"""The market data store as the portfolio's source of corporate actions and prices (the only module here that imports
marketdata). Raw prices and raw share ratios, because the live record holds the shares the broker holds.

- `actions`: each split, bonus, demerger and dividend with its ex-date in (after, upto] for the tickers named, as events with source
  STORE_ACTION and the key `ACT-<ticker>-<ex_date>-<kind>`, so a sync that sees one twice adds it once. A split or bonus
  carries the ex-date's close (else the last one before it), at which a fraction of a share is paid in cash.
- `closes`, `day_bar`: the day's close, and its (low, high, close), for valuation and for pricing a missed buy.
- `is_trading_day`, `symbols`, `price_range`: the NSE calendar, the stock symbols the store knows (to read a broker symbol) and a
  stock's prices since a day (to check a seed row).
- `open_market`, `reading`: the store opened read-only as marketdata's own config says, and its update holding it turned
  into this package's Gate.

Only marketdata.api is imported (ADR 0011; tests/portfolio/test_boundary.py checks it).
"""

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import date, timedelta
from typing import TYPE_CHECKING

from portfolio.core.events import Event
from portfolio.errors import Gate

if TYPE_CHECKING:
    from marketdata.api import MarketData


def open_market() -> "MarketData":
    """The market data store (marketdata.api.MarketData), read-only; the caller closes it. No store yet is portfolio.errors.Gate (exit 3:
    run the market data backfill first); its update holding the store past the reader's wait is Gate too (the next try reads)."""
    from marketdata.api import MarketData  # here, so importing the portfolio does not load DuckDB

    try:
        return MarketData.open()
    except FileNotFoundError as e:  # with marketdata's config loaded, only the store file can be missing
        raise Gate(f"no market data store yet ({e}); run python -m marketdata backfill first") from None


@contextmanager
def reading() -> Iterator[None]:
    """Turn marketdata's Busy (its update holds the store) into portfolio.errors.Gate for the block."""
    from marketdata.api import Busy

    try:
        yield
    except Busy as e:
        raise Gate(f"the market data update holds the store: {e}; the next try reads it") from None


KINDS = {"split": "Split", "bonus": "Bonus", "dividend": "Dividend", "demerger": "Demerger"}
ORDER = {"Dividend": 0, "Demerger": 1, "Split": 2, "Bonus": 3}
LOOKBACK_DAYS = 30


class StoreActions:
    def __init__(self, md, portfolio: str = "live"):
        """md: a marketdata.api.MarketData (or a view of it) the caller opened and closes."""
        self.md, self.portfolio = md, portfolio

    def actions(self, tickers: Iterable[str], after: str, upto: str) -> list[Event]:
        """Asked one ticker at a time, so each event names the ticker the book holds even when the store knows the stock by a
        newer name. On one ex-date a dividend comes before a split or bonus (its amount is per share before them)."""
        events = []
        for ticker in sorted(set(tickers)):
            frame = self.md.actions([ticker], start=after, end=upto, basis="raw")
            for r in frame[frame.ex_date > after].itertuples(index=False):
                kind = KINDS[r.kind]
                if kind == "Dividend":
                    payload = {"ticker": ticker, "perShare": float(r.amount)}
                else:
                    payload = {"ticker": ticker, "ratio": float(r.ratio)}
                    close = self._close_by(ticker, r.ex_date)
                    if kind == "Demerger":  # what left each share, at the last close before it
                        before = self._close_by(ticker, (date.fromisoformat(r.ex_date) - timedelta(days=1)).isoformat())
                        payload["valuePerShare"] = (before or 0.0) * (1 - 1 / float(r.ratio))
                    elif close:
                        payload["close"] = close
                events.append(Event(self.portfolio, "strategy", r.ex_date, kind, f"ACT-{ticker}-{r.ex_date}-{r.kind}", payload, "STORE_ACTION"))
        return sorted(events, key=lambda e: (e.day, e.get("ticker"), ORDER[e.kind]))

    def _close_by(self, ticker: str, day: str) -> float | None:
        """The last raw close on or before day within LOOKBACK_DAYS (the ex-date's own when the store has it), at which a fraction
        of a share is paid; None when the stock has no bar in that window (the fraction is then flagged, not paid)."""
        start = (date.fromisoformat(day) - timedelta(days=LOOKBACK_DAYS)).isoformat()
        bars = self.md.bars([ticker], start=start, end=day, adjust="raw")
        return float(bars.close.iloc[-1]) if len(bars) else None

    def stored_through(self) -> str | None:
        """The newest session the store has: after an absence it can be far behind the day of the sync."""
        return self.md.date

    def is_trading_day(self, day: str) -> bool:
        return bool(self.md.calendar().is_trading_day(day))

    def is_special_day(self, day: str) -> bool:
        """Whether day has a special session (Muhurat, a weekend session) whose hours may differ from a normal day's."""
        return bool(self.md.calendar().is_special_day(day))

    def next_trading_day(self, day: str) -> str:
        """The first full trading day after day: a weekday that is not a special session. A special session (Muhurat, an hour
        on Diwali, or a weekend session) is not the one more trading day a stock that left the buy list keeps: core.routing."""
        d = date.fromisoformat(day) + timedelta(days=1)
        while d.weekday() >= 5 or self.is_special_day(d.isoformat()) or not self.is_trading_day(d.isoformat()):
            d += timedelta(days=1)
        return d.isoformat()

    def symbols(self) -> frozenset[str]:
        return frozenset(self.md.instruments("equity").symbol)

    def trades(self, ticker: str, day: str) -> bool:
        """Whether the store has a price of ticker in the LOOKBACK_DAYS up to day."""
        return self._close_by(ticker, day) is not None

    def price_range(self, ticker: str, start: str, end: str) -> tuple[float, float] | None:
        """(lowest, highest) price of ticker over the sessions from start to end, both as traded and split-adjusted (a cost from before a
        split may be written either way); None when the store has no price of it by start (LOOKBACK_DAYS), so the range would miss some."""
        if self._close_by(ticker, start) is None:
            return None
        since = (date.fromisoformat(start) - timedelta(days=LOOKBACK_DAYS)).isoformat()
        frames = [self.md.bars([ticker], start=since, end=end, adjust=how) for how in ("raw", "splits")]
        return min(float(f.low.min()) for f in frames), max(float(f.high.max()) for f in frames)

    def close_on(self, ticker: str, day: str) -> float | None:
        """The last raw close of ticker on or before day (within the look-back), or None."""
        return self._close_by(ticker, day)

    def closes(self, tickers: Iterable[str], day: str) -> dict[str, float]:
        """ticker -> its raw close on day (a ticker that did not trade that day is left out)."""
        names = sorted(set(tickers))
        if not names:
            return {}
        bars = self.md.bars(names, start=day, end=day, adjust="raw")
        return {r.symbol: float(r.close) for r in bars.itertuples(index=False)}

    def open_on(self, ticker: str, day: str) -> float | None:
        """The open of ticker on day as known on day (no later adjustment applies to it), None when it has no bar that day (a
        simulated fill is then skipped with a warning)."""
        df = self.md.as_of(day).frame_compat(ticker, day)
        return float(df.Open.iloc[-1]) if len(df) and df.Date.iloc[-1] == day else None

    def day_bar(self, ticker: str, day: str) -> tuple[float, float, float] | None:
        """(low, high, close) of ticker on day, raw, or None when it has no bar that day."""
        bars = self.md.bars([ticker], start=day, end=day, adjust="raw")
        if bars.empty:
            return None
        r = bars.iloc[0]
        return float(r.low), float(r.high), float(r.close)
