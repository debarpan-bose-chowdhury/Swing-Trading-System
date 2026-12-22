"""What the review reads: the strategy's proposed orders and one portfolio's facts for one session, built by the adapters from the
portfolio record and the market data store. risk/core reads nothing else, so a backtest and the live stage hand it the same shapes."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, Protocol


class ChargeModel(Protocol):
    """Brokerage, taxes and fees in rupees for one order of the given notional."""

    def buy(self, notional: float) -> float: ...

    def sell(self, notional: float) -> float: ...


@dataclass(frozen=True)
class ProposedOrder:
    """One order a strategy proposes (or the risk manager makes): priority orders the work, lower first; a buy needs its stop."""

    ticker: str
    side: Literal["BUY", "SELL"]
    qty: int
    reason: str
    priority: int
    stop: float | None


@dataclass(frozen=True)
class Holding:
    """A strategy-part position: close is None when the stock has no row today (suspended); stop is the strategy's for it."""

    ticker: str
    qty: int
    close: float | None
    stop: float | None


@dataclass(frozen=True)
class Surveillance:
    """NSE surveillance lists as of asof: names on each exit list (GSM, T2T), names blocked from entry, price band percent by
    ticker; age_days is trading days since asof (None when unknown), so a stale list is never read as an empty one."""

    asof: str | None
    exit_lists: Mapping[str, frozenset[str]]
    entry_blocked: frozenset[str]
    band_pct: Mapping[str, float]
    age_days: int | None


@dataclass(frozen=True)
class Facts:
    """One portfolio on one session: NAV and cash, the strategy part's holdings, the own part's tickers (never sold), the strategy
    part's TWR index ((ISO date, value), ascending) and rebalance days, today's closes, ADV in rupees, cap buckets from the store,
    the surveillance lists and the charge model."""

    asof: str
    nav: float
    cash: float
    holdings: tuple[Holding, ...]
    own: frozenset[str]
    twr: tuple[tuple[str, float], ...]
    rebalance_days: frozenset[str]
    closes: Mapping[str, float]
    adv_value: Mapping[str, float]
    bucket: Mapping[str, str]
    surveillance: Surveillance
    charges: ChargeModel
