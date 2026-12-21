"""The strategy's read-only view of its portfolio."""

import dataclasses

import pytest

from portfolio.core.book import Book, fold
from portfolio.core.events import Event
from portfolio.core.view import view_of


def buy(t, qty, price, day, part="strategy", key=None, charges=0.0):
    return Event("p", part, day, "Buy", key or f"b-{t}-{day}-{part}", {"ticker": t, "qty": qty, "price": price, "charges": charges,
                                                                      "cashDelta": -(qty * price + charges)}, "FILL")


def book() -> Book:
    b = fold(Book("p", 10_000.0), [buy("A", 10, 100.0, "2025-01-02"), buy("A", 10, 120.0, "2025-06-02"), buy("B", 5, 50.0, "2025-07-01"),
                                   buy("C", 3, 10.0, "2025-01-02", part="own")])
    b.apply(Event("p", "strategy", "2025-07-01", "Intent", "i1", {"ticker": "D", "side": "BUY", "qty": 4, "executionDate": "2025-07-02",
                                                                   "expires": "2025-07-09"}, "MANUAL"))
    return b


def test_unrealised_and_days_held():
    v = view_of(book(), "2025-07-01", {"A": 130.0, "B": 40.0, "C": 12.0})
    a = v.holdings()["A"]
    assert (a.qty, a.avg_cost, a.opened, a.days_held) == (20, 110.0, "2025-01-02", 180)
    assert (a.value, a.unrealised, a.unrealised_pct) == (2600.0, 400.0, pytest.approx(130 / 110 - 1))
    assert [(lot.qty, lot.acquired, lot.long_from, lot.unrealised) for lot in a.lots] == [(10, "2025-01-02", "2026-01-03", 300.0),
                                                                                          (10, "2025-06-02", "2026-06-03", 100.0)]
    assert a.priced == "close"
    assert v.cash == 10_000.0 - 1000 - 1200 - 250 and v.nav == v.cash + 2600 + 200
    assert list(v.own_holdings()) == ["C"] and "C" not in v.holdings()


def test_missing_close_values_at_last_close_then_cost():
    h = view_of(book(), "2025-07-01", {}, last={"A": 125.0}).holdings()
    assert (h["A"].value, h["A"].priced, h["B"].value, h["B"].priced) == (2500.0, "last", 250.0, "cost")


def test_exposure_by_bucket():
    v = view_of(book(), "2025-07-01", {"A": 130.0, "B": 40.0})
    ex = v.exposure_by({"A": "LargeCap", "B": "MidCap"})
    assert ex == {"LargeCap": pytest.approx(2600 / v.nav), "MidCap": pytest.approx(200 / v.nav)}


def test_cash_after_orders_subtracts_buy_intents():
    v = view_of(book(), "2025-07-03", {"A": 130.0})
    assert [(o.key, o.qty) for o in v.open_orders()] == [("i1", 4)]
    assert v.cash_after_orders(lambda t: 25.0) == v.cash - 100.0
    assert v.cash_after_orders(lambda t: 25.0, lambda side, value: 0.01 * value) == v.cash - 101.0
    assert view_of(book(), "2025-07-10", {}).open_orders() == []


def test_a_filled_intent_is_no_longer_open():
    b = book()
    b.apply(buy("D", 3, 25.0, "2025-07-02"))
    b.close_session()
    assert [(o.key, o.qty) for o in view_of(b, "2025-07-02", {}).open_orders()] == [("i1", 1)]
    b.apply(buy("D", 1, 25.0, "2025-07-03"))
    b.close_session()
    assert view_of(b, "2025-07-03", {}).open_orders() == []


def test_view_refused_with_unsettled_fills():
    b = book()
    b.apply(buy("D", 1, 25.0, "2025-07-02"))
    with pytest.raises(RuntimeError, match="unsettled"):
        view_of(b, "2025-07-02", {})


def test_view_is_read_only():
    v = view_of(book(), "2025-07-01", {})
    with pytest.raises(dataclasses.FrozenInstanceError):
        v.cash = 1.0  # type: ignore[misc]
    with pytest.raises(TypeError):
        v._holdings["Z"] = None  # type: ignore[index]
    v.holdings().clear()
    assert "A" in v.holdings()


def test_index_peak_and_drawdown():
    v = view_of(book(), "2025-07-01", {}, [{"twr_index": 1.0}, {"twr_index": 1.2}, {"twr_index": 0.9}])
    assert (v.twr_index, v.peak_index, v.drawdown_from_peak) == (0.9, 1.2, pytest.approx(0.9 / 1.2 - 1))


def test_realised_pnl_and_fees_only_of_the_strategy_part():
    b = book()
    for e in (Event("p", "strategy", "2025-08-01", "Sell", "s", {"ticker": "A", "qty": 10, "price": 130.0, "charges": 5.0, "cashDelta": 1295.0}, "FILL"),
              Event("p", "own", "2025-08-01", "Sell", "o", {"ticker": "C", "qty": 3, "price": 20.0, "charges": 1.0, "cashDelta": 59.0}, "FILL")):
        b.apply(e)
    b.close_session()
    v = view_of(b, "2025-08-01", {})
    assert v.realised_pnl() == pytest.approx(300.0 - 5.0) and v.fees() == pytest.approx(5.0) and v.realised_pnl("2025-08-02") == 0.0
    assert v.holdings()["A"].lots[0].unrealised is None  # no close, no last close
