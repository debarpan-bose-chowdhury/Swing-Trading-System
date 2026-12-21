"""The market data store as the portfolio's source of corporate actions and prices (the only module here that imports
marketdata). Raw prices and raw share ratios, because the live record holds the shares the broker holds.

- `actions`: each split, bonus and dividend with its ex-date in (after, upto] for the tickers named, as events with source
  STORE_ACTION and the key `ACT-<ticker>-<ex_date>-<kind>`, so a sync that sees one twice adds it once. A split or bonus
  carries the ex-date's close, at which a fraction of a share is paid in cash.
- `closes`, `day_bar`: the day's close, and its (low, high, close), for valuation and for pricing a missed buy.
"""

from collections.abc import Iterable

from portfolio.core.events import Event

KINDS = {"split": "Split", "bonus": "Bonus", "dividend": "Dividend"}


class StoreActions:
    def __init__(self, md, portfolio: str = "live"):
        """md: a marketdata.api.MarketData (or a view of it) the caller opened and closes."""
        self.md, self.portfolio = md, portfolio

    def actions(self, tickers: Iterable[str], after: str, upto: str) -> list[Event]:
        names = sorted(set(tickers))
        if not names:
            return []
        frame = self.md.actions(names, start=after, end=upto, basis="raw")
        frame = frame[frame.ex_date > after]
        closes = self._closes_on(frame)
        events = []
        for r in frame.itertuples(index=False):
            kind = KINDS[r.kind]
            payload = {"ticker": r.symbol, "perShare": float(r.amount)} if kind == "Dividend" else {"ticker": r.symbol, "ratio": float(r.ratio)}
            close = closes.get((r.symbol, r.ex_date))
            if kind != "Dividend" and close:
                payload["close"] = close
            events.append(Event(self.portfolio, "strategy", r.ex_date, kind, f"ACT-{r.symbol}-{r.ex_date}-{r.kind}", payload, "STORE_ACTION"))
        return sorted(events, key=lambda e: (e.day, e.get("ticker"), e.kind))

    def _closes_on(self, frame) -> dict[tuple[str, str], float]:
        wanted = frame[frame.kind != "dividend"]
        if wanted.empty:
            return {}
        bars = self.md.bars(sorted(set(wanted.symbol)), start=wanted.ex_date.min(), end=wanted.ex_date.max(), adjust="raw")
        return {(r.symbol, r.date): float(r.close) for r in bars.itertuples(index=False)}

    def closes(self, tickers: Iterable[str], day: str) -> dict[str, float]:
        """ticker -> its raw close on day (a ticker that did not trade that day is left out)."""
        names = sorted(set(tickers))
        if not names:
            return {}
        bars = self.md.bars(names, start=day, end=day, adjust="raw")
        return {r.symbol: float(r.close) for r in bars.itertuples(index=False)}

    def day_bar(self, ticker: str, day: str) -> tuple[float, float, float] | None:
        """(low, high, close) of ticker on day, raw, or None when it has no bar that day."""
        bars = self.md.bars([ticker], start=day, end=day, adjust="raw")
        if bars.empty:
            return None
        r = bars.iloc[0]
        return float(r.low), float(r.high), float(r.close)
