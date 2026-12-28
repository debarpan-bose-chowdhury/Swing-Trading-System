"""The live signal file, built from the strategy's part and the risk manager's review (the risk manager's own figures in it come from
risk.api.risk_figures, which the backtest loop uses too):

- reviewed: the live signal file, schema 3: the strategy's part (app.live.run.strategy_signal: the session's plan, checks, trail,
  step durations and facts, its orders priced at the close, the holdings and the NAV) with the review's orders as its actions
  (approved and trimmed strategy orders and the risk manager's own sells, RISK_* reasons, in the review's order) plus `verdicts`,
  `riskSells`, `limits` and the accepted `account` (version and sha256).
"""

import json
from collections.abc import Mapping

from risk.api import risk_figures
from risk.core.account import Account
from risk.core.checks import FALLBACK_BUCKET
from risk.core.manager import Review
from risk.core.ports import Facts

SCHEMA_VERSION = 3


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
