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
from portfolio.core.events import Event
from portfolio.core.lots import Lot, anniversary


@dataclass(frozen=True)
class LotView:
    qty: int
    price: float
    acquired: str
    long_from: str  # the first day a sale of this lot counts as long term (the day after its 12-month anniversary)


@dataclass(frozen=True)
class Holding:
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


def _lot(lot: Lot) -> LotView:
    end = anniversary(date.fromisoformat(lot.acquired))
    return LotView(lot.qty, lot.price, lot.acquired, date.fromordinal(end.toordinal() + 1).isoformat())


def _holding(t: str, part: str, p: Position, asof: str, close: float | None) -> Holding:
    price = close if close is not None else p.avg
    value = p.qty * price
    cost = p.qty * p.avg
    days = (date.fromisoformat(asof) - date.fromisoformat(p.opened)).days if p.opened != "UNKNOWN" else None
    return Holding(t, part, p.qty, p.avg, p.opened, days, tuple(_lot(lot) for lot in p.lots), close, value, value - cost,
                   (price / p.avg - 1) if p.avg else None, p.entry_source)


@dataclass(frozen=True)
class PortfolioView:
    asof: str
    cash: float
    _holdings: Mapping[str, Holding]
    _own: Mapping[str, Holding]
    twr_index: float | None
    peak_index: float | None
    _realised: tuple[tuple[str, str, float, float], ...]  # (sell day, part, pnl, sell charges)
    _intents: tuple[Event, ...]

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
        """The strategy part's realised P&L after charges, of sales on or after since."""
        return float(sum(p for d, part, p, _ in self._realised if part == "strategy" and (since is None or d >= since)))

    def fees(self, since: str | None = None) -> float:
        """Sell-side charges of the strategy part's sales on or after since (buy charges are inside each lot's cost)."""
        return float(sum(f for d, part, _, f in self._realised if part == "strategy" and (since is None or d >= since)))

    def exposure_by(self, bucket_of: Mapping[str, str]) -> dict[str, float]:
        """Share of NAV held in each bucket (tickers bucket_of does not name go under "")."""
        nav = self.nav
        out: dict[str, float] = {}
        for t, h in self._holdings.items():
            b = bucket_of.get(t, "")
            out[b] = out.get(b, 0.0) + (h.value / nav if nav else 0.0)
        return out

    def open_orders(self) -> list[Event]:
        return list(self._intents)

    def cash_after_orders(self, price: Callable[[str], float]) -> float:
        """Cash less what the open buy intents of the strategy part would cost at price(ticker), plus what the sells would bring."""
        delta = sum(int(e.get("qty")) * price(e.get("ticker")) * (-1 if e.get("side") == "BUY" else 1)
                    for e in self._intents if e.part == "strategy")
        return self.cash + delta


def view_of(book: Book, asof: str, closes: Mapping[str, float], valuations: Sequence[Mapping] = ()) -> PortfolioView:
    """The view of book on asof at closes (ticker -> close; a missing close values the holding at its average cost).
    valuations: the strategy's NAV rows so far (each with twr_index), for the index and its peak."""
    held = {t: _holding(t, "strategy", p, asof, closes.get(t)) for t, p in sorted(book.positions("strategy").items())}
    own = {t: _holding(t, "own", p, asof, closes.get(t)) for t, p in sorted(book.positions("own").items())}
    twr = [float(v["twr_index"]) for v in valuations]
    realised = tuple((pc.sell_day, pc.part, pc.pnl, pc.sell_cps * pc.qty) for pc in book.pieces)
    return PortfolioView(asof, book.cash, MappingProxyType(held), MappingProxyType(own), twr[-1] if twr else None, max(twr) if twr else None, realised,
                         tuple(e for e in book.open_intents(asof) if e.part == "strategy"))
