"""Backfill and first fill (architecture.md §8, Backfill): fill every session from start to the newest final session that the store lacks, resumable.

Order: calendar (each year not stored yet, and the newest year) -> special sessions (calendar.SPECIAL_SESSIONS in the range, which
NSE's holiday list lacks: reference.special_sessions_step) -> symbol changes (NSE's symbol-change file and the manual map, as exact
links, before any day is stored: services.symbols) -> stock bars by day from the whole-market sources over every session from start
(or their history start) that has no stock bars (daypass.day_pass: one write a session holding the day's instrument list, its
renames as symbol links, and its bars) -> instruments (today's list) -> stock bars by stock from the per-stock sources, for the
range no whole-market source reaches (one write a stock, the range split at each source's history_start; resumes after the last
stock done) -> a reach check (a span before every source's history start is reported, never ok) -> index bars a year at a time, each
session an index lacks -> inferred holidays (the weekdays before 2011 no file had a bar for: reference.inferred_holidays_step) ->
corporate actions a year at a time from the whole-market and site sources over the span not checked yet, then once over the whole
range from the per-stock sources (first_seen is each action's ex-date) -> TRI, each session it lacks. The lock is held throughout;
every write commits on its own, so a stopped backfill keeps what it stored and the next call goes on from there, and a later call
from an earlier start fills the earlier span.

A backfill that ends with no failed step moves run mark backfillFrom down to its start when its range joins the span already covered
(history_mark: never over a hole between them); until the mark reaches config historyStart the update reports behind.

Symbol links come from the symbol-change file and the manual map first, then from the ISIN chain in the day files as each day is
stored (a rename the ISIN chain sees on two consecutive sessions replaces the file's link of that pair); the point-in-time membership is computed at read time
from the stored bars' traded value, so neither needs a pass of its own once the bars are stored.
"""

import logging
from collections.abc import Callable, Mapping
from datetime import date, datetime

import pandas as pd

from marketdata.config import CalendarRef, SourceSet, load_env
from marketdata.core.calendar import HALTED_SESSIONS, IST, Calendar
from marketdata.core.models import day_before, next_day
from marketdata.core.ports import CorporateActions, DailyBars
from marketdata.core.universe import FUND_ISIN
from marketdata.errors import Busy, NotPublished
from marketdata.services import mailer, reference, steps, symbols
from marketdata.services.actions import LIQUID_INR, fetch_actions, log_vetted, store_actions, vet
from marketdata.services.daypass import alive_symbols, day_pass
from marketdata.services.history import FIRST_DAY, shift
from marketdata.services.run import CallLog, Progress, Run, RunResult, StepFailed, busy
from marketdata.services.update import _aware, open_store, sources_for
from marketdata.storage.duckdb_store import Store

log = logging.getLogger("marketdata.backfill")


def check_range(start: str, end: str | None, now: datetime) -> None:
    """ValueError for a range no backfill can fill: not ISO dates, ending before it starts, or starting after today."""
    date.fromisoformat(start)
    if end is not None and date.fromisoformat(end).isoformat() < start:
        raise ValueError(f"start {start} is after end {end}")
    _aware(now)
    today = now.astimezone(IST).date().isoformat()
    if start > today:
        raise ValueError(f"start {start} is after today {today}")


def run_backfill(
    cfg: dict,
    start: str = FIRST_DAY,
    end: str | None = None,
    sources: SourceSet | Mapping[str, object] | None = None,
    store: Store | None = None,
    *,
    now: datetime | None = None,
    env: Mapping[str, str] | None = None,
    smtp: Callable | None = None,
    sleep: Callable[[float], None] | None = None,
) -> RunResult:
    """Fill start .. end (default: the newest final session as of now; never later). Same sources, store, lock and exit codes as
    run_update; now (aware) is for tests. Bad arguments raise ValueError before anything is opened or written."""
    now = datetime.now(IST) if now is None else now
    check_range(start, end, now)
    env = load_env() if env is None else env
    owned = store is None
    try:
        if owned:
            store = open_store(cfg, env)
        with store.hold():
            result = _backfill(cfg, start, end, now, sources, store, env, sleep)
    except Busy as exc:
        log.warning("backfill: %s", exc)
        return busy(str(exc))
    finally:
        if owned and store is not None:
            store.close()
    log.info("%s", result.summary)
    mailer.report(cfg.get("mail"), f"[Market Data] backfill {result.status.upper()}", result, env, smtp)
    return result


def _backfill(cfg: dict, start: str, end: str | None, now: datetime, sources: SourceSet | Mapping[str, object] | None, store: Store,
              env: Mapping[str, str], sleep: Callable[[float], None] | None) -> RunResult:
    calendar, calls = CalendarRef(Calendar(store.calendar())), CallLog()
    built, close = sources_for(cfg, env, sources, calendar, now, calls)
    try:
        with Run(cfg, store, built, calls, calendar, now, sleep=sleep) as run:  # an error outside a step ends the run failed
            final = lambda: calendar.last_final_session(now, cfg["session"]["finalAfterIST"]).isoformat()
            run.step("calendar", lambda: reference.calendar_step(run, years(store, start, min(end or final(), final())), strict=False))
            run.newest = min(end or final(), final())
            if run.newest < start:
                run.failed.append(f"backfill: start {start} is after the newest final session {run.newest}")
                return run.finish("backfill")
            run.step("specialSessions", lambda: reference.special_sessions_step(run, start, run.newest))
            run.step("symbolChanges", lambda: symbols.symbol_changes_step(run, backfill=True))
            run.step("dailyBars", lambda: bars_by_day(run, start))
            run.step("instruments", lambda: reference.instruments_step(run))
            run.step("stockBars", lambda: stock_pass(run, start))
            run.step("dailyBarsReach", lambda: reach_check(run, start))
            run.step("indexBars", lambda: index_pass(run, list(cfg["indices"]), start))
            run.step("inferredHolidays", lambda: reference.inferred_holidays_step(run))
            run.step("corporateActions", lambda: actions_pass(run, start))
            run.step("totalReturn", lambda: reference.tri_step(run, start=start))
            stored = store.last_session("bars")
            if stored is not None and stored < run.newest and not any(b.startswith("dailyBars") for b in run.behind):
                run.behind.append(f"dailyBars: stored through {stored}; python -m marketdata update fetches the rest")
            if not run.failed:
                history_mark(run, start)
            return run.finish("backfill")
    finally:
        if close:
            built.close()


def history_mark(run: Run, start: str) -> None:
    """Move run mark backfillFrom down to start only when this run's range joins the span it already covers (it ends on or after the
    session before the mark), or, with no mark yet, when no stock bar is stored after the run's newest session (the update goes on
    from there). Otherwise the sessions between are a hole the mark must not claim: it stays, with a note."""
    done, last = run.store.mark("backfillFrom"), run.store.last_session("bars")
    if done and start >= done:
        return
    joins = run.newest >= shift(run.calendar, done, 1) if done else last is not None and last <= run.newest
    if not joins:
        between = f"the span backfilled from {done}" if done else f"the bars stored through {last}" if last else "any stored stock bar"
        run.notes.append(f"history: {start} .. {run.newest} doesn't reach {between}; backfillFrom stays {done or 'unset'}"
                         f" (backfill --from {start} with no --to fills the sessions between)")  # fmt: skip
        return
    with run.write(None, data=False) as w:
        w.set_mark("backfillFrom", start)


def years(store: Store, start: str, end: str) -> list[int]:
    """The years start .. end whose holidays the store lacks, and end's year always (its list may have grown)."""
    stored = {d[:4] for d in store.calendar()}
    last = int(end[:4])
    return [y for y in range(int(start[:4]), last + 1) if y == last or str(y) not in stored]


def chunks(start: str, end: str) -> list[tuple[str, str]]:
    """start .. end cut at each new year."""
    out, s = [], start
    while s <= end:
        e = min(f"{s[:4]}-12-31", end)
        out.append((s, e))
        s = f"{int(s[:4]) + 1}-01-01"
    return out


def _whole(run: Run, dataset: str, port: type) -> list[str]:
    reg = run.sources.registry
    return [n for n in run.order.get(dataset, []) if isinstance(reg[n], port) and getattr(reg[n], "whole_market", False)]


def _per_stock(run: Run) -> list[str]:
    reg = run.sources.registry
    return [n for n in run.order.get("dailyBars", []) if isinstance(reg[n], DailyBars) and not reg[n].whole_market]


def bars_by_day(run: Run, start: str) -> None:
    """Every session from start (or the whole-market sources' history start) through the newest final session that has no stock
    bars and no day_missing issue (a holiday the calendar lacks isn't asked again; a halted session is), oldest first, by the day pass
    over the whole-market sources."""
    names = _whole(run, "dailyBars", DailyBars)
    if not names:
        return
    first = max(start, min(run.sources.registry[n].limits.history_start for n in names))
    if first > run.newest:
        return
    have = run.store.bar_dates(first, run.newest) | (set(run.store.issues(first, kinds=["day_missing"]).date) - set(HALTED_SESSIONS))
    have -= refused_days(run, first) | fundless_days(run, first)
    days = [d for d in run.calendar.sessions_between(day_before(first), run.newest) if d not in have]
    day_pass(run, days, run.router_for({"dailyBars": names}))


def refused_days(run: Run, first: str) -> set[str]:
    """The sessions from first on whose bar of a stock was left out (issue bars_refused: its instrument was refused that day) where
    the store now holds that stock but not that bar: a fix that lets the instrument in (an ETF whose ISIN changed) makes the next
    backfill ask those days again. Each is asked again once: a (stock, day) refused by more than one run is left out, so a stock
    refused for good doesn't make every backfill read its days again. A stock the store doesn't hold at all is not asked."""
    refused = run.store.issues(first, kinds=["bars_refused"])
    if refused.empty:
        return set()
    runs = refused.groupby(["symbol", "date"]).run_id.nunique()
    refused = refused.set_index(["symbol", "date"]).loc[runs[runs == 1].index].reset_index()
    if refused.empty:
        return set()
    held = run.store.instruments("equity")
    ids = dict(zip(held.symbol, held.instrument_id, strict=True))
    wanted = refused[refused.symbol.isin(ids)]
    if wanted.empty:
        return set()
    stored = run.store.bars([int(ids[s]) for s in set(wanted.symbol)], first, run.newest)
    have = set(zip(stored.symbol, stored.date, strict=True))
    return {d for s, d in zip(wanted.symbol, wanted.date, strict=True) if (s, d) not in have}


def fundless_days(run: Run, first: str) -> set[str]:
    """The sessions stored with stock bars but no fund's, though an earlier one from first on has some: funds trade every session, so
    these were stored from a list without them (before Dec 2026 the newest session's was: EQUITY_L names no fund)."""
    held = run.store.instruments("equity")
    is_fund = held["isin"].astype(object).fillna("").astype(str).str.startswith(FUND_ISIN)
    if not is_fund.any():
        return set()
    funds = run.store.bar_dates(first, run.newest, [int(i) for i in held.instrument_id[is_fund]])
    return {d for d in run.store.bar_dates(first, run.newest) if d > min(funds)} - funds if funds else set()


def reach_check(run: Run, start: str) -> None:
    """A span before every dailyBars source's history start can't be filled: fail, naming it, rather than report ok."""
    reg = run.sources.registry
    reach = [reg[n].limits.history_start for n in run.order.get("dailyBars", []) if isinstance(reg[n], DailyBars)]
    if not reach:
        raise StepFailed("no dailyBars source to fill from")
    if min(reach) > start:
        raise StepFailed(f"no source reaches {start} .. {day_before(min(reach))}: not filled (the earliest history start is {min(reach)})")


def stock_pass(run: Run, start: str) -> None:
    """Each stored stock's bars from the per-stock sources, from start to the day before the whole-market sources begin (all of it
    when there is none); one write a stock, resumable (run mark backfillStocks: start and the cuts, the range's end, the last stock
    done). The range is cut at each per-stock source's history_start, so an older range goes to a source that has it."""
    names = _per_stock(run)
    whole = _whole(run, "dailyBars", DailyBars)
    reg = run.sources.registry
    stop = day_before(min(reg[n].limits.history_start for n in whole)) if whole else run.newest
    stop = min(stop, run.newest)
    if not names or stop < start:
        return
    cuts = sorted({reg[n].limits.history_start for n in names if start < reg[n].limits.history_start <= stop})
    key = " ".join([start, *cuts])  # not the range's end: with no whole-market source that is the newest session, which moves daily
    mark_key, mark_stop, done = ((run.store.mark("backfillStocks") or "").split("|") + ["", "", ""])[:3]
    if mark_key == key and mark_stop:
        stop = min(stop, mark_stop)  # a resumed pass keeps its range; the update fetches the sessions after it
    else:
        done = ""
    cuts = [c for c in cuts if c <= stop]
    bounds = [start, *cuts]
    segments = [(s, day_before(e)) for s, e in zip(bounds, cuts, strict=False)] + [(bounds[-1], stop)]
    router = run.router_for({"dailyBars": names})
    count = 0
    todo = [s for s in sorted(run.store.instruments("equity").symbol) if s > done]
    progress = Progress(f"stockBars {', '.join(names)} {start} .. {stop}{f' (resumed after {done})' if done else ''}", len(todo))
    for symbol in todo:
        progress.tick(symbol)
        frames, rejections = [], []
        for s, e in segments:
            try:
                got = router.fetch("dailyBars", symbol, s, e)
            except NotPublished:
                continue
            rejections += got.rejections
            if got.data is not None and len(got.data):
                frames.append(got.data)
        with run.write(None, data=bool(frames)) as w:
            run.log_rejections(w, rejections)
            if frames:
                try:
                    w.upsert_bars(pd.concat(frames, ignore_index=True).drop_duplicates(["symbol", "date"]))
                    count += 1
                except ValueError as exc:
                    run.issue(w, "stock_refused", str(exc)[:300], symbol=symbol)
            w.set_mark("backfillStocks", f"{key}|{stop}|{symbol}")
    if count:
        run.caught.setdefault("stockBars", []).append(f"{count} stock(s) {start} .. {stop}")


def index_pass(run: Run, names: list[str], start: str) -> None:
    """Index bars from start, a year at a time (each year resumes after the newest stored bar). A year no source gave is a note;
    the step fails only when none did."""
    failed = []
    spans = chunks(start, run.newest)
    progress = Progress("indexBars years", len(spans))
    for s, e in spans:
        progress.tick(s[:4])
        try:
            steps.index_step(run, names, start=s, end=e)
            reference.inferred_holidays_step(run, e)  # now, so a resumed run does not ask this year's holidays again
        except StepFailed as exc:
            failed.append(f"{s[:4]}: {exc}")
    if failed and len(failed) == len(spans):
        raise StepFailed("; ".join(failed))
    if failed:
        run.notes.append("indexBars: " + "; ".join(failed))


def _unanswered(run: Run, per: list[str], alive: set[str]) -> list[str]:
    """The stocks still trading that a per-stock source's last actions call gave no answer for (Yahoo.unanswered); no answer for a
    stock that stopped trading is taken as it is: Yahoo drops those."""
    return sorted({s for name in per for s in getattr(run.sources.registry[name], "unanswered", ())} & alive)


def actions_pass(run: Run, start: str) -> None:
    """Corporate actions from start through the newest stored stock bars: the whole-market and site sources a year at a time over the
    span not checked yet (run mark backfillActions: "from through", the one span checked; an earlier start extends it back, newest
    year first, so it stays one span), then the per-stock sources over the span they haven't checked (run mark backfillPerStock:
    "from through"; an earlier start asks only the span before it, a later newest session nothing, as the update's actions go on from
    there), adding only actions not stored. A stock that still trades and got no answer is asked once more, then logged and kept in the
    run mark backfillPerStockMissed, which the next backfill asks again over the span checked. Each action's first_seen is its
    ex-date. Sets the update's mark corporateActions, so the update goes on from here."""
    through = run.store.last_session("bars")
    order = run.order.get("corporateActions", [])
    if not order or through is None or through < start:
        return
    reg = run.sources.registry
    per = [n for n in order if isinstance(reg[n], CorporateActions) and getattr(reg[n], "whole_market", None) is False]
    bulk = [n for n in order if isinstance(reg[n], CorporateActions) and n not in per]
    symbols = sorted(run.store.instruments("equity").symbol)
    span = (run.store.mark("backfillActions") or "").split()
    lo, hi = (span[0], span[1]) if len(span) == 2 else (None, None)
    passes = [list(reversed(chunks(start, day_before(lo)))) if lo and start < lo else [], chunks(next_day(hi), through) if hi and hi < through else []]
    if lo is None:
        passes = [[], chunks(start, through)]
    failed = []
    for spans in passes if bulk else []:
        checked, found = [], 0
        progress = Progress(f"corporateActions {', '.join(bulk)} years", len(spans))
        for s, e in spans:
            progress.tick(s[:4])
            batches, rejections = fetch_actions(run, s, e, symbols, names=bulk, pad_from=s)
            batches, told = vet(run, batches, least_value=LIQUID_INR)
            with run.write(None, data=bool(batches)) as w:
                run.log_rejections(w, rejections)
                log_vetted(run, w, told)
                if batches:
                    found += store_actions(run, w, batches, None)
                    lo, hi = min(s, lo or s), max(e, hi or e)
                    w.set_mark("backfillActions", f"{lo} {hi}")
            if not batches:
                failed.append(f"{s} .. {e}")
                break  # the checked span stays one span; the next backfill goes on from here
            checked.append((s, e))
        if checked:
            first, last = min(c[0] for c in checked), max(c[1] for c in checked)
            run.caught.setdefault("corporateActions", []).append(f"{first} .. {last}: {found} action(s)")
    span = (run.store.mark("backfillPerStock") or "").split()
    checked = (span[0], span[1]) if len(span) == 2 else None
    upto = min(day_before(checked[0]), through) if checked else through  # never keyed on the newest session, which moves daily
    owed = sorted(set((run.store.mark("backfillPerStockMissed") or "").split()) & set(symbols))
    asks = [(*checked, owed)] if per and checked and owed else []
    if per and start <= upto:
        asks.append((start, upto, symbols))
    alive = alive_symbols(run, run.store.instruments("equity"), through, through) if asks else set()
    missed: set[str] = set()
    for first, last, asked in asks:
        log.info("corporateActions: %s for %d stocks, %s .. %s", ", ".join(per), len(asked), first, last)
        batches, rejections = fetch_actions(run, first, last, asked, names=per)
        silent = _unanswered(run, per, alive)
        if batches and silent:
            again, also = fetch_actions(run, first, last, silent, names=per)
            batches, rejections, silent = batches + again, rejections + also, _unanswered(run, per, alive)
        missed |= set(silent)
        stored = 0
        with run.write(None, data=bool(batches)) as w:
            run.log_rejections(w, rejections)
            if batches:
                stored = store_actions(run, w, batches, None, replace=False)
                if asked is symbols:
                    w.set_mark("backfillPerStock", f"{start} {checked[1] if checked else through}")
                w.set_mark("backfillPerStockMissed", " ".join(sorted(missed)))
                if silent:
                    text = f"{len(silent)} stock(s) that still trade got no answer from {', '.join(per)}: {', '.join(silent[:10])}"
                    run.issue(w, "source_empty", text, source=per[0])
                    run.notes.append(f"corporateActions: {text}; the next backfill asks again")
        if batches:
            run.caught.setdefault("corporateActions", []).append(f"{', '.join(per)} {first} .. {last}: {stored} action(s)")
        else:
            failed.append(f"{', '.join(per)} {first} .. {last}")
    if failed:
        raise StepFailed("no source gave corporate actions for " + "; ".join(failed))
    with run.write(None, data=False) as w:
        w.set_mark("corporateActions", through)

