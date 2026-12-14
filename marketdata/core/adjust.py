"""Corporate-action adjustment: standard back-adjustment of raw bars, and splits implied by the exchange's prev_close.

Walking ex-dates newest first, a split or bonus with ratio r multiplies every earlier row's prices by 1/r (and its volume by r); a
dividend d multiplies every earlier row's prices by (1 - d / the close on the trading row before the ex-date). "splits" applies only
splits and bonuses, "total" both, "raw" neither. The newest row's factor is always 1.0. An ex-date with no row of its own adjusts the
rows before it; one on or before the first row, or after the last, changes nothing.
"""

from collections.abc import Sequence
from typing import Literal, get_args

import numpy as np
import pandas as pd

from marketdata.core.models import Action

Mode = Literal["raw", "splits", "total"]
# The usual split and bonus factors, the same values as backtest.adjust.NICE.
NICE_RATIOS = (1.5, 5 / 3, 1.75, 2, 2.5, 3, 4, 5, 6, 8, 10, 20, 50, 100)
PRICE_COLS = ("open", "high", "low", "close", "prev_close")
IMPLIED_SOURCE = "nse_prev_close"


def _check_mode(mode: str) -> None:
    if mode not in get_args(Mode):
        raise ValueError(f"mode must be one of {get_args(Mode)}, got {mode!r}")


def factors(dates: Sequence[str], closes: np.ndarray, actions: list[Action], mode: Mode) -> np.ndarray:
    """Price multiplier per row (dates ascending ISO text, closes raw) that puts each row on the newest row's basis."""
    _check_mode(mode)
    dates = np.asarray(dates, dtype=str)
    closes = np.asarray(closes, dtype=np.float64)
    n = len(dates)
    if len(closes) != n:
        raise ValueError(f"dates and closes differ in length: {n} and {len(closes)}")
    if n > 1 and not (dates[1:] > dates[:-1]).all():
        raise ValueError("dates must be strictly ascending")
    kinds = ("split", "bonus") if mode == "splits" else ("split", "bonus", "dividend") if mode == "total" else ()
    acts = [a for a in actions if a.kind in kinds]
    out = np.ones(n, dtype=np.float64)
    if not acts or n == 0:
        return out
    pos = np.searchsorted(dates, np.array([a.ex_date for a in acts], dtype=str), side="left")  # first row on or after the ex-date
    live = (pos > 0) & (pos < n)  # on or before the first row: nothing earlier; after the last row: not happened yet
    if not live.any():
        return out
    acts = [a for a, keep in zip(acts, live, strict=True) if keep]
    pos = pos[live]
    is_div = np.array([a.kind == "dividend" for a in acts])
    size = np.array([a.amount if a.kind == "dividend" else a.ratio for a in acts], dtype=np.float64)
    before = closes[pos - 1]
    bad = is_div & ~(before > size)  # also catches a NaN or zero close before the ex-date
    if bad.any():
        a = acts[int(np.flatnonzero(bad)[0])]
        raise ValueError(f"dividend {a.amount} on {a.symbol} {a.ex_date} needs a close above it on the row before, got {closes[pos[bad][0] - 1]}")
    mult = np.where(is_div, 1.0 - size / np.where(is_div, before, 1.0), 1.0 / size)
    step = np.ones(n, dtype=np.float64)
    np.multiply.at(step, pos - 1, mult)  # each action lands on the last row it adjusts
    return np.cumprod(step[::-1])[::-1].copy()


def adjust_frame(bars: pd.DataFrame, actions: list[Action], mode: Mode) -> pd.DataFrame:
    """One symbol's BAR_COLS (dates ascending) adjusted: prices x factor, volume / the split part of the factor (float64)."""
    _check_mode(mode)
    if "symbol" in bars.columns:
        symbols = set(bars.symbol.unique())
        if len(symbols) > 1:
            raise ValueError(f"adjust_frame takes one symbol, got {sorted(symbols)}")
        other = sorted({a.symbol for a in actions} - symbols) if symbols else []
        if other:
            raise ValueError(f"actions for another symbol than {sorted(symbols)}: {other}")
    out = bars.copy()
    if mode == "raw":
        return out
    dates, closes = bars.date.to_numpy(), bars.close.to_numpy(np.float64)
    price = factors(dates, closes, actions, mode)
    for col in PRICE_COLS:
        if col in out.columns:
            out[col] = out[col].to_numpy(np.float64) * price
    if "volume" in out.columns:
        shares = price if mode == "splits" else factors(dates, closes, actions, "splits")
        out["volume"] = out["volume"].to_numpy(np.float64) / shares
    return out


def implied_actions(bars: pd.DataFrame, tol: float = 0.005) -> list[Action]:
    """Splits and bonuses implied by previous close / prev_close on each row, per symbol, within tol of a NICE_RATIOS factor or its inverse."""
    df = bars.sort_values(["symbol", "date"], kind="stable")
    before = df.groupby("symbol", sort=False).close.shift(1).to_numpy(np.float64)
    prev = df.prev_close.to_numpy(np.float64)
    with np.errstate(divide="ignore", invalid="ignore"):
        r = before / prev
    ok = np.isfinite(r) & (r > 0)
    k = np.where(ok & (r < 1), 1.0 / np.where(ok, r, 1.0), np.where(ok, r, 1.0))  # the size of the move, always >= 1
    nice = np.asarray(NICE_RATIOS, dtype=np.float64)
    off = np.abs(k[:, None] / nice[None, :] - 1)
    best = off.argmin(axis=1)
    hit = ok & (off[np.arange(len(k)), best] <= tol)
    out = []
    for i in np.flatnonzero(hit):
        n = float(nice[best[i]])
        out.append(Action(str(df.symbol.iloc[i]), str(df.date.iloc[i]), "split", n if r[i] > 1 else 1.0 / n, None, IMPLIED_SOURCE))
    return out


def confirm(actions: list[Action], implied: list[Action], tol: float) -> tuple[list[Action], list[str]]:
    """(source actions confirmed, one line per disagreement). A split or bonus is confirmed when an implied one has its symbol, ex-date
    and ratio within tol; a ratio that differs, or a split seen on one side only, is a disagreement. Dividends cannot be implied from
    prev_close and pass through unchecked."""
    seen = {(a.symbol, a.ex_date): a for a in implied}
    matched, confirmed, notes = set(), [], []
    for a in actions:
        if a.kind == "dividend":
            confirmed.append(a)
            continue
        key = (a.symbol, a.ex_date)
        imp = seen.get(key)
        if imp is None:
            notes.append(f"{a.symbol} {a.ex_date}: {a.source} {a.kind} {a.ratio:g}, none implied by prev_close")
            continue
        matched.add(key)
        if abs(a.ratio / imp.ratio - 1) <= tol:
            confirmed.append(a)
        else:
            notes.append(f"{a.symbol} {a.ex_date}: {a.source} {a.kind} {a.ratio:g} vs {imp.ratio:g} implied by prev_close")
    for key, imp in seen.items():
        if key not in matched:
            notes.append(f"{imp.symbol} {imp.ex_date}: split {imp.ratio:g} implied by prev_close, none from the source")
    return confirmed, notes
