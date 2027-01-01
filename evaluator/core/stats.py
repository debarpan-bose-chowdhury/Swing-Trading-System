"""Statistics: performance, risk, benchmark, bear, regime, per-symbol, trade and rule figures (reporting only).

Pure: every input is passed in (the Engine reads its record, signal files and positions and hands them over); nothing here reads or
writes a file. The live weekly report (build) compares against the benchmark the Engine records as bench_close: the Nifty 50 total
return index, as the backtest does (Deba, 28 Dec 2026).
"""

import math
from collections.abc import Callable
from datetime import date, timedelta

import numpy as np
import pandas as pd

from evaluator.core.tax import TRUSTED, fy

TRADED_KINDS = ("FILL", "ESTIMATED", "UNKNOWN", "BROKER_AVG")  # the fill kinds of the record that moved money; a seed predates the record
DAYS = 252  # trading days per year (evaluator.tradingDaysPerYear); also the length of the trailing252 window (a label, not a scaling)


def num(x) -> float | None:
    return None if x is None or not np.isfinite(x) else round(float(x), 6)


def xirr(flows: list[tuple[str, float]]) -> float | None:
    """Annual rate r with sum(amount / (1 + r) ** (days / 365)) = 0, by bisection; None without a sign change."""
    t0 = date.fromisoformat(flows[0][0])
    f = lambda r: sum(a / (1 + r) ** ((date.fromisoformat(d) - t0).days / 365) for d, a in flows)
    lo, hi = -0.99, 100.0
    if f(lo) * f(hi) > 0:
        return None
    for _ in range(200):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if f(lo) * f(mid) > 0 else (lo, mid)
    return (lo + hi) / 2


def drawdown_days(curve: pd.Series) -> int | None:
    """The longest spell under a previous peak, in calendar days: from the last date at the running peak to the first later date
    back at or above it (the last date when not recovered). 0 for a curve that never falls; None for fewer than two points.
    The one rule for the live drawdownDurationDays and the backtest timeUnderWaterDays."""
    if len(curve) < 2:
        return None
    peak, peak_day, under, best = -math.inf, None, False, 0
    for day, v in curve.items():
        if v >= peak:
            if under:
                best = max(best, (date.fromisoformat(day) - date.fromisoformat(peak_day)).days)
            peak, peak_day, under = v, day, False
        else:
            under = True
    if under:
        best = max(best, (date.fromisoformat(curve.index[-1]) - date.fromisoformat(peak_day)).days)
    return int(best)


def spread(r: pd.Series) -> float:
    """The standard deviation (ddof=1); 0.0 when it is only the rounding of equal values."""
    sd = float(r.std(ddof=1))
    return 0.0 if sd <= 1e-12 * max(1.0, float(r.abs().max())) else sd


def perf(r: pd.Series, rf: float, flows: list | None = None, days: int = DAYS) -> dict:
    """Return, risk and risk-adjusted figures of a daily return series (index = ISO dates); days = trading days per year."""
    r = r.dropna()
    if len(r) < 2:
        return {}
    curve = (1 + r).cumprod()
    dd = curve / curve.cummax().clip(lower=1.0) - 1  # the start (1.0) is a peak too: a fall on the first day counts
    if curve.min() < 0:  # below zero a fall is no fraction of the peak: no drawdown figure
        dd = dd * np.nan
    total = float(curve.iloc[-1] - 1)
    cagr = (1 + total) ** (days / len(r)) - 1 if total > -1 else None
    if flows:
        cagr = xirr(flows) if xirr(flows) is not None else cagr
    ex = r - rf / days
    sd, down = spread(r), math.sqrt(float((np.minimum(ex, 0) ** 2).mean()))
    tail = r[r <= r.quantile(0.05)]
    return {k: num(v) for k, v in {
        "totalReturn": total, "cagr": cagr, "volatility": sd * math.sqrt(days), "maxDrawdown": dd.min(), "drawdownDurationDays": drawdown_days(curve),
        "ulcerIndex": math.sqrt(float(((dd * 100) ** 2).mean())), "cvar95": tail.mean(),
        "sharpe": ex.mean() / sd * math.sqrt(days) if sd else None, "sortino": ex.mean() / down * math.sqrt(days) if down else None,
        "calmar": cagr / abs(dd.min()) if cagr is not None and dd.min() < 0 else None}.items()}


def versus(r: pd.Series, b: pd.Series, rf: float, days: int = DAYS) -> dict:
    """Beta, annualised Jensen's alpha and up / down capture against the benchmark."""
    j = pd.concat([r, b], axis=1, keys=["r", "b"]).dropna()
    if len(j) < 3 or j.b.var() == 0:
        return {}
    beta = j.r.cov(j.b) / j.b.var()
    d = rf / days
    up, dn = j[j.b > 0], j[j.b < 0]
    return {k: num(v) for k, v in {"beta": beta, "alphaAnnual": ((j.r - d).mean() - beta * (j.b - d).mean()) * days,
                                   "upCapture": up.r.mean() / up.b.mean() if len(up) else None,
                                   "downCapture": dn.r.mean() / dn.b.mean() if len(dn) else None}.items()}


def compound(r: pd.Series) -> float | None:
    return num((1 + r).prod() - 1) if len(r) else None


def regime_stats(df: pd.DataFrame, rf: float, days: int = DAYS) -> dict:
    out = {}
    for name, g in df.groupby("regime"):
        p = perf(g.actual, rf, days=days)
        out[name] = {"days": len(g), "return": compound(g.actual), "volatility": p.get("volatility"), "maxDrawdown": p.get("maxDrawdown")}
    dominant = max(out, key=lambda k: out[k]["days"]) if out else None
    return {"byRegime": out, "dominant": dominant}


def frames(actual: pd.DataFrame, shadow: pd.DataFrame) -> pd.DataFrame:
    """Daily returns of actual, shadow and the benchmark with the active regime, indexed by date. actual, shadow: the record's NAV
    histories (date, twr_index, bench_close, active_regime; the shadow's may be empty). The benchmark's return on the day after a
    day it misses covers both."""
    a = actual.set_index("date")
    df = pd.DataFrame({"actual": a.twr_index.pct_change(), "bench": a.bench_close.dropna().pct_change(), "regime": a.active_regime})
    df["shadow"] = shadow.set_index("date").twr_index.pct_change() if len(shadow) else np.nan
    return df.iloc[1:]


def periods(df: pd.DataFrame) -> dict[str, pd.DataFrame]:
    """The report's windows: inception, the trailing 252 sessions, each financial year and each calendar year."""
    out = {"inception": df, "trailing252": df.tail(DAYS)}
    for name, key in (("fy", fy), ("cy", lambda d: d[:4])):
        for year, g in df.groupby(df.index.map(key)):
            out[f"{name}:{year}"] = g
    return out


def window_report(g: pd.DataFrame, navs: pd.DataFrame, ev: dict) -> dict:
    """One window's figures. ev: the evaluator block (riskFreeRatePct, tradingDaysPerYear, minObs, bearRegime)."""
    rf, days = ev["riskFreeRatePct"], ev["tradingDaysPerYear"]
    flows = None
    rows = navs[navs.date.isin(g.index)]
    if len(rows) > 1 and (rows.flow.iloc[1:] != 0).any():  # XIRR from the NAV and the external flows of the window
        flows = (
            [(rows.date.iloc[0], -float(rows.nav.iloc[0]))]
            + [(d, -float(f)) for d, f in zip(rows.date.iloc[1:], rows.flow.iloc[1:], strict=True) if f]
            + [(rows.date.iloc[-1], float(rows.nav.iloc[-1]))]
        )
    out = {"observations": len(g), "flags": ["LOW_SAMPLE"] if len(g) < ev["minObs"] else [],
           "actual": {**perf(g.actual, rf, flows, days), **versus(g.actual, g.bench, rf, days)},
           "shadow": {**perf(g.shadow, rf, days=days), **versus(g.shadow, g.bench, rf, days)}, "benchmark": perf(g.bench, rf, days=days),
           "trackingGap": num(compound(g.actual) - compound(g.shadow)) if g.shadow.notna().any() and compound(g.actual) is not None else None}
    bear = g[g.regime == ev["bearRegime"]]
    out["bear"] = {"negativeDaysStrategy": int((g.actual < 0).sum()), "negativeDaysBenchmark": int((g.bench < 0).sum()), "bearDays": len(bear),
                   "strategyCompound": compound(bear.actual), "benchmarkCompound": compound(bear.bench)}
    out["regime"] = regime_stats(g, rf, days)
    return out


def per_symbol(positions: pd.DataFrame) -> list[dict]:
    rows = []
    for t, g in positions.groupby("ticker"):
        rows.append({"ticker": t, "daysHeld": len(g), "maxDrawdownFromHwm": num(g.drawdown.astype(float).min()),
                     "returnPct": compound(g.day_return.astype(float)), "plInr": round(float(g.day_pl.astype(float).sum()), 2)})
    rows.sort(key=lambda r: -r["plInr"])
    return [{**r, "plRank": i} for i, r in enumerate(rows, 1)]


def stop_signals(files: list[tuple[str, dict]]) -> dict[str, list[dict]]:
    """ticker -> its STOP signals (oldest first), each with the stop it broke: the held ticker's stopPrice in the same file
    (positions; schema 3 and later) or, in an older file, the action's detail.stopPrice. A STOP with neither is left out."""
    out = {}
    for day, sig in files:
        stops = {p["ticker"]: p.get("stopPrice") for p in sig.get("positions", [])}
        for a in sig.get("actions", []):
            if a.get("reason") != "STOP":
                continue
            stop = stops.get(a["ticker"]) or (a.get("detail") or {}).get("stopPrice")
            if stop:
                out.setdefault(a["ticker"], []).append({"asOf": day, "stopPrice": float(stop), "bucket": a["bucket"]})
    return out


def bought_again(files: list[tuple[str, dict]], ticker: str, after: date, weeks: int = 4) -> bool:
    """Whether a live signal after the day `after`, within `weeks`, buys ticker again (the strategy picked it back)."""
    return any(after < date.fromisoformat(day) <= after + timedelta(weeks=weeks)
               and any(a["ticker"] == ticker and a.get("side") == "BUY" for a in sig.get("actions", [])) for day, sig in files)


def trade_stats(asof: str, navs: pd.DataFrame, journal: pd.DataFrame, fills: pd.DataFrame, files: list[tuple[str, dict]],
                shadow_files: list[dict], add_sessions: Callable[[date, int], date]) -> dict:
    """Trades (journal), turnover and cost drag, and the rule figures: slippage beyond stop, whipsaw, time in market, adherence.
    files: the live signal files, oldest first, as (day, content); shadow_files: the shadow signal files' contents, oldest first;
    add_sessions: the market calendar's (a day plus n sessions)."""
    j = journal[journal.source.isin(TRUSTED)].copy()
    pnl = j.net_pl.astype(float)
    wins, losses = pnl[pnl > 0], -pnl[pnl < 0]
    p = len(wins) / len(pnl) if len(pnl) else None
    avg_nav = float(navs.nav.mean()) if len(navs) else None
    traded = (
        float((fills.qty.astype(float) * fills.price.astype(float))[fills.kind.isin(TRADED_KINDS) & fills.side.isin(["BUY", "SELL"])].sum())
        if len(fills)
        else 0.0
    )
    trades = {"count": len(pnl), "hitRate": num(p), "payoffRatio": num(wins.mean() / losses.mean()) if len(wins) and len(losses) else None,
              "expectancyInr": num(pnl.mean()) if len(pnl) else None,
              "turnover": num(traded / 2 / avg_nav) if avg_nav else None,
              "costDrag": num(j.est_charges.astype(float).sum() / avg_nav) if avg_nav and len(j) else None}
    stops, slip = stop_signals(files), []
    for r in j.itertuples():
        prior = [s for s in stops.get(r.ticker, []) if s["asOf"] < r.exit_date]
        if prior:
            s = prior[-1]
            slip.append({"bucket": s["bucket"], "pct": (s["stopPrice"] - float(r.exit_price)) / s["stopPrice"]})
    sl = pd.DataFrame(slip, columns=["bucket", "pct"])
    stat = lambda x: {"count": len(x), "mean": num(x.mean()), "p95": num(x.quantile(0.95)), "p99": num(x.quantile(0.99))} if len(x) else {"count": 0}
    reselected = sum(bought_again(files, t, date.fromisoformat(sigs[0]["asOf"])) for t, sigs in stops.items())
    week_ago = (date.fromisoformat(asof) - timedelta(days=7)).isoformat()
    sent = matched = 0
    for sig in shadow_files:
        if not week_ago < sig["executionDate"] <= asof:  # by the day it is traded: a Friday's signal belongs to the week after it
            continue
        end = add_sessions(date.fromisoformat(sig["executionDate"]), 3).isoformat()
        for a in sig["actions"]:
            sent += 1
            matched += bool(
                len(fills)
                and ((fills.ticker == a["ticker"]) & (fills.side == a["side"]) & (fills.trade_date >= sig["executionDate"]) & (fills.trade_date <= end)).any()
            )
    rules = {"slippageBeyondStop": {"all": stat(sl.pct), **{b: stat(g.pct) for b, g in sl.groupby("bucket")}},
             "whipsawRate": num(reselected / len(stops)) if stops else None,
             "timeInMarket": num((navs.positions_value > 0).mean()) if len(navs) else None,
             "signalFollowedRate": num(matched / sent) if sent else None}
    return {"trades": trades, "rules": rules}


def build(ev: dict, asof: str, actual: pd.DataFrame, shadow: pd.DataFrame, journal: pd.DataFrame, fills: pd.DataFrame,
          positions: pd.DataFrame, files: list[tuple[str, dict]], shadow_files: list[dict], add_sessions: Callable[[date, int], date]) -> dict:
    """The weekly stats report: every window for actual, shadow and the benchmark, plus per-symbol, trade and rule figures.
    ev: the evaluator block; actual, shadow: the record's NAV histories; the rest as trade_stats."""
    df = frames(actual, shadow)
    return {"asOf": asof, "benchmark": ev["benchmark"], "riskFreeRatePct": ev["riskFreeRatePct"],
            "windows": {k: window_report(g, actual, ev) for k, g in periods(df).items()},
            "perSymbol": per_symbol(positions), **trade_stats(asof, actual, journal, fills, files, shadow_files, add_sessions)}
