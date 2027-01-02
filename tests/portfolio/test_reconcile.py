"""Reconciling the book with the broker's holdings, ported from the old ledger's cases."""

import pytest

from portfolio.core.book import fold
from portfolio.core.events import Event
from portfolio.core.reconcile import missed_buy_price, reconcile
from tests.portfolio.test_routing import D1, D2, book, buy, intent, next_day


def run(b, observed, actions=None, ltp=None, bar=None, first=False, ignore=frozenset(), since=None, day=D2, synced=None):
    actions = {t: (r, D2) if isinstance(r, float) else r for t, r in (actions or {}).items()}  # a bare ratio: ex-date today
    events, lines, held_back, waiting = reconcile(b, observed, day, "run-2", ltp or (lambda t: None), bar or (lambda t: None), actions, first,
                                                  ignore, grace_days=10, waiting_since=since, next_day=next_day, synced=synced)
    assert held_back == {line.split()[1].rstrip(":") for line in lines if line.startswith(("CREDIT_OVERDUE", "UNPRICED"))}
    assert set(waiting) == {line.split()[1].rstrip(":") for line in lines if line.startswith(("AWAITING", "CREDIT_OVERDUE"))}
    return events, lines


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
    b = book(buy("A", 10), intent("A", "BUY", qty=5))  # 10 @ 100 on D1; the signal asks for 5 more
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
    assert missed_buy_price(10, 120.0, 11, 100.0, None, ltp=99.0) == 99.0  # then the last LTP before it
    assert missed_buy_price(10, 120.0, 11, 0.0, None) is None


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


def test_a_missed_sell_with_no_order_takes_deba_own_shares_first():
    b = book(buy("A", 10), buy("A", 4, "own", key="own-A"))
    events, _ = run(b, {"A": (8, 100.0)}, ltp=lambda t: 101.0)
    assert kinds(events) == [("strategy", "Sell", "ESTIMATED", "A", 2, 101.0), ("own", "Sell", "ESTIMATED", "A", 4, 101.0)]


def test_a_missed_sell_is_split_as_a_fill_is():
    # the strategy's order for 10 and Deba's own 20 both sold, the fills never seen: each part's estimate is its own shares
    b = book(buy("A", 10), buy("A", 20, "own", key="own-A"), intent("A", "SELL", qty=10))
    events, _ = run(b, {"A": (0, 0.0)}, ltp=lambda t: 101.0)
    assert kinds(events) == [("strategy", "Sell", "ESTIMATED", "A", 10, 101.0), ("own", "Sell", "ESTIMATED", "A", 20, 101.0)]


def test_quantities_compared_over_both_parts():
    assert run(book(buy("A", 10), buy("A", 4, "own", key="own-A")), {"A": (14, 100.0)}) == ([], [])


def test_a_consolidation_the_broker_has_not_shown_is_an_action_gap_and_not_booked():
    events, lines = run(book(buy("A", 10)), {"A": (50, 20.0)}, actions={"A": 0.2})  # the book took a 5:1 consolidation; broker still 50
    assert (events, lines[0].split()[0]) == ([], "AWAITING_CREDIT")


def test_a_split_with_a_fraction_paid_out_is_explained():
    events, lines = run(book(buy("A", 10)), {"A": (7, 140.0)}, actions={"A": 1.5})  # 7 at the broker became 10 in the book
    assert (events, lines[0].split()[0]) == ([], "AWAITING_CREDIT")


def test_a_bonus_the_store_applied_but_the_broker_not_yet():
    events, lines = run(book(buy("A", 20)), {"A": (10, 100.0)}, actions={"A": 2.0})
    assert (events, lines[0].split()[0]) == ([], "AWAITING_CREDIT")


@pytest.mark.parametrize(("sold", "broker"), [(4, 6), (10, 0)])
def test_shares_sold_before_a_bonus_is_credited_leave_only_the_new_ones_owed(sold, broker):
    b = book(buy("A", 10))  # bought on D1
    fold(b, [Event("live", "strategy", D2, "Bonus", "bonus", {"ticker": "A", "ratio": 2.0}, "STORE_ACTION"),
             Event("live", "strategy", D2, "Sell", "s", {"ticker": "A", "qty": sold, "price": 50.0, "charges": 0.0, "cashDelta": sold * 50.0}, "FILL")])
    events, lines = run(b, {"A": (broker, 100.0)}, actions={"A": 2.0})
    assert (events, lines[0].split()[0]) == ([], "AWAITING_CREDIT")
    events, _ = run(b, {"A": (broker + 1, 100.0)}, actions={"A": 2.0})  # one share off: a trade
    assert len(events) == 1


def test_split_within_cost_tolerance_is_an_action_gap_without_a_trade():
    """The old ledger's CORP_ACTION case: the broker split 10 @ 100 into 20 @ 50 and the store has no action for it."""
    events, lines = run(book(buy("A", 10)), {"A": (20, 50.0)})
    assert events == [] and lines[0].startswith("AWAITING_STORE A") and "does not have" in lines[0]


def test_gap_no_action_explains_is_a_trade():
    events, lines = run(book(buy("A", 10)), {"A": (20, 80.0)}, actions={"A": 3.0})
    assert lines[0].startswith("MISSED_BUY A") and kinds(events)[0][1] == "Buy"


def test_unseeded_holding_is_priced_at_the_broker_average_not_todays_close():
    events, _ = run(book(), {"CCC": (7, 50.0)}, first=True, bar=lambda t: (300.0, 320.0, 310.0))
    assert kinds(events) == [("own", "Buy", "UNKNOWN", "CCC", 7, 50.0)]


def test_missed_buy_without_any_price_is_held_back():
    events, lines = run(book(buy("A", 10)), {"A": (11, 0.0)})
    assert events == [] and lines[0].startswith("UNPRICED A")


def test_pending_fills_refused():
    b = book()
    b.rounding = b.rounding.__class__("per_session")
    b.apply(buy("A", 5, day=D2))
    with pytest.raises(RuntimeError, match="session is closed"):
        run(b, {"A": (5, 100.0)})


def test_missed_sell_with_a_sell_intent_takes_the_strategy_part_first():
    b = book(buy("A", 10), buy("A", 4, "own", key="own-A"), intent("A", "SELL", qty=4))
    events, _ = run(b, {"A": (10, 100.0)}, ltp=lambda t: 101.0)
    assert kinds(events) == [("strategy", "Sell", "ESTIMATED", "A", 4, 101.0)]


def test_ignored_symbol_missed_buy_goes_to_own():
    events, _ = run(book(intent("A", "BUY")), {"A": (4, 50.0)}, ignore=frozenset({"A"}))
    assert kinds(events)[0][0] == "own"


def test_keys_are_stable_so_a_rerun_adds_nothing_twice():
    a, _ = run(book(buy("A", 10)), {"A": (4, 100.0)})
    b, _ = run(book(buy("A", 10)), {"A": (4, 100.0)})
    assert [e.key for e in a] == [e.key for e in b] == ["ADJ-2026-01-06-A-ESTIMATED-strategy-4"]
    c, _ = run(book(buy("A", 10)), {"A": (3, 100.0)})  # a forced rerun after holdings changed is a new fact
    assert [e.key for e in c] == ["ADJ-2026-01-06-A-ESTIMATED-strategy-3"]


def test_a_split_still_not_credited_after_the_grace_days_is_overdue_and_held_back():
    old = {"A": (2.0, "2025-12-20")}
    for seen in ({"since": {"A": "2025-12-20"}}, {"synced": "2025-12-19"}):  # the last sync waited for it; no sync since the ex-date
        events, lines = run(book(buy("A", 20)), {"A": (10, 200.0)}, actions=old, **seen)  # the average before the split
        assert events == [] and lines[0].startswith("CREDIT_OVERDUE A")


@pytest.mark.parametrize("average, sold", [(200.0, False), (150.0, False), (140.0, True), (100.0, True), (0.0, False)])
def test_the_brokers_average_tells_a_missing_credit_from_a_sale_nobody_saw(average, sold):
    """S12-MIS-033: half the shares sold unseen before a split leave the quantity a missing credit leaves."""
    events, lines = run(book(buy("A", 20)), {"A": (10, average)}, actions={"A": (2.0, "2025-12-20")}, since={"A": "2025-12-20"})
    assert lines[0].startswith("MISSED_SELL A" if sold else "CREDIT_OVERDUE A") and bool(events) is sold
    recent, lines = run(book(buy("A", 20)), {"A": (10, average)}, actions={"A": (2.0, "2026-01-02")})
    assert recent == [] and lines[0].startswith("AWAITING_CREDIT A")  # within the grace it may only be late


def test_a_sale_missed_after_an_old_bonus_was_credited_is_a_trade():
    """S1-PF-065: half the shares sold with the PC off looked like the old bonus never credited, and was held back for good."""
    events, lines = run(book(buy("A", 20)), {"A": (10, 50.0)}, actions={"A": (2.0, "2025-06-03")}, synced=D1)
    assert lines[0].startswith("MISSED_SELL A") and [(e.kind, e.get("qty")) for e in events] == [("Sell", 10)]


def test_a_split_the_store_lacks_is_inferred_from_the_broker_after_the_grace_days():
    """Seen first on D2 (the last sync's awaiting map; the 2 shares bought that day are new shares), still absent from the
    store 14 days later: a split from D2 on the shares bought before it."""
    later = Event("live", "strategy", D2, "Buy", "later", {"ticker": "A", "qty": 2, "price": 20.0, "charges": 0.0, "cashDelta": -40.0}, "FILL")
    b = book(buy("A", 10), later)  # 2 shares bought after the split, at the new price
    events, lines = run(b, {"A": (52, 20.0)}, since={"A": D2}, day="2026-01-20")
    assert lines[0].startswith("INFERRED_SPLIT A") and [(e.kind, e.day, e.get("ratio"), e.source) for e in events] == \
        [("Split", D2, 5.0, "BROKER_AVG")]
    b.apply(events[0])
    assert b.held("A") == 52


def test_a_kept_value_gap_no_ratio_explains_is_a_trade_once_the_grace_is_over():
    """Seen since D2 but the 10 shares bought on D2 leave no shares before it to split: after the grace it is a missed sale."""
    later = Event("live", "strategy", D2, "Buy", "later", {"ticker": "A", "qty": 10, "price": 100.0, "charges": 0.0, "cashDelta": -1000.0}, "FILL")
    events, lines = run(book(buy("A", 10), later), {"A": (10, 200.0)}, since={"A": D2}, day="2026-01-20")
    assert lines[0].startswith("MISSED_SELL A") and [(e.kind, e.get("qty")) for e in events] == [("Sell", 10)]


def test_a_split_the_store_lacks_waits_from_the_first_sync_that_saw_it():
    _, lines = run(book(buy("A", 10)), {"A": (20, 50.0)}, since={"A": "2026-01-01"})
    assert lines[0].startswith("AWAITING_STORE A") and "since 2026-01-01" in lines[0]


def test_a_missed_buy_above_the_signals_quantity_is_split_with_the_own_part():
    events, lines = run(book(intent("N", "BUY", qty=3)), {"N": (5, 50.0)})
    assert [(e.part, e.get("qty")) for e in events] == [("strategy", 3), ("own", 2)]
    assert "3 in the strategy part and 2 in the own part" in lines[0]
