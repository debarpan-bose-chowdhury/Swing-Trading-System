"""The session's checks (design 6.12, S13). Each check has a code, says what it looked at, and either passes or raises
StrategyCheckFailed: that strategy sends no signals that day, the caller emails the check, the risk manager's own sells still go out.

| Code | Fails when |
|---|---|
| DATA_NOT_READY | the market data layer says the day is not complete |
| SECTION_ERROR | a section raised, or returned the wrong type, or a value in its answer is not what the field takes; or the memory
  (ctx.state) holds a value that can't be saved |
| SESSION_ERROR | something outside the sections stopped the session (a data port error, for one) |
| LOOKAHEAD | a section was handed data after the run date (a faulty data port) |
| SHORT_HISTORY | the calendar has fewer sessions up to the day than the strategy's warm-up |
| CLOSE_NOT_LIVE | a live, paper or shadow day plans its orders at the close: the daily run starts after the close, so they could not fill |
| EXECUTE_DAY | a live, paper or shadow day plans its orders for a day that is not a trading day after the run day |
| EMPTY_UNIVERSE | a rebalance day's universe is empty |
| EMPTY_SCORE | a rebalance day's universe is not empty but no stock has a score |
| BAD_SCORE | a score is not a finite number, or scores a stock outside the universe, or repeats one |
| BAD_EXIT | an exit sells a stock not held or more shares than held; a stop that is not a price above 0 |
| BAD_TARGET | a weight outside 0 to 1, weights adding up above 1, shares worth more than the portfolio, a target that sells
  more of a stock than its exit does |
| NO_NAV | weight targets on a portfolio whose value is not above 0 |
| MISSING_PRICE | a stock an order needs has no price on the run date (a held stock without one, and no order, only warns) |
| MISSING_STOP | a buy without a stop, or with a stop not below its price |
| EMPTY_DECISION | a rebalance day ends with no orders and nothing held, and the strategy gives no reason for holding cash |
"""

from __future__ import annotations

from strategy_sdk.core.errors import StrategyCheckFailed
from strategy_sdk.core.types import Check

CODES = ("DATA_NOT_READY", "SECTION_ERROR", "SESSION_ERROR", "LOOKAHEAD", "SHORT_HISTORY", "CLOSE_NOT_LIVE", "EXECUTE_DAY",
         "EMPTY_UNIVERSE", "EMPTY_SCORE", "BAD_SCORE", "BAD_EXIT", "BAD_TARGET", "NO_NAV", "MISSING_PRICE", "MISSING_STOP", "EMPTY_DECISION")


class Checks:
    """The checks a session ran, in order. passed() records a pass; fail() records the failure and raises."""

    def __init__(self) -> None:
        self.ran: list[Check] = []

    def passed(self, code: str, detail: str = "") -> None:
        _known(code)
        self.ran.append(Check(code, True, detail))

    def require(self, ok: bool, code: str, detail: str, passed_detail: str = "") -> None:
        """passed(code) when ok, else fail(code, detail)."""
        if ok:
            self.passed(code, passed_detail)
        else:
            self.fail(code, detail)

    def fail(self, code: str, detail: str) -> None:
        _known(code)
        self.ran.append(Check(code, False, detail))
        raise StrategyCheckFailed(code, detail, tuple(self.ran))


def _known(code: str) -> None:
    if code not in CODES:
        raise ValueError(f"unknown check {code!r}")
