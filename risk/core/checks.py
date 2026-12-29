"""The buy chain: one class per check, run in CHECKS order on each strategy buy. A check sees the order at the quantity the checks
before it left and returns the quantity it allows (never more) and its rule when it cut. State is the portfolio as the review goes:
what the strategy part holds, how much is invested and at risk, and the cash room left after every order so far."""

import math
from dataclasses import dataclass, field, replace
from typing import Protocol

from risk.core.account import Account
from risk.core.ports import Facts, Holding, ProposedOrder

BUCKET_ORDER = ("SmallCap", "MidCap", "LargeCap")  # smaller first: the riskier tie goes first in the cap cut
FALLBACK_BUCKET = "SmallCap"  # a ticker the store has no bucket for gets the tightest caps
EPS = 1e-9  # 199.99999999 shares of room is 200


def is_price(value: object) -> bool:
    """A finite number above zero (bools refused)."""
    return isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def shares(rupees: float, price: float) -> int:
    """Whole shares that fit in rupees at price; 0 when there is no room."""
    return max(0, math.floor(rupees / price + EPS))


def value_per_share(holding: Holding) -> float:
    """What a share counts for in invested and heat: today's close, else the mark NAV values it at (ADR 0015)."""
    if is_price(holding.close):
        return holding.close
    mark = holding.mark
    if mark is None or not (math.isfinite(mark) and mark >= 0):  # 0: shares that cost nothing and never had a close
        raise ValueError(f"facts: holding {holding.ticker!r} has no close and no value (mark {mark!r}): adapter fault")
    return mark


def heat_per_share(holding: Holding) -> float:
    """Rupees at risk per share of a holding: down to its stop, or its whole value when it has none."""
    value = value_per_share(holding)
    return value if holding.stop is None else max(value - holding.stop, 0.0)


@dataclass
class State:
    """The strategy part during one review. invested and heat count every holding, one with no close today (warned
    NO_ROW) at the mark NAV values it at; cash_room is cash less the buffer, plus net sale proceeds, less what buys spent."""

    account: Account
    facts: Facts
    base: float
    cap_pct: float
    fresh: bool
    positions: dict[str, Holding]
    held: dict[str, int]
    invested: float
    heat: float
    cash_room: float
    orders: int = 0
    warnings: list[str] = field(default_factory=list)

    @classmethod
    def start(cls, account: Account, facts: Facts, cap_pct: float) -> "State":
        """The state before any order; warns SURVEILLANCE_STALE and NO_ROW:<t>. Bad facts raise ValueError (adapter faults): a NAV
        or cash that is not a finite number, a ticker twice, qty <= 0, or a holding's close that differs from the session's."""
        for name, value in (("nav", facts.nav), ("cash", facts.cash)):
            if not (isinstance(value, int | float) and not isinstance(value, bool) and math.isfinite(value)):
                raise ValueError(f"facts: {name} is {value!r}, not a finite number (adapter fault)")
        cap = account.capital_cap_inr
        base = facts.nav if cap is None else min(facts.nav, cap)
        age = facts.surveillance.age_days
        fresh = age is not None and age <= account.surveillance_max_list_age_days
        state = cls(account, facts, base, cap_pct, fresh, {}, {}, 0.0, 0.0, facts.cash - account.cash_buffer_pct * base)
        if not fresh:
            state.warn("SURVEILLANCE_STALE")
        for h in facts.holdings:
            if h.ticker in state.positions or h.qty <= 0:
                raise ValueError(f"facts: holding {h.ticker!r} is listed twice or has qty {h.qty} (adapter fault)")
            session = facts.closes.get(h.ticker)
            if h.close is not None and session is not None and h.close != session:
                raise ValueError(f"facts: holding {h.ticker!r} has close {h.close!r} but the session has {session!r} (adapter fault)")
            state.positions[h.ticker], state.held[h.ticker] = h, h.qty
            state.invested += h.qty * value_per_share(h)
            state.heat += h.qty * heat_per_share(h)
            if not is_price(h.close):
                state.warn(f"NO_ROW:{h.ticker}")
        return state

    def warn(self, warning: str) -> None:
        if warning not in self.warnings:
            self.warnings.append(warning)

    def close(self, ticker: str) -> float | None:
        """Today's price: a held name's own close (None when it has no row today, whatever the session says), else the session's."""
        value = self.positions[ticker].close if ticker in self.positions else self.facts.closes.get(ticker)
        return value if is_price(value) else None

    def priced(self, ticker: str) -> bool:
        return is_price(self.positions[ticker].close)

    def bucket(self, ticker: str) -> str:
        """The store's bucket; SmallCap with warning UNKNOWN_BUCKET:<t> when it has none."""
        bucket = self.facts.bucket.get(ticker)
        if bucket in BUCKET_ORDER:
            return bucket
        self.warn(f"UNKNOWN_BUCKET:{ticker}")
        return FALLBACK_BUCKET

    @property
    def min_new(self) -> float:
        return min(self.account.min_order["newInr"], self.account.min_order["newPctOfNav"] * self.base)

    @property
    def min_adjust(self) -> float:
        return min(self.account.min_order["adjustInr"], self.account.min_order["adjustPctOfNav"] * self.base)

    def blocked(self) -> frozenset[str]:
        """Tickers no buy may take: doNotTrade, the entry lists and price bands at or below blockEntryBandPct."""
        surv, band = self.facts.surveillance, self.account.surveillance_block_entry_band_pct
        banded = {t for t, pct in surv.band_pct.items() if pct <= band}
        return frozenset(self.account.do_not_trade) | surv.entry_blocked | banded

    def sell(self, ticker: str, qty: int) -> None:
        """Takes qty of a strategy holding off; a priced one frees invested value and heat and adds proceeds net of charges.
        One with no close today can't trade, so it frees nothing."""
        h = self.positions[ticker]
        self.held[ticker] -= qty
        if is_price(h.close):
            notional = qty * h.close
            self.invested -= notional
            self.heat -= qty * heat_per_share(h)
            self.cash_room += notional - self.facts.charges.sell(notional)

    def buy(self, order: ProposedOrder) -> None:
        """Adds an approved buy: its value, its risk down to the stop, and its cost with charges."""
        close = self.close(order.ticker)
        _require(close is not None and order.stop is not None, "an order without a close or a stop")
        notional = order.qty * close
        self.held[order.ticker] = self.held.get(order.ticker, 0) + order.qty
        self.invested += notional
        self.heat += order.qty * (close - order.stop)
        self.cash_room -= notional + self.facts.charges.buy(notional)


class Check(Protocol):
    """One rule of the buy chain."""

    name: str

    def apply(self, order: ProposedOrder, state: State) -> tuple[int, str | None]: ...


def _price(order: ProposedOrder, state: State) -> float:
    close = state.close(order.ticker)
    _require(close is not None, "no close: NO_PRICE runs first")
    return close


class TradingState:
    """sellsOnly and halted take no buy."""

    name = "TRADING_STATE"

    def apply(self, order: ProposedOrder, state: State) -> tuple[int, str | None]:
        return (order.qty, None) if state.account.trading_state == "active" else (0, self.name)


class NoCapital:
    """A NAV at or below zero takes no buy."""

    name = "NO_CAPITAL"

    def apply(self, order: ProposedOrder, state: State) -> tuple[int, str | None]:
        return (order.qty, None) if state.facts.nav > 0 else (0, self.name)


class DoNotTrade:
    name = "DO_NOT_TRADE"

    def apply(self, order: ProposedOrder, state: State) -> tuple[int, str | None]:
        return (0, self.name) if order.ticker in state.account.do_not_trade else (order.qty, None)


class SurveillanceEntry:
    """A stale or undated list refuses every buy (NO_SURVEILLANCE_DATA); a name on an entry list or in a band at or below
    blockEntryBandPct is refused SURVEILLANCE."""

    name = "SURVEILLANCE"

    def apply(self, order: ProposedOrder, state: State) -> tuple[int, str | None]:
        if not state.fresh:
            return 0, "NO_SURVEILLANCE_DATA"
        surv = state.facts.surveillance
        band = surv.band_pct.get(order.ticker)
        if order.ticker in surv.entry_blocked or (band is not None and band <= state.account.surveillance_block_entry_band_pct):
            return 0, self.name
        return order.qty, None


class NoStop:
    name = "NO_STOP"

    def apply(self, order: ProposedOrder, state: State) -> tuple[int, str | None]:
        return (0, self.name) if order.stop is None else (order.qty, None)


class NoPrice:
    name = "NO_PRICE"

    def apply(self, order: ProposedOrder, state: State) -> tuple[int, str | None]:
        return (0, self.name) if state.close(order.ticker) is None else (order.qty, None)


class BadStop:
    """A stop must be a finite price at or above zero and below today's close."""

    name = "BAD_STOP"

    def apply(self, order: ProposedOrder, state: State) -> tuple[int, str | None]:
        stop = order.stop
        _require(stop is not None, "no stop: NO_STOP runs first")
        good = math.isfinite(stop) and 0 <= stop < _price(order, state)
        return (order.qty, None) if good else (0, self.name)


class NameCap:
    """The position after the buy stays within the bucket's share of base; trims buys only, never forces a sale."""

    name = "NAME_CAP"

    def apply(self, order: ProposedOrder, state: State) -> tuple[int, str | None]:
        cap = state.account.name_cap_pct[state.bucket(order.ticker)] * state.base
        room = shares(cap, _price(order, state)) - state.held.get(order.ticker, 0)
        return _cut(order.qty, room, self.name)


class InvestedCap:
    """Invested value stays within min(maxInvestedPct, drawdown cap, volatility cap) of base."""

    name = "INVESTED_CAP"

    def apply(self, order: ProposedOrder, state: State) -> tuple[int, str | None]:
        return _cut(order.qty, shares(state.cap_pct * state.base - state.invested, _price(order, state)), self.name)


class HeatCap:
    """Open risk (each holding down to its stop, a holding with no stop at full value) stays within heatCapPct of base."""

    name = "HEAT_CAP"

    def apply(self, order: ProposedOrder, state: State) -> tuple[int, str | None]:
        _require(order.stop is not None, "an order without a stop")
        per_share = _price(order, state) - order.stop
        return _cut(order.qty, shares(state.account.heat_cap_pct * state.base - state.heat, per_share), self.name)


class Liquidity:
    """The order is at most the bucket's participation share of ADV in rupees; no ADV is no room (warning NO_ADV:<t>)."""

    name = "LIQUIDITY"

    def apply(self, order: ProposedOrder, state: State) -> tuple[int, str | None]:
        adv = state.facts.adv_value.get(order.ticker)
        if not is_price(adv):
            state.warn(f"NO_ADV:{order.ticker}")
            return 0, self.name
        cap = state.account.liquidity_max_participation_pct[state.bucket(order.ticker)] * adv
        return _cut(order.qty, shares(cap, _price(order, state)), self.name)


class Cash:
    """The order and its buy charges fit the cash room: cash less the buffer, plus approved sales net of sell charges."""

    name = "CASH"

    def apply(self, order: ProposedOrder, state: State) -> tuple[int, str | None]:
        close, room, charges = _price(order, state), state.cash_room, state.facts.charges
        lo, hi = 0, min(order.qty, shares(room, close))
        while lo < hi:  # charges rise with the notional, so the largest affordable quantity is found by halving
            mid = (lo + hi + 1) // 2
            notional = mid * close
            lo, hi = (mid, hi) if notional + charges.buy(notional) <= room + EPS else (lo, mid - 1)
        return _cut(order.qty, lo, self.name)


class MaxOrder:
    name = "MAX_ORDER"

    def apply(self, order: ProposedOrder, state: State) -> tuple[int, str | None]:
        cap = state.account.max_order_inr
        return (order.qty, None) if cap is None else _cut(order.qty, shares(cap, _price(order, state)), self.name)


class MinOrder:
    """A buy below the minimum is dropped: the new-name minimum when the strategy part holds none, else the adjustment one. A sale is
    never dropped for its size: the review warns about a small partial one (SMALL_SELL)."""

    name = "MIN_ORDER"

    def apply(self, order: ProposedOrder, state: State) -> tuple[int, str | None]:
        floor = state.min_adjust if state.held.get(order.ticker, 0) else state.min_new
        return (order.qty, None) if order.qty * _price(order, state) >= floor - EPS else (0, self.name)


class MaxOrdersPerDay:
    """Buys past maxOrdersPerDay are dropped. Approved strategy sells (made first) count toward it but are never dropped; risk sells
    are not counted."""

    name = "MAX_ORDERS_PER_DAY"

    def apply(self, order: ProposedOrder, state: State) -> tuple[int, str | None]:
        cap = state.account.max_orders_per_day
        return (0, self.name) if cap is not None and state.orders >= cap else (order.qty, None)


def _cut(qty: int, room: int, rule: str) -> tuple[int, str | None]:
    return (qty, None) if room >= qty else (max(room, 0), rule)


CHECKS: tuple[Check, ...] = (TradingState(), NoCapital(), DoNotTrade(), SurveillanceEntry(), NoStop(), NoPrice(), BadStop(), NameCap(),
                             InvestedCap(), HeatCap(), Liquidity(), Cash(), MaxOrder(), MinOrder(), MaxOrdersPerDay())


def run_chain(order: ProposedOrder, state: State, checks: tuple[Check, ...] = CHECKS) -> tuple[int, str | None]:
    """The quantity left after every check and the rule of the last cut (the one that bound); stops at the first refusal."""
    qty, rule = order.qty, None
    for check in checks:
        allowed, why = check.apply(replace(order, qty=qty), state)
        if allowed < qty:
            qty, rule = allowed, why
        if qty == 0:
            break
    return qty, rule


def _require(ok: bool, what: str) -> None:
    """An invariant the check order guarantees, kept under python -O (assert would be dropped)."""
    if not ok:
        raise RuntimeError(f"risk review invariant broken: {what}")
