"""The daily update (spec 6.8): bring the store up to the newest final session, as often as it is run.

Order: calendar -> stock bars (every session since the newest stored, by the day pass: each day's instrument list with its bars, so
a missed span has its listings, delistings and renames on their own days; then the sample check against the next source) ->
instruments (today's list, when the day pass didn't store it) -> market caps -> index bars -> corporate actions -> surveillance lists
-> TRI -> health summary (and mail, if set). The spec lists instruments before bars; they come after so a rename inside a missed span
is dated on its day, not on today. The run holds the writer lock throughout (another writer: busy, exit 2, nothing written). Each
step commits on its own and works out what to fetch from the store, so running twice does nothing the second time and a missed or
failed run is caught up by the next one.

Exit codes: 0 ok, 1 failed or partial (a step failed; earlier steps stay committed), 2 busy, 3 behind (the newest final session's
stock bars or benchmark bar aren't out yet, a data set needs a backfill first, or no backfill has yet covered config historyStart:
run mark backfillFrom; the update still stores what it can).

A credentialed source (SmartAPI) whose login is refused is recorded in the store and skipped by later runs until clear_refusal, so a
wrong MPIN costs one refused login, not one per scheduled retry.
"""

import logging
from collections.abc import Callable, Mapping
from datetime import datetime

from marketdata.config import CalendarRef, SourceSet, build_sources, home, load_env
from marketdata.core.calendar import Calendar
from marketdata.errors import Busy
from marketdata.services import actions, barstep, mailer, reference, steps
from marketdata.services.run import CLEARED, CallLog, Run, RunResult, busy, next_run_id, standing_refusals
from marketdata.storage.duckdb_store import Store

FIRST_DAY = "2007-09-17"  # config historyStart's default
log = logging.getLogger("marketdata.update")


def _aware(now: datetime) -> None:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone aware (IST or UTC)")


def open_store(cfg: dict, env: Mapping[str, str]) -> Store:
    lock = cfg["lock"]
    return Store.open(home(cfg, env), read_only=False, wait_seconds=float(lock["readerWaitSeconds"]), stale_after_hours=float(lock["staleAfterHours"]))


def sources_for(cfg: dict, env: Mapping[str, str], sources, calendar: CalendarRef, now: datetime, calls: CallLog) -> tuple[SourceSet, bool]:
    """(the run's SourceSet, whether this run built it and so closes it). sources may be a SourceSet or a plain name -> source dict."""
    if isinstance(sources, SourceSet):
        return sources, False
    if sources is not None:
        return SourceSet(dict(sources)), False
    return build_sources(cfg, env, calendar=calendar, now=lambda: now, on_call=calls), True


def run_update(
    cfg: dict,
    now: datetime,
    sources=None,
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
    mailer.send(cfg.get("mail"), f"[Market Data] update {result.status.upper()} {result.sessions[-1] if result.sessions else ''}".strip(),
                result.summary, env, smtp)  # fmt: skip
    return result


def _update(cfg: dict, now: datetime, sources, store: Store, env: Mapping[str, str], sleep) -> RunResult:
    calendar, calls = CalendarRef(Calendar(store.calendar())), CallLog()
    built, close = sources_for(cfg, env, sources, calendar, now, calls)
    try:
        run = Run(cfg, store, built, calls, calendar, now, sleep=sleep)
        run.step("calendar", lambda: reference.calendar_step(run))
        run.newest = calendar.last_final_session(now, cfg["session"]["finalAfterIST"]).isoformat()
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
        history_check(run)
        return run.finish("update")
    finally:
        if close:
            built.close()


def history_check(run: Run) -> None:
    """Behind until a backfill has covered config historyStart (history_problems)."""
    run.behind.extend(history_problems(run.cfg, run.store, run.calendar))


def history_problems(cfg: dict, store: Store, calendar: Calendar, through: str | None = None) -> list[str]:
    """Why the stored history can't be trusted (empty when it can): no backfill has covered config historyStart (run mark backfillFrom:
    the earliest start a finished backfill covered), so a store an update filled alone, or a backfill stopped part way, is never
    reported ok; or a session from the mark (with no mark: from the oldest stored stock bars) through the newest stored stock bars (on
    or before through, if given) has none and no day_missing issue explains it, naming that hole, so a hole the mark claims is never
    reported ok either. Each line starts "history:"."""
    want = cfg.get("historyStart") or FIRST_DAY
    done = store.mark("backfillFrom")
    covered = bool(done) and done <= want
    last = store.last_session("bars", as_of=through)
    if covered and last is None:
        return [f"history: no stock bars stored though backfillFrom is {done}; run python -m marketdata backfill --from {want}"]
    have = store.bar_dates(done if covered else want, last) if last else set()
    first = done if covered else min(have, default=None)
    logged = set(store.issues(first, kinds=["day_missing"]).date) if first else set()
    holes = [d for d in calendar.sessions_between(steps.day_before(first), last) if d not in have and d not in logged] if first else []
    span = f"{holes[0]} .. {holes[-1]}" if len(holes) > 1 else holes[0] if holes else ""
    if not covered:
        have_text = f"backfilled from {done} only" if done else "no backfill has finished yet"
        gap = f"; {len(holes)} session(s) in {span} have no stock bars" if holes else ""
        return [f"history: {have_text}{gap}; run python -m marketdata backfill --from {want}"]
    if holes:
        return [f"history: {len(holes)} session(s) in {span} have no stock bars though backfillFrom is {done};"
                f" run python -m marketdata backfill --from {holes[0]}"]  # fmt: skip
    return []


def refusals(store: Store) -> dict[str, str]:
    """Source -> why it is skipped: a login refusal no clear_refusal has cleared yet."""
    return standing_refusals(store)


def clear_refusal(store: Store, source: str) -> bool:
    """Let later runs try source again after a stored login refusal (fix its credentials first). False when none stood."""
    if source not in standing_refusals(store):
        return False
    with store.hold(), store.write(None, next_run_id(store)) as w:
        w.log_issue(CLEARED, f"{source}: login refusal cleared by hand; the next run tries it again", source=source)
    return True
