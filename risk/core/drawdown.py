"""Drawdown and volatility caps on the time-weighted NAV index. The drawdown state is rebuilt from the whole series on every run
(no state file): cushion (the default) or steps, both with a floor lock that only a manual restartFrom date lifts."""

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from itertools import pairwise

from risk.core.account import Drawdown

TRADING_DAYS_PER_YEAR = 252
DECIMALS = 6  # drawdown and cap are rounded before comparing: 14.999999999999997% must not fall on the wrong side of 15%


@dataclass(frozen=True)
class CapState:
    """The invested cap after the series' last day. peak is the running maximum since the last restart (0.0 with no history);
    rung is the steps rung (0 = fully invested, len(levels) = flat) and None for cushion; reason names what binds."""

    cap: float
    drawdown_pct: float
    peak: float
    locked: bool
    locked_since: str | None
    rung: int | None
    reason: str


def replay_drawdown(rule: Drawdown, twr: Sequence[tuple[str, float]], rebalance_days: set[str]) -> CapState:
    """The drawdown cap after the last day of twr ((ISO date, index value), ascending). An empty or one-day series is 100%."""
    _check_series(twr)
    if rule.kind == "cushion":
        return _cushion(rule, twr)
    return _steps(rule, twr, rebalance_days)


def volatility_cap(target_pct: float | None, window_days: int, twr: Sequence[tuple[str, float]]) -> float:
    """min(1, target / annualised sample stdev of the last window_days daily log returns); 1.0 when off, short or flat."""
    if target_pct is None:
        return 1.0
    if window_days < 2:
        raise ValueError(f"window_days must be at least 2 for a standard deviation, got {window_days}")
    _check_series(twr)
    if len(twr) - 1 < window_days:
        return 1.0
    values = [v for _, v in twr[-(window_days + 1):]]
    returns = [math.log(b / a) for a, b in pairwise(values)]
    realised = statistics.stdev(returns) * math.sqrt(TRADING_DAYS_PER_YEAR)
    return 1.0 if realised <= 0 else min(1.0, target_pct / realised)


def _cushion(rule: Drawdown, twr: Sequence[tuple[str, float]]) -> CapState:
    """cap = clamp(m x (twr - (1 - maxDD) x peak) / twr, 0, 1), written as m x (maxDD - dd) / (1 - dd) on the rounded drawdown so
    the lock and the cap agree at the floor; a cap of 0 locks until a restartFrom after the lock. At the peak (no drawdown) the
    cap is 1.0 whatever m is: with m x maxDD just under 1 (3.33 x 0.30 = 0.999) the formula would keep 0.1% in cash at every
    new high and name DRAWDOWN as the binding reason."""
    max_dd, m = _need(rule.max_drawdown_pct, "maxDrawdownPct"), _need(rule.multiplier, "multiplier")
    peak, dd, cap, locked, since = 0.0, 0.0, 1.0, False, None
    for day, value in twr:
        if _restarts(rule, locked, since, day):
            peak, locked, since = value, False, None
        peak = max(peak, value)
        dd = _drawdown(peak, value)
        if not locked:
            cap = 1.0 if dd == 0 else 0.0 if dd >= max_dd else round(min(1.0, max(0.0, m * (max_dd - dd) / (1 - dd))), DECIMALS)
            if cap == 0.0:
                locked, since = True, day
    cap = 0.0 if locked else cap
    return CapState(cap, dd, peak, locked, since, None, _reason(cap))


def _steps(rule: Drawdown, twr: Sequence[tuple[str, float]], rebalance_days: set[str]) -> CapState:
    """app/risk/ladder.step without the regime and NAV-above-minimum conditions: a step down at once (skipping rungs); a step up
    of rungsPerWeek on a rebalance day once reRiskAfterWeeks ISO weeks have passed since the last rung change (down, up or
    restart), never above the drawdown's floor rung; the last rung locks flat until a restartFrom after the lock, which resets
    the peak to that day's index and resumes on the second-last rung."""
    levels = rule.levels
    if not levels:
        raise ValueError("steps drawdown rule needs at least one level")
    weeks, per_week = _need(rule.re_risk_after_weeks, "reRiskAfterWeeks"), _need(rule.rungs_per_week, "rungsPerWeek")
    top = len(levels)
    peak, dd, rung, locked, since, changed = 0.0, 0.0, 0, False, None, None
    for day, value in twr:
        if _restarts(rule, locked, since, day):
            peak, rung, locked, since, changed = value, top - 1, False, None, day
        peak = max(peak, value)
        dd = _drawdown(peak, value)
        floor = max((i for i, (level_dd, _) in enumerate(levels, 1) if dd >= level_dd), default=0)
        if floor > rung:
            rung, changed = floor, day
        if day in rebalance_days and not locked and floor < rung < top and _weeks_between(changed, day) >= weeks:
            rung, changed = max(floor, rung - per_week), day
        if rung == top and not locked:
            locked, since = True, day
    cap = levels[rung - 1][1] if rung else 1.0
    return CapState(cap, dd, peak, locked, since, rung, _reason(cap))


def _restarts(rule: Drawdown, locked: bool, since: str | None, day: str) -> bool:
    """A restartFrom lifts a lock only when it is after the day the lock began and on or before today; it fires once, because
    a later lock begins after it."""
    return locked and rule.restart_from is not None and since is not None and since < rule.restart_from <= day


def _drawdown(peak: float, value: float) -> float:
    return round((peak - value) / peak, DECIMALS)


def _reason(cap: float) -> str:
    return "DRAWDOWN" if cap < 1.0 else "NONE"


def _weeks_between(first: str | None, last: str) -> int:
    """Whole ISO weeks from the week of first to the week of last (0 in the same Monday-to-Sunday week)."""
    if first is None:
        return 0
    monday = lambda d: (dt := date.fromisoformat(d)).toordinal() - dt.weekday()
    return (monday(last) - monday(first)) // 7


def _need[T](value: T | None, key: str) -> T:
    if value is None:
        raise ValueError(f"drawdown rule is missing {key}")
    return value


def _check_series(twr: Sequence[tuple[str, float]]) -> None:
    """Dates are ISO days in strictly ascending order; values are finite and positive (an index cannot reach zero)."""
    previous = ""
    for day, value in twr:
        if not (isinstance(day, str) and len(day) == 10 and _is_day(day)):
            raise ValueError(f"twr date {day!r} is not an ISO date (YYYY-MM-DD)")
        if day <= previous:
            raise ValueError(f"twr dates must be strictly ascending: {day} after {previous}")
        if not (math.isfinite(value) and value > 0):
            raise ValueError(f"twr value on {day} must be finite and positive, got {value!r}")
        previous = day


def _is_day(text: str) -> bool:
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True
