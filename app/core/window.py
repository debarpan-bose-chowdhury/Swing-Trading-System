"""The retry window of a day's run and evaluation: Task Scheduler repeats them hourly from the evening of the session asOf until
retryUntil (engine.json gate.retryUntil, 08:00) the next morning, or the Monday morning after a Friday or a Saturday session, which
Friday's task repeats over (app.adapters.schedule's triggers; tests/app/test_engine.py keeps the two equal). The window is the
scheduler's, so it counts calendar days, not trading days: the last try is the one an hour before its end, which turns a gate not met
into a failed run (no signals for asOf)."""

from datetime import date, datetime, time, timedelta

from app.core.clock import IST

RETRY_MINUTES = 60  # the triggers' repeat interval


def retry_end(asof: date, retry_until: str) -> datetime:
    """When the scheduler's repeats for the session asof stop (IST): retry_until (HH:MM) the next morning, Monday's after a Friday or a Saturday."""
    return datetime.combine(asof + timedelta(days={4: 3, 5: 2}.get(asof.weekday(), 1)), time.fromisoformat(retry_until), IST)


def final_attempt(retry_until: str, now: datetime, asof: date) -> bool:
    """True for the last scheduled try of the session asof: the one in the window's last hour."""
    return now >= retry_end(asof, retry_until) - timedelta(minutes=RETRY_MINUTES)
