"""The risk manager's own sells, made before any strategy order: first every held strategy name on a surveillance exit list (exitOn),
then, while invested is above the invested cap, the riskiest names whole and at most one trim. The own part is never sold, and a
holding with no close today is never priced into a sale (it was warned NO_ROW when the state started)."""

import math

from risk.core.checks import BUCKET_ORDER, EPS, State, heat_per_share
from risk.core.ports import Holding, ProposedOrder

SURVEILLANCE = "RISK_SURVEILLANCE"
RUPEE = 0.01  # an excess under a paisa is rounding, not a breach


def forced_sells(state: State, cap_reason: str) -> list[ProposedOrder]:
    """The risk sells for state (nothing applied to it): surveillance exits by ticker, then the cap cut with reason cap_reason
    (RISK_DRAWDOWN, RISK_VOLATILITY or RISK_INVESTED_CAP). Warns OWN_PART_FLAGGED:<t> and CAP_NOT_REACHED:<rupees>."""
    sells = _surveillance_exits(state)
    sold = {s.ticker for s in sells}
    invested = state.invested - sum(s.qty * _close(state.positions[s.ticker]) for s in sells)
    left = [h for t, h in state.positions.items() if t not in sold and state.priced(t)]
    return sells + _cap_cut(state, left, invested - state.cap_pct * state.base, cap_reason)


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
    """Riskiest first (no stop first, then rupees at risk down to the stop, ties smaller bucket then ticker): whole names while
    one fits in the excess, then one trim of the rest if it reaches the adjustment minimum, else CAP_NOT_REACHED."""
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
    return sells


def _riskiest(state: State, h: Holding) -> tuple[int, float, int, str]:
    """Sort key: a holding with no stop is riskiest; risk is rupees at risk (value x stop distance; the same order as / base)."""
    risk = 0.0 if h.stop is None else h.qty * heat_per_share(h)
    return (0 if h.stop is None else 1, -risk, BUCKET_ORDER.index(state.bucket(h.ticker)), h.ticker)


def _close(h: Holding) -> float:
    assert h.close is not None
    return h.close


def _sell(ticker: str, qty: int, reason: str) -> ProposedOrder:
    return ProposedOrder(ticker, "SELL", qty, reason, 0, None)
