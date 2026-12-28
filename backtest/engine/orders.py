"""The backtest engine's order and decision types: what SdkStrategy (backtest.engine.sdk_strategy) hands the loop each session and
what the broker queues. The engine runs Strategy SDK strategies only; a test may hand the loop any object with on_session(view)
that returns a Decision."""

from dataclasses import dataclass, field
from typing import Literal


@dataclass(frozen=True)
class Order:
    """One order a strategy wants placed: ticker, sizing bucket, side, whole-share quantity, why, priority (lower first), and
    its stop in raw price (rupees, the Close basis; None when the strategy has none, which the risk manager refuses on a buy)."""

    ticker: str
    bucket: str
    side: Literal["BUY", "SELL"]
    qty: int
    reason: str
    priority: int = 9
    stop: float | None = None


@dataclass
class Decision:
    """What a strategy returns for one session: its orders, the NAV row it records, warnings, an optional signal record, and
    the raw-price stop of every held ticker that has one (the risk manager's heat)."""

    orders: list[Order]
    nav_row: dict
    warnings: list[str]
    signal: dict | None = None
    stops: dict[str, float] = field(default_factory=dict)
