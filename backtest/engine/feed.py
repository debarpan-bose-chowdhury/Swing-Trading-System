"""Point-in-time market data for the engine: the in-memory PitData behind O(1) per-day lookups and an as-of view of one session
whose reads are `iloc` slices of the stored frames (no copies), cut so that no row after the session is visible."""

import math

import numpy as np
import pandas as pd

from backtest.pit import PitData

OHLCV = ("Open", "High", "Low", "Close", "Volume")


class AsOf:
    """The data parts of a strategy's View for one session; nothing in it reaches past `asof`."""

    def __init__(self, feed: "Feed", asof: str):
        self._feed, self.asof = feed, asof
        self.data = feed.data  # the run's PitData: a reader cuts it at asof (backtest.engine.sdk_strategy.PitMarket)

    def members(self) -> dict[str, set[str]]:
        return self._feed.data.members(self.asof)

    def panels(self) -> tuple[pd.DataFrame, pd.DataFrame]:
        adj, value = self._feed.data.panels()
        n = int(adj.index.searchsorted(pd.Timestamp(self.asof), side="right"))
        return adj.iloc[:n], value.iloc[:n]

    def bench_close(self) -> float | None:
        return self._feed.bench_close(self.asof)

    def index_closes(self) -> pd.Series:
        s = self._feed.index_close
        return s.iloc[:int(s.index.searchsorted(pd.Timestamp(self.asof), side="right"))]


class Feed:
    """Built once per run from PitData; `at(asof)` hands out the as-of view for a session."""

    def __init__(self, data: PitData):
        self.data = data
        self.carried: set[str] = set()  # trading days whose benchmark close is the previous one carried forward (carry_bench)
        self._ohlcv: dict[str, dict[str, np.ndarray]] = {}  # ticker -> raw OHLCV arrays, built on first use (realism models, risk facts)
        self._index()

    def _index(self) -> None:
        idx = self.data.index
        self.index_close = pd.Series(idx.Close.to_numpy(float), index=pd.DatetimeIndex(idx.Date))  # the regime history's input
        known = idx.Close.notna().to_numpy()
        self._sessions = idx.Date.to_numpy(str)[known]
        self._bench = dict(zip(self._sessions.tolist(), idx.Close.to_numpy(float)[known].tolist(), strict=True))

    def carry_bench(self, days: list[str]) -> None:
        """Give each of `days` (trading days the benchmark index has no close for) a row that carries the previous available close
        forward: Open, High, Low and Close are that close, AdjClose is copied, Volume is 0. The rows go into data.index itself, so
        bench_close, the strategy's index_closes (its regime), the recorded NAV rows and everything that reads the run's index later
        see the same carried value. The days are remembered in `carried` (warm-up days too; the loop raises BENCH_GAP:<date> on each
        that is a session)."""
        days = sorted(set(days) - self.carried)
        if not days:
            return
        idx = self.data.index
        known = idx[idx.Close.notna()]
        at = np.searchsorted(known.Date.to_numpy(str), days, side="left")
        if not at.all():
            raise ValueError(f"no benchmark close before {days[int(np.argmin(at))]} to carry forward")
        rows = known.iloc[at - 1].copy()
        rows["Date"] = days
        for c in ("Open", "High", "Low"):
            if c in rows.columns:
                rows[c] = rows.Close
        if "Volume" in rows.columns:
            rows["Volume"] = 0
        keep = idx[~idx.Date.isin(days)]
        self.data.index = pd.concat([keep, rows]).sort_values("Date", kind="stable").reset_index(drop=True)
        self.carried |= set(days)
        self._index()

    def sessions_with_bench(self) -> np.ndarray:
        """Dates (ISO text, ascending) on which the benchmark has a close."""
        return self._sessions

    def at(self, asof: str) -> AsOf:
        return AsOf(self, asof)

    def open(self, t: str, day: str) -> float | None:
        """Raw Open of `t` on `day`, None when it has no row that day."""
        return self.data.open_price(t, day)

    def ohlcv(self, t: str) -> dict[str, np.ndarray] | None:
        """t's raw Open, High, Low, Close and Volume, and Value (PitData.traded_value), over its whole series (NaN for a missing
        value), built once and cached; None for a ticker with no series. Read-only: callers slice up to their session (no look-ahead is their job)."""
        return self._arrays(t)

    def _arrays(self, t: str) -> dict[str, np.ndarray] | None:
        a = self._ohlcv.get(t)
        if a is None and t in self.data.dates:
            df = self.data.series[t]
            a = {c: df[c].to_numpy(dtype=float, na_value=np.nan) for c in OHLCV}
            a["Value"] = self.data.traded_value(t)
            self._ohlcv[t] = a
        return a

    def bar(self, t: str, day: str) -> dict[str, float] | None:
        """Raw Open, High, Low, Close and Volume of `t` on `day`, None when it has no row that day."""
        a = self._arrays(t)
        i = self.data.cut(t, day) if a is not None else 0
        if not i or self.data.dates[t][i - 1] != day:
            return None
        return {c: float(a[c][i - 1]) for c in OHLCV}

    def prev_close(self, t: str, day: str) -> float | None:
        """Raw Close of `t`'s last row strictly before `day`, None when there is none."""
        a = self._arrays(t)
        i = int(np.searchsorted(self.data.dates[t], day, side="left")) if a is not None else 0
        return float(a["Close"][i - 1]) if i else None

    def adv_value(self, t: str, day: str, n: int = 20) -> float:
        """Mean traded value (PitData.traded_value) over `t`'s last n rows strictly before `day` (no look-ahead: `day`'s own bar is
        not known at its open); rows without a value are left out. NaN when there is no such row."""
        a = self._arrays(t)
        i = int(np.searchsorted(self.data.dates[t], day, side="left")) if a is not None else 0
        if not i:
            return math.nan
        v = a["Value"][max(0, i - n):i]
        v = v[np.isfinite(v)]
        return float(v.mean()) if len(v) else math.nan

    def has_row(self, t: str, day: str) -> bool:
        """Whether `t` has a row dated `day` (reads nothing after `day`)."""
        dates = self.data.dates.get(t)
        if dates is None:
            return False
        i = int(np.searchsorted(dates, day, side="right"))
        return bool(i and dates[i - 1] == day)

    def last_date(self, t: str) -> str | None:
        return self.data.last_date(t)

    def last_close(self, t: str) -> float:
        return self.data.last_close(t)

    def bench_close(self, day: str) -> float | None:
        return self._bench.get(day)

    def data_hash(self) -> str:
        return self.data.data_hash()
