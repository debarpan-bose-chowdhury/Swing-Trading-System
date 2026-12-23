"""Score blocks: vectorised measures over a price table (dates down, tickers across, oldest first), one call for the whole universe.
Each returns a Series by ticker, NaN where the window is not complete; a strategy combines them and drops what it cannot score
(dropna) before returning, since the pipeline refuses a NaN or infinite score (design 9, bad numbers)."""

from __future__ import annotations

import numpy as np
import pandas as pd


def _window(prices: pd.DataFrame, rows: int, what: str) -> pd.DataFrame:
    if not isinstance(rows, int) or isinstance(rows, bool) or rows < 1:
        raise ValueError(f"{what}: window must be a whole number of rows from 1 (got {rows!r})")
    return prices.iloc[-rows:]


def momentum(prices: pd.DataFrame, lookback: int, skip: int = 0) -> pd.Series:
    """Return over `lookback` rows ending `skip` rows before the last: p[-1-skip] / p[-1-skip-lookback] - 1."""
    _window(prices, lookback, "momentum")  # lookback itself: a whole number from 1
    if not isinstance(skip, int) or isinstance(skip, bool) or skip < 0:
        raise ValueError(f"momentum: skip must be a whole number from 0 (got {skip!r})")
    w = _window(prices, lookback + skip + 1, "momentum")
    if len(w) < lookback + skip + 1:
        return pd.Series(np.nan, index=prices.columns)
    return w.iloc[-1 - skip] / w.iloc[0] - 1


def volatility(prices: pd.DataFrame, days: int) -> pd.Series:
    """Standard deviation (sample) of the last `days` daily returns; NaN unless all days + 1 prices are there."""
    _window(prices, days, "volatility")
    w = prices.iloc[-days - 1:]
    if len(w) < days + 1:
        return pd.Series(np.nan, index=prices.columns)
    return w.pct_change(fill_method=None).iloc[1:].std(skipna=False)


def per_risk(score: pd.Series, risk: pd.Series) -> pd.Series:
    """score / risk where the risk is above 0 (NaN otherwise): momentum per unit of volatility, for one."""
    return score / risk.where(risk > 0)


def moving_average(prices: pd.DataFrame, days: int) -> pd.Series:
    """Mean of the last `days` rows; NaN unless all are there."""
    w = _window(prices, days, "moving_average")
    if len(w) < days:
        return pd.Series(np.nan, index=prices.columns)
    return w.mean(skipna=False)


def distance(prices: pd.DataFrame, level: pd.Series) -> pd.Series:
    """Last price over level, minus 1 (how far above a moving average, for one); NaN where either is missing or level is not above 0."""
    last = prices.iloc[-1] if len(prices) else pd.Series(np.nan, index=prices.columns)
    return last / level.where(level > 0) - 1


def above(prices: pd.DataFrame, level: pd.Series, buffer: float = 0.0) -> pd.Series:
    """The last price is above level x (1 + buffer); False where either is missing."""
    last = prices.iloc[-1] if len(prices) else pd.Series(np.nan, index=prices.columns)
    return (last > level * (1 + buffer)).fillna(False).astype(bool)


def drawdown(prices: pd.DataFrame, days: int) -> pd.Series:
    """Last price over the highest of the last `days` rows, minus 1 (0 at a new high; NaN unless all are there)."""
    w = _window(prices, days, "drawdown")
    if len(w) < days or w.isna().any().all():
        return pd.Series(np.nan, index=prices.columns)
    return (w.iloc[-1] / w.max(skipna=False) - 1).where(w.notna().all())


def hit_rate(prices: pd.DataFrame, days: int) -> pd.Series:
    """Share of the last `days` daily returns above 0; NaN unless all days + 1 prices are there."""
    _window(prices, days, "hit_rate")
    w = prices.iloc[-days - 1:]
    if len(w) < days + 1:
        return pd.Series(np.nan, index=prices.columns)
    r = w.pct_change(fill_method=None).iloc[1:]
    return (r > 0).mean().where(r.notna().all())


def finite(score: pd.Series) -> pd.Series:
    """The scores that are real numbers (drops NaN and infinities): what a score section returns."""
    s = pd.to_numeric(score, errors="coerce").astype(float)
    return s[np.isfinite(s)]
