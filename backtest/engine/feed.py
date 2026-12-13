"""Point-in-time market data for the engine: the in-memory PitData behind O(1) per-day lookups and an as-of view whose
reads are `iloc` slices of the stored frames (no copies), cut so that no row after the session is visible."""

from datetime import date, timedelta

import numpy as np
import pandas as pd

from app.market.common import COLS
from backtest.pit import PitData

FRESH_DAYS = 400  # read_fresh holds the rows of the last 400 calendar days up to asof; read_archive the older ones


def _empty() -> pd.DataFrame:
    return pd.DataFrame(columns=COLS)


class AsOfStore:
    """The two-tier Store that app.risk.common.history reads, as of one date: fresh = (asof - 400d, asof], archive = older."""

    def __init__(self, data: PitData, asof: str):
        self.data, self.asof = data, asof
        self.boundary = (date.fromisoformat(asof) - timedelta(days=FRESH_DAYS)).isoformat()

    def _bounds(self, key: str) -> tuple[int, int] | None:
        dates = self.data.dates.get(key)
        if dates is None:
            return None
        return int(np.searchsorted(dates, self.boundary, side="right")), int(np.searchsorted(dates, self.asof, side="right"))

    def read_fresh(self, key: str) -> pd.DataFrame:
        b = self._bounds(key)
        return _empty() if b is None else self.data.series[key].iloc[b[0]:b[1]]

    def read_archive(self, key: str) -> pd.DataFrame:
        """No older rows gives the untyped empty frame, as the live Store and PitStore do: history() concatenates it, and
        its object dtype then carries into the result exactly as in today's replay."""
        b = self._bounds(key)
        return _empty() if b is None or min(b) == 0 else self.data.series[key].iloc[:min(b)]


class AsOf:
    """The data parts of a strategy's View for one session; nothing in it reaches past `asof`."""

    def __init__(self, feed: "Feed", asof: str):
        self.feed, self.asof = feed, asof
        self.store = AsOfStore(feed.data, asof)

    def members(self) -> dict[str, set[str]]:
        return self.feed.data.members(self.asof)

    def panels(self) -> tuple[pd.DataFrame, pd.DataFrame]:
        adj, value = self.feed.data.panels()
        n = int(adj.index.searchsorted(pd.Timestamp(self.asof), side="right"))
        return adj.iloc[:n], value.iloc[:n]

    def bench_close(self) -> float | None:
        return self.feed.bench_close(self.asof)

    def index_closes(self) -> pd.Series:
        s = self.feed.index_close
        return s.iloc[:int(s.index.searchsorted(pd.Timestamp(self.asof), side="right"))]


class Feed:
    """Built once per run from PitData; `at(asof)` hands out the as-of view for a session."""

    def __init__(self, data: PitData):
        self.data = data
        idx = data.index
        self.index_close = pd.Series(idx.Close.to_numpy(float), index=pd.DatetimeIndex(idx.Date))  # as targets.Targets reads it
        known = idx.Close.notna().to_numpy()
        self._sessions = idx.Date.to_numpy(str)[known]
        self._bench = dict(zip(self._sessions.tolist(), idx.Close.to_numpy(float)[known].tolist(), strict=True))

    @classmethod
    def from_pit(cls, data: PitData) -> "Feed":
        return cls(data)

    def sessions_with_bench(self) -> np.ndarray:
        """Dates (ISO text, ascending) on which the benchmark has a close."""
        return self._sessions

    def at(self, asof: str) -> AsOf:
        return AsOf(self, asof)

    def open(self, t: str, day: str) -> float | None:
        """Raw Open of `t` on `day`, None when it has no row that day."""
        return self.data.open_price(t, day)

    def last_date(self, t: str) -> str | None:
        return self.data.last_date(t)

    def last_close(self, t: str) -> float:
        return self.data.last_close(t)

    def bench_close(self, day: str) -> float | None:
        return self._bench.get(day)

    def data_hash(self) -> str:
        return self.data.data_hash()
