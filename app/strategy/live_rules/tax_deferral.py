"""live_rules' tax deferral: a held name no longer selected waits for its 12-month anniversary (long-term gain) while it is in
profit and above its trend, else it is sold as a DROP."""

from datetime import date, timedelta

import pandas as pd

from app.risk.common import Context, is_date
from app.shared.clock import iso
from app.strategy.live_rules.exits import add
from portfolio.core.lots import anniversary


def trend_ma(ctx: Context, ticker: str, window: int) -> float | None:
    df = ctx.hist(ticker, iso(date.fromisoformat(ctx.asof) - timedelta(days=int(window * 1.6) + 10)))
    return float(df.AdjClose.tail(window).mean()) if len(df) >= window else None


def deferral(ctx: Context, p: dict, row) -> tuple[str, dict]:
    """('HOLD' | 'RELEASE' | 'SELL', info) for a NOT_SELECTED name. row: its deferred_drops row, None for a new DROP.

    New deferral needs a known entry date, asOf within windowDays before the 12-month anniversary, an unrealised gain of
    at least minGainPct and AdjClose above its trendDays average (the Risk Manager's own trend test).
    An existing deferral lasts until the anniversary or a trend break.
    """
    d = ctx.cfg["tax"]["deferral"]
    if not d["enabled"] or not is_date(p["entry_date"]):
        return "SELL", {}
    asof = date.fromisoformat(ctx.asof)
    anniv = date.fromisoformat(row["anniversary"]) if row is not None else anniversary(date.fromisoformat(p["entry_date"]))
    gain = p["adj"] / p["avg"] - 1
    info = {"release": iso(anniv), "unrealisedGainPct": round(gain, 4)}
    ma = trend_ma(ctx, p["ticker"], d["trendDays"]) if d["requireAboveTrend"] else None
    trend_ok = not d["requireAboveTrend"] or (ma is not None and p["adj"] > ma)
    if row is not None:
        if asof >= anniv:
            return "RELEASE", info
        return ("HOLD", info) if trend_ok else ("SELL", {**info, "deferralEnded": "BELOW_TREND"})
    ok = 0 < (anniv - asof).days <= d["windowDays"] and gain >= d["minGainPct"] and trend_ok
    return ("HOLD" if ok else "SELL"), info


def deferrals(ctx: Context, held: list[dict], st: dict, cands: dict, drops: dict | None) -> tuple[list[dict], pd.DataFrame]:
    """HOLD_DEFERRED entries and the new deferred_drops table.

    drops: {ticker: DROP reason} on a rebalance day (a held name that is not in it was re-selected and leaves the file);
    None on other days, when only the names already in the file are re-checked. Non-NOT_SELECTED reasons are never deferred.
    """
    rows = st["deferred"].set_index("ticker")
    keep, holds = [], []
    for p in held:
        t = p["ticker"]
        row = rows.loc[t] if t in rows.index else None
        if (drops is None and row is None) or (drops is not None and t not in drops):
            continue
        if not p["has_row"]:
            if row is not None:
                keep.append({"ticker": t, **row.to_dict()})
            continue
        reason = drops[t] if drops is not None else "NOT_SELECTED"
        if reason != "NOT_SELECTED":
            add(cands, t, f"DROP_{reason}", p["qty"], {"dropReason": reason})
        elif t in cands:  # a STOP, ladder, regime-cap or surveillance exit sells it now, with that reason
            add(cands, t, "DROP_NOT_SELECTED", p["qty"], {"dropReason": "NOT_SELECTED"})
        else:
            decision, info = deferral(ctx, p, row)
            if decision == "HOLD":
                holds.append({"ticker": t, "bucket": p["bucket"], "action": "HOLD_DEFERRED", **info})
                keep.append({"ticker": t, **row.to_dict()} if row is not None else
                            {"ticker": t, "drop_date": ctx.asof, "anniversary": info["release"], "entry_date": p["entry_date"]})
            elif decision == "RELEASE":
                add(cands, t, "DROP_DEFERRED_RELEASED", p["qty"], info)
            else:
                add(cands, t, "DROP_NOT_SELECTED", p["qty"], {"dropReason": "NOT_SELECTED", **info})
    return holds, pd.DataFrame(keep, columns=["ticker", "drop_date", "anniversary", "entry_date"])
