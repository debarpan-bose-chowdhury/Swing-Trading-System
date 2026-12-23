"""The Strategy SDK's market-data port for one day of the daily run (design 6.7): the market data store as of the run day, read in
bulk and kept for the day, so the live, shadow and paper strategies share one data load.

What it gives is what a backtest's port gives (backtest.engine.sdk_strategy.PitMarket), so a strategy decides alike in both:
- prices: open, high, low, close split-adjusted; adj_close total-adjusted (dividends too); volume split-adjusted and rounded to
  whole shares; value = close x volume (the traded value the backtest's point-in-time data builds);
- each stock's own bars with those six fields;
- one index, NIFTY 50 (the benchmark a backtest loads; another name is refused, so a strategy never reads an index live that its
  backtests could not);
- one universe, cap_buckets with no rules: the live cap buckets of the run day (bucket -> symbols), as the backtest's size groups.

Every read ends at the run day; the SDK's context refuses any later row. A stock asked for from an earlier start than it was
loaded from is read again from that start; the rest of the day's reads come from what was loaded."""

from collections.abc import Mapping, Sequence

import numpy as np
import pandas as pd

FIELDS = ("open", "high", "low", "close", "volume", "adj_close")
INDEX_NAME = "NIFTY 50"
UNIVERSE_KIND = "cap_buckets"
_EMPTY = pd.DataFrame({f: pd.Series(dtype=float) for f in FIELDS}, index=pd.Index([], dtype=object))


class LiveMarket:
    """The SDK's MarketPort over the market data store (a marketdata.api.MarketData) as of day; buckets: bucket -> symbols of the
    day's live cap buckets (app.shared.market.bucket_symbols)."""

    def __init__(self, md, day: str, buckets: Mapping[str, Sequence[str]]) -> None:  # noqa: ANN001 - a marketdata.api.MarketData
        self.view, self.day = md.as_of(day), day
        self.buckets = {b: sorted(set(ts)) for b, ts in buckets.items()}
        self._frames: dict[str, pd.DataFrame] = {}
        self._from: dict[str, str | None] = {}  # the start each stock was loaded from (None: its first bar)
        self._symbols: set[str] | None = None
        self.loads = 0  # bulk reads made (the speed budget's count)

    def _covers(self, ticker: str, start: str | None) -> bool:
        if ticker not in self._from:
            return False
        have = self._from[ticker]
        return have is None or (start is not None and start >= have)

    def _load(self, tickers: Sequence[str], start: str | None) -> None:
        need = sorted({t for t in tickers if not self._covers(t, start)})
        if not need:
            return
        self.loads += 1
        split = self.view.bars(need, start, self.day, adjust="splits")
        total = self.view.panel("close", need, start, self.day, adjust="total")
        for t, rows in split.groupby("symbol", sort=False):
            days = pd.Index(rows.date.to_numpy(str), dtype=object)
            adj = total[t].reindex(days).to_numpy(float) if t in total.columns else np.full(len(days), np.nan)
            self._frames[t] = pd.DataFrame({"open": rows.open.to_numpy(float), "high": rows.high.to_numpy(float),
                                            "low": rows.low.to_numpy(float), "close": rows.close.to_numpy(float),
                                            "volume": np.rint(rows.volume.to_numpy(float)), "adj_close": adj}, index=days)
        for t in need:
            self._frames.setdefault(t, _EMPTY)
            self._from[t] = start

    @staticmethod
    def _span(frame: pd.DataFrame, start: str | None, end: str) -> pd.DataFrame:
        days = frame.index.to_numpy(str)
        lo = 0 if start is None else int(days.searchsorted(start, side="left"))
        return frame.iloc[lo:int(days.searchsorted(end, side="right"))]

    def panel(self, field_name: str, tickers: Sequence[str] | None, start: str | None, end: str) -> pd.DataFrame:
        if field_name not in FIELDS and field_name != "value":
            raise ValueError(f"no field {field_name!r}: {', '.join([*FIELDS, 'value'])}")
        names = list(tickers) if tickers is not None else sorted({t for ts in self.buckets.values() for t in ts})
        self._load(names, start)
        cols = {}
        for t in names:
            f = self._span(self._frames[t], start, end)
            cols[t] = f["close"] * f["volume"] if field_name == "value" else f[field_name]
        out = pd.DataFrame(cols, columns=names)
        out.index = pd.Index(out.index.astype(str), dtype=object)
        return out.sort_index()

    def bars(self, ticker: str, start: str | None, end: str) -> pd.DataFrame:
        self._load([ticker], start)
        return self._span(self._frames[ticker], start, end).copy()

    def index_closes(self, name: str, start: str | None, end: str) -> pd.Series:
        if name != INDEX_NAME:
            raise ValueError(f"index {name!r}: the daily run gives only {INDEX_NAME!r}, as a backtest does")
        df = self.view.index(name, start, end)
        return pd.Series(df.close.to_numpy(float), index=pd.Index(df.date.to_numpy(str), dtype=object), name=name)

    def universe(self, kind: str, rules: Mapping, day: str) -> dict[str, list[str]]:
        if kind != UNIVERSE_KIND or rules or day != self.day:
            raise ValueError(f"universe {kind!r} with rules {dict(rules or {})!r} on {day}: the daily run builds only {UNIVERSE_KIND!r} "
                             f"with no rules, on its own day {self.day} (as a backtest builds its size groups)")
        return {b: list(ts) for b, ts in self.buckets.items()}

    def symbols(self) -> set[str]:
        if self._symbols is None:
            self._symbols = set(self.view.instruments("equity").symbol)
        return self._symbols
