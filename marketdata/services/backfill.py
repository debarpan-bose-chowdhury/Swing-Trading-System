"""Backfill and first fill (spec 6.10): fill the store from start to the newest final session, resumable.

Order: calendar (each year not stored yet, and the newest year) -> stock bars by day from the whole-market sources (one write a
session: the day's instrument list, its ISIN renames as symbol links, and its bars; resumes after the newest stored session) ->
instruments (today's list) -> stock bars by stock from the per-stock sources, for the range no whole-market source reaches (one write
a stock, the range split at each source's history_start; resumes after the last stock done) -> index bars a year at a time -> corporate
actions a year at a time from the whole-market and site sources, then once over the whole range from the per-stock sources (first_seen
is each action's ex-date) -> TRI. The lock is held throughout; every write commits on its own, so a stopped backfill keeps what it
stored and the next call goes on from there.

Symbol links come from the ISIN chain in the day files as each day is stored (an ISIN that moves to a new symbol links old -> new,
core.links.isin_links); the point-in-time membership is computed at read time from the stored bars' traded value, so neither needs a
pass of its own once the bars are stored.
"""

import logging
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta

import pandas as pd

from marketdata.config import CalendarRef, load_env
from marketdata.core.calendar import IST, Calendar
from marketdata.core.models import BAR_COLS
from marketdata.core.ports import CorporateActions, DailyBars, Instruments
from marketdata.core.validate import too_many_rejects
from marketdata.errors import Busy, NotPublished
from marketdata.services import mailer, reference, steps
from marketdata.services.run import CallLog, Run, RunResult, StepFailed, busy
from marketdata.services.steps import day_before, fetch_actions, store_actions, store_instruments
from marketdata.services.update import _aware, open_store, sources_for
from marketdata.storage.duckdb_store import Store

FIRST_DAY = "2007-09-17"
log = logging.getLogger("marketdata.backfill")


def run_backfill(
    cfg: dict,
    start: str = FIRST_DAY,
    end: str | None = None,
    sources=None,
    store: Store | None = None,
    *,
    now: datetime | None = None,
    env: Mapping[str, str] | None = None,
    smtp: Callable | None = None,
    sleep: Callable[[float], None] | None = None,
) -> RunResult:
    """Fill start .. end (default: the newest final session as of now; never later). Same sources, store, lock and exit codes as
    run_update; now (aware) is for tests."""
    date.fromisoformat(start)
    if end is not None:
        date.fromisoformat(end)
    now = datetime.now(IST) if now is None else now
    _aware(now)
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
    mailer.send(cfg.get("mail"), f"[Market Data] backfill {result.status.upper()}", result.summary, env, smtp)
    return result


def _backfill(cfg: dict, start: str, end: str | None, now: datetime, sources, store: Store, env, sleep) -> RunResult:
    calendar, calls = CalendarRef(Calendar(store.calendar())), CallLog()
    built, close = sources_for(cfg, env, sources, calendar, now, calls)
    try:
        run = Run(cfg, store, built, calls, calendar, now, sleep=sleep)
        final = lambda: calendar.last_final_session(now, cfg["session"]["finalAfterIST"]).isoformat()  # noqa: E731
        run.step("calendar", lambda: reference.calendar_step(run, years(store, start, min(end or final(), final())), strict=False))
        run.newest = min(end or final(), final())
        if run.newest < start:
            raise ValueError(f"start {start} is after the newest final session {run.newest}")
        run.step("dailyBars", lambda: day_pass(run, start))
        run.step("instruments", lambda: reference.instruments_step(run))
        run.step("stockBars", lambda: stock_pass(run, start))
        run.step("indexBars", lambda: index_pass(run, list(cfg["indices"]), start))
        run.step("corporateActions", lambda: actions_pass(run, start))
        run.step("totalReturn", lambda: reference.tri_step(run, start=start))
        return run.finish("backfill")
    finally:
        if close:
            built.close()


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


def day_pass(run: Run, start: str) -> None:
    """Every session from start (or after the newest stored one) through the newest final session that a whole-market source
    reaches, oldest first, one write a session: the day's instruments (renames linked by ISIN) and its bars. A day whose answer is
    mostly rejected (quality rejectShareRollback) is stored without bars and logged (day_rolled_back). A session no source has, followed
    by one that has, is a day_missing issue; empty sessions at the end fail the step and are asked again next run."""
    names = _whole(run, "dailyBars", DailyBars)
    if not names:
        return
    first = max(start, min(run.sources.registry[n].limits.history_start for n in names))
    prev = run.store.last_session("bars")
    after = prev if prev is not None and prev >= first else day_before(first)
    days = run.calendar.sessions_between(after, run.newest)
    if not days:
        return
    router = run.router_for({"dailyBars": names, "instruments": _whole(run, "instruments", Instruments)})
    equity = run.store.instruments("equity")
    previous = run.store.bars(equity.instrument_id.tolist(), after, after)[list(BAR_COLS)] if prev is not None and after == prev else None
    known = run.store.actions(None, days[0], days[-1])  # actions come later (actions_pass); those stored already help check_bars
    empty, seen = [], None
    for day in days:
        try:
            listed = router.fetch("instruments", day) if router.order["instruments"] else None
            got = router.fetch_day_bars(day, _symbols(run, listed), previous, [a for a in known if a.ex_date == day])
        except NotPublished:
            if day == run.newest:
                run.behind.append(f"dailyBars: {day} not published yet; the next run fetches it")
                break
            empty.append((day, None))
            continue
        if got.rows.empty:
            empty.append((day, got))
            continue
        rejected = sum(r.severity == "reject" and r.rule != "missing_all_sources" for r in got.rejections)
        rolled = too_many_rejects(rejected, rejected + len(got.rows), run.cfg["quality"])
        with run.write(day) as w:
            for missing, answer in empty:
                run.issue(w, "day_missing", f"no source gave any bar for {missing} though {day} has bars: a holiday the calendar lacks?", day=missing)
                if answer is not None:
                    run.log_rejections(w, answer.rejections, skip=lambda r: r.rule == "missing_all_sources")
            if listed is not None:
                run.log_rejections(w, listed.rejections)
                if listed.data and set(listed.data) != seen:  # the list rarely changes from one day to the next
                    store_instruments(run, w, list(listed.data), day)
                    seen = set(listed.data)
            if rolled:
                run.issue(w, "day_rolled_back", f"{rejected} of {rejected + len(got.rows)} bars rejected: none of {day} stored", day=day)
            else:
                w.upsert_bars(got.rows)
            run.log_rejections(w, got.rejections, skip=lambda r: r.rule == "missing_all_sources")
        empty = []
        if not rolled:
            previous = got.rows[list(BAR_COLS)]
            run.caught.setdefault("dailyBars", []).append(day)
    if empty:
        with run.write(None, data=False) as w:
            for _, answer in empty:
                if answer is not None:
                    run.log_rejections(w, answer.rejections, skip=lambda r: r.rule == "missing_all_sources")
        raise StepFailed(f"no source gave any bar for {empty[0][0]} .. {empty[-1][0]}")


def _symbols(run: Run, listed) -> list[str]:
    """The day's stocks: the whole-market instrument list when it came, else the stored ones."""
    if listed is not None and listed.data:
        return sorted({i.symbol for i in listed.data if i.kind == "equity"})
    return sorted(run.store.instruments("equity").symbol)


def stock_pass(run: Run, start: str) -> None:
    """Each stored stock's bars from the per-stock sources, from start to the day before the whole-market sources begin (all of it
    when there is none); one write a stock, resumable (run mark backfillStocks: the range and the last stock done). The range is cut at
    each per-stock source's history_start, so an older range goes to a source that has it."""
    names = _per_stock(run)
    whole = _whole(run, "dailyBars", DailyBars)
    reg = run.sources.registry
    stop = day_before(min(reg[n].limits.history_start for n in whole)) if whole else run.newest
    stop = min(stop, run.newest)
    if not names or stop < start:
        return
    cuts = sorted({reg[n].limits.history_start for n in names if start < reg[n].limits.history_start <= stop})
    bounds = [start, *cuts]
    segments = [(s, day_before(e)) for s, e in zip(bounds, cuts, strict=False)] + [(bounds[-1], stop)]
    key = f"{start} {stop}"
    mark = run.store.mark("backfillStocks") or ""
    done = mark[len(key) + 1 :] if mark.startswith(key + " ") else ""
    router = run.router_for({"dailyBars": names})
    count = 0
    for symbol in sorted(run.store.instruments("equity").symbol):
        if symbol <= done:
            continue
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
            w.set_mark("backfillStocks", f"{key} {symbol}")
    if count:
        run.caught.setdefault("stockBars", []).append(f"{count} stock(s) {start} .. {stop}")


def index_pass(run: Run, names: list[str], start: str) -> None:
    """Index bars from start, a year at a time (each year resumes after the newest stored bar). A year no source gave is a note;
    the step fails only when none did."""
    failed = []
    spans = chunks(start, run.newest)
    for s, e in spans:
        try:
            steps.index_step(run, names, start=s, end=e)
        except StepFailed as exc:
            failed.append(f"{s[:4]}: {exc}")
    if failed and len(failed) == len(spans):
        raise StepFailed("; ".join(failed))
    if failed:
        run.notes.append("indexBars: " + "; ".join(failed))


def actions_pass(run: Run, start: str) -> None:
    """Corporate actions from start through the newest stored stock bars: the whole-market and site sources a year at a time (run mark
    backfillActions: checked through), then the per-stock sources once over the whole range, adding only actions not stored. Each
    action's first_seen is its ex-date. Sets the update's mark corporateActions, so the update goes on from here."""
    through = run.store.last_session("bars")
    order = run.order.get("corporateActions", [])
    if not order or through is None or through < start:
        return
    reg = run.sources.registry
    per = [n for n in order if isinstance(reg[n], CorporateActions) and getattr(reg[n], "whole_market", None) is False]
    bulk = [n for n in order if isinstance(reg[n], CorporateActions) and n not in per]
    symbols = sorted(run.store.instruments("equity").symbol)
    done = run.store.mark("backfillActions")
    found, failed = 0, []
    for s, e in chunks(start if done is None or done < start else _next_day(done), through) if bulk else []:
        actions, rejections, answered = fetch_actions(run, s, e, symbols, names=bulk, pad_from=s)
        with run.write(None, data=answered > 0) as w:
            run.log_rejections(w, rejections)
            if answered:
                store_actions(run, w, actions, None)
                w.set_mark("backfillActions", e)
        found += len(actions)
        if not answered:
            failed.append(f"{s} .. {e}")
    if per and run.store.mark("backfillPerStock") != f"{start} {through}":
        actions, rejections, answered = fetch_actions(run, start, through, symbols, names=per, replace=False)
        with run.write(None, data=answered > 0) as w:
            run.log_rejections(w, rejections)
            if answered:
                store_actions(run, w, actions, None)
                w.set_mark("backfillPerStock", f"{start} {through}")
        found += len(actions)
        if not answered:
            failed.append(f"{', '.join(per)} {start} .. {through}")
    if failed:
        raise StepFailed("no source gave corporate actions for " + "; ".join(failed))
    with run.write(None, data=False) as w:
        w.set_mark("corporateActions", through)
    run.caught.setdefault("corporateActions", []).append(f"{start} .. {through}: {found} action(s)")


def _next_day(day: str) -> str:
    return (date.fromisoformat(day) + timedelta(days=1)).isoformat()
