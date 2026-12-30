"""The risk manager's own sells, made before any strategy order: first every held strategy name on a surveillance exit list (exitOn),
then, while invested is still above the invested cap x NAV once the strategy's approved sells are made, the riskiest names whole and
at most one trim. The own part is never sold, and a holding with no close today is never sold (it was warned NO_ROW
when the state started), though it counts in invested: what the other sells can't cover is warned CAP_NOT_REACHED."""

import math
from collections.abc import Mapping
from dataclasses import replace
from types import MappingProxyType

from risk.core.checks import BUCKET_ORDER, EPS, State, heat_per_share
from risk.core.ports import Holding, ProposedOrder

SURVEILLANCE = "RISK_SURVEILLANCE"
RUPEE = 0.01  # an excess under a paisa is rounding, not a breach


def forced_sells(state: State, cap_reason: str, strategy_sells: Mapping[str, int] = MappingProxyType({})) -> list[ProposedOrder]:
    """The risk sells for state (nothing applied to it): surveillance exits by ticker (whole holdings), then the cap cut with reason
    cap_reason (RISK_DRAWDOWN, RISK_VOLATILITY or RISK_INVESTED_CAP). strategy_sells is the quantity of each strategy sell the review
    will approve (capped at held): the cut measures invested after them, ranks what they leave, and a cut on a name the strategy
    also sells is one sell of both quantities. The cap binds on NAV, not on capitalCapInr, which only limits buys. Warns
    OWN_PART_FLAGGED:<t> and CAP_NOT_REACHED:<rupees>."""
    sells = _surveillance_exits(state)
    sold = {s.ticker for s in sells}
    strategy = {t: q for t, q in strategy_sells.items() if t not in sold and state.priced(t)}
    invested = (state.invested - sum(s.qty * _close(state.positions[s.ticker]) for s in sells)
                - sum(q * _close(state.positions[t]) for t, q in strategy.items()))
    left = [replace(h, qty=state.held[t] - strategy.get(t, 0)) for t, h in state.positions.items() if t not in sold and state.priced(t)]
    if state.facts.nav <= 0:  # no capital to measure a cap against: a broken record is no reason to sell everything
        state.warn("NO_CAPITAL")
        return sells
    cut = _cap_cut(state, [h for h in left if h.qty > 0], invested - state.cap_pct * state.facts.nav, cap_reason)
    return sells + [replace(c, qty=c.qty + strategy.get(c.ticker, 0)) for c in cut]


def _surveillance_exits(state: State) -> list[ProposedOrder]:
    if not state.fresh:
        return []
    lists = state.facts.surveillance.exit_lists
    flagged = sorted({t for name in state.account.surveillance_exit_on for t in lists.get(name, frozenset())})
    sells = []
    for ticker in flagged:
        if ticker in state.facts.own:
            state.warn(f"OWN_PART_FLAGGED:{ticker}")
        if ticker in state.positions and state.priced(ticker):
            sells.append(_sell(ticker, state.held[ticker], SURVEILLANCE))
    return sells


def _cap_cut(state: State, left: list[Holding], excess: float, reason: str) -> list[ProposedOrder]:
    """Riskiest first (no stop first, larger value first; then rupees at risk down to the stop; ties smaller bucket then ticker):
    whole names while one fits in the excess, then one trim of the rest if it reaches the adjustment minimum, else CAP_NOT_REACHED."""
    if excess <= RUPEE:
        return []
    sells = []
    for h in sorted(left, key=lambda h: _riskiest(state, h)):
        value = h.qty * _close(h)
        if value <= excess + RUPEE:
            sells.append(_sell(h.ticker, h.qty, reason))
            excess -= value
        else:
            trim = math.ceil(excess / _close(h) - EPS)
            if trim * _close(h) >= state.min_adjust - EPS:
                sells.append(_sell(h.ticker, trim, reason))
            else:
                state.warn(f"CAP_NOT_REACHED:{excess:.0f}")
            break
        if excess <= RUPEE:
            break
    else:  # every name that can be sold is, and a holding with no close today still keeps invested above the cap
        state.warn(f"CAP_NOT_REACHED:{excess:.0f}")
    return sells


def _riskiest(state: State, h: Holding) -> tuple[int, float, int, str]:
    """Sort key: holdings with no stop first, larger value first (all of it is at risk); then rupees at risk down to the stop
    (value x stop distance; the same order as / base); ties smaller bucket, then ticker."""
    risk = h.qty * heat_per_share(h)  # a holding with no stop is at risk to its full value
    return (0 if h.stop is None else 1, -risk, BUCKET_ORDER.index(state.bucket(h.ticker)), h.ticker)


def _close(h: Holding) -> float:
    assert h.close is not None
    return h.close


def _sell(ticker: str, qty: int, reason: str) -> ProposedOrder:
    return ProposedOrder(ticker, "SELL", qty, reason, 0, None)
