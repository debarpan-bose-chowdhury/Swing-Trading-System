"""What a hand-downloaded total return index file must pass before `import-tri` stores it (N09): the benchmark every backtest is judged
against comes from it, and a wrong value would replace a right one."""

from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from marketdata.storage.duckdb_store import Store

MAX_MOVE = 1.35  # one session's change: NSE halts for the day at 20%, and the largest since 2007 is under 18%
MAX_GAP_DAYS = 12  # two values further apart may differ by more
# A total return index starts equal to its price index and pulls ahead by the dividends, about 1.3% a year: 1.21 times the Nifty 50 in
# 2007, 1.52 in 2026.
RATIO = (0.95, 4.0)
SAME = 0.002  # every value this near the price index's: it is the price index
SAME_ROWS = 5  # fewer rows can't tell


def check_tri(store: Store, df: pd.DataFrame, path: Path | str, today: str) -> None:
    """ValueError naming the file and the first value that can't be right: a date after today, a jump from the value before or after it
    (the file's own, or the store's where the file has none), or a value out of line with the price index of that day. df is
    import_tri_csv's."""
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
    for (d0, v0), (d1, v1) in zip(merged, merged[1:], strict=False):
        near = (date.fromisoformat(d1) - date.fromisoformat(d0)).days <= MAX_GAP_DAYS
        if near and (d0 in new or d1 in new) and not 1 / MAX_MOVE <= v1 / v0 <= MAX_MOVE:
            raise ValueError(f"{path}: {name} goes from {v0:g} on {d0} to {v1:g} on {d1}: one of them can't be right")
