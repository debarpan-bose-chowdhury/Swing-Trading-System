"""The verdict on a finished run: rolling windows against a taxed benchmark, and pass or fail (the holdout's lock is the backtest's).

Rolling windows are cut from one continuous post-tax equity curve (the walk-forward view of one run): each window starts with
whatever the strategy held. Window anchors are the curve's first date + k * step years (k = 0, 1, ...); a window runs from the
first date on or after its anchor to the last date on or before anchor + years, and only windows whose anchor + years is on or
before the curve's last date are kept (a 10-year curve gives 8 three-year windows stepped 1 year).

In each window the benchmark is a buy-and-hold of its pre-tax total-return curve over the window, bought with the strategy's
post-tax value at the window start and taxed on exit at the window end (tax.buy_and_hold_after_tax), so both sides start with
the same money, both pay tax, and the long-term exemption is on the run's scale. CAGR and maxDrawdown follow the metrics'
conventions (metrics), so the window table agrees with the report.

The verdict passes only when the strategy beats the benchmark in at least `share` of the windows AND on the holdout (the backtest
opens the holdout under its lock, backtest/engine/holdout.py, and passes its excess in).
"""

from collections.abc import Callable
from datetime import date

import pandas as pd

from evaluator.core import stats
from evaluator.core.metrics import cagr, date_series
from evaluator.core.stats import num
from evaluator.core.tax import buy_and_hold_after_tax

WINDOW_COLS = ["start", "end", "cagr", "maxDrawdown", "benchCagr", "excess", "won"]


def _plus_years(d: date, years: int) -> date:
    """d + years calendar years; 29 February falls back to 28 February in a non-leap year."""
    try:
        return d.replace(year=d.year + years)
    except ValueError:
        return d.replace(year=d.year + years, day=28)


def _spans(first: date, last: date, years: int, step: int) -> list[tuple[date, date]]:
    """(anchor, anchor + years) for anchors first + k * step years, k = 0, 1, ..., while anchor + years is on or before last."""
    if years < 1 or step < 1:
        raise ValueError(f"window years and step must be at least 1 (got {years}, {step})")
    out, k = [], 0
    while (stop := _plus_years(anchor := _plus_years(first, k * step), years)) <= last:
        out.append((anchor, stop))
        k += 1
    return out


def _max_drawdown(curve: pd.Series, days: int) -> float | None:
    """The metrics' maxDrawdown (stats.perf on the daily returns: the running peak starts at the first value)."""
    return stats.perf(curve.pct_change().dropna(), 0.0, days=days).get("maxDrawdown")


def versus(curve: pd.Series, bench: pd.Series, schedule: list[dict], *, days: int, is_long: Callable[[str, str], bool]) -> dict:
    """{cagr, benchCagr, excess} of curve (indexed by ISO date) against a buy-and-hold of bench bought with curve's first value on its
    first day and taxed when sold on its last; None for a figure that can't be computed (fewer than two values). A curve day the
    benchmark misses takes its close before, so both sides are annualised over the same days; ValueError when it has no value from
    the curve's first day to its last."""
    first, last = curve.index[0], curve.index[-1]
    if bench[(bench.index >= first) & (bench.index <= last)].empty:
        raise ValueError(f"the benchmark has no value between {first} and {last}")
    held = bench.reindex(bench.index.union(curve.index)).ffill().reindex(curve.index).dropna()
    b = buy_and_hold_after_tax(held, first, last, schedule, capital=float(curve.iloc[0]), is_long=is_long)
    cs, cb = cagr(curve, days), cagr(b, days)
    return {"cagr": num(cs) if cs is not None else None, "benchCagr": num(cb) if cb is not None else None,
            "excess": num(cs - cb) if cs is not None and cb is not None else None}


def windows(post_tax: pd.Series, bench_curve: pd.Series, schedule: list[dict], years: int = 3, step: int = 1, *,
            days: int = stats.DAYS, is_long: Callable[[str, str], bool]) -> pd.DataFrame:
    """Rolling windows of the post-tax curve against the taxed buy-and-hold benchmark (see the module text).

    post_tax: the strategy's post-tax NAV indexed by date (ISO text or DatetimeIndex). bench_curve: the benchmark's PRE-tax
    total-return curve indexed by date. schedule: the tax schedule (evaluator/config.json tax.schedule). is_long: the portfolio's
    holding-period rule (the benchmark sale's term). days: trading days per year for
    the CAGR, as the metrics. Columns: start, end (ISO dates), cagr, maxDrawdown (a negative fraction), benchCagr,
    excess (cagr - benchCagr), won (excess > 0). Values rounded to 6 decimals like the metrics; a figure that cannot be
    computed (a window with fewer than two values) is None and such a window is not won. Raises ValueError when the benchmark
    has no value in a window (from versus).
    """
    curve, bench = date_series(post_tax), date_series(bench_curve)
    rows = []
    if len(curve):
        first, last = date.fromisoformat(curve.index[0]), date.fromisoformat(curve.index[-1])
        for anchor, stop in _spans(first, last, years, step):
            w = curve[(curve.index >= anchor.isoformat()) & (curve.index <= stop.isoformat())]
            if w.empty:
                continue
            v = versus(w, bench, schedule, days=days, is_long=is_long)
            rows.append({"start": w.index[0], "end": w.index[-1], "cagr": v["cagr"], "maxDrawdown": _max_drawdown(w, days),
                         "benchCagr": v["benchCagr"], "excess": v["excess"], "won": v["excess"] is not None and v["excess"] > 0})
    return pd.DataFrame(rows, columns=WINDOW_COLS)


def verdict(windows_df: pd.DataFrame, holdout_excess: float | None, share: float) -> dict:
    """{"windows": "passed"|"failed", "windowShare": won / windows or None, "holdout": "passed"|"failed"|"not opened", "pass": bool}.

    Windows pass when windowShare >= share; with no windows windowShare is None and windows fail. The holdout passes when its
    excess over the taxed benchmark is > 0, and reads "not opened" when holdout_excess is None. pass needs both.
    """
    n = len(windows_df)
    window_share = int(windows_df["won"].astype(bool).sum()) / n if n else None
    win = "passed" if window_share is not None and window_share >= share else "failed"
    hold = "not opened" if holdout_excess is None else ("passed" if holdout_excess > 0 else "failed")
    return {"windows": win, "windowShare": num(window_share) if window_share is not None else None, "holdout": hold,
            "pass": win == "passed" and hold == "passed"}
