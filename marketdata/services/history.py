"""The update's rules that the read API shares, apart from the update so a reader loads no provider: session arithmetic, the source
refusals that outlast a run, and why stored history can't be trusted. Imports only core and the store."""

from datetime import date, timedelta

from marketdata.core.calendar import Calendar
from marketdata.storage.duckdb_store import Store

FIRST_DAY = "2007-09-17"  # config historyStart's default
BENCHMARK = "NIFTY 50"  # its newest bar missing is "behind" (live regime checks read it); another index's lag is a note
DORMANT_AFTER = 5  # sessions; config quality.dormantAfterSessions overrides
REFUSED, CLEARED = "source_refused", "source_cleared"


def day_before(day: str) -> str:
    return (date.fromisoformat(day) - timedelta(days=1)).isoformat()


def next_session(calendar: Calendar, day: str) -> str:
    """The first trading day after day."""
    d = date.fromisoformat(day) + timedelta(days=1)
    while not calendar.is_trading_day(d):
        d += timedelta(days=1)
    return d.isoformat()


def shift(calendar: Calendar, day: str, sessions: int) -> str:
    """The trading day `sessions` sessions before day (sessions >= 0)."""
    d = date.fromisoformat(day)
    while sessions > 0:
        d -= timedelta(days=1)
        sessions -= calendar.is_trading_day(d)
    return d.isoformat()


def standing_refusals(store: Store, through: str | None = None) -> dict[str, str]:
    """Source -> the detail of its login refusal that no later clear_refusal has cleared; through: as known on that day (refusals
    and clears dated on or before it; None: now)."""
    out: dict[str, str] = {}
    rows = store.issues(kinds=(REFUSED, CLEARED))
    if through is not None:
        rows = rows[rows.date <= through]
    for row in rows.itertuples(index=False):
        if row.kind == REFUSED:
            out[row.source] = f"{row.detail} (on {row.date})"
        else:
            out.pop(row.source, None)
    return out


def history_problems(cfg: dict, store: Store, calendar: Calendar, through: str | None = None) -> list[str]:
    """Why the stored history can't be trusted (empty when it can): no backfill has covered config historyStart (run mark backfillFrom:
    the earliest start a finished backfill covered), so a store an update filled alone, or a backfill stopped part way, is never
    reported ok; or a session from the mark (with no mark: from the oldest stored stock bars) through the newest stored stock bars (on
    or before through, if given) has none and no day_missing issue explains it, naming that hole, so a hole the mark claims is never
    reported ok either. Each line starts "history:". The mark is read as it stands now, also for a through in the past."""
    want = cfg.get("historyStart") or FIRST_DAY
    done = store.mark("backfillFrom")
    covered = bool(done) and done <= want
    last = store.last_session("bars", as_of=through)
    if covered and last is None:
        return [f"history: no stock bars stored though backfillFrom is {done}; run python -m marketdata backfill --from {want}"]
    have = store.bar_dates(done if covered else want, last) if last else set()
    first = done if covered else min(have, default=None)
    logged = set(store.issues(first, kinds=["day_missing"]).date) if first else set()
    holes = [d for d in calendar.sessions_between(day_before(first), last) if d not in have and d not in logged] if first else []
    span = f"{holes[0]} .. {holes[-1]}" if len(holes) > 1 else holes[0] if holes else ""
    if not covered:
        have_text = f"backfilled from {done} only" if done else "no backfill has finished yet"
        gap = f"; {len(holes)} session(s) in {span} have no stock bars" if holes else ""
        return [f"history: {have_text}{gap}; run python -m marketdata backfill --from {want}"]
    if holes:
        return [f"history: {len(holes)} session(s) in {span} have no stock bars though backfillFrom is {done};"
                f" run python -m marketdata backfill --from {holes[0]}"]  # fmt: skip
    return []
