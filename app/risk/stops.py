"""Stop engine: ATR20 on adjusted prices and the ratcheting trailing stop, replayed from the track start every run."""

from typing import NamedTuple

import numpy as np
import pandas as pd


def adjusted(df: pd.DataFrame) -> pd.DataFrame:
    """Date, adjusted High / Low (H, L) and AdjClose (C): each bar scaled by f = AdjClose / Close."""
    f = df.AdjClose / df.Close
    return pd.DataFrame({"Date": df.Date.to_numpy(), "H": (df.High * f).to_numpy(), "L": (df.Low * f).to_numpy(), "C": df.AdjClose.to_numpy()})


def atr(a: pd.DataFrame, period: int) -> pd.Series:
    """Simple mean of the last `period` true ranges; NaN until period + 1 rows exist."""
    prev = a.C.shift().fillna(a.C)  # the first row has no previous close: its true range is dropped below
    tr = np.maximum(np.maximum(a.H - a.L, (a.H - prev).abs()), (a.L - prev).abs())
    tr.iloc[:1] = np.nan
    return tr.rolling(period).mean()


def width_pct(atr_value: float, close: float, k: float, lo: float, hi: float) -> float:
    """Nominal stop width as a fraction of price: clamp(k x ATR%, lo, hi); the widest clamp when ATR is unknown."""
    return hi if not np.isfinite(atr_value) else min(max(k * atr_value / close, lo), hi)


class StopPath(NamedTuple):
    """The stop track from its start: one entry per bar in each array (dates are ISO strings)."""

    dates: np.ndarray
    close: np.ndarray
    hwm: np.ndarray
    atr: np.ndarray
    stop: np.ndarray


def _cummax(x: np.ndarray) -> np.ndarray:
    """Running maximum that skips NaN and keeps NaN in place, as pandas cummax does."""
    out = np.fmax.accumulate(x)
    out[np.isnan(x)] = np.nan
    return out


def _atr(h: np.ndarray, low: np.ndarray, c: np.ndarray, period: int) -> np.ndarray:
    """atr() on arrays. The rolling mean stays pandas' own (compensated running sum) so every value is bit-identical.

    atr() keeps its own copy of the TR formula: on object-dtype frames with NaN cells its np.maximum skips NaN where
    this one propagates it, and the sizer reads atr().
    """
    prev = np.empty(len(c))
    prev[:1], prev[1:] = c[:1], c[:-1]
    prev = np.where(np.isnan(prev), c, prev)
    tr = np.maximum(np.maximum(h - low, np.abs(h - prev)), np.abs(low - prev))
    tr[:1] = np.nan
    return pd.Series(tr).rolling(period).mean().to_numpy()


def stop_path(df: pd.DataFrame, start: str, k: float, lo: float, hi: float, period: int) -> StopPath:
    """dates, close (AdjClose), hwm, atr and stop for every bar from `start` (a bar before the first row starts at the first row).

    width = max(lo x hwm, min(k x ATR, hi x hwm)); stop = ratchet of hwm - width. Without ATR the width is hi x hwm.
    """
    c = df.AdjClose.to_numpy(float)
    f = c / df.Close.to_numpy(float)
    a = _atr(df.High.to_numpy(float) * f, df.Low.to_numpy(float) * f, c, period)
    dates = df.Date.to_numpy()
    keep = dates >= start
    dates, c, a = dates[keep], c[keep], a[keep]
    hwm = _cummax(c)
    width = np.maximum(lo * hwm, np.minimum(k * np.where(np.isnan(a), np.inf, a), hi * hwm))
    return StopPath(dates, c, hwm, a, _cummax(hwm - width))


def first_breach(path: StopPath, after: str | None, asof: str) -> dict | None:
    """First bar in (after, asof] closing at or below its stop; the first bar of the path can never trigger."""
    d, stop = path.dates[1:], path.stop[1:]
    hit = np.flatnonzero((stop >= path.close[1:]) & (d <= asof) & ((d > after) if after else (d == asof)))
    if not len(hit):
        return None
    i = hit[0]
    return {"breachDate": d[i], "stopPrice": float(stop[i])}


def stop_at(path: StopPath, day: str) -> float | None:
    """The stop on `day`, None when the path has no bar that day."""
    i = np.flatnonzero(path.dates == day)
    return float(path.stop[i[0]]) if len(i) else None
