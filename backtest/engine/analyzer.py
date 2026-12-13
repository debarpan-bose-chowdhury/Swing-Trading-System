"""Metrics of a finished run: returns and risk, trades, the benchmark comparison, calendar years and stress windows.

Conventions (one place, so the report, the verdict and xcheck agree):
- Return figures reuse app.risk.evaluator.perf, the maths of the old backtest report and of the live weekly stats, on the daily
  returns of the NAV (index = ISO dates). Hence: cagr = (1 + total) ** (days / number of daily returns) - 1; rf is an annual
  rate as a fraction (risk.json evaluator.riskFreeRatePct, e.g. 0.055 for 5.5%), taken as rf / days per day; Sharpe =
  mean(daily return - rf / days) / std(daily return, ddof=1) x sqrt(days); Sortino divides by the downside deviation of the
  daily excess return (sqrt of the mean of min(0, excess) ** 2 over all days) instead; days = trading days per year
  (risk.json evaluator.tradingDaysPerYear, 252). Every float is rounded to 6 decimals (evaluator.num), as the old report.
- maxDrawdown comes from evaluator.perf (kept for agreement with the old report). perf compounds the daily returns, so the
  first point of its curve is the NAV after the first daily return (the second NAV), and the running peak starts there, not at
  the starting NAV: a drop on the first day from the starting NAV is missed (NAV 100, 95, 97 gives maxDrawdown 0, not -5%).
- maxDrawdownDays and timeUnderWaterDays are computed here on the full NAV curve (starting NAV included), in calendar days,
  with one peak/recovery rule: a spell starts on the last date the curve stood at its running peak and ends on the first later
  date it is back at or above that peak (or the last date, when never recovered). maxDrawdownDays is the spell that holds the
  deepest trough; timeUnderWaterDays is the longest spell, so it is never shorter than maxDrawdownDays and is 0 for a curve that
  never falls (weekends included).
- sharpeTV / sortinoTV follow TradingView's documentation: monthly returns from month-end NAV, a 2% annual risk-free rate
  (0.02 / 12 a month), not annualised. They are from TradingView's documentation; whether TradingView annualises, and its
  exact standard deviation, are not confirmed.
- Trade figures come from closed round trips: the FIFO pieces of backtest.tax.lots (net P&L after the buy and sell charges
  allocated to each piece). A key that cannot be computed from the inputs is None; nothing raises on an empty or short series.
"""

import math
from datetime import date

import numpy as np
import pandas as pd

from app.risk import evaluator
from app.risk.evaluator import num
from backtest import tax

TV_RF_ANNUAL = 0.02  # TradingView's documented default risk-free rate
VS_BENCH_KEYS = ("excessCagr", "beta", "alpha", "trackingError", "informationRatio", "upCapture", "downCapture")  # metrics vs the benchmark


def date_series(x: pd.Series) -> pd.Series:
    """A float series indexed by ISO date strings, ascending, without missing values."""
    s = pd.Series(np.asarray(x, dtype=float), index=x.index)
    if isinstance(s.index, pd.DatetimeIndex):
        s.index = s.index.strftime("%Y-%m-%d")
    else:
        s.index = [str(d)[:10] for d in s.index]
    return s.dropna().sort_index()


def _frame_parts(nav) -> tuple[pd.Series, pd.Series | None]:
    """(NAV series, positions value series or None) from a NAV series or the loop's NAV frame (date, nav[, positions_value])."""
    if isinstance(nav, pd.DataFrame):
        idx = nav.date.astype(str).to_numpy()
        pos = pd.Series(nav.positions_value.to_numpy(float), index=idx) if "positions_value" in nav else None
        return date_series(pd.Series(nav.nav.to_numpy(float), index=idx)), pos
    return date_series(nav), None


def cagr(curve: pd.Series, days: int) -> float | None:
    """evaluator.perf's CAGR, unrounded: (last / first) ** (days / number of daily returns) - 1."""
    if len(curve) < 2 or curve.iloc[0] <= 0 or curve.iloc[-1] <= 0:
        return None
    return float((curve.iloc[-1] / curve.iloc[0]) ** (days / (len(curve) - 1)) - 1)


def _max_drawdown_days(curve: pd.Series) -> int | None:
    """Calendar days from the peak before the deepest trough to the recovery of that peak (the last date when not recovered)."""
    if len(curve) < 2:
        return None
    peak = curve.cummax()
    dd = curve / peak - 1
    if dd.min() >= 0:
        return 0
    trough = dd.idxmin()
    before = curve.loc[:trough]
    peak_day = before[before == peak.loc[trough]].index[-1]
    after = curve.loc[trough:]
    rec = after[after >= peak.loc[trough]]
    end = rec.index[0] if len(rec) else curve.index[-1]
    return (date.fromisoformat(end) - date.fromisoformat(peak_day)).days


def _time_under_water_days(curve: pd.Series) -> int | None:
    """The longest spell under a previous peak, in calendar days: from the last date at the running peak to the first later date
    back at or above it (the last date when not recovered). 0 for a curve that never falls; the rule of _max_drawdown_days."""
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


def tv_ratios(nav: pd.Series) -> dict:
    """sharpeTV, sortinoTV: TradingView's documented ratios on monthly returns.

    Monthly returns are the percentage changes of the NAV at each calendar month's last observation (the first, usually partial,
    month only serves as the base). Excess = monthly return - 0.02 / 12. Sharpe = mean(excess) / std(excess, ddof=1); Sortino =
    mean(excess) / sqrt(mean(min(0, excess) ** 2)) over all months. Neither is annualised. None with fewer than 2 monthly returns.
    From TradingView's documentation; whether TradingView annualises, and its exact standard deviation, are not confirmed.
    """
    s = date_series(nav)
    if len(s) < 2:
        return {"sharpeTV": None, "sortinoTV": None}
    month_end = s.groupby(s.index.str[:7]).last()
    ex = month_end.pct_change().dropna() - TV_RF_ANNUAL / 12
    if len(ex) < 2:
        return {"sharpeTV": None, "sortinoTV": None}
    sd = ex.std(ddof=1)
    down = math.sqrt(float((np.minimum(ex, 0) ** 2).mean()))
    return {"sharpeTV": num(ex.mean() / sd) if sd else None, "sortinoTV": num(ex.mean() / down) if down else None}


def _trade_stats(fills: pd.DataFrame | None, curve: pd.Series, days: int, capital: float | None) -> dict:
    keys = ("profitFactor", "winRate", "avgWin", "avgLoss", "expectancy", "turnover", "chargesShare", "trades")
    if fills is None:
        return dict.fromkeys(keys)
    pieces = tax.lots(fills)
    pnl = pieces.pnl.astype(float)
    wins, losses = pnl[pnl > 0], pnl[pnl < 0]
    years = (len(curve) - 1) / days if len(curve) > 1 else 0.0
    avg_nav = float(curve.mean()) if len(curve) else 0.0
    traded = float((fills.qty.astype(float) * fills.price.astype(float)).sum()) if len(fills) else 0.0
    base = capital if capital is not None else (float(curve.iloc[0]) if len(curve) else None)
    return {
        "profitFactor": num(wins.sum() / -losses.sum()) if len(losses) else None,
        "winRate": num(len(wins) / len(pnl)) if len(pnl) else None,
        "avgWin": num(wins.mean()) if len(wins) else None,
        "avgLoss": num(losses.mean()) if len(losses) else None,
        "expectancy": num(pnl.mean()) if len(pnl) else None,
        "turnover": num(traded / avg_nav / years) if avg_nav and years else None,
        "chargesShare": num(float(fills.charges.astype(float).sum()) / base) if base else None,
        "trades": len(pieces),
    }


def _bench_stats(curve: pd.Series, bench: pd.Series | None, rf: float, days: int) -> dict:
    if bench is None:
        return dict.fromkeys(VS_BENCH_KEYS)
    j = pd.concat([curve, date_series(bench)], axis=1, keys=["s", "b"], join="inner").dropna()
    r, b = j.s.pct_change().dropna(), j.b.pct_change().dropna()
    cs, cb = cagr(j.s, days), cagr(j.b, days)
    v = evaluator.versus(r, b, rf, days)
    active = r - b
    te = active.std(ddof=1) * math.sqrt(days) if len(active) > 1 else None
    return {
        "excessCagr": num(cs - cb) if cs is not None and cb is not None else None,
        "beta": v.get("beta"), "alpha": v.get("alphaAnnual"),
        "trackingError": num(te) if te is not None else None,
        "informationRatio": num(active.mean() * days / te) if te else None,
        "upCapture": v.get("upCapture"), "downCapture": v.get("downCapture"),
    }


def metrics(nav, bench: pd.Series | None, rf: float, trades: pd.DataFrame | None, *, days: int = evaluator.DAYS,
            capital: float | None = None) -> dict:
    """Every run metric. See the module text for the conventions.

    nav: the NAV as a Series indexed by date (ISO text or DatetimeIndex), or the loop's NAV frame (date, nav, and positions_value
    for `exposure`). bench: benchmark closes indexed by date, or None. rf: annual risk-free rate as a fraction (0.055), the unit
    evaluator.perf takes. trades: the run's fills (columns ledger.FILL_COLS), or None. days: trading days per year.
    capital: the base of chargesShare (total charges / capital); default the first NAV.

    Keys: cagr, vol, sharpe, sortino, calmar, maxDrawdown (a negative fraction), maxDrawdownDays (calendar days from the peak
    before the deepest trough to that peak's recovery, or the last date), timeUnderWaterDays (the longest spell under a previous
    peak, same rule, calendar days, on the full NAV curve), sharpeTV, sortinoTV; profitFactor (gross wins / gross losses of the
    round trips), winRate, avgWin, avgLoss (a negative INR mean), expectancy (mean net P&L per round trip, INR), exposure
    (share of sessions with positions_value > 0),
    turnover (traded value, buys plus sells, / average NAV / years, years = daily returns / days), chargesShare, trades (round
    trips); excessCagr (strategy CAGR - benchmark CAGR), beta, alpha (annualised Jensen's alpha), trackingError (std of the daily
    active return x sqrt(days)), informationRatio (mean daily active return x days / trackingError), upCapture, downCapture, all
    on the two curves aligned on their common dates (returns between consecutive common dates).
    """
    curve, pos = _frame_parts(nav)
    p = evaluator.perf(curve.pct_change().dropna(), rf, days=days)
    return {
        "cagr": p.get("cagr"), "vol": p.get("volatility"), "sharpe": p.get("sharpe"), "sortino": p.get("sortino"), "calmar": p.get("calmar"),
        "maxDrawdown": p.get("maxDrawdown"), "maxDrawdownDays": _max_drawdown_days(curve),
        "timeUnderWaterDays": _time_under_water_days(curve),
        **tv_ratios(curve),
        **_trade_stats(trades, curve, days, capital),
        "exposure": num(float((pos > 0).mean())) if pos is not None and len(pos) else None,
        **_bench_stats(curve, bench, rf, days),
    }


def per_year(nav) -> dict[str, float]:
    """Calendar-year returns keyed "YYYY": each year's last NAV over the previous year's last NAV (the first year: over the first NAV)."""
    curve, _ = _frame_parts(nav)
    if len(curve) < 2:
        return {}
    ends = curve.groupby(curve.index.str[:4]).last()
    bases = pd.Series([curve.iloc[0], *ends.iloc[:-1]], index=ends.index)
    return {y: num(ends[y] / bases[y] - 1) for y in ends.index}


def stress(nav: pd.DataFrame, windows: dict) -> dict:
    """Pre-tax strategy vs the Nifty 50 price index (the NAV frame's bench_close) for each stress span that overlaps the simulated
    range. nav: the loop's NAV frame."""
    s = nav.set_index("date")
    strat, bench = s.nav.pct_change().dropna(), s.bench_close.pct_change().dropna()
    out = {}
    for name, spans in windows.items():
        rows = []
        for a, b in spans:
            r, m = strat[(strat.index >= a) & (strat.index <= b)], bench[(bench.index >= a) & (bench.index <= b)]
            if len(r) < 2:
                rows.append({"span": [a, b], "days": len(r), "note": "outside the simulated range"})
                continue
            p = evaluator.perf(r, 0.0)
            rows.append(
                {"span": [a, b], "days": len(r), "strategy": evaluator.compound(r), "maxDrawdown": p.get("maxDrawdown"), "benchmark": evaluator.compound(m)}
            )
        out[name] = rows
    return out
