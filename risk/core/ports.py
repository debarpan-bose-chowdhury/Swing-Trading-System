"""What the review reads: the strategy's proposed orders and one portfolio's facts for one session, built by the adapters from the
portfolio record and the market data store. risk/core reads nothing else, so a backtest and the live stage hand it the same shapes."""

import math
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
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

    @classmethod
    def of(cls, asof: str | None, lists: Mapping[str, Mapping[str, object]], age_days: int | None) -> "Surveillance":
        """The one surveillance rule, from the lists as stored (list name -> symbol -> stage: a stage number for ASM and GSM, the
        series for T2T, the band percent for BAND): each list but BAND is an exit list by name; every name on one blocks entry,
        but an ASM name only from stage 1 (the old live rule; the store keeps stage 0 when NSE's stage is unreadable); BAND gives
        ticker -> band percent (a band that is not a number is left out)."""
        on = {name: frozenset(rows) for name, rows in lists.items() if name != BAND}
        blocked = {t for name, names in on.items() if name != "ASM" for t in names}
        blocked.update(t for t, stage in lists.get("ASM", {}).items() if _stage(stage) >= 1)
        return cls(asof, MappingProxyType(on), frozenset(blocked), MappingProxyType(_bands(lists.get(BAND, {}))), age_days)


def _stage(value: object) -> int:
    """An ASM stage as a number; a stage that is not a whole number reads as 0 (unreadable), so one odd row can't stop the review."""
    try:
        number = float(str(value).strip())  # "1", "1.0" and 1.0 are stage 1; "II", "1.5" and NaN read as unreadable
    except ValueError:
        return 0
    return int(number) if number.is_integer() else 0


BAND = "BAND"  # the price band list; every other list names stocks under surveillance


def _bands(rows: Mapping[str, object]) -> dict[str, float]:
    out = {}
    for t, v in rows.items():
        try:
            band = float(v)
        except (TypeError, ValueError):
            continue
        if not math.isnan(band):
            out[t] = band
    return out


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
