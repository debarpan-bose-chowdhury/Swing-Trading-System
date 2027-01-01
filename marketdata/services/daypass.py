"""The day pass: stock bars session by session, oldest first, one write a session (all of a day's rows or none) that also stores the
day's instrument list: new listings, the stocks still listed that day (so one listed and delisted inside a caught-up span is stored),
and renames linked on the day they happened (steps.store_instruments). A span caught up this way has the same stocks as one
backfilled; the backfill runs it over every session it lacks, the update over the sessions after its newest stored one.

A past day's list comes from the whole-market instrument sources (each day's file); the newest final session's from the whole
instruments order, whose first source may serve today's list only, joined with that day's own file (the order's first list may leave
ETFs out); when that file is not out, every stock with a bar the session before is asked too (one delisted that day logs one
missing_all_sources). With no list, the stored stocks listed that day are asked.

A session no source has any bar for, followed by one that has, is an issue (day_missing: a holiday the calendar lacks, most likely);
empty sessions at the end fail the pass and are asked again next run, unless (backfill) the session after them has stored stock bars,
which makes them day_missing too (the same rule, on what is stored). An empty session a source failed on (source_failed: an outage,
not NoData) is never day_missing: it fails the pass, naming the ways out; the backfill goes on past it (the next backfill asks it
again), the update stops there (the next update asks it again). A day mostly rejected (quality rejectShareRollback) is stored
without bars (day_rolled_back) and fails the pass, so it is asked again; the update stops there, so it never stores past a hole. A day
every source keeps rejecting stays stuck until quality.rejectShareRollback is raised (in the file MARKETDATA_CONFIG names; point it at
an override file if none is set) and the run is repeated; the failure says so.

A day before a non-ISIN link's date that carries both its old and its new symbol (in its bars or its list), not both with an ISIN,
refuses that link in the same write (Writer.refuse_crossed_links, issue link_conflict): before the rename the new symbol was another
company's.

Rows of a symbol the store doesn't hold once the day's list is stored (refused, or not adopted: e.g. a rename the store judged the
wrong way round) are left out with a bars_refused issue, so one symbol can't fail the day.
"""

from collections.abc import Sequence

import pandas as pd

from marketdata.core.models import BAR_COLS
from marketdata.core.ports import Instruments
from marketdata.core.validate import too_many_rejects
from marketdata.errors import NotPublished
from marketdata.services.history import DORMANT_AFTER, next_session, shift
from marketdata.services.routing import DayBars, Fetched, Router
from marketdata.services.run import Progress, Run, StepFailed
from marketdata.services.steps import store_instruments
from marketdata.storage.duckdb_store import Writer


def alive_symbols(run: Run, equity: pd.DataFrame, through: str, day: str) -> set[str]:
    """The stocks alive on day: a bar stored in the quality.dormantAfterSessions sessions through `through` (today's dead-ticker
    rule), or listed after the first of those sessions and on or before day."""
    dormant = int(run.cfg["quality"].get("dormantAfterSessions", DORMANT_AFTER))
    since = shift(run.calendar, through, max(dormant - 1, 0))
    recent = run.store.bars(equity.instrument_id.tolist(), since, through)
    listed = equity.listed.astype(object).where(equity.listed.notna(), "").astype(str)
    return set(recent.symbol) | set(equity.symbol[(listed > since) & (listed <= day)])


def listed_on(equity: pd.DataFrame, day: str) -> list[str]:
    """The stored stocks listed on day (an unknown listing: listed all along). No source sets delisted yet (architecture.md, known
    shortcuts), so a stock that has left stays on this list."""
    starts = equity.listed.astype(object).where(equity.listed.notna(), "").astype(str)
    ends = equity.delisted.astype(object).where(equity.delisted.notna(), "9999-12-31").astype(str)
    return sorted(equity.symbol[(starts <= day) & (ends > day)])


def _fetch_list(router: Router | None, day: str) -> Fetched | None:
    if router is None or not router.order.get("instruments"):
        return None
    try:
        return router.fetch("instruments", day)
    except NotPublished:
        return None


def _day_list(run: Run, past: Router | None, final: str, day: str) -> tuple[Fetched | None, bool]:
    """The day's instrument list, and whether the day's own file (past) answered. A past day's list comes from its own file. The
    newest final session's comes from the whole instruments order, and its stocks are joined with that day's own file when it is
    out: the first source may serve a listing that leaves some kinds out (NSE's EQUITY_L.csv lists no ETFs), and fetch_day_bars
    keeps only the names on the list, so every ETF's bar was lost each newest session (Beast, 21-24 Dec 2026). A stock on both, by
    symbol or ISIN (a rename's old symbol in the file, its new one on the site), keeps the order's record."""
    own = _fetch_list(past, day)
    has_own = own is not None and bool(own.data)
    if day != final:
        return own, has_own
    got = _fetch_list(run.router, day)
    notes = (got.rejections if got is not None else []) + (own.rejections if own is not None else [])
    if not has_own:
        if got is not None:
            return Fetched(got.data, got.source, notes), False
        return (Fetched(None, None, notes) if notes else None), False
    if got is None or not got.data:
        return Fetched(own.data, own.source, notes), True
    stocks = [i for i in got.data if i.kind == "equity"]
    named, isins = {i.symbol for i in stocks}, {i.isin for i in stocks if i.isin}
    extra = [i for i in own.data if i.kind == "equity" and i.symbol not in named and not (i.isin and i.isin in isins)]
    return Fetched(list(got.data) + extra, got.source, notes), True


def _with_previous(names: list[str], listed: Fetched | None, equity: pd.DataFrame, previous: pd.DataFrame) -> list[str]:
    """names and every stock with a bar the session before: the newest session asked without its own file. A stock whose ISIN the
    list already names under another symbol (renamed today) is left out, so it is not asked under both."""
    isins = {i.isin for i in listed.data if i.kind == "equity" and i.isin} if listed is not None and listed.data else set()
    renamed = set(equity.symbol[equity["isin"].isin(isins)]) - set(names)  # a symbol two instruments share is a plain set member
    return sorted(set(names) | (set(previous.symbol) - renamed))


def _next_listed(run: Run, listed: str | None, day: str, skipped: set[str]) -> bool:
    """Whether no session lies between listed and day but those that had no bars in this pass (holidays the calendar lacks, say)."""
    p = shift(run.calendar, day, 1)
    while p in skipped and p != listed:
        p = shift(run.calendar, p, 1)
    return p == listed


def day_pass(run: Run, days: Sequence[str], router: Router, *, wrapped: Sequence = (), update: bool = False) -> tuple | None:
    """Store days (sessions, oldest first) through router (its dailyBars order). wrapped: the router's per-stock sources (barstep.Alive),
    told each day which stocks are alive, so only those are asked of them. update: the daily update's pass, which logs a stock missing
    from every source only when it is alive and stops at a rolled-back day. Returns (router, day, answer) of the newest session
    stored."""
    if not days:
        return None
    final = run.calendar.last_final_session(run.now, run.cfg["session"]["finalAfterIST"]).isoformat()
    reg = run.sources.registry
    whole_lists = [n for n in run.order.get("instruments", []) if isinstance(reg[n], Instruments) and getattr(reg[n], "whole_market", False)]
    past = run.router_for({"instruments": whole_lists}) if whole_lists else None
    equity = run.store.instruments("equity")
    known = run.store.actions(None, days[0], days[-1])
    rollback = run.cfg["quality"]
    empty: list[tuple[str, DayBars | None]] = []
    skipped, rolled, outage = set(), [], []
    last, last_rows, newest, seen, before, before_day, refused = None, None, None, None, None, None, set()
    progress = Progress("dailyBars", len(days))
    for day, following in zip(days, [*days[1:], None], strict=True):
        progress.tick(day)
        p = shift(run.calendar, day, 1)
        alive: set[str] = set()
        if last_rows is not None and (last == p or p in skipped):
            previous = last_rows
        else:
            rows = run.store.bars(equity.instrument_id.tolist(), p, p)
            previous = rows[list(BAR_COLS)] if len(rows) else None
        if before is not None and not _next_listed(run, before_day, day, skipped):
            before = None  # days fills holes: a rename since then happened on a session between, not on this one
        listed, has_own = _day_list(run, past, final, day)
        names = sorted({i.symbol for i in listed.data if i.kind == "equity"}) if listed is not None and listed.data else listed_on(equity, day)
        if day == final and not has_own and previous is not None:
            names = _with_previous(names, listed, equity, previous)
        if update:
            alive = alive_symbols(run, equity, p, day) | (set(names) - set(equity.symbol))  # a stock the store doesn't hold yet is new
            for source in wrapped:
                source.alive = alive
        try:
            got = router.fetch_day_bars(day, names, previous, [a for a in known if a.ex_date == day])
        except NotPublished:
            if day == run.newest:
                run.behind.append(f"dailyBars: {day} not published yet; the next run fetches it")
                break
            empty.append((day, None))
            skipped.add(day)
            continue
        if got.rows.empty:
            empty.append((day, got))
            skipped.add(day)
            continue
        if update and any(_outage(answer) for _, answer in empty):
            break  # the update never stores past an outage: the next update asks it again
        lost = sum(r.severity == "reject" and r.rule != "missing_all_sources" and r.symbol not in got.used for r in got.rejections)
        roll = too_many_rejects(lost, lost + len(got.rows), rollback)
        keep = got.rows
        with run.write(day) as w:
            outage += _missing(run, w, empty, f"{day} has bars")
            stocks = [i for i in listed.data if i.kind == "equity"] if listed is not None and listed.data else []
            told = {i.symbol for i in stocks if i.isin}
            w.refuse_crossed_links(set(keep.symbol) | {i.symbol for i in stocks}, day, told)  # a rename's new symbol another company held before it
            if listed is not None:
                run.log_rejections(w, listed.rejections)
                # The list rarely changes from one day to the next. A span's last day is stored all the same: when later sessions are
                # held already, it dates a rename between the two on the day after it.
                if listed.data and (set(listed.data) != seen or following is None or following != next_session(run.calendar, day)):
                    _, refused = store_instruments(run, w, list(listed.data), day, before)
                    seen = set(listed.data)
                    equity = run.store.instruments("equity")
                if listed.data and day == final:
                    w.set_mark("instruments", day)  # the instruments step has nothing left to do this session
            out = refused & set(keep.symbol)
            for symbol in sorted(out):
                run.issue(w, "bars_refused", f"{symbol}: its instrument was refused (instrument_refused); its bar of {day} left out", symbol=symbol, day=day)
            odd = set(keep.symbol) - set(equity.symbol) - out  # only a symbol not held under its own name is looked up
            for symbol in w.unknown(odd) if odd else []:
                out.add(symbol)
                run.issue(w, "bars_refused", f"{symbol}: the store holds no instrument under it on {day}; its bar left out", symbol=symbol, day=day)
            keep = keep[~keep.symbol.isin(out)]
            if roll:
                run.issue(w, "day_rolled_back", f"{lost} of {lost + len(got.rows)} bars rejected: none of {day} stored", day=day)
            else:
                w.upsert_bars(keep)
            run.log_rejections(w, got.rejections, skip=lambda r, a=alive: r.rule == "missing_all_sources" and (not update or r.symbol not in a))
        empty = []
        if listed is not None and listed.data:
            before, before_day = {i.isin: i.symbol for i in listed.data if i.kind == "equity" and i.isin}, day
        if roll:
            skipped.add(day)
            rolled.append(day)
            if update:
                break
            continue
        last, last_rows, newest = day, keep[list(BAR_COLS)], (router, day, got)
        run.caught.setdefault("dailyBars", []).append(day)
    after = next_session(run.calendar, empty[-1][0]) if empty and not update else None
    if after is not None and run.store.bar_dates(after, after):  # the next session is stored: these are a holiday the calendar lacks
        with run.write(None, data=False) as w:
            outage += _missing(run, w, empty, f"{after} has stored bars")
        empty = []
    if empty:
        with run.write(None, data=False) as w:
            for _, answer in empty:
                if answer is not None:
                    run.log_rejections(w, answer.rejections, skip=lambda r: r.rule == "missing_all_sources")
        outage += [day for day, answer in empty if _outage(answer)]
    if outage:
        again = "the update stops there and the next update asks it again" if update else "the next backfill asks it again"
        raise StepFailed(
            f"a source failed on {', '.join(outage[:3])}{' ...' if len(outage) > 3 else ''} and none had it: not stored; {again}. If it keeps"
            f" failing, put {outage[0]}.csv (its bhavcopy) in an nseFiles.localDirs folder, or a {outage[0]}.missing marker if it had no session"
        )
    if empty:
        raise StepFailed(f"no source gave any bar for {empty[0][0]} .. {empty[-1][0]}")
    if rolled:
        raise StepFailed(
            f"{len(rolled)} session(s) mostly rejected and not stored ({', '.join(rolled[:5])}): asked again next run; if every source keeps"
            " rejecting it, raise quality.rejectShareRollback in the file MARKETDATA_CONFIG names (point MARKETDATA_CONFIG at an override"
            " file if none is set) and rerun"
        )
    return newest


def _outage(answer: DayBars | None) -> bool:
    """A source failed on the day (not NotPublished, not NoData): an outage, not a holiday."""
    return answer is not None and any(r.rule == "source_failed" for r in answer.rejections)


def _missing(run: Run, w: Writer, empty: Sequence[tuple[str, DayBars | None]], why: str) -> list[str]:
    """A day_missing issue for each empty session no source failed on (a holiday the calendar lacks, most likely), with its answer's
    rejections. A session a source failed on (an outage) gets no day_missing, so it stays a hole asked again; those sessions are
    returned."""
    failed = []
    for missing, answer in empty:
        if answer is not None:
            run.log_rejections(w, answer.rejections, skip=lambda r: r.rule == "missing_all_sources")
        if _outage(answer):
            failed.append(missing)
            continue
        run.issue(w, "day_missing", f"no source gave any bar for {missing} though {why}: a holiday the calendar lacks?", day=missing)
    return failed
