"""live_rules' daily decision for one portfolio: NAV, the drawdown ladder, exits, the weekly sizing on rebalance days and the
signal file's contents. Reads and writes no file: the live stage (app.risk.run) and the backtest (LiveRules) pass the state in."""

from datetime import date, datetime, timedelta

import pandas as pd

from app.analyst import costs
from app.risk.common import Account, Context, add_trading_days
from app.shared.clock import IST, iso
from app.strategy.live_rules import exits, ladder, sizing, tax_deferral
from portfolio.core.valuation import flow_between, nav_row

SCHEMA_VERSION = 1


def adv_cap_qty(ctx: Context, p: dict) -> float:
    df = ctx.hist(p["ticker"])
    adv = float((df.Close * df.Volume).tail(ctx.cfg["liquidity"]["advDays"]).median())
    return ctx.cfg["liquidity"]["maxParticipationPct"][p["bucket"]] * adv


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
    cur, history_regimes = regimes
    ls = st["ladder"] or ladder.new_state(asof, twr)
    ls, lad = ladder.step(ls, twr, asof, cfg, ctx.rebalance, history_regimes[-cfg["ladder"]["reRisk"]["consecutiveWeeks"]:], list(prior.twr_index))
    caps = ladder.caps(cfg, cur["active"], lad["rung"])
    detail = ({"drawdownPct": lad["drawdownPct"], "rung": lad["rung"], "finalCap": caps["finalCap"]} if caps["reason"] == "LADDER"
              else {"regime": cur["active"], "finalCap": caps["finalCap"]})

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
    buys, blocked, fin = sizing.buys(ctx, held, sells, st["cooldown"], tgts, topups, value, pf.cash, caps)

    c, actions = cfg["costs"], []
    for t, s in sells.items():
        p = by[t]
        n = s["qty"] * p["close"]
        if n > adv_cap_qty(ctx, p) > 0:
            ctx.warn(f"LIQUIDITY:{t}")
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

    row |= {"bench_close": bench, "active_regime": cur["active"], "rung": lad["rung"]}
    surv = ctx.surv
    signal = {
        "schemaVersion": SCHEMA_VERSION, "runId": run_id, "generatedAt": datetime.now(IST).isoformat(timespec="seconds"), "status": "ok",
        "asOf": asof, "executionDate": iso(ctx.cal.execution_date(date.fromisoformat(asof))), "executionAt": "open",
        "weekly": {"included": bool(T), "targetsFile": f"targets_{asof}.json" if T else None, **({"rebalanceDate": asof} if T else {})},
        "regime": cur,
        "nav": {"navInr": value, "cashInr": row["cash"], "positionsValueInr": row["positions_value"],
                "investedPct": round(row["positions_value"] / value, 4) if value else 0.0, "twrIndex": twr,
                "peakIndex": ls["peakIndex"], "drawdownPct": lad["drawdownPct"]},
        "ladder": {k: lad[k] for k in ("rung", "maxInvestedPct", "reRiskEligible", "flatLocked")},
        "exposure": {"regimeCap": caps["regimeCap"], "ladderCap": caps["ladderCap"], "finalCap": caps["finalCap"],
                     "heatPct": round(fin["heatPct"], 4), "heatCapPct": cfg["heat"]["capPct"]},
        "surveillance": {"status": surv["status"], "asOf": surv["asOf"]},
        "actions": actions, "holds": holds, "blocked": blocked,
        "positions": [{"ticker": p["ticker"], "bucket": p["bucket"], "qty": p["qty"], "avgCostInr": round(p["avg"], 2), "closeInr": round(p["close"], 2),
                       "stopPrice": round(p["stop"], 2) if p["stop"] is not None else None,
                       "stopDistancePct": round((p["adj"] - p["stop"]) / p["adj"], 4) if p["stop"] is not None else None,
                       "highWaterMark": round(p["hwm"], 2) if p["hwm"] is not None else None, "trackStart": p["track_start"]} for p in held],
        "untracked": untracked,
        "warnings": list(ctx.warnings),
    }
    stops = {p["ticker"]: p["close"] * p["stop"] / p["adj"] for p in held if p["stop"] is not None and p["adj"] > 0}  # raw price
    return {"signal": signal, "nav_row": row, "state": {"positions": positions, "cooldown": cool, "deferred": deferred, "ladder": ls},
            "stops": stops}
