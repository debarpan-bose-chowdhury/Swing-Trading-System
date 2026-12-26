"""The Strategy SDK's market-data port for one day of the daily run (design 6.7): the market data store as of the run day, read in
bulk and kept for the day, so the live, shadow and paper strategies share one data load.

What it gives is what a backtest's port gives (backtest.engine.sdk_strategy.PitMarket), so a strategy decides alike in both:
- prices: open, high, low, close split-adjusted; adj_close total-adjusted (dividends too); volume split-adjusted and rounded to
  whole shares; value = close x volume (the traded value the backtest's point-in-time data builds), the raw ones for a stock with
  a demerger, which lowers the earlier closes and not the volumes (N11);
- each stock's own bars with those six fields;
- one index, NIFTY 50 (the benchmark a backtest loads; another name is refused, so a strategy never reads an index live that its
  backtests could not), its rows without a close left out, and each run of at most INDEX_MAX_GAP trading days without a row
  given the previous close, as a backtest's clock carries them (backtest.engine.clock); a longer run stays a gap, as in a backtest
  that starts after it;
- every panel's rows are the calendar's sessions in the span, as a backtest's panels have every session (NaN where a stock has
  no bar);
- one universe, cap_buckets with no rules: the live cap buckets of the run day (bucket -> symbols), as the backtest's size groups.

Every read ends at the run day: the SDK's context asks for no later row, and the port itself refuses a read past it
(LookaheadRefused), as the backtest's port does, so a strategy that calls the port directly cannot read a later day in a replay of
an earlier one. A stock asked for from an earlier start than it was loaded from is read again from that start; the rest of the
day's reads come from what was loaded.

Where it differs from a backtest on purpose: the universe is the run day's live cap buckets (the backtest's are point in time,
which on the run day are the same names for a store that is up to date); panel(tickers=None) gives the universe's members (the
backtest gives every series it loaded, which is its universe's history); symbols() is every stock the store lists."""

from collections.abc import Mapping, Sequence
from datetime import date

import numpy as np
import pandas as pd

from strategy_sdk.core.errors import LookaheadRefused

FIELDS = ("open", "high", "low", "close", "volume", "adj_close")
INDEX_NAME = "NIFTY 50"
INDEX_MAX_GAP = 5  # the backtest's BENCHMARK_MAX_GAP (backtest.data): tests/app/test_live_market_port.py checks they agree
UNIVERSE_KIND = "cap_buckets"
_EMPTY = pd.DataFrame({f: pd.Series(dtype=float) for f in (*FIELDS, "value")}, index=pd.Index([], dtype=object))


class LiveMarket:
    """The SDK's MarketPort over the market data store (a marketdata.api.MarketData) as of day; buckets: bucket -> symbols of the
    day's live cap buckets (app.shared.market.bucket_symbols)."""

    def __init__(self, md, day: str, buckets: Mapping[str, Sequence[str]], cal) -> None:  # noqa: ANN001 - MarketData, its Calendar
        self.view, self.day, self.cal = md.as_of(day), day, cal
        self.buckets = {b: sorted(set(ts)) for b, ts in buckets.items()}
        self._frames: dict[str, pd.DataFrame] = {}
        self._from: dict[str, str | None] = {}  # the start each stock was loaded from (None: its first bar)
        self._symbols: set[str] | None = None
        self._index: pd.Series | None = None
        self.carried: list[str] = []  # the index's carried days (the run reports them, as a backtest's BENCH_GAP)
        self.loads = 0  # bulk reads made (the speed budget's count)

    def _until(self, end: str, what: str) -> None:
        if str(end) > self.day:
            raise LookaheadRefused(f"{what}: asked up to {end}, after the run day {self.day}")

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
        acts = self.view.actions(need, start)
        demerged = sorted(set(acts.symbol[acts.kind == "demerger"]))
        raw = self.view.bars(demerged, start, self.day, adjust="raw") if demerged else None
        for t, rows in split.groupby("symbol", sort=False):
            days = pd.Index(rows.date.to_numpy(str), dtype=object)
            adj = total[t].reindex(days).to_numpy(float) if t in total.columns else np.full(len(days), np.nan)
            self._frames[t] = pd.DataFrame({"open": rows.open.to_numpy(float), "high": rows.high.to_numpy(float),
                                            "low": rows.low.to_numpy(float), "close": rows.close.to_numpy(float),
                                            "volume": np.rint(rows.volume.to_numpy(float)), "adj_close": adj}, index=days)
            own = raw[raw.symbol == t] if t in demerged else self._frames[t]
            self._frames[t]["value"] = own.close.to_numpy(float) * own.volume.to_numpy(float)
        for t in need:
            self._frames.setdefault(t, _EMPTY)
            self._from[t] = start

    @staticmethod
    def _span(frame: pd.DataFrame, start: str | None, end: str) -> pd.DataFrame:
        days = frame.index.to_numpy(str)
        lo = 0 if start is None else int(days.searchsorted(start, side="left"))
        return frame.iloc[lo:int(days.searchsorted(end, side="right"))]

    def _sessions(self, start: str | None, end: str, frames: list[pd.DataFrame]) -> list[str]:
        """The calendar's sessions from start (None: the first bar of the frames) through end."""
        firsts = [f.index[0] for f in frames if len(f)]
        lo = start or (min(firsts) if firsts else end)
        return [d.isoformat() for d in self.cal.days(date.fromisoformat(lo), date.fromisoformat(end))]

    def panel(self, field_name: str, tickers: Sequence[str] | None, start: str | None, end: str) -> pd.DataFrame:
        if field_name not in FIELDS and field_name != "value":
            raise ValueError(f"no field {field_name!r}: {', '.join([*FIELDS, 'value'])}")
        self._until(end, f"panel {field_name}")
        names = list(tickers) if tickers is not None else sorted({t for ts in self.buckets.values() for t in ts})
        self._load(names, start)
        frames = [self._span(self._frames[t], start, end) for t in names]
        days = pd.Index(self._sessions(start, end, frames), dtype=object)
        cols = {t: f[field_name].reindex(days) for t, f in zip(names, frames, strict=True)}
        return pd.DataFrame(cols, index=days, columns=names, dtype=float)

    def bars(self, ticker: str, start: str | None, end: str) -> pd.DataFrame:
        self._until(end, f"bars {ticker}")
        self._load([ticker], start)
        return self._span(self._frames[ticker], start, end)[list(FIELDS)].copy()

    def index_closes(self, name: str, start: str | None, end: str) -> pd.Series:
        if name != INDEX_NAME:
            raise ValueError(f"index {name!r}: the daily run gives only {INDEX_NAME!r}, as a backtest does")
        self._until(end, f"index {name}")
        s = self._carried_index(name)
        days = s.index.to_numpy(str)
        lo = 0 if start is None else int(days.searchsorted(start, side="left"))
        return s.iloc[lo:int(days.searchsorted(end, side="right"))].copy()

    def _carried_index(self, name: str) -> pd.Series:
        """The index's closes through the day, rows without a close left out, short gaps carried (the module text)."""
        if self._index is None:
            df = self.view.index(name, None, self.day)
            df = df[df.close.notna()]
            s = pd.Series(df.close.to_numpy(float), index=pd.Index(df.date.to_numpy(str), dtype=object), name=name)
            carry = []
            if len(s):
                have = set(s.index)
                run: list[str] = []
                for d in [*self._sessions(s.index[0], self.day, []), None]:
                    if d is not None and d not in have:
                        run.append(d)
                        continue
                    if 0 < len(run) <= INDEX_MAX_GAP:
                        carry += run
                    run = []
            if carry:
                filled = s.reindex(sorted(set(s.index) | set(carry))).ffill()
                s = pd.Series(filled.to_numpy(float), index=pd.Index(filled.index, dtype=object), name=name)
            self._index, self.carried = s, carry
        return self._index

    def universe(self, kind: str, rules: Mapping, day: str) -> dict[str, list[str]]:
        if kind != UNIVERSE_KIND or rules or day != self.day:
            raise ValueError(f"universe {kind!r} with rules {dict(rules or {})!r} on {day}: the daily run builds only {UNIVERSE_KIND!r} "
                             f"with no rules, on its own day {self.day} (as a backtest builds its size groups)")
        return {b: list(ts) for b, ts in self.buckets.items()}

    def first_day(self) -> str | None:
        """The store's first day of prices: its benchmark's first close (the store holds the index from its first day)."""
        s = self._carried_index(INDEX_NAME)
        return str(s.index[0]) if len(s) else None

    def symbols(self) -> set[str]:
        if self._symbols is None:
            self._symbols = set(self.view.instruments("equity").symbol)
        return self._symbols
