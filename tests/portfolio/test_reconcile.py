"""Reconciling the book with the broker's holdings, ported from the old ledger's cases (tests/app/test_analyst_ledger.py)."""

from portfolio.core.book import fold
from portfolio.core.reconcile import missed_buy_price, reconcile
from tests.portfolio.test_routing import D1, D2, book, buy, intent


def run(b, observed, actions=None, ltp=None, bar=None, first=False, ignore=frozenset()):
    return reconcile(b, observed, D2, "run-2", ltp or (lambda t: None), bar or (lambda t: None), actions or {}, first, ignore)


def kinds(events):
    return [(e.part, e.kind, e.source, e.get("ticker"), e.get("qty"), e.get("price")) for e in events]


def test_agreeing_book_adds_nothing():
    assert run(book(buy("A", 10)), {"A": (10, 100.0)}) == ([], [])


def test_holdings_missing_from_the_seed_file_enter_the_book_as_unknown():
    events, lines = run(book(), {"CCC": (7, 50.0)}, first=True)
    assert kinds(events) == [("own", "Buy", "UNKNOWN", "CCC", 7, 50.0)]
    assert lines[0].startswith("UNSEEDED CCC")
    p = fold(book(), events).position("CCC", "own")
    assert (p.qty, p.avg, p.opened, p.entry_source) == (7, 50.0, "UNKNOWN", "UNKNOWN")


def test_missed_buy_takes_the_broker_average_and_keeps_the_entry_date():
    b = book(buy("A", 10))  # 10 @ 100 on D1
    events, lines = run(b, {"A": (15, 108.0)})
    assert kinds(events) == [("strategy", "Buy", "BROKER_AVG", "A", 5, (15 * 108.0 - 10 * 100.0) / 5)]
    assert lines[0].startswith("MISSED_BUY A")
    p = fold(b, events).position("A")
    assert (p.qty, round(p.avg, 6), p.opened, p.entry_source) == (15, 108.0, D1, "BROKER_AVG")


def test_missed_buy_price_falls_back_to_close_outside_range():
    assert missed_buy_price(10, 100.0, 15, 108.0, (110.0, 130.0, 120.0)) == 124.0  # implied 124 is inside: kept
    assert missed_buy_price(10, 100.0, 15, 108.0, (110.0, 120.0, 115.0)) == 115.0  # implied 124 above the high
    assert missed_buy_price(10, 120.0, 11, 100.0, (90.0, 110.0, 95.0)) == 95.0  # implied -100: not a price
    assert missed_buy_price(10, 120.0, 11, 100.0, None) == 100.0  # no bar: the broker's average


def test_missed_buy_routed_by_intent_or_to_own():
    events, _ = run(book(intent("N", "BUY")), {"N": (4, 50.0)})
    assert kinds(events)[0][:2] == ("strategy", "Buy")
    events, _ = run(book(), {"M": (4, 50.0)})
    assert kinds(events)[0][:3] == ("own", "Buy", "BROKER_AVG")  # not the first sync: a missed buy, Deba's part


def test_missed_sell_writes_an_estimated_sell_at_the_last_known_ltp():
    b = book(buy("A", 10))
    events, lines = run(b, {"A": (4, 100.0)}, ltp=lambda t: 104.0)
    assert kinds(events) == [("strategy", "Sell", "ESTIMATED", "A", 6, 104.0)]
    assert "MISSED_SELL A" in lines[0] and "corrections.csv" in lines[0]
    after = fold(b, events)
    assert after.position("A").qty == 4 and after.estimated == {events[0].key: "strategy"}


def test_ticker_gone_from_holdings_is_fully_sold_at_cost_without_an_ltp():
    events, _ = run(book(buy("A", 10)), {})
    assert kinds(events) == [("strategy", "Sell", "ESTIMATED", "A", 10, 100.0)]


def test_missed_sell_takes_deba_own_shares_first():
    b = book(buy("A", 10), buy("A", 4, "own", key="own-A"))
    events, _ = run(b, {"A": (8, 100.0)}, ltp=lambda t: 101.0)
    assert kinds(events) == [("own", "Sell", "ESTIMATED", "A", 4, 101.0), ("strategy", "Sell", "ESTIMATED", "A", 2, 101.0)]


def test_quantities_compared_over_both_parts():
    assert run(book(buy("A", 10), buy("A", 4, "own", key="own-A")), {"A": (14, 100.0)}) == ([], [])


def test_split_the_broker_has_not_applied_is_an_action_gap_and_still_booked():
    b = book(buy("A", 10))
    events, lines = run(b, {"A": (2, 500.0)}, actions={"A": 0.2})  # the book took a 1:5 consolidation the broker has not shown
    assert lines[0].startswith("ACTION_GAP A") and lines[1].startswith("MISSED_SELL A")
    assert kinds(events)[0][:4] == ("strategy", "Sell", "ESTIMATED", "A")


def test_gap_no_action_explains_is_not_an_action_gap():
    _, lines = run(book(buy("A", 10)), {"A": (20, 50.0)}, actions={"A": 3.0})
    assert not any(line.startswith("ACTION_GAP") for line in lines)


def test_ignored_symbol_missed_buy_goes_to_own():
    events, _ = run(book(intent("A", "BUY")), {"A": (4, 50.0)}, ignore=frozenset({"A"}))
    assert kinds(events)[0][0] == "own"


def test_keys_are_stable_so_a_rerun_adds_nothing_twice():
    a, _ = run(book(buy("A", 10)), {"A": (4, 100.0)})
    b, _ = run(book(buy("A", 10)), {"A": (4, 100.0)})
    assert [e.key for e in a] == [e.key for e in b] == ["ADJ-2026-01-06-A-ESTIMATED-strategy"]
