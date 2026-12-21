"""Routing a broker fill to the strategy part or Deba's own part (design §6.5)."""

import pytest

from portfolio.core.book import Book, fold
from portfolio.core.events import Event
from portfolio.core.routing import route

D1, D2, D3, D9 = "2026-01-05", "2026-01-06", "2026-01-07", "2026-01-30"


def buy(ticker: str, qty: int, part: str = "strategy", day: str = D1, key: str | None = None) -> Event:
    return Event("live", part, day, "Buy", key or f"B-{part}-{ticker}-{day}", {"ticker": ticker, "qty": qty, "price": 100.0, "charges": 0.0,
                                                                                "cashDelta": -qty * 100.0}, "FILL")


def intent(ticker: str, side: str, execution: str = D2, expires: str = D3, qty: int = 5) -> Event:
    return Event("live", "strategy", D1, "Intent", f"I-{ticker}-{side}", {"ticker": ticker, "side": side, "qty": qty, "reason": "rank",
                                                                          "executionDate": execution, "expires": expires}, "SIMULATED")


def book(*events: Event) -> Book:
    return fold(Book("live", 100_000.0), [Event("live", "strategy", D1, "CashFlow", "OPEN", {"type": "OPENING", "amount": 100_000.0}), *events])


def test_buy_routed_by_intent():
    b = book(intent("A", "BUY"))
    assert route("BUY", "A", D2, b) == ("strategy", [])
    assert route("BUY", "A", D1, b) == ("own", [])  # before the intent's execution day
    assert route("BUY", "A", D9, b) == ("own", [])  # after it expired


def test_buy_of_held_strategy_ticker_stays_in_strategy():
    assert route("BUY", "A", D2, book(buy("A", 3))) == ("strategy", [])


def test_other_buy_goes_to_own_part():
    assert route("BUY", "Z", D2, book(buy("A", 3), buy("Z", 2, "own"))) == ("own", [])


def test_a_filled_intent_no_longer_routes():
    b = book(intent("A", "BUY", qty=3), buy("A", 3, day=D2), buy("Z", 1, "own"))
    b.apply(Event("live", "strategy", D2, "Sell", "S-A", {"ticker": "A", "qty": 3, "price": 100.0, "charges": 0.0, "cashDelta": 300.0}, "FILL"))
    b.close_session()
    assert route("BUY", "A", D3, b) == ("own", [])


def test_ignore_symbols_always_own():
    b = book(intent("A", "BUY"), buy("A", 3), intent("A", "SELL"))
    assert route("BUY", "A", D2, b, frozenset({"A"})) == ("own", [])
    assert route("SELL", "A", D2, b, frozenset({"A"})) == ("own", [])


def test_sell_with_a_sell_intent_comes_from_strategy():
    assert route("SELL", "A", D2, book(buy("A", 3), buy("A", 2, "own", key="own-A"), intent("A", "SELL"))) == ("strategy", [])


def test_sell_never_crosses_parts():
    both = book(buy("A", 3), buy("A", 2, "own", key="own-A"))
    assert route("SELL", "A", D2, both) == ("own", [])  # no signal: Deba's own shares first
    assert route("SELL", "A", D2, book(buy("A", 3))) == ("strategy", ["SELL_WITHOUT_SIGNAL:A"])
    assert route("SELL", "Q", D2, book()) == ("strategy", ["SELL_WITHOUT_SIGNAL:Q"])


def test_bad_side_refused():
    with pytest.raises(ValueError, match="side"):
        route("SET", "A", D2, book())


def test_a_sale_larger_than_the_routed_part_is_flagged_not_taken_from_the_other_part():
    b = book(buy("A", 3), buy("A", 2, "own", key="own-A"))
    part, _ = route("SELL", "A", D2, b)
    b.apply(Event("live", part, D2, "Sell", "S-A", {"ticker": "A", "qty": 5, "price": 100.0, "charges": 0.0, "cashDelta": 500.0}, "FILL"))
    b.close_session()
    assert (b.held("A", "own"), b.held("A", "strategy")) == (0, 3)
    assert any(f.startswith("OVERSELL:A") for f in b.flags), b.flags
