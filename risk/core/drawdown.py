"""Drawdown and volatility caps on the time-weighted NAV index. The drawdown state is rebuilt from the whole series on every run
(no state file): cushion (the default) or steps, both with a floor lock that only a manual restartFrom date lifts. Stepper is the
rule one day at a time; replay_drawdown runs a fresh one over the series, and the backtest keeps one and adds a day a session."""

import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from itertools import pairwise

from risk.core.account import Drawdown

TRADING_DAYS_PER_YEAR = 252
STUCK_ORDERS, STUCK_SESSIONS = 4, 20  # a cushion cap too small for this many smallest orders, on an index still for that many sessions, locks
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


def replay_drawdown(rule: Drawdown, twr: Sequence[tuple[str, float]], rebalance_days: set[str], smallest: float = 0.0) -> CapState:
    """The drawdown cap after the last day of twr ((ISO date, index value), ascending). An empty or one-day series is 100%.
    smallest: as Stepper."""
    stepper = Stepper(rule, smallest)
    for day, value in twr:
        stepper.step(day, value, day in rebalance_days)
    return stepper.state()


class Stepper:
    """The drawdown cap built one day at a time: step adds the series' next (day, value), state is the cap after the last day
    stepped. replay_drawdown is a fresh Stepper over the whole series, so a caller that keeps one and steps each new day (the
    backtest, one day a session) gets what a replay of the series so far gives. The rule is fixed: a caller whose rule changes
    (a new restartFrom) starts a new Stepper and steps the series again. smallest: the smallest new order as a share of NAV
    (minOrder.newPctOfNav), which tells a cushion cap nothing can be bought under (_stuck); 0 leaves that check out."""

    def __init__(self, rule: Drawdown, smallest: float = 0.0) -> None:
        self.rule, self._smallest = rule, smallest
        self._value, self._still = 0.0, 0  # cushion only: the last value, and the sessions it has not moved
        if rule.kind == "cushion":
            self._max_dd, self._m = _need(rule.max_drawdown_pct, "maxDrawdownPct"), _need(rule.multiplier, "multiplier")
        else:
            if not rule.levels:
                raise ValueError("steps drawdown rule needs at least one level")
            self._weeks, self._per_week = _need(rule.re_risk_after_weeks, "reRiskAfterWeeks"), _need(rule.rungs_per_week, "rungsPerWeek")
        self._last = ""  # the last day stepped
        self._peak, self._dd, self._cap, self._locked, self._since = 0.0, 0.0, 1.0, False, None
        self._rung, self._changed = 0, None  # steps only: the rung and the day it last changed

    def step(self, day: str, value: float, rebalance: bool) -> None:
        """Add the series' next day (strictly after the last one); rebalance says whether it is a rebalance day (steps re-risk
        only on one)."""
        _check_point(day, value, self._last)
        self._last = day
        if self.rule.kind == "cushion":
            self._cushion(day, value)
        else:
            self._steps(day, value, rebalance)

    def state(self) -> CapState:
        """The cap after the last day stepped (100% before any)."""
        if self.rule.kind == "cushion":
            # locked only when the cap reached 0, and the cap is not recomputed while locked: _cap is 0 then
            return CapState(self._cap, self._dd, self._peak, self._locked, self._since, None, _reason(self._cap))
        cap = self.rule.levels[self._rung - 1][1] if self._rung else 1.0
        return CapState(cap, self._dd, self._peak, self._locked, self._since, self._rung, _reason(cap))

    def _cushion(self, day: str, value: float) -> None:
        """cap = clamp(m x (twr - (1 - maxDD) x peak) / twr, 0, 1), written as m x (maxDD - dd) / (1 - dd) on the rounded drawdown
        so the lock and the cap agree at the floor; a cap of 0 locks until a restartFrom after the lock. At the peak (no
        drawdown) the cap is 1.0 whatever m is: with m x maxDD just under 1 (3.33 x 0.30 = 0.999) the formula would keep 0.1% in
        cash at every new high and name DRAWDOWN as the binding reason."""
        if _restarts(self.rule, self._locked, self._since, day):
            self._peak, self._locked, self._since = value, False, None
        self._peak = max(self._peak, value)
        dd = self._dd = _drawdown(self._peak, value)
        self._still = self._still + 1 if math.isclose(value, self._value, rel_tol=1e-9) else 0
        self._value = value
        if not self._locked:
            max_dd, m = self._max_dd, self._m
            self._cap = 1.0 if dd <= 0 else 0.0 if dd >= max_dd else round(min(1.0, max(0.0, m * (max_dd - dd) / (1 - dd))), DECIMALS)
            if self._cap <= 0 or self._stuck():
                self._cap, self._locked, self._since = 0.0, True, day

    def _stuck(self) -> bool:
        """Whether the cap has stopped all buying short of 0: it holds fewer than STUCK_ORDERS smallest orders, and the index has not
        moved for STUCK_SESSIONS, so nothing is held or bought. Then the index, and with it the cap, never moves again; only a lock
        can be restarted. Under a cap this low a strategy that stays in cash by its own choice locks too."""
        return self._still >= STUCK_SESSIONS and self._cap < STUCK_ORDERS * self._smallest

    def _steps(self, day: str, value: float, rebalance: bool) -> None:
        """The old live ladder's step (before the risk manager) without the regime and NAV-above-minimum conditions: a step down
        at once (skipping rungs); a step up of rungsPerWeek on a rebalance day once reRiskAfterWeeks ISO weeks have passed since
        the last rung change (down, up or restart), never above the drawdown's floor rung; the last rung locks flat until a
        restartFrom after the lock, which resets the peak to that day's index and resumes on the second-last rung."""
        levels = self.rule.levels
        top = len(levels)
        if _restarts(self.rule, self._locked, self._since, day):
            self._peak, self._rung, self._locked, self._since, self._changed = value, top - 1, False, None, day
        self._peak = max(self._peak, value)
        dd = self._dd = _drawdown(self._peak, value)
        floor = max((i for i, (level_dd, _) in enumerate(levels, 1) if dd >= level_dd), default=0)
        if floor > self._rung:
            self._rung, self._changed = floor, day
        if (rebalance and not self._locked and floor < self._rung < top
                and _weeks_between(self._changed, day) >= self._weeks):
            self._rung, self._changed = max(floor, self._rung - self._per_week), day
        if self._rung == top and not self._locked:
            self._locked, self._since = True, day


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
        _check_point(day, value, previous)
        previous = day


def _check_point(day: str, value: float, previous: str) -> None:
    """One point of the series after previous ("" for the first)."""
    if not (isinstance(day, str) and len(day) == 10 and _is_day(day)):
        raise ValueError(f"twr date {day!r} is not an ISO date (YYYY-MM-DD)")
    if day <= previous:
        raise ValueError(f"twr dates must be strictly ascending: {day} after {previous}")
    if not (math.isfinite(value) and value > 0):
        raise ValueError(f"twr value on {day} must be finite and positive, got {value!r}")


def _is_day(text: str) -> bool:
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True
