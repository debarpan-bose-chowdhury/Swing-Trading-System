"""The ATR trailing stop on adjusted prices: ATR is the simple mean of the last `period` true ranges, the stop width is
max(low x high-water mark, min(k x ATR, high x high-water mark)) and the stop only ratchets up, replayed from the track start
every day. bars: one stock's rows (ctx.bars), ISO text index."""

from typing import NamedTuple

import numpy as np
import pandas as pd


class StopPath(NamedTuple):
    """The stop track from its start: one entry per bar (dates are ISO text)."""

    dates: np.ndarray
    close: np.ndarray  # adjusted close
    hwm: np.ndarray
    atr: np.ndarray
    stop: np.ndarray


def _cummax(x: np.ndarray) -> np.ndarray:
    """Running maximum that skips NaN and keeps NaN in place."""
    out = np.fmax.accumulate(x)
    out[np.isnan(x)] = np.nan
    return out


def _atr(h: np.ndarray, low: np.ndarray, c: np.ndarray, period: int) -> np.ndarray:
    """Mean of the last `period` true ranges (NaN until period + 1 rows). The rolling mean is pandas' own, so every value is the
    same to the last bit as the live stage's."""
    prev = np.empty(len(c))
    prev[:1], prev[1:] = c[:1], c[:-1]
    prev = np.where(np.isnan(prev), c, prev)
    tr = np.maximum(np.maximum(h - low, np.abs(h - prev)), np.abs(low - prev))
    tr[:1] = np.nan
    return pd.Series(tr).rolling(period).mean().to_numpy()


def _adjusted(bars: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Adjusted high, low and close: each bar scaled by adj_close / close."""
    c = bars["adj_close"].to_numpy(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        f = c / bars["close"].to_numpy(float)
    return bars["high"].to_numpy(float) * f, bars["low"].to_numpy(float) * f, c


def last_atr(bars: pd.DataFrame, period: int) -> tuple[float, float]:
    """(the last ATR, the last adjusted close) of bars with at least one row."""
    h, low, c = _adjusted(bars)
    return float(_atr(h, low, c, period)[-1]), float(c[-1])


def width_pct(atr_value: float, close: float, k: float, lo: float, hi: float) -> float:
    """A new buy's stop width as a share of its price: k x ATR / price clamped to [lo, hi]; hi when ATR is unknown."""
    return hi if not np.isfinite(atr_value) else min(max(k * atr_value / close, lo), hi)


def stop_path(bars: pd.DataFrame, start: str, k: float, lo: float, hi: float, period: int) -> StopPath:
    """The stop for every bar from `start` (ATR uses the bars before it too)."""
    h, low, c = _adjusted(bars)
    a = _atr(h, low, c, period)
    dates = np.asarray(bars.index, dtype=object)
    keep = dates >= start
    dates, c, a = dates[keep], c[keep], a[keep]
    hwm = _cummax(c)
    width = np.maximum(lo * hwm, np.minimum(k * np.where(np.isnan(a), np.inf, a), hi * hwm))
    return StopPath(dates, c, hwm, a, _cummax(hwm - width))


def first_breach(path: StopPath, after: str | None, day: str) -> dict | None:
    """The first bar in (after, day] that closed at or below its stop (only `day` when after is None); the track's first bar never
    counts."""
    d, stop = path.dates[1:], path.stop[1:]
    hit = np.flatnonzero((stop >= path.close[1:]) & (d <= day) & ((d > after) if after else (d == day)))
    if not len(hit):
        return None
    i = hit[0]
    return {"breachDate": d[i], "stopPrice": float(stop[i])}


def stop_at(path: StopPath, day: str) -> float | None:
    """The stop on `day`; None when the track has no bar that day."""
    i = np.flatnonzero(path.dates == day)
    return float(path.stop[i[0]]) if len(i) else None
