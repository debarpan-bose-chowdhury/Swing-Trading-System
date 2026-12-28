"""Exit and stop blocks: average true range and the ratcheting trailing stop, the usual parts of an exits section.

All prices are one ticker's bars, oldest first, on the same index. A strategy that trades adjusted prices passes adjusted bars;
the stop it sends the risk manager is in raw rupees, so it converts with the day's raw close / adjusted close (to_raw)."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class StopPath:
    """The stop track from its start, one value per bar: close, high-water mark, ATR and stop (NaN before ATR is known only in
    atr; the stop then uses the widest width)."""

    dates: tuple[str, ...]
    close: np.ndarray
    hwm: np.ndarray
    atr: np.ndarray
    stop: np.ndarray

    def on(self, day: str) -> float | None:
        """The stop on `day`; None when the path has no bar then."""
        i = np.flatnonzero(np.asarray(self.dates, dtype=object) == day)
        return float(self.stop[i[0]]) if len(i) else None

    def first_breach(self, after: str | None, through: str) -> tuple[str, float] | None:
        """(day, stop) of the first bar after `after` (exclusive; None: only `through` itself) up to `through` whose close is at or
        below its stop. The path's first bar never breaches. Vectorised: a strategy asks this of every held stock every session."""
        d = np.asarray(self.dates[1:], dtype=object)
        stop, close = self.stop[1:], self.close[1:]
        hit = np.flatnonzero((stop >= close) & (d <= through) & ((d > after) if after else (d == through)))
        return (str(d[hit[0]]), float(stop[hit[0]])) if len(hit) else None


def true_range(high: pd.Series, low: pd.Series, close: pd.Series) -> pd.Series:
    """max(high - low, |high - previous close|, |low - previous close|); NaN on the first bar (no previous close)."""
    prev = close.shift()
    tr = pd.concat([high - low, (high - prev).abs(), (low - prev).abs()], axis=1).max(axis=1, skipna=False)
    tr.iloc[:1] = np.nan
    return tr


def atr(high: pd.Series, low: pd.Series, close: pd.Series, period: int) -> pd.Series:
    """Simple mean of the last `period` true ranges; NaN until period + 1 bars exist."""
    if not isinstance(period, int) or isinstance(period, bool) or period < 1:
        raise ValueError(f"atr: period must be a whole number from 1 (got {period!r})")
    return true_range(high, low, close).rolling(period).mean()


def stop_width(atr_value: float, close: float, multiplier: float, low: float, high: float) -> float:
    """Stop width as a fraction of price: multiplier x ATR / close, held between low and high; high when ATR is unknown."""
    _fractions(low, high)
    if not (np.isfinite(atr_value) and close > 0):
        return high
    return min(max(multiplier * atr_value / close, low), high)


def trailing_stop(high: pd.Series, low: pd.Series, close: pd.Series, start: str, multiplier: float, period: int,
                  low_pct: float, high_pct: float) -> StopPath:
    """The ratcheting stop from `start` (the day the position opened): high-water mark of the close minus a width of multiplier x
    ATR, held between low_pct and high_pct of the high-water mark; the stop never falls. ATR uses the bars before `start` too."""
    _fractions(low_pct, high_pct)
    a = atr(high, low, close, period).to_numpy(float)
    dates = np.array([_iso(d) for d in close.index])
    keep = dates >= start
    c, a = close.to_numpy(float)[keep], a[keep]
    hwm = _cummax(c)
    width = np.maximum(low_pct * hwm, np.minimum(multiplier * np.where(np.isnan(a), np.inf, a), high_pct * hwm))
    return StopPath(tuple(dates[keep].tolist()), c, hwm, a, _cummax(hwm - width))


def to_raw(stop_adjusted: float, raw_close: float, adjusted_close: float) -> float:
    """A stop on adjusted prices as raw rupees on the same day (what the risk manager and the broker read)."""
    if not (adjusted_close > 0 and raw_close > 0):
        raise ValueError(f"to_raw: closes must be above 0 (raw {raw_close}, adjusted {adjusted_close})")
    return stop_adjusted * raw_close / adjusted_close


def _cummax(x: np.ndarray) -> np.ndarray:
    """Running maximum that skips NaN and keeps NaN in place."""
    if not len(x):
        return x.copy()
    out = np.fmax.accumulate(x)
    out[np.isnan(x)] = np.nan
    return out


def _fractions(low: float, high: float) -> None:
    if not (0 < low <= high < 1):
        raise ValueError(f"stop widths must satisfy 0 < low <= high < 1 (got {low}, {high})")


def _iso(v: object) -> str:
    return v if isinstance(v, str) else getattr(v, "isoformat", lambda: str(v))()[:10]
