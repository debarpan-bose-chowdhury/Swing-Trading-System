"""The daily update (architecture.md §8): bring the store up to the newest final session, as often as it is run.

Order: calendar -> symbol changes (NSE's symbol-change file once a week and the manual map: renames the day files can't link,
services.symbols) -> stock bars (every session since the newest stored, by the day pass: each day's instrument list with its bars, so
a missed span has its listings, delistings and renames on their own days; then the sample check against the next source) ->
instruments (today's list, when the day pass didn't store it) -> market caps -> index bars -> corporate actions -> surveillance lists ->
TRI -> futures and options (services.contracts, last so a long catch-up delays no other data set; none fetched unless config
sources.contractMaster and sources.contractBars both name a source, and by default neither does) -> health summary (and mail, if
set, when the run has news: services.mailer). Instruments come after the bars so a rename inside a missed
span is dated on its day, not on today. The run holds the writer lock throughout (another writer: busy, exit 2, nothing
written). Each step commits on its own and works out what to fetch from the store, so running twice does nothing the second time and a
missed or failed run is caught up by the next one.

Exit codes: 0 ok, 1 failed or partial (a step failed; earlier steps stay committed), 2 busy, 3 behind (the newest final session's
stock bars or benchmark bar aren't out yet, a data set needs a backfill first, or no backfill has yet covered config historyStart:
run mark backfillFrom; the update still stores what it can).

A scheduled run does nothing once a run has ended ok for the newest final session (up_to_date; run mark updateOk), so the evening's
repeats, a start-up and a log-on work only after a run that failed, was behind, or was not made yet.

A credentialed source (SmartAPI) whose login is refused is recorded in the store and skipped by later runs until clear_refusal, so a
wrong MPIN costs one refused login, not one per scheduled retry.
"""

import logging
from collections.abc import Callable, Mapping
from contextlib import closing
from datetime import datetime

from marketdata.config import CalendarRef, SourceSet, build_sources, home, load_env
from marketdata.core.calendar import Calendar
from marketdata.errors import Busy
from marketdata.services import actions, barstep, contracts, mailer, reference, steps, symbols
from marketdata.services.history import CLEARED, history_problems, standing_refusals
from marketdata.services.run import CallLog, Run, RunResult, busy, next_run_id
from marketdata.storage.duckdb_store import Store

log = logging.getLogger("marketdata.update")
UPDATE_OK = "updateOk"  # run mark: the newest final session an update ended ok for, "" after one that did not


def _aware(now: datetime) -> None:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone aware (IST or UTC)")


def open_store(cfg: dict, env: Mapping[str, str]) -> Store:
    lock = cfg["lock"]
    return Store.open(home(cfg, env), read_only=False, wait_seconds=float(lock["readerWaitSeconds"]), stale_after_hours=float(lock["staleAfterHours"]))


def sources_for(cfg: dict, env: Mapping[str, str], sources: SourceSet | Mapping[str, object] | None, calendar: CalendarRef, now: datetime,
                calls: CallLog) -> tuple[SourceSet, bool]:
    """(the run's SourceSet, whether this run built it and so closes it). sources may be a SourceSet or a plain name -> source dict."""
    if isinstance(sources, SourceSet):
        return sources, False
    if sources is not None:
        return SourceSet(dict(sources)), False
    return build_sources(cfg, env, calendar=calendar, now=lambda: now, on_call=calls), True


def up_to_date(cfg: dict, env: Mapping[str, str], now: datetime) -> str | None:
    """The newest final session as of now when an update has already ended ok for it, else None: a run is needed. Read-only. Anything
    that stops the read (no store yet, another writer, a schema to migrate) is None too: the run itself deals with it."""
    _aware(now)
    try:
        with closing(Store.open(home(cfg, env), read_only=True)) as store:
            newest = Calendar(store.calendar()).last_final_session(now, cfg["session"]["finalAfterIST"]).isoformat()
            return newest if store.mark(UPDATE_OK) == newest else None
    except Exception as exc:
        log.info("no look at the last run (%s); running", type(exc).__name__)
        return None


def run_update(
    cfg: dict,
    now: datetime,
    sources: SourceSet | Mapping[str, object] | None = None,
    store: Store | None = None,
    *,
    env: Mapping[str, str] | None = None,
    smtp: Callable | None = None,
    sleep: Callable[[float], None] | None = None,
) -> RunResult:
    """One update run as of now (an aware datetime, IST or UTC). sources: None builds them from cfg and env (once for the whole run);
    store: None opens the store in home(cfg). smtp and sleep are for tests."""
    _aware(now)
    env = load_env() if env is None else env
    owned = store is None
    try:
        if owned:
            store = open_store(cfg, env)
        with store.hold():
            result = _update(cfg, now, sources, store, env, sleep)
    except Busy as exc:
        log.warning("update: %s", exc)
        return busy(str(exc))
    finally:
        if owned and store is not None:
            store.close()
    log.info("%s", result.summary)
    mailer.report(cfg.get("mail"), f"[Market Data] update {result.status.upper()} {result.sessions[-1] if result.sessions else ''}".strip(),
                  result, env, smtp)  # fmt: skip
    return result


def _update(cfg: dict, now: datetime, sources: SourceSet | Mapping[str, object] | None, store: Store, env: Mapping[str, str],
            sleep: Callable[[float], None] | None) -> RunResult:
    calendar, calls = CalendarRef(Calendar(store.calendar())), CallLog()
    built, close = sources_for(cfg, env, sources, calendar, now, calls)
    try:
        with Run(cfg, store, built, calls, calendar, now, sleep=sleep) as run:  # an error outside a step ends the run failed
            run.step("calendar", lambda: reference.calendar_step(run))
            run.newest = calendar.last_final_session(now, cfg["session"]["finalAfterIST"]).isoformat()
            run.step("symbolChanges", lambda: symbols.symbol_changes_step(run))
            prev = store.last_session("bars")
            last: dict = {}
            run.step("dailyBars", lambda: last.update(day=barstep.bars_step(run, prev)))
            if last.get("day"):
                run.step("sampleCheck", lambda: barstep.sample_step(run, *last["day"]))
            run.step("instruments", lambda: reference.instruments_step(run))
            run.step("marketCaps", lambda: reference.day_only_step(run, "marketCaps", "caps"))
            run.step("indexBars", lambda: steps.index_step(run, list(cfg["indices"])))
            run.step("corporateActions", lambda: actions.actions_step(run, prev))
            run.step("surveillance", lambda: reference.day_only_step(run, "surveillance", "surveillance"))
            run.step("totalReturn", lambda: reference.tri_step(run))
            run.step("contractMaster", lambda: contracts.contracts_step(run, prev))  # last: a long catch-up delays no other data set
            history_check(run)
            with run.write(None, data=False) as w:
                w.set_mark(UPDATE_OK, "" if run.failed or run.behind else run.newest)
            return run.finish("update")
    finally:
        if close:
            built.close()


def history_check(run: Run) -> None:
    """Behind until a backfill has covered config historyStart (history_problems)."""
    run.behind.extend(history_problems(run.cfg, run.store, run.calendar))


def clear_refusal(store: Store, source: str) -> bool:
    """Let later runs try source again after a stored login refusal (fix its credentials first). False when none stood."""
    if source not in standing_refusals(store):
        return False
    with store.hold(), store.write(None, next_run_id(store), kind="maintenance") as w:
        w.log_issue(CLEARED, f"{source}: login refusal cleared by hand; the next run tries it again", source=source)
    return True
