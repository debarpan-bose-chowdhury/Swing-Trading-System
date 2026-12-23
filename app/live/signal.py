"""The signal file's figures the risk manager owns, shared by the live stage and the backtest loop (one implementation):

- risk_figures: the strategy's signal with its ladder, drawdown and exposure figures filled from the review;
- reviewed: the live signal file, schema 3: the strategy's part (app.live.run.strategy_signal: the session's plan, checks, trail,
  step durations and facts, its orders priced at the close, the holdings and the NAV) with the review's orders as its actions
  (approved and trimmed strategy orders and the risk manager's own sells, RISK_* reasons, in the review's order) plus `verdicts`,
  `riskSells`, `limits` and the accepted `account` (version and sha256).

Imports only risk.core types, so the backtest can use it."""

import json
from collections.abc import Mapping

from risk.core.account import Account
from risk.core.checks import FALLBACK_BUCKET
from risk.core.manager import Review
from risk.core.ports import Facts

SCHEMA_VERSION = 3


def risk_figures(sig: dict, review: Review, account: Account) -> dict:
    """The decision's signal with the figures the risk manager now owns: ladder (the drawdown cap: rung for steps, None for cushion;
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


def _review_plain(review: Review) -> dict:
    """The review as record_review stores it (risk.api.review_json's shape: camelCase keys, sets as sorted lists)."""
    from risk.api import review_json  # the live stage only: the backtest never builds a reviewed file

    return json.loads(review_json(review))


def reviewed(sig: dict, review: Review, account: Account, facts: Facts, accepted: Mapping) -> dict:
    """The live signal file (schema 3) for one portfolio's day. sig is the strategy's part; facts the review's;
    accepted {version, sha256} of the account version in force. Actions are the review's orders in its order: a strategy order
    keeps its fields at the reviewed quantity (notional and charges re-priced when trimmed); a risk sell gets its own action
    (kind EXIT or TRIM, reason RISK_*, at the session's close)."""
    by: dict[tuple, dict] = {}
    for a in sig["actions"]:  # the first action of a (ticker, side): the review keeps a ticker's first order and refuses repeats
        by.setdefault((a["ticker"], a["side"]), a)
    risk = {v.ticker for v in review.verdicts if v.status == "RISK_SELL"}
    held = {h.ticker: h for h in facts.holdings}
    positions = {p["ticker"]: p for p in sig.get("positions", [])}
    actions = []
    for o in review.orders:
        if o.ticker in risk and o.side == "SELL":
            close = facts.closes[o.ticker]  # the risk manager sells only a priced holding: a missing close is a broken invariant
            n = o.qty * close
            bucket = (positions.get(o.ticker) or {}).get("bucket") or facts.bucket.get(o.ticker, FALLBACK_BUCKET)
            actions.append({"ticker": o.ticker, "bucket": bucket, "side": "SELL", "kind": "EXIT" if o.qty >= held[o.ticker].qty else "TRIM",
                            "qty": o.qty, "refPriceInr": round(close, 2), "notionalInr": round(n, 2), "reason": o.reason,
                            "estChargesInr": round(facts.charges.sell(n), 2), "priority": o.priority, "detail": {"riskManager": True}})
            continue
        a = dict(by[(o.ticker, o.side)])
        if o.qty != a["qty"]:
            n = o.qty * a["refPriceInr"]
            a.update(qty=o.qty, notionalInr=round(n, 2),
                     estChargesInr=round(facts.charges.buy(n) if o.side == "BUY" else facts.charges.sell(n), 2))
        actions.append(a)
    plain = _review_plain(review)
    out = risk_figures(sig, review, account)
    out.update(schemaVersion=SCHEMA_VERSION, actions=actions, warnings=list(dict.fromkeys([*sig.get("warnings", []), *review.warnings])),
               verdicts=plain["verdicts"], riskSells=[{"ticker": v.ticker, "qty": v.qty_out, "reason": v.reason} for v in review.verdicts
                                                      if v.status == "RISK_SELL"],
               limits=plain["limits"], account={"version": accepted["version"], "sha256": accepted["sha256"]})
    return out
