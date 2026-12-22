"""Routing a broker fill to the strategy part or Deba's own part (design §6.5)."""

from datetime import date, timedelta

from portfolio.core.book import Book, fold
from portfolio.core.events import Event
from portfolio.core.routing import buy_room, route_sell, split_buy

D1, D2, D3, D4, D5, D9 = "2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09", "2026-01-30"


def buy(ticker: str, qty: int, part: str = "strategy", day: str = D1, key: str | None = None) -> Event:
    return Event("live", part, day, "Buy", key or f"B-{part}-{ticker}-{day}", {"ticker": ticker, "qty": qty, "price": 100.0, "charges": 0.0,
                                                                                "cashDelta": -qty * 100.0}, "FILL")


def intent(ticker: str, side: str, execution: str = D2, expires: str = D3, qty: int = 5, day: str = D1) -> Event:
    return Event("live", "strategy", day, "Intent", f"I-{ticker}-{side}-{day}", {"ticker": ticker, "side": side, "qty": qty, "reason": "rank",
                                                                               "executionDate": execution, "expires": expires}, "SIMULATED")


def valued(day: str) -> Event:
    """A signal day: the risk run values the book and writes the day's intents."""
    return Event("live", "strategy", day, "Valued", f"V-{day}", {"closes": {}, "positionsValue": 0.0, "nav": 100_000.0, "flow": 0.0,
                                                               "twrIndex": 1.0}, "MANUAL")


def next_day(day: str) -> str:
    """Weekdays as the trading calendar."""
    d = date.fromisoformat(day) + timedelta(days=1)
    while d.weekday() >= 5:
        d += timedelta(days=1)
    return d.isoformat()


def book(*events: Event) -> Book:
    return fold(Book("live", 100_000.0), [Event("live", "strategy", D1, "CashFlow", "OPEN", {"type": "OPENING", "amount": 100_000.0}), *events])


def test_a_buy_on_the_list_goes_to_the_strategy_up_to_the_signals_quantity():
    b = book(intent("A", "BUY", qty=5))
    assert split_buy(b, "A", D2, 8, next_day) == [("strategy", 5), ("own", 3)]  # the 3 above the signal are Deba's
    assert split_buy(b, "A", D2, 4, next_day) == [("strategy", 4)]
    assert split_buy(b, "A", D1, 4, next_day) == [("own", 4)]  # before the intent's execution day
    assert split_buy(b, "A", D9, 4, next_day) == [("own", 4)]  # past its expiry


def test_a_buy_with_no_intent_is_deba_s_even_when_the_strategy_holds_the_stock():
    assert split_buy(book(buy("A", 3)), "A", D2, 2, next_day) == [("own", 2)]


def test_fills_cover_the_signal_so_later_buys_go_to_the_own_part():
    b = book(intent("A", "BUY", qty=5))
    b.apply(buy("A", 3, day=D2, key="F1"))
    assert buy_room(b, "A", D2, next_day) == 2  # this session's fill counts before the session closes
    b.close_session()
    assert split_buy(b, "A", D2, 4, next_day) == [("strategy", 2), ("own", 2)]


def test_a_newer_listing_replaces_the_older_one_and_is_not_added_to_it():
    b = book(intent("A", "BUY", qty=5, execution=D2, expires=D9), valued(D1),
             intent("A", "BUY", qty=2, execution=D3, expires=D9, day=D2), valued(D2))
    assert buy_room(b, "A", D2, next_day) == 5  # D1's listing still governs on D2
    assert buy_room(b, "A", D3, next_day) == 2  # D2's (2 left to buy) governs from its execution day


def test_a_stock_off_the_list_stays_the_strategy_s_for_one_trading_day_after_it_leaves():
    # listed on Mon D1 (buy from Tue D2); Tue's signal drops it, so it is off the list from Tue: one more trading day, Wed D3
    b = book(intent("A", "BUY", qty=5, execution=D2, expires=D9), valued(D1), valued(D2))
    assert [buy_room(b, "A", d, next_day) for d in (D2, D3, D4, D5)] == [5, 5, 0, 0]


def test_the_strategy_sees_a_buy_order_from_its_signal_day_until_a_newer_listing_replaces_it():
    first = intent("A", "BUY", qty=5, execution=D2, expires=D9)
    newer = intent("A", "BUY", qty=2, execution=D3, expires=D9, day=D2)
    b = book(first, valued(D1), newer, valued(D2))
    assert [e.key for e in b.open_intents(D1)] == [first.key]  # on the signal day itself, before it executes
    assert [e.key for e in b.open_intents(D2)] == [newer.key]


def test_ignore_symbols_always_own():
    assert split_buy(book(intent("A", "BUY")), "A", D2, 3, next_day, frozenset({"A"})) == [("own", 3)]
    assert route_sell("A", D2, book(buy("A", 3), intent("A", "SELL")), frozenset({"A"})) == ("own", [])


def test_sell_with_a_sell_intent_comes_from_strategy():
    assert route_sell("A", D2, book(buy("A", 3), buy("A", 2, "own", key="own-A"), intent("A", "SELL"))) == ("strategy", [])


def test_sell_never_crosses_parts():
    both = book(buy("A", 3), buy("A", 2, "own", key="own-A"))
    assert route_sell("A", D2, both) == ("own", [])  # no signal: Deba's own shares first
    assert route_sell("A", D2, book(buy("A", 3))) == ("strategy", ["SELL_WITHOUT_SIGNAL:A"])
    assert route_sell("Q", D2, book()) == ("strategy", ["SELL_WITHOUT_SIGNAL:Q"])


def test_a_sale_larger_than_the_routed_part_is_flagged_not_taken_from_the_other_part():
    b = book(buy("A", 3), buy("A", 2, "own", key="own-A"))
    part, _ = route_sell("A", D2, b)
    b.apply(Event("live", part, D2, "Sell", "S-A", {"ticker": "A", "qty": 5, "price": 100.0, "charges": 0.0, "cashDelta": 500.0}, "FILL"))
    b.close_session()
    assert (b.held("A", "own"), b.held("A", "strategy")) == (0, 3)
    assert any(f.startswith("OVERSELL:A") for f in b.flags), b.flags
