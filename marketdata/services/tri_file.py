"""What a hand-downloaded total return index file must pass before `import-tri` stores it (N09): the benchmark every backtest is judged
against comes from it, and a wrong value would replace a right one."""

from datetime import date, timedelta
from itertools import pairwise
from math import inf, log
from pathlib import Path
from statistics import median

import pandas as pd

from marketdata.storage.duckdb_store import Store

MAX_MOVE = 1.35  # one session's change: NSE halts for the day at 20%, and the largest since 2007 is under 18%
MAX_GAP_DAYS = 12  # two values further apart may differ by more
# A total return index starts equal to its price index and pulls ahead by the dividends, about 1.3% a year: 1.21 times the Nifty 50 in
# 2007, 1.52 in 2026.
RATIO = (0.95, 4.0)
SAME = 0.002  # every value this near the price index's: it is the price index
SAME_ROWS = 5  # fewer rows can't tell
# Changes judged together against the price index's. In 2007 to 2026 no 5 true ones in a row fit the session before or after better, and
# every 5 that were moved by a session did.
SHIFT_ROWS = 5


def check_tri(store: Store, df: pd.DataFrame, path: Path | str, today: str) -> None:
    """ValueError naming the file and the first value that can't be right: a date after today, a jump from the value before or after it
    (the file's own, or the store's where the file has none), a value out of line with the price index of that day, or values dated a
    session late or early (check_shift). df is import_tri_csv's."""
    name, new = str(df["index"].iloc[0]), dict(zip(df.date, df.value.astype(float), strict=True))
    if (last := max(new)) > today:
        raise ValueError(f"{path}: {last} is in the future")
    first = (date.fromisoformat(min(new)) - timedelta(days=MAX_GAP_DAYS)).isoformat()
    until = (date.fromisoformat(last) + timedelta(days=MAX_GAP_DAYS)).isoformat()
    known = store.instruments("index")
    bars = store.bars(known.instrument_id[known.symbol == name].tolist(), first, until)
    price = dict(zip(bars.date, bars.close.astype(float), strict=True))
    ratios = {d: v / price[d] for d, v in new.items() if price.get(d, 0) > 0}
    for d, r in ratios.items():
        if not RATIO[0] <= r <= RATIO[1]:
            raise ValueError(f"{path}: {name} of {new[d]:g} on {d} can't be its total return index: the price index closed at {price[d]:g}")
    if len(ratios) >= SAME_ROWS and all(abs(r - 1) < SAME for r in ratios.values()):
        raise ValueError(f"{path}: these are the values of the price index {name}, not of its total return index")
    stored = store.tri(name, first, until)
    merged = sorted((dict(zip(stored.date, stored.value.astype(float), strict=True)) | new).items())
    for (d0, v0), (d1, v1) in pairwise(merged):
        near = (date.fromisoformat(d1) - date.fromisoformat(d0)).days <= MAX_GAP_DAYS
        if near and (d0 in new or d1 in new) and not 1 / MAX_MOVE <= v1 / v0 <= MAX_MOVE:
            raise ValueError(f"{path}: {name} goes from {v0:g} on {d0} to {v1:g} on {d1}: one of them can't be right")
    if shifted := check_shift([p for p in pairwise(merged) if p[0][0] in new or p[1][0] in new], price):
        raise ValueError(f"{path}: {name} moves as the price index did a session {shifted[1]} around {shifted[0]}: the values are on the wrong dates")


def check_shift(pairs: list[tuple[tuple[str, float], tuple[str, float]]], price: dict[str, float]) -> tuple[str, str] | None:
    """(a date, "earlier" or "later") of the first SHIFT_ROWS changes in a row that fit the price index's change of the session before or
    after better than that of their own day (by the median difference), None when there are none. A total return index moves with its price
    index each day, but for the dividends. pairs: neighbouring (date, value); one that is not two sessions in a row is left out."""
    days = sorted(d for d, close in price.items() if close > 0)
    at, move = {d: k for k, d in enumerate(days)}, [inf, *(log(price[b] / price[a]) for a, b in pairwise(days)), inf]
    off = []
    for (d0, v0), (d1, v1) in pairs:
        k = at.get(d1, 0)
        if k and days[k - 1] == d0:
            off.append((d1, [abs(log(v1 / v0) - move[k + s]) for s in (0, -1, 1)]))
    for i in range(len(off) - SHIFT_ROWS + 1):
        own, before, after = (median(o[c] for _, o in off[i : i + SHIFT_ROWS]) for c in range(3))
        if min(before, after) < own:
            return off[i][0], "earlier" if before < after else "later"
    return None
