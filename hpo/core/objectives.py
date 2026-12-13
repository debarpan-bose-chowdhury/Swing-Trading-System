"""The goal registry: each goal's metric key, fixed direction and absolute plateau tolerance; the metrics a cap may name (the
goals' and two exposure metrics) and the caps every study gets unless it names them; and the score of a run's metrics against
a goal and caps (higher is better; a missing metric or a broken cap is infeasible and scores worst)."""

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class Goal:
    """A goal: the metric key it reads, whether higher is better, and how far from the best a plateau neighbour may be."""

    name: str
    key: str
    maximise: bool
    tolerance: float

    def shown(self, value: float) -> float:
        """A score (see score) back in the goal's own units: a minimised goal's score negated back (never -0.0)."""
        return value if self.maximise else 0.0 - value


def _goal(name: str, maximise: bool, tolerance: float) -> tuple[str, Goal]:
    return name, Goal(name, name, maximise, tolerance)


GOALS: dict[str, Goal] = dict(
    [
        _goal("windows.medianExcess", True, 0.01),
        _goal("windows.share", True, 0.1),
        _goal("postTax.cagr", True, 0.01),
        _goal("postTax.sharpe", True, 0.1),
        _goal("postTax.sortino", True, 0.1),
        _goal("postTax.calmar", True, 0.1),
        _goal("postTax.maxDrawdown", True, 0.02),
        _goal("postTax.ulcerIndex", False, 0.02),
    ]
)
DEFAULT_GOAL = "windows.medianExcess"
METRIC_KEYS = frozenset(goal.key for goal in GOALS.values())

# exposure.investedShare: mean over sessions of invested value / NAV (0..1); exposure.longestCashSessions: the longest run of
# consecutive sessions with less than 5% invested. A run stuck in cash must not pass as a low-risk win.
EXPOSURE_KEYS = frozenset({"exposure.investedShare", "exposure.longestCashSessions"})
CAP_KEYS = METRIC_KEYS | EXPOSURE_KEYS
DEFAULT_CAPS: dict[str, dict] = {"exposure.investedShare": {"min": 0.2}, "exposure.longestCashSessions": {"max": 252}}


def _value(metrics: dict, key: str) -> float | None:
    value = metrics.get(key)
    if value is None:
        return None
    value = float(value)
    return None if math.isnan(value) else value


def score(goal: Goal, metrics: dict, caps: dict) -> tuple[float, bool]:
    """The goal's value to maximise (minimised goals negated) and whether the run is feasible. Caps are {key: {"min": x}}
    and/or {"max": y}, inclusive."""
    value = _value(metrics, goal.key)
    if value is None:
        return -math.inf, False
    for key, cap in caps.items():
        capped = _value(metrics, key)
        if capped is None or ("min" in cap and capped < cap["min"]) or ("max" in cap and capped > cap["max"]):
            return -math.inf, False
    return (value if goal.maximise else -value), True
