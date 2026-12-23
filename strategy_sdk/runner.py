"""One strategy run session after session for one portfolio (design 6.4: backtest_runner): the strategy's memory is kept between
sessions, as the daily run keeps it in STRATEGY_HOME/_state, and every session goes through the same pipeline as the live run.
The caller's adapter turns its own world (the backtest's View, the live run's day data) into the context's parts: a market port,
the holdings, cash, NAV, the risk manager's room and the charge estimate."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from strategy_sdk.core.context import CalendarLike, HoldingLike, MarketPort, Mode, SessionContext
from strategy_sdk.core.pipeline import run_session
from strategy_sdk.core.state import StrategyState
from strategy_sdk.core.strategy import Strategy
from strategy_sdk.core.types import Decision, RunPlan


class SessionRunner:
    """Runs one strategy for one portfolio, keeping its memory across sessions."""

    def __init__(self, strategy: Strategy, portfolio: str, mode: Mode = "backtest", state: Mapping | None = None) -> None:
        self.strategy, self.portfolio, self.mode = strategy, portfolio, mode
        self.state = StrategyState(state or {})

    def context(self, day: str, calendar: CalendarLike, market: MarketPort, holdings: Sequence[HoldingLike], cash: float, nav: float,
                limits: Any = None, charges: Callable[[str, float], float] | None = None,
                extras: Mapping[str, Any] | None = None) -> SessionContext:
        """The session's context, with this runner's memory."""
        return SessionContext(day, calendar, market, self.portfolio, tuple(holdings), float(cash), float(nav), self.mode, limits,
                              self.state, dict(extras or {}), charges=charges)

    def session(self, ctx: SessionContext, data_status: str | None = None) -> Decision:
        """One session (strategy_sdk.core.pipeline.run_session): raises StrategyCheckFailed, with the memory as it was."""
        return run_session(self.strategy, ctx, data_status)

    def plan(self, ctx: SessionContext) -> RunPlan:
        """The schedule section's answer alone, without running the session or touching the memory (a backtest asks it for its
        first ready day): the section reads a copy of the memory, so a schedule that writes to ctx.state changes nothing kept.
        TypeError when the section returns something else."""
        ctx = replace(ctx, state=StrategyState(ctx.state.snapshot()))
        got = self.strategy.schedule(ctx)
        if not isinstance(got, RunPlan):
            raise TypeError(f"schedule returned {type(got).__name__}, not RunPlan")
        return got
