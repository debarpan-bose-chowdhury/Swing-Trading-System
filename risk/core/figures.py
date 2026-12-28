"""The risk manager's figures in a signal file (the daily run's and the backtest's, one implementation): its drawdown cap (the
ladder), the NAV index's peak and drawdown, and its exposure figures, filled into the strategy's signal from the review. Pure."""

from risk.core.account import Account
from risk.core.manager import Review


def risk_figures(sig: dict, review: Review, account: Account) -> dict:
    """The decision's signal with the figures the risk manager owns: ladder (the drawdown cap: rung for steps, None for cushion;
    maxInvestedPct the cap; reRiskEligible None; flatLocked a cap locked at 0%), nav.peakIndex and drawdownPct, and exposure's
    ladderCap, finalCap (the lower of the strategy's regime cap and the invested cap) and heat (after the risk manager's sells,
    before the strategy's orders, as a share of the sizing base)."""
    lim, dd = review.limits, review.limits.drawdown
    heat = account.heat_cap_pct * lim.base_inr - lim.heat_room_inr
    exposure = sig.get("exposure") or {}
    regime = exposure.get("regimeCap", 1.0)
    return {**sig, "ladder": {"rung": dd.rung, "maxInvestedPct": dd.cap, "reRiskEligible": None, "flatLocked": dd.locked},
            "nav": {**(sig.get("nav") or {}), "peakIndex": dd.peak, "drawdownPct": dd.drawdown_pct},
            "exposure": {**exposure, "ladderCap": dd.cap, "finalCap": min(regime, lim.invested_cap_pct),
                         "heatPct": round(heat / lim.base_inr, 4) if lim.base_inr > 0 else 0.0, "heatCapPct": account.heat_cap_pct}}
