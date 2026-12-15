"""Cash dividends on the ex-date for the shares held at the previous close, credited to cash (so NAV and the TWR index carry them).

The stored series are split-adjusted and so are the amounts backtest.data.load_dividends reads from the market data store (its
actions on the "splits" basis), so quantity x amount needs no further adjustment. Live shadow never credits dividends (it runs
with no cash flows); the backtest does, which is the only intended difference. Tax on dividends is not modelled (slab-rate
income); the report says so. No dividends is not silent: found False puts the "no dividends" label on the run's report.
load() reads the old backtest/data/dividends.csv layout (Ticker, ExDate, Amount); the runs no longer use it.
"""

import os
from collections import defaultdict
from pathlib import Path

import pandas as pd


class Dividends:
    def __init__(self, table: pd.DataFrame | None = None, found: bool = True):
        self.found = found  # False: load() found no dividends file, so none are credited
        self.by_date: dict[str, list[tuple[str, float]]] = defaultdict(list)
        if table is not None:
            for t, d, a in zip(table.Ticker, table.ExDate, table.Amount.astype(float), strict=True):
                self.by_date[str(d)].append((t, a))

    @classmethod
    def load(cls, path: Path) -> "Dividends":
        base = os.path.realpath(os.getcwd())
        full = os.path.realpath(os.path.join(base, path))
        if not full.startswith(base + os.sep):  # inline, so the check sits next to the file access
            raise ValueError(f"path escapes the working directory: {path}")
        path = Path(full)
        if not path.exists():
            return cls(None, found=False)
        return cls(pd.read_csv(path, dtype={"Ticker": str, "ExDate": str}))

    def cut(self, before: str) -> None:
        """Drop every dividend dated on or after `before` (a locked run's data ends the day before the holdout start)."""
        self.by_date = defaultdict(list, {d: v for d, v in self.by_date.items() if d < before})
