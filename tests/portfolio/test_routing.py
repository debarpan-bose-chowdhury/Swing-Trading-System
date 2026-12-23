"""Routing a broker fill to the strategy part or Deba's own part (design §6.5)."""

from datetime import date, timedelta

from portfolio.core.book import Book, fold
from portfolio.core.events import Event
from portfolio.core.routing import buy_room, has_intent, sell_room, split_buy, split_sell

D1, D2, D3, D4, D5, D9 = "2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09", "2026-01-30"


def buy(ticker: str, qty: int, part: str = "strategy", day: str = D1, key: str | None = None) -> Event:
    return Event("live", part, day, "Buy", key or f"B-{part}-{ticker}-{day}", {"ticker": ticker, "qty": qty, "price": 100.0, "charges": 0.0,
                                                                                "cashDelta": -qty * 100.0}, "FILL")


def intent(ticker: str, side: str, execution: str = D2, expires: str = D3, qty: int = 5, day: str = D1) -> Event:
    return Event("live", "strategy", day, "Intent", f"I-{ticker}-{side}-{day}", {"ticker": ticker, "side": side, "qty": qty, "reason": "rank",
                                                                               "executionDate": execution, "expires": expires}, "SIMULATED")


def valued(day: str, rebalance: bool = True) -> Event:
    """A risk run's valuation of the day; rebalance: the day published a buy list (a daily valuation without one does not)."""
    return Event("live", "strategy", day, "Valued", f"V-{day}", {"closes": {}, "positionsValue": 0.0, "nav": 100_000.0, "flow": 0.0,
                                                               "twrIndex": 1.0, "rebalance": rebalance}, "MANUAL")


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


def test_a_daily_valuation_with_no_new_list_does_not_end_the_buy_window():
    # Friday-style list on D1; the risk run values every day (D2, D3) without publishing a list: the window stays open to expiry
    b = book(intent("A", "BUY", qty=5, execution=D2, expires=D4), valued(D1), valued(D2, rebalance=False), valued(D3, rebalance=False))
    assert [buy_room(b, "A", d, next_day) for d in (D2, D3, D4, D5)] == [5, 5, 5, 0]  # D5 is past its expiry
    old = Event("live", "strategy", D2, "Valued", "V-old", {"closes": {}, "positionsValue": 0.0, "nav": 1.0, "flow": 0.0, "twrIndex": 1.0},
                "MANUAL")  # a Valued event written before the flag existed is not a rebalance day
    assert buy_room(book(intent("A", "BUY", qty=5, execution=D2, expires=D9), valued(D1), old), "A", D5, next_day) == 5


def test_a_fill_pending_in_the_session_narrows_the_room_before_it_settles():
    b = book(intent("A", "BUY", qty=5))
    b.apply(buy("A", 2, day=D2, key="F1"))
    b.apply(buy("A", 2, day=D2, key="F2"))
    assert buy_room(b, "A", D2, next_day) == 1
    assert split_buy(b, "A", D2, 3, next_day) == [("strategy", 1), ("own", 2)]


def test_has_intent_needs_every_condition():
    b = book(intent("A", "SELL", execution=D2, expires=D3))
    assert has_intent(b, "SELL", "A", D2)
    assert not has_intent(b, "BUY", "A", D2)  # another side
    assert not has_intent(b, "SELL", "B", D2)  # another ticker
    assert not has_intent(b, "SELL", "A", D1)  # before its execution date
    assert not has_intent(b, "SELL", "A", D4)  # past its expiry


def test_ignore_symbols_always_own():
    assert split_buy(book(intent("A", "BUY")), "A", D2, 3, next_day, frozenset({"A"})) == [("own", 3)]
    assert split_sell(book(buy("A", 3), intent("A", "SELL")), "A", D2, 3, frozenset({"A"})) == ([("strategy", 3)], [])  # nothing own
    seeded = book(buy("A", 10), buy("A", 2, "own", key="own-A"))  # a seed or a move gave the strategy part an ignored symbol
    assert split_sell(seeded, "A", D2, 12, frozenset({"A"})) == ([("strategy", 10), ("own", 2)], [])  # no oversell, no flag
    assert split_sell(seeded, "A", D2, 2, frozenset({"A"})) == ([("own", 2)], [])


def test_a_sale_with_a_sell_order_comes_from_the_strategy_up_to_the_order():
    both = book(buy("A", 10), buy("A", 20, "own", key="own-A"), intent("A", "SELL", qty=10))
    assert split_sell(both, "A", D2, 10, ) == ([("strategy", 10)], [])
    # one fill selling the strategy's 10 and Deba's own 20 (QA F5): each part gets its own shares, at the fill's price
    assert split_sell(both, "A", D2, 30) == ([("strategy", 10), ("own", 20)], [])
    assert sell_room(both, "A", D2) == 10


def test_two_sales_in_one_session_each_reach_their_own_part():
    # the strategy exits its 10 and, in another order the same day, Deba sells 5 of his own (QA F16)
    b = book(buy("A", 10), buy("A", 20, "own", key="own-A"), intent("A", "SELL", qty=10))
    first, _ = split_sell(b, "A", D2, 10)
    for part, n in first:
        b.apply(Event("live", part, D2, "Sell", f"S1-{part}", {"ticker": "A", "qty": n, "price": 100.0, "charges": 0.0, "cashDelta": n * 100.0}, "FILL"))
    assert sell_room(b, "A", D2) == 0  # the pending strategy sale used the order up before the session settles
    assert split_sell(b, "A", D2, 5) == ([("own", 5)], [])


def test_the_sell_room_is_capped_at_what_the_strategy_holds():
    b = book(buy("A", 4), buy("A", 20, "own", key="own-A"), intent("A", "SELL", qty=10))
    assert split_sell(b, "A", D2, 10) == ([("strategy", 4), ("own", 6)], [])


def test_a_sale_with_no_order_comes_from_the_own_part_first():
    both = book(buy("A", 3), buy("A", 2, "own", key="own-A"))
    assert split_sell(both, "A", D2, 2) == ([("own", 2)], [])  # no signal: Deba's own shares first
    assert split_sell(book(buy("A", 3)), "A", D2, 3) == ([("strategy", 3)], ["SELL_WITHOUT_SIGNAL:A"])
    assert split_sell(book(), "Q", D2, 1) == ([("strategy", 1)], ["SELL_WITHOUT_SIGNAL:Q"])


def test_a_sale_larger_than_the_own_part_takes_the_rest_from_the_strategy_flagged():
    b = book(buy("A", 3), buy("A", 2, "own", key="own-A"))
    parts, flags = split_sell(b, "A", D2, 5)
    assert (parts, flags) == ([("strategy", 3), ("own", 2)], ["SELL_WITHOUT_SIGNAL:A"])
    for part, n in parts:
        b.apply(Event("live", part, D2, "Sell", f"S-{part}", {"ticker": "A", "qty": n, "price": 100.0, "charges": 0.0, "cashDelta": n * 100.0}, "FILL"))
    b.close_session()
    assert (b.held("A", "own"), b.held("A", "strategy")) == (0, 0) and not any(f.startswith("OVERSELL") for f in b.flags)


def test_a_sale_beyond_both_parts_is_the_strategy_part_s_oversell():
    b = book(buy("A", 3), intent("A", "SELL", qty=3))
    assert split_sell(b, "A", D2, 5) == ([("strategy", 5)], [])  # the order names it: the book flags OVERSELL, not SELL_WITHOUT_SIGNAL
