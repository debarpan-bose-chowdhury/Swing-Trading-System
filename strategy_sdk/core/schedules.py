"""Schedule blocks: when a strategy runs, which days rebalance and when its orders execute (design S4: timing belongs to the strategy;
the SDK gives the blocks). Everything here reads the market data layer's trading calendar through the context and nothing else.

The market's week is Monday to Friday: a weekend special session never rebalances and never executes orders. A week's rebalance day
is its last trading day; a month's is the last week's rebalance day that falls in the month (a holiday can move it either way)."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Literal

from strategy_sdk.core.context import CalendarLike, SessionContext
from strategy_sdk.core.types import ExecuteAt, RunPlan

Frequency = Literal["daily", "weekly", "monthly"]
Runs = Literal["every_trading_day", "rebalance_days"]
FREQUENCIES = ("daily", "weekly", "monthly")
MAX_GAP_DAYS = 60  # a calendar with no trading weekday in this many days is broken, not quiet


def _day(value: str | date) -> date:
    return value if isinstance(value, date) else date.fromisoformat(value)


def is_weekday_session(calendar: CalendarLike, day: str | date) -> bool:
    """A Monday-Friday trading day."""
    d = _day(day)
    return d.weekday() < 5 and calendar.is_trading_day(d.isoformat())


def week_rebalance_day(calendar: CalendarLike, day: str | date) -> str | None:
    """The last Monday-Friday trading day of the ISO week holding `day`; None when the week has none."""
    monday = _day(day) - timedelta(days=_day(day).weekday())
    for n in range(4, -1, -1):
        d = monday + timedelta(days=n)
        if calendar.is_trading_day(d.isoformat()):
            return d.isoformat()
    return None


def is_week_end(calendar: CalendarLike, day: str | date) -> bool:
    """`day` is its week's rebalance day."""
    return week_rebalance_day(calendar, day) == _day(day).isoformat()


def is_month_end(calendar: CalendarLike, day: str | date) -> bool:
    """`day` is its week's rebalance day and the next week that has one has it in another month."""
    if not is_week_end(calendar, day):
        return False
    d = _day(day)
    monday = d + timedelta(days=7 - d.weekday())
    for _ in range(MAX_GAP_DAYS // 7 + 1):
        following = week_rebalance_day(calendar, monday)
        if following is not None:
            return date.fromisoformat(following).month != d.month
        monday += timedelta(days=7)
    raise ValueError(f"the calendar has no trading weekday in the {MAX_GAP_DAYS} days after {d.isoformat()}")


def next_session(calendar: CalendarLike, day: str | date) -> str:
    """The first Monday-Friday trading day after `day`."""
    d = _day(day)
    for _ in range(MAX_GAP_DAYS):
        d += timedelta(days=1)
        if is_weekday_session(calendar, d):
            return d.isoformat()
    raise ValueError(f"the calendar has no trading weekday in the {MAX_GAP_DAYS} days after {_day(day).isoformat()}")


def rebalances(calendar: CalendarLike, day: str | date, frequency: Frequency) -> bool:
    """Is `day` a rebalance day for the frequency? daily: every weekday session; weekly: the week's last; monthly: the month's last."""
    if frequency not in FREQUENCIES:
        raise ValueError(f"frequency must be one of {', '.join(FREQUENCIES)} (got {frequency!r})")
    if not is_weekday_session(calendar, day):
        return False
    if frequency == "daily":
        return True
    return is_week_end(calendar, day) if frequency == "weekly" else is_month_end(calendar, day)


def every(ctx: SessionContext, frequency: Frequency, runs: Runs = "every_trading_day", execute_at: ExecuteAt = "open") -> RunPlan:
    """The common plan: rebalance at the frequency; run every weekday session (so exits and stops are checked daily) or only on
    rebalance days; orders execute at the next session's open (or close)."""
    if runs not in ("every_trading_day", "rebalance_days"):
        raise ValueError(f"runs must be every_trading_day or rebalance_days (got {runs!r})")
    rebalance = rebalances(ctx.calendar, ctx.day, frequency)
    if not is_weekday_session(ctx.calendar, ctx.day):
        return RunPlan(False, False, None, execute_at, "not a weekday trading session")
    if runs == "rebalance_days" and not rebalance:
        return RunPlan(False, False, None, execute_at, f"not a {frequency} rebalance day")
    reason = f"{frequency} rebalance day" if rebalance else f"daily check between {frequency} rebalances"
    return RunPlan(True, rebalance, next_session(ctx.calendar, ctx.day), execute_at, reason)
