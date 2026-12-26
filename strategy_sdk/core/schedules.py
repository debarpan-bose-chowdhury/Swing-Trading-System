"""Schedule blocks: when a strategy runs, which days rebalance and when its orders execute (design S4: timing belongs to the strategy;
the SDK gives the blocks). The calendar rules themselves are the market data layer's (conventions 7: one implementation per rule):
these blocks only call its calendar through the context.

The market's week is Monday to Friday: a weekend special session never rebalances and never executes orders. A week's rebalance day
is its last trading day; a month's is the last week's rebalance day that falls in the month (a holiday can move it either way).
Orders execute at the next weekday session's open, or at the run day's own close (for backtests: a live run starts after the close)."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime
from typing import Literal

from strategy_sdk.core.context import CalendarLike, SessionContext
from strategy_sdk.core.types import ExecuteAt, RunPlan

Frequency = Literal["daily", "weekly", "monthly"]
Runs = Literal["every_trading_day", "rebalance_days"]
FREQUENCIES = ("daily", "weekly", "monthly")
WEEKDAYS = ("MON", "TUE", "WED", "THU", "FRI")


def _day(value: str | date) -> date:
    if isinstance(value, datetime):  # a Timestamp too: its date, never its time
        return value.date()
    return value if isinstance(value, date) else date.fromisoformat(value)


def is_weekday_session(calendar: CalendarLike, day: str | date) -> bool:
    """A Monday-Friday trading day."""
    d = _day(day)
    return d.weekday() < 5 and calendar.is_trading_day(d)


def week_rebalance_day(calendar: CalendarLike, day: str | date) -> str | None:
    """The last Monday-Friday trading day of the ISO week holding `day`; None when the week has none."""
    got = calendar.live_rebalance_date(_day(day))
    return got.isoformat() if got else None


def is_week_end(calendar: CalendarLike, day: str | date) -> bool:
    """`day` is its week's rebalance day."""
    return week_rebalance_day(calendar, day) == _day(day).isoformat()


def is_month_end(calendar: CalendarLike, day: str | date) -> bool:
    """`day` is its week's rebalance day and the next week that has one has it in another month."""
    return is_week_end(calendar, day) and calendar.scheduled(_day(day), "monthly")


def next_session(calendar: CalendarLike, day: str | date) -> str:
    """The first Monday-Friday trading day after `day`."""
    return calendar.execution_date(_day(day)).isoformat()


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
    rebalance days; orders execute at the next session's open, or at the day's own close."""
    _check_runs(runs)
    return _plan(ctx, rebalances(ctx.calendar, ctx.day, frequency), runs, execute_at, frequency)


def on_weekdays(ctx: SessionContext, weekdays: Iterable[str], runs: Runs = "every_trading_day", execute_at: ExecuteAt = "open") -> RunPlan:
    """Rebalance on set weekdays (MON to FRI) that are trading days."""
    _check_runs(runs)
    chosen = tuple(w.upper() for w in weekdays)
    wrong = [w for w in chosen if w not in WEEKDAYS]
    if not chosen or wrong:
        raise ValueError(f"weekdays must be some of {', '.join(WEEKDAYS)} (got {list(weekdays)!r})")
    rebalance = is_weekday_session(ctx.calendar, ctx.day) and WEEKDAYS[_day(ctx.day).weekday()] in chosen
    return _plan(ctx, rebalance, runs, execute_at, "/".join(chosen))


def _plan(ctx: SessionContext, rebalance: bool, runs: Runs, execute_at: ExecuteAt, label: str) -> RunPlan:
    if not is_weekday_session(ctx.calendar, ctx.day):
        return RunPlan(False, False, None, execute_at, "not a weekday trading session")
    if runs == "rebalance_days" and not rebalance:
        return RunPlan(False, False, None, execute_at, f"not a {label} rebalance day")
    reason = f"{label} rebalance day" if rebalance else f"daily check between {label} rebalances"
    execute_on = ctx.day if execute_at == "close" else next_session(ctx.calendar, ctx.day)
    return RunPlan(True, rebalance, execute_on, execute_at, reason)


def _check_runs(runs: str) -> None:
    if runs not in ("every_trading_day", "rebalance_days"):
        raise ValueError(f"runs must be every_trading_day or rebalance_days (got {runs!r})")
