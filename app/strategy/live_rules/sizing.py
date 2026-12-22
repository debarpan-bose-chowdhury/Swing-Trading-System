"""live_rules' sizing: weekly targets from the Analyst's selected names (risk-based, capped), KEEP resizing, DROPs and BUY funding.

The caps and minimums that size a target are the risk manager's (ctx.limits(), View.limits()): name cap, invested cap, heat and
cash room, minimum orders. Without limits (no risk manager wired) a target is sized uncapped and with no minimum; the risk manager's
review still trims or refuses each order."""

import math

import pandas as pd

from app.analyst import costs
from app.strategy.configs import NO_TRADE_FLOOR_PCT
from app.strategy.context import Context
from app.strategy.live_rules import exits, stops, tax_deferral


def drop_reason(T: dict, bucket: str) -> str:
    """Why a held, no longer selected ticker is dropped (TDD "Delta against a book")."""
    entry, strategy = T["buckets"].get(bucket), (T["buckets"].get(bucket) or {}).get("strategy")
    if T["regime"]["active"] == "Unknown":
        return "UNKNOWN_REGIME"
    if entry is None or not strategy or strategy["top_n"] == 0 or T["composition"].get(bucket, 0) == 0:
        return "NO_ALLOCATION"
    return "NOT_SELECTED"


def keep_held(T: dict, held: set[str]) -> dict:
    """With a reserve (selector.keepRank), a held name keeps its place while it ranks within selected + reserve; the free places go to
    the best-ranked names not held, up to top_n. Without a reserve T is returned unchanged."""
    if not any(e.get("reserve") for e in T["buckets"].values()):
        return T
    out = {**T, "buckets": dict(T["buckets"])}
    for b, e in T["buckets"].items():
        ranked = e["selected"] + e.get("reserve", [])
        kept = [p for p in ranked if p["ticker"] in held]
        new = [p for p in ranked if p["ticker"] not in held][:max(0, e["strategy"]["top_n"] - len(kept))]
        out["buckets"][b] = {**e, "selected": sorted(kept + new, key=lambda p: p["rank"])}
    return out


def invested_room(ctx: Context, nav: float, caps: dict) -> float:
    """Rupees the book may hold: the regime cap x NAV, and at most the risk manager's invested cap x its base."""
    lim = ctx.limits()
    own = caps["finalCap"] * nav
    return own if lim is None else min(own, lim.invested_cap_pct * lim.base_inr)


def targets(ctx: Context, nav: float, caps: dict) -> list[dict]:
    """Priced target per selected name, in funding order (bucket weight descending, rank ascending).

    N = riskPerPositionPct x NAV / s, capped at the risk manager's name cap, then scaled down so a bucket never exceeds its weight
    of the invested room (invested_room).
    """
    cfg, T, lim = ctx.cfg, ctx.targets, ctx.limits()
    sz, sc = cfg["sizing"], cfg["stops"]
    order = sorted(T["buckets"], key=lambda b: -T["composition"].get(b, 0))  # stable: ties keep the file's order
    room = invested_room(ctx, nav, caps)
    out = []
    for b in order:
        if b not in sc["clampPct"]:
            ctx.warn(f"UNKNOWN_BUCKET:{b}")
            continue
        lo, hi = sc["clampPct"][b]
        cap = math.inf if lim is None else lim.name_cap_inr.get(b, math.inf)
        if T["buckets"][b]["selected"] and lim is not None and lim.min_new_inr > cap:
            ctx.warn(f"MIN_ORDER_ABOVE_NAME_CAP:{b}")  # no new order in this bucket can reach the minimum: the book sits in cash
        names = []
        for pick in sorted(T["buckets"][b]["selected"], key=lambda x: x["rank"]):
            t = pick["ticker"]
            df = ctx.hist(t)
            if df.empty or df.Date.iloc[-1] != ctx.asof:
                ctx.warn(f"NO_ROW:{t}")
                continue
            atr, adj_close = stops.last_atr(df, sc["atrPeriod"])
            s = stops.width_pct(atr, adj_close, sc["atrMultiplier"], lo, hi)
            n = sz["riskPerPositionPct"] * nav / s
            names.append({"ticker": t, "bucket": b, "rank": pick["rank"], "close": float(df.Close.iloc[-1]), "adj": float(df.AdjClose.iloc[-1]),
                          "s": float(s), "n": min(n, cap), "limitedBy": "NAME_CAP" if n > cap else "RISK_TARGET"})
        budget = T["composition"].get(b, 0) * room
        total = sum(x["n"] for x in names)
        if total > budget:
            for x in names:
                x["n"], x["limitedBy"] = x["n"] * budget / total, "BUCKET_BUDGET"
        out += names
    return out


def plan_sells(ctx: Context, held: list[dict], st: dict, cands: dict, tgts: list[dict], nav: float) -> tuple[list, pd.DataFrame, dict]:
    """DROPs (with deferral), REBALANCE_TRIMs and the TOPUP shortfalls. Returns (holds, deferred table, {ticker: topup notional})."""
    sz, T, floor_n = ctx.cfg["sizing"], ctx.targets, exits.min_adjust(ctx)
    selected = {x["ticker"] for b in T["buckets"].values() for x in b["selected"]}
    drops = {p["ticker"]: drop_reason(T, p["bucket"]) for p in held if p["ticker"] not in selected}
    holds, deferred = tax_deferral.deferrals(ctx, held, st, cands, drops)
    by_ticker = {p["ticker"]: p for p in held}
    topups = {}
    for x in tgts:
        p = by_ticker.get(x["ticker"])
        if p is None or not p["has_row"] or p["ticker"] in cands:
            continue
        gap, target_w = x["n"] - p["value"], x["n"] / nav
        band = max(sz["noTradeBand"]["relative"] * target_w, sz["noTradeBand"]["absolutePct"], sz["noTradeBand"].get("floorPct", NO_TRADE_FLOOR_PCT))
        if abs(gap) / nav <= band or abs(gap) < floor_n:
            continue
        if gap < 0:
            qty = math.floor(-gap / p["close"])
            if qty >= 1 and qty * p["close"] >= floor_n:
                exits.add(cands, p["ticker"], "REBALANCE_TRIM", qty, {"targetNotionalInr": round(x["n"], 2)})
        else:
            topups[p["ticker"]] = gap
    return holds, deferred, topups


def stop_close(ctx: Context, ticker: str, day: str) -> float:
    """AdjClose of the stop day, read from today's history, so a split or bonus since then is in the same units as today's
    AdjClose (the last row on or before the day, as the stop read it); inf without one, which keeps the cooldown. Read through the
    Context's reader (the market data store live, the backtest's own store there)."""
    df = ctx.hist(ticker, day)
    df = df[df.Date <= day]
    return float(df.AdjClose.iloc[-1]) if len(df) else math.inf


def buys(
    ctx: Context, held: list[dict], sells: dict, cooldown: pd.DataFrame, tgts: list[dict], topups: dict, nav: float, cash: float, caps: dict
) -> tuple[list, list]:
    """BUY actions in funding order and blocked intents. Each buy is the least of its target, the cash left (the risk manager's
    cash room, else the cash, plus this run's sale proceeds), the invested room and the heat room (the risk manager's, plus what
    this run's sales free); it is dropped below the risk manager's minimum order."""
    if not tgts:
        return [], []
    cfg, c, lim = ctx.cfg, ctx.cfg["costs"], ctx.limits()
    by_ticker = {p["ticker"]: p for p in held}
    left = {t: p["qty"] - sells[t]["qty"] if t in sells else p["qty"] for t, p in by_ticker.items()}
    proceeds = sum(s["qty"] * by_ticker[t]["close"] - costs.sell_charges(c, s["qty"] * by_ticker[t]["close"]) for t, s in sells.items())
    avail = (cash if lim is None else lim.cash_room_inr) + proceeds
    invested = sum(left[t] * p["close"] for t, p in by_ticker.items())
    room = invested_room(ctx, nav, caps)
    heat = None
    if lim is not None:
        freed = sum(s["qty"] * p["close"] * max(p["adj"] - p["stop"], 0) / p["adj"] for t, s in sells.items()
                    if (p := by_ticker[t])["stop"] is not None and p["adj"] > 0)
        heat = lim.heat_room_inr + freed
    cool = cooldown.set_index("ticker")
    actions, blocked = [], []
    for x in tgts:
        t = x["ticker"]
        if t in sells or nav <= 0:
            continue
        kind = "TOPUP" if t in by_ticker else "ENTRY"
        if kind == "TOPUP" and t not in topups:
            continue
        if kind == "ENTRY" and t in cool.index:
            r = cool.loc[t]
            if not (ctx.asof > r.release_after and (not cfg["cooldown"]["reentryAboveStopClose"] or x["adj"] > stop_close(ctx, t, r.trigger_date))):
                blocked.append({"ticker": t, "intent": kind, "reason": "COOLDOWN"})
                continue
        target = x["n"] if kind == "ENTRY" else topups[t]
        limits = {"TARGET": target, "INSUFFICIENT_CASH": avail - costs.buy_charges(c, max(avail, 0.0)), "EXPOSURE_CAP": room - invested}
        if heat is not None:
            limits["HEAT_CAP"] = heat / x["s"]
        bound = min(limits, key=limits.get)  # TARGET first on a tie
        n = max(0.0, limits[bound])
        qty = math.floor(n / x["close"])
        floor_n = exits.min_new(ctx) if kind == "ENTRY" else exits.min_adjust(ctx)
        if qty == 0 or qty * x["close"] < floor_n:
            blocked.append({"ticker": t, "intent": kind, "reason": bound if bound != "TARGET" else "ZERO_QTY" if qty == 0 else "BELOW_MIN_NOTIONAL"})
            continue
        notional = qty * x["close"]
        avail -= notional + costs.buy_charges(c, notional)
        invested += notional
        if heat is not None:
            heat -= notional * x["s"]
        detail = {"rank": x["rank"], "stopWidthPct": round(x["s"], 4), "limitedBy": x["limitedBy"] if bound == "TARGET" else bound}
        if kind == "ENTRY":
            detail["stopPriceAtEntry"] = round(x["close"] * (1 - x["s"]), 2)
        actions.append({"ticker": t, "bucket": x["bucket"], "side": "BUY", "kind": kind, "qty": qty, "refPriceInr": round(x["close"], 2),
                        "notionalInr": round(notional, 2), "reason": kind, "estChargesInr": round(costs.buy_charges(c, notional), 2),
                        "priority": exits.BUY_PRIORITY, "detail": detail})
    return actions, blocked
