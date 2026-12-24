"""Corporate-action adjustment: standard back-adjustment of raw bars, and splits found in the bars themselves.

Walking ex-dates newest first, a split or bonus with ratio r multiplies every earlier row's prices by 1/r (and its volume by r); a
dividend d multiplies every earlier row's prices by (1 - d / the close on the trading row before the ex-date). A demerger with ratio r
multiplies earlier prices by 1/r and leaves volume alone: value left the company, no share was added. "splits" applies splits, bonuses
and demergers, "total" dividends too, "raw" none; "shares" (volume only) splits and bonuses. The newest row's factor is always 1.0.
An ex-date with no row of its own adjusts the rows before it; one on or before the first row, or after the last, changes nothing.

Splits are found two ways, because it is not yet known whether NSE adjusts the bhavcopy's prev_close on an ex-date (the old
backtest adjuster found it unadjusted on 171 of 171 real splits): implied_actions reads them from prev_close, and tape_actions from
what a split does to the price and volume series (a port of backtest.adjust.events). confirm merges source actions with implied ones,
taking a source split dated up to MATCH_DAYS calendar days off the implied one as the same event.
"""

import math
from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import date
from typing import Literal, get_args

import numpy as np
import pandas as pd

from marketdata.core.models import Action

Mode = Literal["raw", "splits", "total"]
# mode -> the kinds that move a price; "shares" is the change in the share count alone, what a volume is divided by.
MODE_KINDS = {"raw": (), "shares": ("split", "bonus"), "splits": ("split", "bonus", "demerger"), "total": ("split", "bonus", "demerger", "dividend")}
# The usual split and bonus factors, the same values as backtest.adjust.NICE.
NICE_RATIOS = (1.5, 5 / 3, 1.75, 2, 2.5, 3, 4, 5, 6, 8, 10, 20, 50, 100)
PRICE_COLS = ("open", "high", "low", "close", "prev_close")
IMPLIED_SOURCE = "nse_prev_close"
TAPE_SOURCE = "tape"
# tape_actions' rules, the same values as backtest.adjust.DEFAULTS (see tape_actions).
TAPE_RULES = {"minMove": 0.30, "niceTolerance": 0.05, "volumeWindow": 10, "volumeTolerance": 0.40, "minPost": 5, "tightTolerance": 0.03, "crashSpike": 4.0}
# confirm's window: a source split or bonus this many calendar days or fewer from an implied one is the same event.
MATCH_DAYS = 3


def first_per_kind(actions: Iterable[Action], *, by_source: bool = False) -> tuple[list[Action], list[tuple[Action, Action]]]:
    """One source's actions with only the first of each (symbol, ex_date, kind) kept, in order (by_source: a list of several sources'
    actions, keyed by source too), and (kept, later) for each later one with another ratio or amount (the same row repeated is no
    conflict). A source's actions may carry several source names (NSE files: nse_prev_close, tape), so one source's are keyed without
    them. The store (services.actions.store_actions) and verify (services.compare) both read a source this way, so a source giving
    two splits for one stock-day reads the same in both."""
    first: dict[tuple, Action] = {}
    clashes: list[tuple[Action, Action]] = []
    for a in actions:
        key = (a.source if by_source else "", a.symbol, a.ex_date, a.kind)
        if key not in first:
            first[key] = a
        elif (a.ratio, a.amount) != (first[key].ratio, first[key].amount):
            clashes.append((first[key], a))
    return list(first.values()), clashes


def clash_text(kept: Action, other: Action) -> str:
    """One line for a first_per_kind conflict: symbol, ex-date, then each one's kind and ratio or amount (checked fields only)."""
    sizes = [f"{a.kind} {a.ratio if a.amount is None else a.amount:g}" for a in (kept, other)]
    return f"{kept.symbol} {kept.ex_date} {sizes[0]} kept, {sizes[1]} also given"


def _check_mode(mode: str) -> None:
    if mode not in get_args(Mode):
        raise ValueError(f"mode must be one of {get_args(Mode)}, got {mode!r}")


def factors(dates: Sequence[str], closes: np.ndarray, actions: list[Action], mode: str) -> np.ndarray:
    """Price multiplier per row (dates ascending ISO text, closes raw) that puts each row on the newest row's basis.

    A dividend's amount is per share on the ex-date's share basis, as declared, not split-adjusted: it is divided by the raw close
    before the ex-date. A provider that returns split-adjusted dividends (Yahoo) must convert them back before they reach here."""
    if mode != "shares":
        _check_mode(mode)
    dates = np.asarray(dates, dtype=str)
    closes = np.asarray(closes, dtype=np.float64)
    n = len(dates)
    if len(closes) != n:
        raise ValueError(f"dates and closes differ in length: {n} and {len(closes)}")
    if n > 1 and not (dates[1:] > dates[:-1]).all():
        raise ValueError("dates must be strictly ascending")
    acts = [a for a in actions if a.kind in MODE_KINDS[mode] and (a.kind != "demerger" or a.ratio is not None)]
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
    """One symbol's BAR_COLS (dates ascending) adjusted: prices x factor, volume / the split part of the factor (float64).

    prev_close becomes the previous row's adjusted close (the first row's is its own x its factor), so it stays right on an ex-date
    whose prev_close NSE did not adjust."""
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
    if "prev_close" in out.columns and len(out) > 1:
        prev = out["prev_close"].to_numpy(np.float64).copy()
        prev[1:] = out["close"].to_numpy(np.float64)[:-1]
        out["prev_close"] = prev
    if "volume" in out.columns:
        shares = factors(dates, closes, actions, "shares")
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


def _days(a: str, b: str) -> int:
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def confirm(actions: list[Action], implied: list[Action], tol: float) -> tuple[list[Action], list[str]]:
    """(actions to use, one note per disagreement). Every source action is used (dividends, and splits prev_close does not show, pass
    without a note), but a source split or bonus group (one symbol and ex-date) within MATCH_DAYS calendar days of an implied split for
    the symbol is the same event: the nearest group matches (a tie goes to the earlier date; a group matches one implied split at most)
    and takes the implied ex-date, and where the group's ratios' product differs from the implied ratio by more than tol, the implied
    ratio replaces them, keeping the source's kind. An implied split no group matches is added. Each moved date, replaced ratio and
    addition is noted: the exchange's own date and factor are authoritative."""
    if not tol >= 0:
        raise ValueError(f"tol must be >= 0, got {tol}")
    shown = {(a.symbol, a.ex_date): a for a in implied if a.kind != "dividend"}
    source: dict[tuple[str, str], list[Action]] = {}
    for a in actions:
        if a.kind != "dividend":
            source.setdefault((a.symbol, a.ex_date), []).append(a)
    dated: dict[str, list[str]] = {}
    for sym, d in source:
        dated.setdefault(sym, []).append(d)
    match: dict[tuple[str, str], Action] = {}  # source group key -> the implied split it is
    for key in sorted(shown):
        near = [(abs(_days(key[1], d)), d) for d in dated.get(key[0], []) if (key[0], d) not in match and abs(_days(key[1], d)) <= MATCH_DAYS]
        if near:
            match[(key[0], min(near)[1])] = shown[key]  # min of (distance, ISO date): the nearest, then the earlier
    swap: dict[tuple[str, str], Action] = {}
    notes = []
    for key, imp in match.items():
        group = source[key]
        ratio = math.prod(a.ratio for a in group)
        said = " x ".join(f"{a.source} {a.kind} {a.ratio:g}" for a in group)
        why = []
        if key[1] != imp.ex_date:
            why.append(f"{said} dated {key[1]} vs ex-date {imp.ex_date} implied by prev_close; using {imp.ex_date}")
        if abs(ratio / imp.ratio - 1) > tol:
            kinds = {a.kind for a in group}
            swap[key] = replace(imp, kind=kinds.pop() if len(kinds) == 1 else "split")
            why.append(f"{said} vs {imp.ratio:g} implied by prev_close; using {imp.ratio:g}")
        if why:
            notes.append(f"{imp.symbol} {imp.ex_date}: " + "; ".join(why))
    used, done = [], set()
    for a in actions:
        key = (a.symbol, a.ex_date)
        if a.kind == "dividend" or key not in match:
            used.append(a)
        elif key not in swap:
            used.append(replace(a, ex_date=match[key].ex_date))  # the ratio agrees: the source's action, on the exchange's date
        elif key not in done:
            used.append(swap[key])
            done.add(key)
    taken = {(imp.symbol, imp.ex_date) for imp in match.values()}
    for key, imp in shown.items():
        if key not in taken:
            used.append(imp)
            notes.append(f"{imp.symbol} {imp.ex_date}: {imp.kind} {imp.ratio:g} implied by prev_close, none from the source; added")
    return used, notes


def _nearest_nice(k: float, tol: float) -> float | None:
    best = min(NICE_RATIOS, key=lambda n: abs(k / n - 1))
    return best if abs(k / best - 1) <= tol else None


def tape_actions(bars: pd.DataFrame, rules: dict | None = None) -> tuple[list[Action], list[str]]:
    """(splits found in one symbol's price and volume series, one note per unresolved break), a port of backtest.adjust.events.

    A day whose close moved by a factor k beyond 1 / (1 - minMove) is judged on the volumeWindow sessions before and after it: a usual
    factor (NICE_RATIOS within niceTolerance) whose volume level shifts the same way (within volumeTolerance), or one within
    tightTolerance of the price on a day that is not a crash (a one-day volume spike over crashSpike x the normal level that does not
    last), is a split (ratio k for a fall, 1/k for a rise: a reverse split). A move whose volume level stays within 0.5x to 2x is a
    real move, and one with fewer than minPost sessions on either side is pending: neither gives an action or a note. Anything else
    is an unresolved break. rules override TAPE_RULES. Rows without a positive close are skipped, as the old adjuster dropped them;
    dates must be strictly ascending."""
    unknown = sorted(set(rules or {}) - set(TAPE_RULES))
    if unknown:
        raise ValueError(f"unknown tape rules {unknown}, known: {sorted(TAPE_RULES)}")
    tol = {**TAPE_RULES, **(rules or {})}
    missing = [c for c in ("symbol", "date", "close", "volume") if c not in bars.columns]
    if missing:
        raise ValueError(f"tape_actions needs columns {missing}")
    symbols = sorted(bars.symbol.unique())
    if len(symbols) > 1:
        raise ValueError(f"tape_actions takes one symbol, got {symbols}")
    dates = np.asarray(bars.date, dtype=str)
    if len(dates) > 1 and not (dates[1:] > dates[:-1]).all():
        raise ValueError("dates must be strictly ascending")
    close = bars.close.to_numpy(np.float64)
    keep = close > 0  # False for NaN too
    dates, close, vol = dates[keep], close[keep], bars.volume.to_numpy(np.float64)[keep]
    acts, notes = [], []
    if len(close) < 2:
        return acts, notes
    symbol, w = str(symbols[0]), tol["volumeWindow"]
    r_all = close[1:] / close[:-1]
    k_all = np.where(r_all < 1, 1 / r_all, r_all)
    for i in np.flatnonzero(k_all > 1 / (1 - tol["minMove"])) + 1:  # the old loop's per-day screen, done for every day at once
        r, k = r_all[i - 1], k_all[i - 1]
        pre, post = vol[max(0, i - w):i], vol[i:i + w]
        if len(post) < tol["minPost"] or len(pre) < tol["minPost"] or np.median(pre) <= 0:
            continue  # pending
        pre_med = float(np.median(pre))
        vr = float(np.median(post) / pre_med)
        n = _nearest_nice(k, tol["niceTolerance"])
        tight = bool(n) and tol["tightTolerance"] > 0 and abs(k / n - 1) <= tol["tightTolerance"]  # 0 turns the price-only rule off
        crash = vol[i] > tol["crashSpike"] * pre_med and vr < 1.5  # a one-day volume spike that does not stay: news, not a share-count change
        vol_ok = bool(n) and (abs(vr / n - 1) <= tol["volumeTolerance"] if r < 1 else abs(vr * n - 1) <= tol["volumeTolerance"])
        if n and (vol_ok or (tight and not crash)):
            acts.append(Action(symbol, str(dates[i]), "split", float(n) if r < 1 else 1.0 / n, None, TAPE_SOURCE))
        elif not 0.5 <= vr <= 2.0:
            why = f"no usual factor near {k:.2f}" if n is None else f"the volume does not follow factor {n:g}"
            notes.append(f"{symbol} {dates[i]}: unresolved break, close x{r:.3f} and volume x{vr:.2f}: {why}, and the volume level shifted")
    return acts, notes
