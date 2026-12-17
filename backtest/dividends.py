"""Cash dividends on the ex-date for the shares held at the previous close, credited to cash (so NAV and the TWR index carry them).

The stored series are split-adjusted and so are the amounts backtest.data.load_dividends reads from the market data store (its
actions on the "splits" basis), so quantity x amount needs no further adjustment. Live shadow never credits dividends (it runs
with no cash flows); the backtest does, which is the only intended difference. Tax on dividends is not modelled (slab-rate
income); the report says so. No dividends is not silent: found False puts the "no dividends" label on the run's report.
"""

from collections import defaultdict

import pandas as pd


class Dividends:
    def __init__(self, table: pd.DataFrame | None = None, found: bool = True):
        self.found = found  # False: the store holds no dividends for the run's names, so none are credited
        self.by_date: dict[str, list[tuple[str, float]]] = defaultdict(list)
        if table is not None:
            for t, d, a in zip(table.Ticker, table.ExDate, table.Amount.astype(float), strict=True):
                self.by_date[str(d)].append((t, a))

    def cut(self, before: str) -> None:
        """Drop every dividend dated on or after `before` (a locked run's data ends the day before the holdout start)."""
        self.by_date = defaultdict(list, {d: v for d, v in self.by_date.items() if d < before})
