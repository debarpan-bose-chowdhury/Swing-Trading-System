"""live_rules' exits: stop engine over the held positions, regime-cap reduction (deferred DROPs: tax_deferral). Surveillance exits
and the drawdown cap are the risk manager's sells; the surveillance lists here only raise warnings.

`cands` is the shared collection of SELL candidates, {ticker: [{"reason", "qty", "detail"}]}; `resolve` turns it into
one SELL per ticker (highest-priority reason, the rest in alsoTriggered).
"""

import math
from collections import defaultdict
from datetime import date, timedelta

import numpy as np
import pandas as pd

from app.shared.clock import is_date, iso
from app.strategy.context import Account, Context
from app.strategy.live_rules import stops, surveil

PRIORITY = {"STOP": 1, "REGIME_CAP": 3, "DROP_NOT_SELECTED": 4, "DROP_NO_ALLOCATION": 4, "DROP_UNKNOWN_REGIME": 4,
            "DROP_DEFERRED_RELEASED": 4, "REBALANCE_TRIM": 5}
BUY_PRIORITY = 6


def holdings(ctx: Context, pf: Account, st: dict) -> tuple[list[dict], pd.DataFrame]:
    """One dict per book row (prices, stop, breach) and the updated positions table (track_start per held ticker)."""
    asof, sc = ctx.asof, ctx.cfg["stops"]
    old = st["positions"].set_index("ticker")
    cooldown = st["cooldown"].set_index("ticker")
    scan_after = ctx.last_good if ctx.last_good and ctx.last_good < asof else None
    held, rows = [], []
    for r in pf.book.itertuples():
        t = r.ticker
        bucket = ctx.bucket(t, old.bucket.get(t))
        known = is_date(r.entry_date)
        start = r.entry_date if known else (old.track_start.get(t) or asof)
        source = "ENTRY_DATE" if known else "FIRST_RUN"
        df = ctx.hist(t, iso(date.fromisoformat(start) - timedelta(days=60)))
        has_row = bool(len(df)) and df.Date.iloc[-1] == asof
        close = float(df.Close.iloc[-1]) if len(df) else float(r.avg_price)
        p = {"ticker": t, "bucket": bucket, "qty": int(r.qty), "avg": float(r.avg_price), "entry_date": r.entry_date,
             "entry_source": r.entry_source, "close": close, "adj": float(df.AdjClose.iloc[-1]) if len(df) else close,
             "prev_close": float(df.Close.iloc[-2]) if len(df) > 1 else None, "has_row": has_row, "value": r.qty * close,
             "track_start": start, "track_source": source, "stop": None, "hwm": None, "breach": None}
        if not has_row:
            ctx.warn(f"NO_ROW:{t}")
        else:
            lo, hi = sc["clampPct"][bucket]
            path = stops.stop_path(df, start, sc["atrMultiplier"], lo, hi, sc["atrPeriod"])
            p["stop"], p["hwm"] = float(path.stop[-1]), float(path.hwm[-1])
            if not np.isfinite(path.atr[-1]):
                ctx.warn(f"ATR_UNAVAILABLE:{t}")
            b = stops.first_breach(path, scan_after, asof)
            if b:
                p["breach"] = {**b, "lateBreach": b["breachDate"] < asof}
            elif t in cooldown.index and cooldown.trigger_date[t] >= start:  # a STOP repeats until the book no longer holds the ticker
                day = cooldown.trigger_date[t]
                at = stops.stop_at(path, day)
                p["breach"] = {"breachDate": day, "stopPrice": at if at is not None else p["stop"], "lateBreach": False}
        held.append(p)
        rows.append({"ticker": t, "bucket": bucket, "track_start": start, "track_source": source, "last_seen": asof})
    return held, pd.DataFrame(rows, columns=["ticker", "bucket", "track_start", "track_source", "last_seen"])


def add(cands: dict, ticker: str, reason: str, qty: int, detail: dict | None = None) -> None:
    cands[ticker].append({"reason": reason, "qty": qty, "detail": detail or {}})


def exits(ctx: Context, held: list[dict], caps: dict, nav: float, cands: dict, info: dict) -> None:
    """STOP and regime-cap SELL candidates; ASM and circuit warnings."""
    s = (ctx.surv or {}).get("exits")
    for p in held:
        if not p["has_row"]:
            continue
        t = p["ticker"]
        if p["breach"]:
            add(cands, t, "STOP", p["qty"], p["breach"])
        for w in surveil.warn_flags(s, t):
            ctx.warn(w)
        b = surveil.band(s, t)
        if b is not None and p["prev_close"] and p["close"] / p["prev_close"] - 1 <= -(b - 0.1) / 100:
            ctx.warn(f"LOWER_CIRCUIT_LIKELY:{t}")
    reduce_to_cap(ctx, held, caps, nav, cands, info)


def reduce_to_cap(ctx: Context, held: list[dict], caps: dict, nav: float, cands: dict, info: dict) -> None:
    """Sell, highest risk first, until invested value is within the regime cap (whole names, then a trim of the last when it
    reaches the risk manager's adjustment minimum; any trim without one)."""
    qty = {p["ticker"]: p["qty"] for p in held}
    sold = {t for t, cs in cands.items() if any(c["qty"] >= qty[t] for c in cs)}
    excess = sum(p["value"] for p in held if p["ticker"] not in sold) - caps["finalCap"] * nav
    rank = {b: -i for i, b in enumerate(ctx.cfg["buckets"])}  # smaller caps first
    live = [p for p in held if p["ticker"] not in sold and p["has_row"]]
    live.sort(key=lambda p: (-p["value"] * (p["adj"] - p["stop"]) / p["adj"] / nav if nav > 0 else 0, rank[p["bucket"]], p["ticker"]))
    reason = caps["reason"]
    for p in live:
        if excess <= 1e-6:
            return
        if excess >= p["value"]:
            add(cands, p["ticker"], reason, p["qty"], info)
            excess -= p["value"]
            continue
        trim = math.ceil(excess / p["close"])
        if trim * p["close"] >= min_adjust(ctx):
            add(cands, p["ticker"], reason, min(trim, p["qty"]), info)
        else:
            ctx.warn(f"CAP_NOT_REACHED:{excess:.0f}")
        return
    if excess > 1e-6:
        ctx.warn(f"CAP_NOT_REACHED:{excess:.0f}")


def min_adjust(ctx: Context) -> float:
    """The risk manager's minimum adjustment in rupees (View.limits()); 0 without limits."""
    lim = ctx.limits()
    return 0.0 if lim is None else lim.min_adjust_inr


def min_new(ctx: Context) -> float:
    """The risk manager's minimum new order in rupees (View.limits()); 0 without limits."""
    lim = ctx.limits()
    return 0.0 if lim is None else lim.min_new_inr


def resolve(cands: dict, held: dict) -> dict:
    """One SELL per ticker: {ticker: {reason, qty, kind, priority, detail}}; the largest quantity wins."""
    out = {}
    for t, found in cands.items():
        cs = sorted(found, key=lambda c: PRIORITY[c["reason"]])
        qty = min(max(c["qty"] for c in cs), held[t]["qty"])
        primary = cs[0]
        also = list(dict.fromkeys(c["reason"] for c in cs[1:] if c["reason"] != primary["reason"]))
        out[t] = {"reason": primary["reason"], "qty": qty, "kind": "EXIT" if qty >= held[t]["qty"] else "TRIM",
                  "priority": PRIORITY[primary["reason"]], "detail": {**primary["detail"], "alsoTriggered": also}}
    return out


def new_cands() -> dict:
    return defaultdict(list)
