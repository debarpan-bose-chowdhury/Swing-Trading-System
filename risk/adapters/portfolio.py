"""The portfolio record, read-only through portfolio.api: one portfolio's strategy part on one session (NAV, cash, holdings and
the time-weighted index), its own part's tickers, and the record's cost model as a ChargeModel.

The NAV and the index are the strategy part's only: the own part is never in NAV (portfolio.core.view) and the record's Valued
rows are the strategy part's NAV (app.adapters.record.record_signal). The session's own index point is not in the record yet (the
live run writes it after the review), so it is computed here with the portfolio core's rule (nav_row, flow_between): the drawdown
and volatility caps see today's close, as the old ladder did. The book is replayed once per Record (the first call that needs
it), and the view is built from that book with the portfolio core's view rule (view_of), so one facts_for replays it once."""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from portfolio.api import Book, charges, open_portfolio
from portfolio.core.valuation import flow_between, nav_row
from portfolio.core.view import view_of


@dataclass(frozen=True)
class StrategyPart:
    """One portfolio's strategy part on asof: NAV (positions at the session's closes, else the last close, else cost, plus cash),
    cash, quantity and the price NAV values it at by ticker, the own part's tickers, and the index ((ISO date, value), ascending, ending on asof)."""

    nav: float
    cash: float
    qty: Mapping[str, int]
    mark: Mapping[str, float]
    own: frozenset[str]
    twr: tuple[tuple[str, float], ...]


class Record:
    """One portfolio of the record at home (default: the portfolio's configured home), opened read-only; its book is read once,
    when first needed (a Record lives for one review): as of the end of upto when given (nothing recorded for a later day),
    else as it is now."""

    def __init__(self, name: str, home: Path | None = None, upto: str | None = None) -> None:
        self._p = open_portfolio(name, home, readonly=True)
        self._book: Book | None = None
        self._upto = upto

    def _the_book(self) -> Book:
        if self._book is None:
            self._book = self._p.book(upto=self._upto)
        return self._book

    def close(self) -> None:
        self._p.close()

    def __enter__(self) -> "Record":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def tickers(self) -> frozenset[str]:
        """The strategy part's tickers held now."""
        return frozenset(self._the_book().positions("strategy"))

    def strategy_part(self, asof: str, closes: Mapping[str, float], last: Mapping[str, float]) -> StrategyPart:
        """The strategy part on asof, valued at closes (ticker -> the session's close), else last (ticker -> the last close before
        it), else the average cost. The index is the record's Valued rows before asof, then asof's point by nav_row: 1.0 on the
        first day, else the last row's index x (NAV - the flows since) / its NAV."""
        book = self._the_book()
        view = view_of(book, asof, closes, (), last)  # no valuations: the view's own index is unused, the index is built below
        prior = sorted((day, e) for day, e in book.valuations.items() if day < asof)
        prev = None
        flow = 0.0
        if prior:
            day, e = prior[-1]
            prev = {"nav": float(e.get("nav")), "twr_index": float(e.get("twrIndex"))}
            flow = flow_between(book.flows, day, asof)
        row, _ = nav_row(asof, view.positions_value, view.cash, flow, prev)
        twr = (*((day, float(e.get("twrIndex"))) for day, e in prior), (asof, float(row["twr_index"])))
        held = view.holdings()
        qty, mark = {t: h.qty for t, h in held.items()}, {t: h.value / h.qty for t, h in held.items()}
        return StrategyPart(view.nav, view.cash, qty, mark, frozenset(view.own_holdings()), twr)


class Charges:
    """The record's cost model (portfolio.api.charges; cfg None: the portfolio's own config) as risk.core's ChargeModel: rupees for
    one NSE delivery order of a notional."""

    def __init__(self, cfg: Mapping | None) -> None:
        self._model = charges(cfg)

    def buy(self, notional: float) -> float:
        return float(self._model.total("BUY", notional))

    def sell(self, notional: float) -> float:
        return float(self._model.total("SELL", notional))
