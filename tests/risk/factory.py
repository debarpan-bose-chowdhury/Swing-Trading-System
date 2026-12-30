"""Builders for the review tests: the schema example account with top-level keys replaced, and one portfolio's facts for one
session with plain defaults (NAV 1,000,000, every listed ticker at 100 in LargeCap with ample ADV, fresh empty surveillance lists,
no charges)."""

import copy
import dataclasses
import json
from collections.abc import Iterable, Mapping

from risk.core.account import Account, parse_account
from risk.core.ports import Facts, Holding, ProposedOrder, Surveillance

EXAMPLE = {
    "version": 1,
    "live": {"strategy": "live_rules", "pin": "1.0.x", "values": "values/live_rules.json", "since": "2026-12-22"},
    "paper": [{"strategy": "simple", "pin": "0.3.x", "values": "values/simple.json", "startCapitalInr": 100000}],
    "tradingState": "active",
    "capitalCapInr": None,
    "drawdown": {"kind": "cushion", "maxDrawdownPct": 0.30, "multiplier": 3.33, "restartFrom": None},
    "volatilityCap": {"targetPct": None, "windowDays": 60},
    "maxInvestedPct": 1.0,
    "heatCapPct": 0.12,
    "cashBufferPct": 0.02,
    "minOrder": {"newInr": 25000, "adjustInr": 10000, "newPctOfNav": 0.03, "adjustPctOfNav": 0.015},
    "maxOrderInr": None,
    "maxOrdersPerDay": None,
    "nameCapPct": {"LargeCap": 0.10, "MidCap": 0.08, "SmallCap": 0.06},
    "liquidity": {"advDays": 20, "maxParticipationPct": {"LargeCap": 0.01, "MidCap": 0.01, "SmallCap": 0.005}},
    "surveillance": {"blockEntryBandPct": 5, "exitOn": ["GSM", "T2T"], "maxListAgeDays": 3},
    "doNotTrade": [],
}

DAY = "2026-12-22"
PRICES = {"AAA": 100.0, "BBB": 100.0, "CCC": 100.0, "DDD": 100.0}
FRESH = Surveillance(asof=DAY, exit_lists={}, entry_blocked=frozenset(), band_pct={}, age_days=0)


def account(**changes: object) -> Account:
    """The schema example with top-level keys replaced (camelCase keys, as in the file)."""
    doc = copy.deepcopy(EXAMPLE)
    doc.update(changes)
    return parse_account(json.dumps(doc))


class Rate:
    """Charges as a flat share of the notional, one rate per side."""

    def __init__(self, buy: float = 0.0, sell: float = 0.0) -> None:
        self.buy_rate, self.sell_rate = buy, sell

    def buy(self, notional: float) -> float:
        return notional * self.buy_rate

    def sell(self, notional: float) -> float:
        return notional * self.sell_rate


def surveillance(**changes: object) -> Surveillance:
    return dataclasses.replace(FRESH, **changes)


def held(ticker: str, qty: int, close: float | None = 100.0, stop: float | None = 90.0, mark: float | None = 100.0) -> Holding:
    return Holding(ticker, qty, close, stop, mark)


def facts(*, nav: float = 1_000_000.0, cash: float | None = None, holdings: Iterable[Holding] = (), own: Iterable[str] = (),
          twr: Iterable[tuple[str, float]] = (), rebalance: Iterable[str] = (), closes: Mapping[str, float] | None = None,
          adv: Mapping[str, float] | None = None, bucket: Mapping[str, str] | None = None, surv: Surveillance = FRESH,
          charges: Rate | None = None) -> Facts:
    """Facts with defaults; cash defaults to NAV less the holdings (a suspended one at its mark), closes to PRICES plus each priced holding's close."""
    holdings = tuple(holdings)
    priced = {h.ticker: h.close for h in holdings if h.close is not None}
    closes = dict(PRICES | priced) if closes is None else dict(closes)
    if cash is None:
        cash = nav - sum(h.qty * (h.mark if h.close is None else h.close) for h in holdings)
    adv = dict.fromkeys(closes, 1e12) if adv is None else dict(adv)
    bucket = dict.fromkeys(closes, "LargeCap") if bucket is None else dict(bucket)
    return Facts(DAY, nav, cash, holdings, frozenset(own), tuple(twr), frozenset(rebalance), closes, adv, bucket, surv,
                 charges or Rate())


def buy(ticker: str, qty: int, stop: float | None = 95.0, priority: int = 1, reason: str = "ENTRY") -> ProposedOrder:
    return ProposedOrder(ticker, "BUY", qty, reason, priority, stop)


def sell(ticker: str, qty: int, priority: int = 1, reason: str = "EXIT") -> ProposedOrder:
    return ProposedOrder(ticker, "SELL", qty, reason, priority, None)
