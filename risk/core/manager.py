"""The review of one portfolio's proposal for one session, in the order of design §6.3: bad input refused; trading state; the risk
manager's own sells (which replace any strategy order on their tickers, except a strategy sell at least as large, which is made
instead); strategy sells; strategy buys through the chain in CHECKS.
Every order gets a verdict, in processing order: risk sells, then strategy sells, buys and malformed sides, each by priority, then
by place in the proposal. Halted makes no order at all, risk sells included, so the verdicts still show what would have been sold."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Literal

from risk.core.account import BUCKETS, Account
from risk.core.checks import State, run_chain
from risk.core.drawdown import CapState, replay_drawdown, volatility_cap
from risk.core.forced import forced_sells
from risk.core.ports import Facts, ProposedOrder

SIDES = ("SELL", "BUY")  # processing order of the strategy's sides; any other side is malformed and comes last


@dataclass(frozen=True)
class Verdict:
    """What became of one order: qty_in as proposed, qty_out as approved (0 when refused, and when MERGED: a strategy sell the risk
    manager's larger sell of the ticker includes, rule MERGED_INTO_RISK_SELL); rule names the check that bound; reason
    is the order's own (RISK_* for a risk sell, kept when halted refuses it; None when a malformed order's is not text)."""

    ticker: str
    side: str
    status: Literal["APPROVED", "TRIMMED", "REFUSED", "RISK_SELL", "MERGED"]
    rule: str | None
    qty_in: int
    qty_out: int
    reason: str | None


@dataclass(frozen=True)
class Caps:
    """The drawdown cap and the volatility cap of one session, and the last day of the TWR series they were worked out on:
    caps() replays them from the facts' series; a caller that steps the series itself (the backtest's Guard, with
    drawdown.Stepper) hands in the same figures. limits and review refuse caps of another day than the facts' last."""

    drawdown: CapState
    vol: float
    day: str | None


@dataclass(frozen=True)
class LimitsView:
    """The room left for one portfolio after the risk sells and before any strategy order (what View.limits() gives a
    strategy): base is min(NAV, capitalCapInr); caps in rupees are shares of it."""

    base_inr: float
    invested_cap_pct: float
    drawdown: CapState
    vol_cap_pct: float
    name_cap_inr: Mapping[str, float]
    heat_room_inr: float
    cash_room_inr: float
    min_new_inr: float
    min_adjust_inr: float
    blocked: frozenset[str]
    trading_state: str


@dataclass(frozen=True)
class Review:
    """The orders to place (risk sells first, then the strategy's approved and trimmed orders), a verdict per order, the limits
    and the warnings, each once, in the order found."""

    orders: tuple[ProposedOrder, ...]
    verdicts: tuple[Verdict, ...]
    limits: LimitsView
    warnings: tuple[str, ...]


def caps(account: Account, facts: Facts) -> Caps:
    """The session's caps from the whole TWR series: the drawdown rule replayed and the volatility cap of its last window."""
    return Caps(replay_drawdown(account.drawdown, facts.twr, set(facts.rebalance_days), account.min_order["newPctOfNav"]),
                volatility_cap(account.vol_target_pct, account.vol_window_days, facts.twr), _last_day(facts))


def _last_day(facts: Facts) -> str | None:
    return facts.twr[-1][0] if facts.twr else None


def limits(account: Account, facts: Facts, session_caps: Caps | None = None) -> LimitsView:
    """The room left after today's risk sells with no strategy order yet (none applied when halted). session_caps: the caps of
    facts' series when the caller already has them (else caps(account, facts))."""
    state, reason, drawdown, vol = _start(account, facts, session_caps)
    if account.trading_state != "halted":
        for s in forced_sells(state, reason):
            state.sell(s.ticker, s.qty)
    return _view(state, drawdown, vol)


def review(account: Account, proposal: Sequence[ProposedOrder], facts: Facts, session_caps: Caps | None = None) -> Review:
    """Every order of proposal approved, trimmed or refused, plus the risk manager's own sells. The cap cut counts the strategy
    sells that will be approved (none when halted); where a risk sell and a strategy sell meet on one ticker, the larger is made:
    the strategy's when it is at least the risk sell's quantity (no risk sell then), else the risk sell. session_caps: as limits."""
    state, reason, drawdown, vol = _start(account, facts, session_caps)
    halted = account.trading_state == "halted"
    repeats = _repeats(proposal)
    planned = {} if halted else _planned_sells(proposal, repeats, state)
    sells = [s for s in forced_sells(state, reason, planned) if planned.get(s.ticker, 0) < s.qty]
    orders: list[ProposedOrder] = []
    verdicts: list[Verdict] = []
    for s in sells:
        if halted:
            verdicts.append(Verdict(s.ticker, s.side, "REFUSED", "TRADING_STATE", s.qty, 0, s.reason))
        else:
            state.sell(s.ticker, s.qty)
            orders.append(s)
            verdicts.append(Verdict(s.ticker, s.side, "RISK_SELL", s.reason, s.qty, s.qty, s.reason))
    view = _view(state, drawdown, vol)
    forced = {s.ticker for s in sells}
    for i, order in sorted(enumerate(proposal), key=_processing_order):
        if _malformed(order) or i in repeats:
            qty, rule = 0, "BAD_ORDER"
        elif halted:
            qty, rule = 0, "TRADING_STATE"
        elif order.ticker in forced:  # a smaller strategy sell is part of the risk sell; any other order is overridden
            qty, rule = 0, "MERGED_INTO_RISK_SELL" if order.side == "SELL" else "RISK_OVERRIDE"
        elif order.side == "SELL":
            qty, rule = _strategy_sell(order, state)
            if 0 < qty < state.held[order.ticker] and qty * (price := state.facts.closes.get(order.ticker) or 0.0) < state.min_adjust and price:
                state.warn(f"SMALL_SELL:{order.ticker}")  # its charges weigh more than the trade is worth; never blocked
        else:
            qty, rule = run_chain(order, state)
        if qty:
            approved = replace(order, qty=qty)
            if order.side == "SELL":
                state.sell(order.ticker, qty)
            else:
                state.buy(approved)
            state.orders += 1
            orders.append(approved)
        status = "MERGED" if rule == "MERGED_INTO_RISK_SELL" else "REFUSED" if not qty else "APPROVED" if qty == order.qty else "TRIMMED"
        verdicts.append(Verdict(order.ticker, order.side, status, rule, order.qty, qty,
                                order.reason if isinstance(order.reason, str) else None))
    return Review(tuple(orders), tuple(verdicts), view, tuple(state.warnings))


def _start(account: Account, facts: Facts, session_caps: Caps | None) -> tuple[State, str, CapState, float]:
    """The opening state, the cap cut's reason and the caps. The invested cap is min(maxInvestedPct, drawdown cap, volatility
    cap); the reason names the one that binds, ties going to drawdown, then volatility, and RISK_INVESTED_CAP when neither is
    below 100%. The cut measures invested against that cap x NAV; capitalCapInr is the base for buys only, so a NAV grown past
    it never forces a sale."""
    if session_caps is not None and session_caps.day != _last_day(facts):
        raise ValueError(f"caps of {session_caps.day} handed in for facts whose series ends on {_last_day(facts)}")
    c = caps(account, facts) if session_caps is None else session_caps
    drawdown, vol = c.drawdown, c.vol
    cap_pct = min(account.max_invested_pct, drawdown.cap, vol)
    if drawdown.cap == cap_pct < 1.0:
        reason = "RISK_DRAWDOWN"
    elif vol == cap_pct < 1.0:
        reason = "RISK_VOLATILITY"
    else:
        reason = "RISK_INVESTED_CAP"
    return State.start(account, facts, cap_pct), reason, drawdown, vol


def _view(state: State, drawdown: CapState, vol: float) -> LimitsView:
    account, base = state.account, state.base
    name_cap = MappingProxyType({b: account.name_cap_pct[b] * base for b in BUCKETS})
    return LimitsView(base, state.cap_pct, drawdown, vol, name_cap, account.heat_cap_pct * base - state.heat, state.cash_room,
                      state.min_new, state.min_adjust, state.blocked(), account.trading_state)


def _strategy_sell(order: ProposedOrder, state: State) -> tuple[int, str | None]:
    """Only the strategy part is sold, at most what it holds: a ticker only the own part holds is OWN_PART, one neither holds
    NOT_HELD. A sell counts toward maxOrdersPerDay but is never dropped by it."""
    held = state.held.get(order.ticker, 0)
    if held == 0:
        return 0, "OWN_PART" if order.ticker in state.facts.own else "NOT_HELD"
    return (held, "HELD_QTY") if order.qty > held else (order.qty, None)


def _planned_sells(proposal: Sequence[ProposedOrder], repeats: set[int], state: State) -> dict[str, int]:
    """The quantity of each strategy sell the review will approve when no risk sell overrides it: well formed, not a repeat,
    held by the strategy part, capped at held (the same rules _strategy_sell applies)."""
    planned = {}
    for i, order in enumerate(proposal):
        if order.side == "SELL" and not _malformed(order) and i not in repeats:
            qty, _ = _strategy_sell(order, state)
            if qty:
                planned[order.ticker] = qty
    return planned


def _malformed(order: ProposedOrder) -> bool:
    """A side other than BUY or SELL, an empty ticker, a quantity that is not a whole number above zero, a priority that is not
    a whole number or a stop that is not a number."""
    whole = lambda v: isinstance(v, int) and not isinstance(v, bool)
    stop_ok = order.stop is None or (isinstance(order.stop, int | float) and not isinstance(order.stop, bool))
    ticker_ok = isinstance(order.ticker, str) and bool(order.ticker.strip())
    return not (order.side in SIDES and ticker_ok and whole(order.qty) and order.qty > 0 and whole(order.priority) and stop_ok)


def _repeats(proposal: Sequence[ProposedOrder]) -> set[int]:
    """Indexes of orders whose ticker an earlier order in the proposal already named."""
    seen: set[object] = set()
    repeats = set()
    for i, order in enumerate(proposal):
        key = order.ticker if isinstance(order.ticker, str) else repr(order.ticker)
        if key in seen:
            repeats.add(i)
        seen.add(key)
    return repeats


def _processing_order(item: tuple[int, ProposedOrder]) -> tuple[int, int, int]:
    i, order = item
    side = SIDES.index(order.side) if order.side in SIDES else len(SIDES)
    priority = order.priority if isinstance(order.priority, int) and not isinstance(order.priority, bool) else 0
    return side, priority, i
