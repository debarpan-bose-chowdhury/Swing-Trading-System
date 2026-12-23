"""What a strategy reads of its portfolio: a frozen, read-only snapshot of one day.

Holdings of the strategy part (quantity, the running average cost and holding start every rule used before, the lots with their
own dates, value and unrealised P&L at the day's close), cash, NAV and the time-weighted index, realised P&L and fees, exposure by
bucket, the open orders (intents) and the cash they would leave, and Deba's own part, shown but never in NAV.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from types import MappingProxyType

from portfolio.core.book import Book, Position
from portfolio.core.lots import Lot, anniversary


@dataclass(frozen=True)
class LotView:
    qty: int
    price: float
    cps: float  # buy charges per share
    acquired: str
    long_from: str  # the first day a sale of this lot counts as long term (the day after its 12-month anniversary)
    unrealised: float | None  # at the day's close, after this lot's buy charges (None without a close)


@dataclass(frozen=True)
class Holding:
    """One holding at the day's close. avg_cost, value and unrealised are as the broker shows them: the running average without
    charges; each lot's unrealised counts its buy charges (what a sale today would realise before sell charges). priced says
    where the price came from: close, last (the last known close), broker (Angel One's last price, for what the store does not
    hold) or cost (no price known: valued at the average cost). A short (qty below 0) has a value below 0."""

    ticker: str
    part: str
    qty: int
    avg_cost: float
    opened: str
    days_held: int | None  # None for a holding started on an unknown day
    lots: tuple[LotView, ...]
    close: float | None
    value: float
    unrealised: float
    unrealised_pct: float | None
    source: str
    priced: str


@dataclass(frozen=True)
class OpenOrder:
    """An intent of the strategy part with the shares its fills have not yet covered."""

    key: str
    ticker: str
    side: str
    qty: int
    execution_date: str
    expires: str
    reason: str


def _lot(lot: Lot, close: float | None, short: bool = False) -> LotView:
    """A short lot (a sale that opened a short) gains as the price falls."""
    end = anniversary(date.fromisoformat(lot.acquired))
    unrealised = None if close is None else lot.qty * (lot.price - close - lot.cps) if short else lot.qty * (close - lot.price - lot.cps)
    return LotView(lot.qty, lot.price, lot.cps, lot.acquired, date.fromordinal(end.toordinal() + 1).isoformat(), unrealised)


def _holding(t: str, part: str, p: Position, asof: str, close: float | None, last: float | None, broker: float | None = None) -> Holding:
    """A short position (qty below 0) is valued below 0 and gains as the price falls."""
    price, priced = ((close, "close") if close is not None else (last, "last") if last is not None
                     else (broker, "broker") if broker is not None else (p.avg, "cost"))
    value = p.qty * price
    cost = p.qty * p.avg
    days = (date.fromisoformat(asof) - date.fromisoformat(p.opened)).days if p.opened != "UNKNOWN" else None
    pct = None if not p.avg else (1 - price / p.avg) if p.qty < 0 else (price / p.avg - 1)
    marked = close if close is not None else last if last is not None else broker
    return Holding(t, part, p.qty, p.avg, p.opened, days, tuple(_lot(lot, marked, p.qty < 0) for lot in p.lots),
                   close, value, value - cost, pct, p.entry_source, priced)


@dataclass(frozen=True)
class PortfolioView:
    asof: str
    cash: float
    _holdings: Mapping[str, Holding]
    _own: Mapping[str, Holding]
    twr_index: float | None
    peak_index: float | None
    _realised: tuple[tuple[str, str, float, float], ...]  # (sell day, part, pnl, both sides' charges)
    _orders: tuple[OpenOrder, ...]

    def holdings(self) -> dict[str, Holding]:
        return dict(self._holdings)

    def own_holdings(self) -> dict[str, Holding]:
        """Deba's own part: never in NAV, never sold by a strategy."""
        return dict(self._own)

    @property
    def positions_value(self) -> float:
        return float(sum(h.value for h in self._holdings.values()))

    @property
    def nav(self) -> float:
        return self.positions_value + self.cash

    @property
    def drawdown_from_peak(self) -> float | None:
        if self.twr_index is None or not self.peak_index:
            return None
        return self.twr_index / self.peak_index - 1

    def realised_pnl(self, since: str | None = None) -> float:
        """The strategy part's realised P&L after both sides' charges, of sales on or after since."""
        return float(sum(p for d, part, p, _ in self._realised if part == "strategy" and (since is None or d >= since)))

    def fees(self, since: str | None = None) -> float:
        """Buy and sell charges of the shares the strategy part sold on or after since."""
        return float(sum(f for d, part, _, f in self._realised if part == "strategy" and (since is None or d >= since)))

    def exposure_by(self, bucket_of: Mapping[str, str]) -> dict[str, float]:
        """Share of NAV held in each bucket (tickers bucket_of does not name go under "")."""
        nav = self.nav
        out: dict[str, float] = {}
        for t, h in self._holdings.items():
            b = bucket_of.get(t, "")
            out[b] = out.get(b, 0.0) + (h.value / nav if nav else 0.0)
        return out

    def open_orders(self) -> list[OpenOrder]:
        return list(self._orders)

    def cash_after_orders(self, price: Callable[[str], float], charges: Callable[[str, float], float] = lambda side, notional: 0.0) -> float:
        """Cash after the open orders fill at price(ticker): buys cost their value and charges(side, value), sells bring their value
        less charges."""
        out = self.cash
        for o in self._orders:
            value = o.qty * price(o.ticker)
            out += -(value + charges("BUY", value)) if o.side == "BUY" else value - charges("SELL", value)
        return out


def view_of(book: Book, asof: str, closes: Mapping[str, float], valuations: Sequence[Mapping] = (),
            last: Mapping[str, float] | None = None, broker: Mapping[str, float] | None = None) -> PortfolioView:
    """The view of book on asof at closes (ticker -> close); a holding without a close is valued at last (ticker -> its last known
    close), else at broker (ticker -> Angel One's last price: a stock the store does not have, such as one listed only on BSE, or
    a contract), else at its average cost. valuations: the strategy's NAV rows so far (each with twr_index), for the index and its peak.
    RuntimeError while the book has unsettled fills (cash moved, positions not yet)."""
    if book.pending:
        raise RuntimeError("view_of between sessions only: the book has unsettled fills")
    last, broker = last or {}, broker or {}
    held = {t: _holding(t, "strategy", p, asof, closes.get(t), last.get(t), broker.get(t)) for t, p in sorted(book.positions("strategy").items())}
    own = {t: _holding(t, "own", p, asof, closes.get(t), last.get(t), broker.get(t)) for t, p in sorted(book.positions("own").items())}
    twr = [float(v["twr_index"]) for v in valuations]
    realised = tuple((pc.closed_day, pc.part, pc.pnl, (pc.buy_cps + pc.sell_cps) * pc.qty) for pc in book.pieces)
    orders = tuple(OpenOrder(e.key, e.get("ticker"), e.get("side"), book.intent_left[e.key], e.get("executionDate"), e.get("expires"),
                             str(e.get("reason", ""))) for e in book.open_intents(asof) if e.part == "strategy")
    return PortfolioView(asof, book.cash, MappingProxyType(held), MappingProxyType(own), twr[-1] if twr else None, max(twr) if twr else None,
                         realised, orders)
