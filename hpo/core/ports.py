"""The ports through which the core talks to the outside: an Evaluator runs one backtest with a set of settings, a Tunable
gives a strategy's settings, limits and defaults as plain data, and a HoldoutGuard says where the locked holdout starts and
how many times it has been opened. TrialResult is what one run gives back; it pickles, so it can come back from a spawn
process pool."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable

import pandas as pd


@dataclass(frozen=True, eq=False)
class TrialResult:
    """One run: its returns, one row per trading session (indexed by the session's ISO date, the post-tax return of that
    session; no rows for days without a session), flat metrics (e.g. postTax.cagr, windows.medianExcess; None when the run
    can't compute one), trade count, the lifetime try key, the longest look-back in sessions and the run's manifest."""

    returns: pd.Series
    metrics: dict[str, float | None]
    trades: int
    try_key: str
    lookback_sessions: int
    manifest: dict = field(default_factory=dict)


@runtime_checkable
class Evaluator(Protocol):
    def evaluate(self, params: dict, start: str, end: str) -> TrialResult:
        """Run the strategy with params applied over the ISO dates start..end inclusive."""
        ...


@runtime_checkable
class Tunable(Protocol):
    def space(self, strategy: str) -> tuple[list[dict], list[dict]]:
        """The strategy's tunable settings with their hard limits, and its constraints, as space_from_plain takes them."""
        ...

    def defaults(self, strategy: str, overlays: list[str]) -> dict:
        """The value of every tunable setting in the strategy's config with the overlays applied."""
        ...


@runtime_checkable
class HoldoutGuard(Protocol):
    def first_locked_day(self) -> str:
        """The ISO date the holdout starts; no window may reach it."""
        ...

    def openings(self, strategy: str) -> int:
        """How many times the holdout has been opened for `strategy`; read-only (the HPO engine never opens it)."""
        ...


EvaluatorFactory = Callable[[], Evaluator]
"""Builds an Evaluator inside a worker process; must pickle (the pool uses spawn)."""
