"""live_rules' daily decision for one portfolio: NAV, exits under the regime cap, the weekly sizing on rebalance days and the
signal file's contents. Reads and writes no file: the live stage (app.live.run) and the backtest (LiveRules) pass the state in.

The account's limits (drawdown cap, heat, cash buffer, liquidity, surveillance, name caps and minimum orders) are the risk
manager's: it reviews these orders. Sizing reads its room from ctx.limits() (View.limits()) where it needs a cap or a minimum to
size a target, and sizes uncapped with no minimum when there is none. The signal's ladder, drawdown and heat figures are the
risk manager's too: null here, filled by whoever runs the review."""

from datetime import date, datetime, timedelta

import pandas as pd

from app.analyst import costs
from app.shared.clock import IST, iso
from app.shared.market import add_trading_days
from app.strategy.context import Account, Context
from app.strategy.live_rules import exits, sizing, tax_deferral
from portfolio.core.valuation import flow_between, nav_row

SCHEMA_VERSION = 1


def regime_caps(cfg: dict, active: str) -> dict:
    """The strategy's own exposure cap: exposure.regimeCap of the active regime (1.0 for one it does not name)."""
    regime = cfg["exposure"]["regimeCap"].get(active, 1.0)
    return {"regimeCap": regime, "finalCap": regime, "reason": "REGIME_CAP"}


def decide(ctx: Context, pf: Account, st: dict, navs: pd.DataFrame, flows: list[tuple[str, float]] | None, bench: float, regimes: tuple,
           run_id: str, untracked: list[str]) -> dict:
    """Everything one portfolio produces for asOf, without reading or writing its files: {signal, nav_row, state, stops}; stops is
    each held ticker's stop in raw price (close x AdjClose stop / AdjClose), for those that have one.

    st is the portfolio's state (load_state), navs its NAV history (the record's, pf.navs), flows its external cash flows (day, signed
    amount), untracked Deba's own holdings (the record's own part: shown, never sized or sold).
    """
    cfg, asof, T = ctx.cfg, ctx.asof, ctx.targets
    prior = navs[navs.date < asof]
    prev = prior.iloc[-1] if len(prior) else None
    held, positions = exits.holdings(ctx, pf, st)
    by = {p["ticker"]: p for p in held}
    flow = flow_between(flows, prev.date, asof) if flows is not None and prev is not None else 0.0
    row, jump = nav_row(asof, float(sum(p["value"] for p in held)), pf.cash, flow, prev)
    if jump:
        ctx.warn("NAV_JUMP")
    value, twr = row["nav"], row["twr_index"]
    cur = regimes[0]
    caps = regime_caps(cfg, cur["active"])
    detail = {"regime": cur["active"], "finalCap": caps["finalCap"]}

    cands = exits.new_cands()
    exits.exits(ctx, held, caps, value, cands, detail)
    tgts, topups, holds = [], {}, []
    if T:
        ctx.targets = T = sizing.keep_held(T, {p["ticker"] for p in held})
        tgts = sizing.targets(ctx, value, caps)
        holds, deferred, topups = sizing.plan_sells(ctx, held, st, cands, tgts, value)
    else:
        holds, deferred = tax_deferral.deferrals(ctx, held, st, cands, None)
    sells = exits.resolve(cands, by)
    buys, blocked = sizing.buys(ctx, held, sells, st["cooldown"], tgts, topups, value, pf.cash, caps)

    c, actions = cfg["costs"], []
    for t, s in sells.items():
        p = by[t]
        n = s["qty"] * p["close"]
        actions.append({"ticker": t, "bucket": p["bucket"], "side": "SELL", "kind": s["kind"], "qty": s["qty"], "refPriceInr": round(p["close"], 2),
                        "notionalInr": round(n, 2), "reason": s["reason"], "estChargesInr": round(costs.sell_charges(c, n), 2),
                        "priority": s["priority"], "detail": s["detail"]})
    actions = sorted(actions, key=lambda a: (a["priority"], a["ticker"])) + buys

    cool = st["cooldown"][~st["cooldown"].ticker.isin([a["ticker"] for a in buys if a["kind"] == "ENTRY"])]
    cool = cool[cool.trigger_date >= iso(date.fromisoformat(asof) - timedelta(weeks=52))]
    new = [{"ticker": a["ticker"], "trigger_date": asof,
            "release_after": iso(add_trading_days(ctx.cal, date.fromisoformat(asof), cfg["cooldown"]["stopTradingDays"]))}
           for a in actions if a["reason"] == "STOP" and a["ticker"] not in set(cool.ticker)]
    cool = pd.concat([cool, pd.DataFrame(new, columns=cool.columns).astype(str)], ignore_index=True) if new else cool

    row |= {"bench_close": bench, "active_regime": cur["active"], "rung": None}
    surv = ctx.surv
    signal = {
        "schemaVersion": SCHEMA_VERSION, "runId": run_id, "generatedAt": datetime.now(IST).isoformat(timespec="seconds"), "status": "ok",
        "asOf": asof, "executionDate": iso(ctx.cal.execution_date(date.fromisoformat(asof))), "executionAt": "open",
        "weekly": {"included": bool(T), "targetsFile": f"targets_{asof}.json" if T else None, **({"rebalanceDate": asof} if T else {})},
        "regime": cur,
        "nav": {"navInr": value, "cashInr": row["cash"], "positionsValueInr": row["positions_value"],
                "investedPct": round(row["positions_value"] / value, 4) if value else 0.0, "twrIndex": twr,
                "peakIndex": None, "drawdownPct": None},
        "ladder": None,
        "exposure": {"regimeCap": caps["regimeCap"], "ladderCap": None, "finalCap": caps["finalCap"], "heatPct": None, "heatCapPct": None},
        "surveillance": {"status": surv["status"], "asOf": surv["asOf"]},
        "actions": actions, "holds": holds, "blocked": blocked,
        "positions": [{"ticker": p["ticker"], "bucket": p["bucket"], "qty": p["qty"], "avgCostInr": round(p["avg"], 2), "closeInr": round(p["close"], 2),
                       "stopPrice": round(p["stop"], 2) if p["stop"] is not None else None,
                       "stopDistancePct": round((p["adj"] - p["stop"]) / p["adj"], 4) if p["stop"] is not None else None,
                       "highWaterMark": round(p["hwm"], 2) if p["hwm"] is not None else None, "trackStart": p["track_start"]} for p in held],
        "untracked": untracked,
        "warnings": list(ctx.warnings),
    }
    return {"signal": signal, "nav_row": row, "state": {"positions": positions, "cooldown": cool, "deferred": deferred}, "stops": raw_stops(held)}


def raw_stops(held: list[dict]) -> dict[str, float]:
    """Each held ticker's stop in raw price (close x AdjClose stop / AdjClose), for those that have one (exits.holdings' rows)."""
    return {p["ticker"]: p["close"] * p["stop"] / p["adj"] for p in held if p["stop"] is not None and p["adj"] > 0}
