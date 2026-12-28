"""The held stocks and the day's sells and buys: the trailing stop and its breaches (a stop repeats while the stock is still held),
the regime's exposure cap, the sells of stocks no longer picked (held back for the long-term tax rate near a stock's first
anniversary while it is in profit and above its trend), the trims and top-ups of held stocks off their target, and the buys
funded in order, each bounded by its target and the room the risk manager gives (cash, heat, invested and name caps) and dropped
below the risk manager's minimum order. Charges are the portfolio layer's estimate (ctx.charge). The account's own limits stay the
risk manager's: it reviews every order."""

import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd

from strategy_sdk import signals

PRIORITY = {"STOP": 1, "REGIME_CAP": 3, "DROP_NOT_SELECTED": 4, "DROP_NO_ALLOCATION": 4, "DROP_UNKNOWN_REGIME": 4,
            "DROP_DEFERRED_RELEASED": 4, "REBALANCE_TRIM": 5}
BUY_PRIORITY = 6
FRESH_DAYS = 400  # a stock's history is read from here back unless an older start needs more (see history)
DEFAULT_SINCE_DAYS = 120


@dataclass(frozen=True)
class NoLimits:
    """The room when the caller runs without a risk manager: the whole portfolio, its cash, no heat cap and no minimum order."""

    base_inr: float
    cash_room_inr: float
    invested_cap_pct: float = 1.0
    heat_room_inr: float = math.inf
    min_new_inr: float = 0.0
    min_adjust_inr: float = 0.0
    name_cap_inr: dict = None  # type: ignore[assignment]


def limits(ctx) -> object:
    """The risk manager's room for the session (NoLimits when there is none)."""
    return ctx.limits if ctx.limits is not None else NoLimits(ctx.nav, ctx.cash, name_cap_inr={})


def is_date(v) -> bool:
    try:
        date.fromisoformat(str(v))
        return True
    except ValueError:
        return False


def iso_minus(day: str, days: int) -> str:
    return (date.fromisoformat(day) - timedelta(days=days)).isoformat()


def history(ctx, ticker: str, since: str | None = None) -> pd.DataFrame:
    """One stock's bars up to the day: the rows of the last FRESH_DAYS calendar days, or every row when the stock's first row in
    that span is after `since`. Kept for the session and read again only when a later call asks for an earlier `since`, as the
    live stage's reader did, so with the same calls in the same order the ATR starts from the same row and matches it to the
    last bit (a rolling mean's last digits depend on where it started)."""
    since = since or iso_minus(ctx.day, DEFAULT_SINCE_DAYS)
    cache = ctx.scratch.setdefault("history", {})
    got = cache.get(ticker)
    if got is None or got[0] > since:
        fresh = ctx.bars(ticker, since=iso_minus(ctx.day, FRESH_DAYS - 1))
        frame = ctx.bars(ticker) if fresh.empty or fresh.index[0] > since else fresh
        got = cache[ticker] = (since, frame)
    return got[1]


def add_sessions(cal, day: str, n: int) -> str:
    """The trading day n sessions after `day` (the day itself for 0)."""
    if n <= 0:
        return day
    end = date.fromisoformat(day) + timedelta(days=n * 3 + 30)
    while True:
        got = cal.sessions_between(day, end.isoformat())
        if len(got) >= n:
            return got[n - 1]
        end += timedelta(days=n * 3 + 30)


def bucket_of(ctx, p, ticker: str, stored: str | None, members: dict) -> str:
    """The size group holding the stock on the day, else the one stored for it, else the fallback (with a warning)."""
    for b in p.buckets:
        if ticker in members.get(b, ()):
            return b
    if stored:
        return stored
    ctx.warn(f"BUCKET_FALLBACK:{ticker}")
    return p.bucket_fallback


def holdings(ctx, p, st: dict, members: dict) -> tuple[list[dict], dict]:
    """One dict per holding (prices, stop, breach) and the new positions table (each stock's track start)."""
    day = ctx.day
    scan_after = st.get("last_good") if st.get("last_good") and st["last_good"] < day else None
    old, cooldown = st["positions"], st["cooldown"]
    held, rows = [], {}
    for h in ctx.holdings:
        t = h.ticker
        bucket = bucket_of(ctx, p, t, (old.get(t) or {}).get("bucket") or None, members)
        known = is_date(h.opened)
        start = h.opened if known else ((old.get(t) or {}).get("track_start") or day)
        bars = history(ctx, t, iso_minus(start, 60))
        has_row = bool(len(bars)) and bars.index[-1] == day
        close = float(bars["close"].iloc[-1]) if len(bars) else float(h.avg_cost)
        x = {"ticker": t, "bucket": bucket, "qty": int(h.qty), "avg": float(h.avg_cost), "entry_date": h.opened, "close": close,
             "adj": float(bars["adj_close"].iloc[-1]) if len(bars) else close, "has_row": has_row, "value": h.qty * close,
             "track_start": start, "stop": None, "hwm": None, "breach": None}
        if not has_row:
            ctx.warn(f"NO_ROW:{t}")
        else:
            lo, hi = p.clamp[bucket]
            path = signals.trailing_stop(*adjusted(bars), start, p.atr_multiplier, p.atr_period, lo, hi)
            x["stop"], x["hwm"] = float(path.stop[-1]), float(path.hwm[-1])
            if not math.isfinite(path.atr[-1]):
                ctx.warn(f"ATR_UNAVAILABLE:{t}")
            if b := path.first_breach(scan_after, day):
                x["breach"] = {"breachDate": b[0], "stopPrice": b[1], "lateBreach": b[0] < day}
            elif t in cooldown and cooldown[t]["trigger_date"] >= start:  # a STOP repeats until the stock is no longer held
                on = cooldown[t]["trigger_date"]
                at = path.on(on)
                x["breach"] = {"breachDate": on, "stopPrice": at if at is not None else x["stop"], "lateBreach": False}
        held.append(x)
        rows[t] = {"bucket": bucket, "track_start": start, "track_source": "ENTRY_DATE" if known else "FIRST_RUN", "last_seen": day}
    return held, rows



def adjusted(bars: pd.DataFrame) -> tuple[pd.Series, pd.Series, pd.Series]:
    """One stock's adjusted high, low and close (each bar scaled by adj_close / close): the prices its ATR stop is drawn on."""
    f = bars["adj_close"] / bars["close"]
    return bars["high"] * f, bars["low"] * f, bars["adj_close"].astype(float)


def add(cands: dict, ticker: str, reason: str, qty: int, detail: dict | None = None) -> None:
    cands[ticker].append({"reason": reason, "qty": qty, "detail": detail or {}})


def new_cands() -> dict:
    return defaultdict(list)


def reduce_to_cap(ctx, p, held: list[dict], cap: float, nav: float, cands: dict, info: dict) -> None:
    """Sell, highest risk first (risk: value x stop distance), until the invested value is within the regime's cap: whole
    holdings, then a trim of the last one when the trim reaches the risk manager's minimum adjustment."""
    qty = {x["ticker"]: x["qty"] for x in held}
    sold = {t for t, cs in cands.items() if any(c["qty"] >= qty[t] for c in cs)}
    excess = sum(x["value"] for x in held if x["ticker"] not in sold) - cap * nav
    rank = {b: -i for i, b in enumerate(p.buckets)}  # smaller caps first
    live = [x for x in held if x["ticker"] not in sold and x["has_row"]]
    live.sort(key=lambda x: (-x["value"] * (x["adj"] - x["stop"]) / x["adj"] / nav if nav > 0 else 0, rank[x["bucket"]], x["ticker"]))
    for x in live:
        if excess <= 1e-6:
            return
        if excess >= x["value"]:
            add(cands, x["ticker"], "REGIME_CAP", x["qty"], info)
            excess -= x["value"]
            continue
        trim = math.ceil(excess / x["close"])
        if trim * x["close"] >= limits(ctx).min_adjust_inr:
            add(cands, x["ticker"], "REGIME_CAP", min(trim, x["qty"]), info)
        else:
            ctx.warn(f"CAP_NOT_REACHED:{excess:.0f}")
        return
    if excess > 1e-6:
        ctx.warn(f"CAP_NOT_REACHED:{excess:.0f}")


def anniversary(d: date) -> date:
    """The same day a year later (29 February becomes 28 February)."""
    try:
        return d.replace(year=d.year + 1)
    except ValueError:
        return d.replace(year=d.year + 1, day=28)


def trend_ma(ctx, ticker: str, window: int) -> float | None:
    bars = history(ctx, ticker, iso_minus(ctx.day, int(window * 1.6) + 10))
    return float(bars["adj_close"].tail(window).mean()) if len(bars) >= window else None


def deferral(ctx, p, x: dict, row: dict | None) -> tuple[str, dict]:
    """HOLD, RELEASE or SELL for a held stock no longer picked. A new hold needs a known entry date, the day within
    tax_window_days before the first anniversary, a gain of at least tax_min_gain and (when asked) the price above its trend; a
    hold lasts until the anniversary or a break of the trend."""
    if not p.tax_deferral or not is_date(x["entry_date"]):
        return "SELL", {}
    day = date.fromisoformat(ctx.day)
    anniv = date.fromisoformat(row["anniversary"]) if row is not None else anniversary(date.fromisoformat(x["entry_date"]))
    gain = x["adj"] / x["avg"] - 1
    info = {"release": anniv.isoformat(), "unrealisedGainPct": round(gain, 4)}
    ma = trend_ma(ctx, x["ticker"], p.tax_trend_days) if p.tax_require_above_trend else None
    trend_ok = not p.tax_require_above_trend or (ma is not None and x["adj"] > ma)
    if row is not None:
        if day >= anniv:
            return "RELEASE", info
        return ("HOLD", info) if trend_ok else ("SELL", {**info, "deferralEnded": "BELOW_TREND"})
    ok = 0 < (anniv - day).days <= p.tax_window_days and gain >= p.tax_min_gain and trend_ok
    return ("HOLD" if ok else "SELL"), info


def deferrals(ctx, p, held: list[dict], st: dict, cands: dict, drops: dict | None) -> tuple[list[dict], dict]:
    """The holds and the new deferred table. drops: {ticker: why it is dropped} on a rebalance day; None on other days, when only
    the stocks already held back are checked again. Only NOT_SELECTED is ever held back."""
    rows = st["deferred"]
    keep, holds = {}, []
    for x in held:
        t = x["ticker"]
        row = rows.get(t)
        if (drops is None and row is None) or (drops is not None and t not in drops):
            continue
        if not x["has_row"]:
            if row is not None:
                keep[t] = dict(row)
            continue
        reason = drops[t] if drops is not None else "NOT_SELECTED"
        if reason != "NOT_SELECTED":
            add(cands, t, f"DROP_{reason}", x["qty"], {"dropReason": reason})
        elif t in cands:  # a STOP or regime-cap exit sells it now, with that reason
            add(cands, t, "DROP_NOT_SELECTED", x["qty"], {"dropReason": "NOT_SELECTED"})
        else:
            decision, info = deferral(ctx, p, x, row)
            if decision == "HOLD":
                holds.append({"ticker": t, "bucket": x["bucket"], **info})
                keep[t] = dict(row) if row is not None else {"drop_date": ctx.day, "anniversary": info["release"],
                                                             "entry_date": x["entry_date"]}
            elif decision == "RELEASE":
                add(cands, t, "DROP_DEFERRED_RELEASED", x["qty"], info)
            else:
                add(cands, t, "DROP_NOT_SELECTED", x["qty"], {"dropReason": "NOT_SELECTED", **info})
    return holds, keep


def resolve(cands: dict, by: dict) -> dict:
    """One sell per stock: the most urgent reason (the others in alsoTriggered) and the largest quantity asked."""
    out = {}
    for t, found in cands.items():
        cs = sorted(found, key=lambda c: PRIORITY[c["reason"]])
        qty = min(max(c["qty"] for c in cs), by[t]["qty"])
        primary = cs[0]
        also = list(dict.fromkeys(c["reason"] for c in cs[1:] if c["reason"] != primary["reason"]))
        out[t] = {"reason": primary["reason"], "qty": qty, "priority": PRIORITY[primary["reason"]],
                  "detail": {**primary["detail"], "alsoTriggered": also}}
    return out


def invested_room(ctx, cap: float, nav: float) -> float:
    """Rupees the book may hold: the regime's cap x NAV, and at most the risk manager's invested cap x its base."""
    lim = limits(ctx)
    return min(cap * nav, lim.invested_cap_pct * lim.base_inr)


def size_targets(ctx, p, picks: dict[str, list[dict]], shares: dict[str, float], cap: float, nav: float) -> list[dict]:
    """A rupee target per picked stock, in funding order (larger group share first, then rank): risk_per_position x NAV / its
    stop width, at most the risk manager's name cap, scaled down so a group never holds more than its share of the invested room."""
    lim = limits(ctx)
    order = sorted(picks, key=lambda b: -shares.get(b, 0))  # stable: ties keep the groups' own order
    room = invested_room(ctx, cap, nav)
    out = []
    for b in order:
        lo, hi = p.clamp[b]
        cap_b = lim.name_cap_inr.get(b, math.inf)
        if picks[b] and lim.min_new_inr > cap_b:
            ctx.warn(f"MIN_ORDER_ABOVE_NAME_CAP:{b}")  # no new order in this group can reach the minimum
        names = []
        for pick in sorted(picks[b], key=lambda x: x["rank"]):
            t = pick["ticker"]
            bars = history(ctx, t)
            if bars.empty or bars.index[-1] != ctx.day:
                ctx.warn(f"NO_ROW:{t}")
                continue
            high, low, adj_close = adjusted(bars)
            s = signals.stop_width(float(signals.atr(high, low, adj_close, p.atr_period).iloc[-1]), float(adj_close.iloc[-1]),
                                   p.atr_multiplier, lo, hi)
            n = p.risk_per_position * nav / s
            names.append({"ticker": t, "bucket": b, "rank": pick["rank"], "close": float(bars["close"].iloc[-1]),
                          "adj": float(bars["adj_close"].iloc[-1]), "s": float(s), "n": min(n, cap_b),
                          "limitedBy": "NAME_CAP" if n > cap_b else "RISK_TARGET"})
        budget = shares.get(b, 0) * room
        total = sum(x["n"] for x in names)
        if total > budget:
            for x in names:
                x["n"], x["limitedBy"] = x["n"] * budget / total, "BUCKET_BUDGET"
        out += names
    return out


def plan_sells(ctx, p, held: list[dict], st: dict, cands: dict, tgts: list[dict], drops: dict, nav: float) -> tuple[list, dict, dict]:
    """The drops (with the tax hold), the trims of held stocks above their target and the top-ups of those below it, outside the
    no-trade band. Returns (holds, deferred table, {ticker: top-up rupees})."""
    floor_n = limits(ctx).min_adjust_inr
    holds, deferred = deferrals(ctx, p, held, st, cands, drops)
    by = {x["ticker"]: x for x in held}
    topups = {}
    for tg in tgts:
        x = by.get(tg["ticker"])
        if x is None or not x["has_row"] or x["ticker"] in cands:
            continue
        gap, target_w = tg["n"] - x["value"], tg["n"] / nav
        band = max(p.band_relative * target_w, p.band_absolute, p.band_floor)
        if abs(gap) / nav <= band or abs(gap) < floor_n:
            continue
        if gap < 0:
            qty = math.floor(-gap / x["close"])
            if qty >= 1 and qty * x["close"] >= floor_n:
                add(cands, x["ticker"], "REBALANCE_TRIM", qty, {"targetNotionalInr": round(tg["n"], 2)})
        else:
            topups[x["ticker"]] = gap
    return holds, deferred, topups


def stop_close(ctx, ticker: str, day: str) -> float:
    """The adjusted close of the stop day in today's units (the last row on or before it); inf without one, which keeps the
    cooldown."""
    bars = history(ctx, ticker, day)
    bars = bars[bars.index <= day]
    return float(bars["adj_close"].iloc[-1]) if len(bars) else math.inf


def buys(ctx, p, held: list[dict], sells: dict, cooldown: dict, tgts: list[dict], topups: dict, nav: float,
         cap: float) -> tuple[list[dict], list[dict]]:
    """The buys in funding order and the ones refused. Each is the least of its target, the cash left (the risk manager's cash
    room plus today's sale proceeds after charges), the invested room and the heat room (plus what today's sales free); below the
    risk manager's minimum order it is refused."""
    if not tgts:
        return [], []
    lim = limits(ctx)
    by = {x["ticker"]: x for x in held}
    left = {t: x["qty"] - sells[t]["qty"] if t in sells else x["qty"] for t, x in by.items()}
    proceeds = sum(s["qty"] * by[t]["close"] - ctx.charge("SELL", s["qty"] * by[t]["close"]) for t, s in sells.items())
    avail = lim.cash_room_inr + proceeds
    invested = sum(left[t] * x["close"] for t, x in by.items())
    room = invested_room(ctx, cap, nav)
    freed = sum(s["qty"] * x["close"] * max(x["adj"] - x["stop"], 0) / x["adj"] for t, s in sells.items()
                if (x := by[t])["stop"] is not None and x["adj"] > 0)
    heat = lim.heat_room_inr + freed
    out, blocked = [], []
    for tg in tgts:
        t = tg["ticker"]
        if t in sells or nav <= 0:
            continue
        kind = "TOPUP" if t in by else "ENTRY"
        if kind == "TOPUP" and t not in topups:
            continue
        if kind == "ENTRY" and t in cooldown:
            r = cooldown[t]
            if not (ctx.day > r["release_after"] and (not p.reentry_above_stop_close or tg["adj"] > stop_close(ctx, t, r["trigger_date"]))):
                blocked.append({"ticker": t, "intent": kind, "reason": "COOLDOWN"})
                continue
        target = tg["n"] if kind == "ENTRY" else topups[t]
        bounds = {"TARGET": target, "INSUFFICIENT_CASH": avail - ctx.charge("BUY", max(avail, 0.0)), "EXPOSURE_CAP": room - invested,
                  "HEAT_CAP": heat / tg["s"]}
        bound = min(bounds, key=bounds.get)  # TARGET first on a tie
        n = max(0.0, bounds[bound])
        qty = math.floor(n / tg["close"])
        floor_n = lim.min_new_inr if kind == "ENTRY" else lim.min_adjust_inr
        if qty == 0 or qty * tg["close"] < floor_n:
            blocked.append({"ticker": t, "intent": kind,
                            "reason": bound if bound != "TARGET" else "ZERO_QTY" if qty == 0 else "BELOW_MIN_NOTIONAL"})
            continue
        notional = qty * tg["close"]
        avail -= notional + ctx.charge("BUY", notional)
        invested += notional
        heat -= notional * tg["s"]
        detail = {"rank": tg["rank"], "stopWidthPct": round(tg["s"], 4), "limitedBy": tg["limitedBy"] if bound == "TARGET" else bound}
        stop = round(tg["close"] * (1 - tg["s"]), 2) if kind == "ENTRY" else None
        out.append({"ticker": t, "bucket": tg["bucket"], "kind": kind, "qty": qty, "close": tg["close"], "s": tg["s"],
                    "stop": stop, "detail": detail})
    return out, blocked


def raw_stops(held: list[dict]) -> dict[str, float]:
    """Each holding's stop in its own (unadjusted) price: close x adjusted stop / adjusted close."""
    return {x["ticker"]: x["close"] * x["stop"] / x["adj"] for x in held if x["stop"] is not None and x["adj"] > 0}
