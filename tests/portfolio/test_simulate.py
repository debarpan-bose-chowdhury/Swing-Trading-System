"""services.simulate (portfolio.api.simulate): a simulated portfolio's day books the store's actions, then the due orders at the raw
open; a rerun of the day reverses the earlier fills first; an order already filled is not filled again; a missing open is a
warning. seed / open_with_cash start a portfolio once."""

from portfolio.api import Book, Event, Pending, RunRecord, open_portfolio, open_with_cash, opening, seed, simulate, start_day_of
from portfolio.core.fills import fill_action
from tests.portfolio.costs_fixture import COSTS


class Market:
    """The store adapter's two reads simulate uses, from a dict."""

    def __init__(self, opens: dict, actions: list | None = None):
        self.opens, self._actions, self.asked = opens, actions or [], []

    def open_on(self, ticker: str, day: str) -> float | None:
        return self.opens.get((ticker, day))

    def actions(self, tickers, after, upto):  # noqa: ANN001, ANN201 - the adapter's duck types
        self.asked.append((sorted(tickers), after, upto))
        return [e for e in self._actions if e.get("ticker") in tickers and after < e.day <= upto]


def day(rec, market, asof, orders, run="r1", carry=7, warn=None):  # noqa: ANN001, ANN201 - the record and the fake market
    return simulate(rec, market, asof, run, orders, COSTS, carry, 5, (warn if warn is not None else []).append)


def test_open_with_cash_once(tmp_path):
    with open_portfolio("paper-x", tmp_path, readonly=False) as rec:
        assert start_day_of(rec) is None and opening(rec) is None
        open_with_cash(rec, "2026-09-01", 100000.004)
        assert start_day_of(rec) == "2026-09-01" and opening(rec) == 100000.0 and rec.book().cash == 100000.0


def test_due_orders_fill_at_the_open_and_a_rerun_replaces_them(tmp_path):
    market = Market({("A", "2026-09-02"): 100.0})
    with open_portfolio("paper-x", tmp_path, readonly=False) as rec:
        open_with_cash(rec, "2026-09-01", 100000)
        buy = Pending("2026-09-01", "2026-09-02", "A", "BUY", 10, "LargeCap")
        late = Pending("2026-09-02", "2026-09-03", "A", "BUY", 5, "LargeCap")  # executes tomorrow: not due
        book = day(rec, market, "2026-09-02", [buy, late])
        fill, _ = fill_action(COSTS, {"ticker": "A", "side": "BUY", "qty": 10, "bucket": "LargeCap"}, 100.0, 100000, 0)
        assert book.positions("strategy")["A"].qty == 10
        assert book.cash == round(100000 + fill["cash_delta"], 2)
        again = day(rec, market, "2026-09-02", [buy], run="r2")  # a rerun of the day: the first fill reversed, one fill stands
        assert again.positions("strategy")["A"].qty == 10 and again.cash == book.cash
        assert sum(1 for e in rec.events() if e.kind == "Reverse") == 1


def test_a_filled_order_is_not_filled_again_and_a_missing_open_warns(tmp_path):
    market = Market({("A", "2026-09-02"): 100.0, ("A", "2026-09-03"): 101.0})
    warnings: list[str] = []
    with open_portfolio("paper-x", tmp_path, readonly=False) as rec:
        open_with_cash(rec, "2026-09-01", 100000)
        buy = Pending("2026-09-01", "2026-09-02", "A", "BUY", 10, "LargeCap")
        day(rec, market, "2026-09-02", [buy])
        book = day(rec, market, "2026-09-03", [buy], run="r2")  # the same signal, one day later: filled already
        assert book.positions("strategy")["A"].qty == 10
        book = day(rec, market, "2026-09-04", [Pending("2026-09-03", "2026-09-04", "B", "BUY", 1, "LargeCap")], run="r3", warn=warnings)
        assert "B" not in book.positions("strategy") and warnings == ["SHADOW_NO_OPEN:B"]


def test_an_order_past_the_carry_window_is_dropped(tmp_path):
    market = Market({("A", "2026-09-20"): 100.0})
    with open_portfolio("paper-x", tmp_path, readonly=False) as rec:
        open_with_cash(rec, "2026-09-01", 100000)
        book = day(rec, market, "2026-09-20", [Pending("2026-09-01", "2026-09-02", "A", "BUY", 10, "LargeCap")], carry=7)
        assert book.positions("strategy") == {}


def test_corporate_actions_since_the_last_day_are_booked_once(tmp_path):
    split = Event("paper-x", "strategy", "2026-09-03", "Split", "ACT-A-2026-09-03-split", {"ticker": "A", "ratio": 2.0, "close": 50.0},
                  "STORE_ACTION")
    market = Market({("A", "2026-09-02"): 100.0}, [split])
    with open_portfolio("paper-x", tmp_path, readonly=False) as rec:
        open_with_cash(rec, "2026-09-01", 100000)
        day(rec, market, "2026-09-02", [Pending("2026-09-01", "2026-09-02", "A", "BUY", 10, "LargeCap")])
        book = day(rec, market, "2026-09-04", [], run="r2")
        assert book.positions("strategy")["A"].qty == 20
        book = day(rec, market, "2026-09-05", [], run="r3")  # asked again over the grace window: not booked twice
        assert book.positions("strategy")["A"].qty == 20


def test_seed_copies_the_strategy_part_and_cash(tmp_path):
    with open_portfolio("live", tmp_path, readonly=False) as live:
        live.record([Event("live", "strategy", "2026-09-01", "CashFlow", "OPEN", {"type": "OPENING", "amount": 1000.0}, "MANUAL"),
                     Event("live", "strategy", "2026-09-01", "Buy", "B1", {"ticker": "A", "qty": 2, "price": 100.0, "charges": 0.0,
                                                                         "cashDelta": -200.0}, "FILL")],
                    RunRecord("r", "sync", "2026-09-01", "2026-09-01", "ok", {"day": "2026-09-01"}))
        source: Book = live.book()
    with open_portfolio("shadow", tmp_path, readonly=False) as rec:
        seed(rec, source, "2026-09-05", lambda d: d == "2026-09-01")
        book = rec.book()
        assert start_day_of(rec) == "2026-09-05" and book.cash == 800.0 and book.positions("strategy")["A"].qty == 2
        assert book.positions("strategy")["A"].opened == "2026-09-01"
