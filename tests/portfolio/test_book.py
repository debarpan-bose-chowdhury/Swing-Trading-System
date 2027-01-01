"""The book: fills, the running average and holding start, sessions, dividends, write-offs, parts, corrections, reversals."""

import json

import pytest

from portfolio.core.book import Book, fold
from portfolio.core.events import Event
from portfolio.core.money import Rounding

D1, D2, D3 = "2026-01-05", "2026-01-06", "2026-01-07"


def fill(kind: str, ticker: str, qty: int, price: float, day: str = D1, part: str = "strategy", charges: float = 0.0, key: str | None = None,
         source: str = "FILL", cash_delta: float | None = None) -> Event:
    n = qty * price
    delta = cash_delta if cash_delta is not None else (-(n + charges) if kind == "Buy" else n - charges)
    return Event("p", part, day, kind, key or f"{kind}-{ticker}-{day}-{qty}", {"ticker": ticker, "qty": qty, "price": price, "charges": charges,
                                                                               "cashDelta": delta}, source)


def ev(kind: str, day: str = D1, part: str = "strategy", key: str | None = None, source: str = "MANUAL", **payload) -> Event:
    return Event("p", part, day, kind, key or f"{kind}-{day}", payload, source)


def test_buy_then_partial_sell_keeps_running_avg_and_opened():
    b = fold(Book("p", 100_000.0), [fill("Buy", "A", 10, 100.0, D1), fill("Buy", "A", 10, 110.0, D2), fill("Sell", "A", 15, 120.0, D3)])
    p = b.position("A")
    assert (p.qty, p.avg, p.opened, p.entry_source) == (5, (10 * 100.0 + 10 * 110.0) / 20, D1, "FILLS")
    assert [(lot.lot_id, lot.qty) for lot in p.lots] == [("Buy-A-2026-01-06-10", 5)]  # the oldest lot went first
    assert [(pc.qty, pc.buy_price) for pc in b.pieces] == [(10, 100.0), (5, 110.0)]
    assert b.sell_opened["Sell-A-2026-01-07-15"] == D1


def test_per_session_settles_buys_first_and_returns_unrounded_cash():
    b = Book("p", 1000.0, Rounding.PER_SESSION)
    b.apply(fill("Sell", "A", 1, 0.333, cash_delta=0.333))
    assert b.held("A") == -1  # pending fills count
    b.apply(fill("Buy", "A", 3, 0.111, cash_delta=-0.333333))
    assert b.held("A") == 2
    before = b.close_session()
    assert before == 1000.0 + 0.333 - 0.333333 and b.cash == round(before, 2)
    assert b.position("A").qty == 2 and b.flags == []  # the buy settled first, so the sell found shares
    assert b.last_fill == {("A", "BUY"): D1, ("A", "SELL"): D1}


def test_per_fill_rounds_each_fill():
    b = Book("p", 1000.0, Rounding.PER_FILL)
    b.apply(fill("Buy", "A", 3, 0.111, cash_delta=-0.333333))
    assert b.cash == 999.67


def test_oversell_capped_and_flagged_at_settle():
    b = fold(Book("p", 0.0), [fill("Buy", "A", 5, 10.0)])
    b.apply(fill("Sell", "A", 8, 10.0, D2))
    b.close_session()
    assert b.flags == ["OVERSELL:A"] and b.position("A") is None and sum(pc.qty for pc in b.pieces) == 5


def test_dividend_on_previous_close_qty():
    b = fold(Book("p", 0.0), [fill("Buy", "A", 10, 10.0), fill("Buy", "A", 4, 10.0, part="own", key="own-buy")])
    b.apply(ev("Dividend", D2, ticker="A", perShare=1.25, source="STORE_ACTION"))
    assert b.cash == -100.0 + 12.5 and b.income == [(D2, "strategy", "A", 12.5), (D2, "own", "A", 5.0)]


def test_dividend_with_pending_fills_raises_per_session():
    b = Book("p", 0.0, Rounding.PER_SESSION)
    b.apply(fill("Buy", "A", 10, 10.0))
    with pytest.raises(RuntimeError, match="before the session's fills"):
        b.apply(ev("Dividend", ticker="A", perShare=1.0, source="STORE_ACTION"))


def test_per_fill_settles_the_day_before_a_same_day_move():
    b = Book("p", 0.0)
    b.apply(fill("Buy", "A", 10, 10.0, part="own"))
    b.apply(ev("Move", D1, part="own", ticker="A", qty=4, to="strategy", closeValue=40.0))
    assert b.position("A").qty == 4 and b.position("A", "own").qty == 6 and b.pending == []


def test_writeoff_rules():
    b = fold(Book("p", 0.0, Rounding.PER_SESSION), [fill("Buy", "A", 3, 10.0)])
    b.apply(ev("WriteOff", D2, key="w", ticker="A", lastClose=12.3456789, haircut=0.5, source="SIMULATED"))
    price = round(12.3456789 * 0.5, 4)
    assert b.position("A") is None and b.cash == round(-30.0 + 3 * price, 2)
    assert b.last_fill[("A", "SELL")] == D2 and b.pieces[-1].sell_price == price and b.sell_opened["w"] == D1


def test_own_part_has_no_cash():
    b = fold(Book("p", 500.0), [fill("Buy", "A", 10, 10.0, part="own"), fill("Sell", "A", 4, 12.0, D2, part="own")])
    assert b.cash == 500.0 and b.position("A", "own").qty == 6 and b.position("A") is None
    assert ("A", "BUY") not in b.last_fill  # the strategy's skip rule never sees the own part


def test_move_keeps_lot_dates_and_records_flow():
    b = fold(Book("p", 0.0), [fill("Buy", "A", 10, 10.0, part="own"), fill("Buy", "A", 5, 11.0, D2, part="own")])
    b.apply(ev("Move", D3, part="own", ticker="A", qty=12, to="strategy", closeValue=144.0))
    s, o = b.position("A"), b.position("A", "own")
    assert [(lot.qty, lot.acquired) for lot in s.lots] == [(10, D1), (2, D2)] and s.opened == D1
    assert o.qty == 3 and b.flows == [(D3, 144.0)] and b.cash == 0.0


def test_move_more_than_held_refused():
    b = fold(Book("p", 0.0), [fill("Buy", "A", 1, 10.0, part="own")])
    with pytest.raises(ValueError, match="fewer than the 2 to move"):
        b.apply(ev("Move", D2, part="own", ticker="A", qty=2, to="strategy", closeValue=20.0))


def test_correct_promotes_estimated_sell():
    b = fold(Book("p", 0.0), [fill("Buy", "A", 10, 10.0), fill("Sell", "A", 10, 9.0, D2, key="est", source="ESTIMATED")])
    b.apply(Event("p", "strategy", D3, "Correct", "fix", {"target": "est", "price": 11.0, "day": D2, "cashAdjust": 20.0}, "MANUAL"))
    assert b.pieces[-1].sell_price == 11.0 and b.pieces[-1].pnl == 10.0 and "est" in b.corrected and b.cash == -100.0 + 90.0 + 20.0


def test_reverse_voids_intent_and_valued():
    b = Book("p", 0.0)
    b.apply(ev("Intent", key="i1", ticker="A", side="BUY", qty=1, executionDate=D2, expires=D3))
    b.apply(ev("Valued", key="v1", closes={}, positionsValue=0.0, nav=0.0, flow=0.0, twrIndex=1.0))
    assert [e.key for e in b.open_intents(D2)] == ["i1"] and b.open_intents("2026-01-08") == []
    b.apply(ev("Reverse", D1, key="r", keys=["i1", "v1"], reason="rerun"))
    assert b.intents == {} and b.valuations == {}


def test_reverse_of_a_fill_rebuilds_from_the_log():
    b = fold(Book("p", 1000.0, keep_log=True), [fill("Buy", "A", 10, 10.0, key="b1"), fill("Buy", "A", 5, 12.0, D2, key="b2")])
    b.apply(ev("Reverse", D2, key="r", keys=["b2"], reason="rerun"))
    assert b.position("A").qty == 10 and b.cash == 900.0 and len(b.log) == 3


def test_reverse_of_a_fill_without_a_log_refused():
    b = fold(Book("p", 0.0), [fill("Buy", "A", 1, 10.0, key="b1")])
    with pytest.raises(ValueError, match="keeps no log"):
        b.apply(ev("Reverse", D2, key="r", keys=["b1"], reason="rerun"))


def test_split_and_bonus_on_both_parts():
    b = fold(Book("p", 0.0), [fill("Buy", "A", 10, 100.0), fill("Buy", "A", 3, 100.0, part="own", key="ob")])
    b.apply(ev("Split", D2, ticker="A", ratio=2.0, source="STORE_ACTION"))
    assert (b.position("A").qty, b.position("A").avg, b.position("A", "own").qty) == (20, 50.0, 6)
    flags = b.apply(ev("Bonus", D3, key="bn", ticker="A", ratio=1.5, close=40.0, source="STORE_ACTION"))
    assert b.position("A").qty == 30 and b.position("A").lots[-1].price == 0.0 and b.position("A").lots[-1].acquired == D3
    assert flags == [] and b.position("A", "own").qty == 9


def test_cashflows_and_external_flows():
    b = Book("p", 0.0)
    for k, (t, a) in enumerate([("OPENING", 1000.0), ("DEPOSIT", 500.0), ("WITHDRAWAL", 200.0), ("OTHER", -50.0)]):
        b.apply(ev("CashFlow", D1, key=f"c{k}", type=t, amount=a))
    assert b.cash == 1250.0 and b.flows == [(D1, 500.0), (D1, -200.0), (D1, -50.0)]


def test_other_portfolio_refused():
    with pytest.raises(ValueError, match="not this book's"):
        Book("q").apply(fill("Buy", "A", 1, 1.0))


def test_snapshot_restore_roundtrip():
    events = [fill("Buy", "A", 10, 10.0), fill("Buy", "B", 5, 20.0, part="own", key="ob"), fill("Sell", "A", 4, 12.0, D2),
              ev("Intent", D2, key="i", ticker="C", side="BUY", qty=1, executionDate=D3, expires=D3),
              ev("Valued", D2, key="v", closes={"A": 12.0}, positionsValue=72.0, nav=100.0, flow=0.0, twrIndex=1.0),
              ev("CashFlow", D2, key="c", type="DEPOSIT", amount=10.0)]
    b = fold(Book("p", 100.0), events)
    again = Book.restore(b.snapshot())
    assert again.snapshot() == b.snapshot()
    with pytest.raises(RuntimeError, match="between sessions"):
        b.apply(fill("Buy", "A", 1, 1.0, D3))
        b.snapshot()


def test_oversell_refused_at_apply_when_asked():
    b = fold(Book("p", 0.0, Rounding.PER_SESSION, refuse_oversell=True), [fill("Buy", "A", 5, 10.0)])
    with pytest.raises(ValueError, match="SELL of 6 A exceeds the 5 held"):
        b.apply(fill("Sell", "A", 6, 10.0, D2))
    assert b.cash == -50.0 and b.pending == []


def test_sell_without_position_still_sets_last_fill():
    b = Book("p", 0.0)
    b.apply(fill("Sell", "Z", 1, 10.0))
    b.close_session()
    assert b.flags == ["OVERSELL:Z"] and b.last_fill[("Z", "SELL")] == D1


def test_reverse_of_a_cash_flow_rebuilds():
    b = Book("p", 100.0, keep_log=True)
    b.apply(ev("CashFlow", D1, key="dep", type="DEPOSIT", amount=50.0))
    b.apply(ev("Reverse", D2, key="r", keys=["dep"], reason="typo"))
    assert b.cash == 100.0 and b.flows == [] and [x.key for x in b.log] == ["dep", "r"]


def test_reverse_unknown_key_refused():
    with pytest.raises(ValueError, match="nothing to reverse"):
        Book("p", 0.0, keep_log=True).apply(ev("Reverse", D1, key="r", keys=["nope"], reason="x"))


def test_reverse_that_strands_a_later_sale_refused_and_book_unchanged():
    b = fold(Book("p", 0.0, keep_log=True), [fill("Buy", "A", 10, 10.0, key="b1"), fill("Sell", "A", 10, 11.0, D2, key="s1")])
    before = b.snapshot()
    with pytest.raises(ValueError, match="leaves a later sale without shares"):
        b.apply(ev("Reverse", D3, key="r", keys=["b1"], reason="x"))
    assert b.snapshot() == before


def test_a_sale_already_short_of_shares_does_not_stop_another_entry_from_being_reversed():
    b = fold(Book("p", 0.0, keep_log=True), [fill("Buy", "A", 10, 10.0, key="b1"), fill("Sell", "A", 11, 11.0, D2, key="s1"),
                                             fill("Buy", "B", 5, 10.0, D2, key="b2")])
    b.apply(ev("Reverse", D3, key="r", keys=["b2"], reason="x"))
    assert b.position("B") is None and len(b.oversold) == 1
    with pytest.raises(ValueError, match="leaves a later sale without shares"):  # the sale would be short by more
        b.apply(ev("Reverse", D3, key="r2", keys=["b1"], reason="x"))


def test_reverse_after_restore_rebuilds_from_the_snapshot():
    b = fold(Book("p", 0.0, keep_log=True), [fill("Buy", "A", 10, 10.0, key="b1")])
    again = Book.restore(b.snapshot(), keep_log=True)
    fold(again, [fill("Buy", "A", 5, 12.0, D2, key="b2")])
    again.apply(ev("Reverse", D3, key="r", keys=["b2"], reason="rerun"))
    assert again.position("A").qty == 10 and again.cash == -100.0


def test_correct_only_an_estimated_sale():
    b = fold(Book("p", 0.0), [fill("Buy", "A", 10, 10.0), fill("Sell", "A", 5, 9.0, D2, key="real")])
    with pytest.raises(ValueError, match="not an ESTIMATED trade"):
        b.apply(Event("p", "strategy", D3, "Correct", "fix", {"target": "real", "price": 11.0}, "MANUAL"))


def test_pieces_know_their_part():
    b = fold(Book("p", 0.0), [fill("Buy", "A", 2, 10.0, part="own"), fill("Sell", "A", 2, 11.0, D2, part="own")])
    assert [pc.part for pc in b.pieces] == ["own"]


def test_a_late_split_or_bonus_leaves_lots_bought_on_or_after_its_ex_date():
    """An action that reaches the record after the ex-date's fills (the store a day behind) scales only the older lots."""
    b = fold(Book("p", 100_000.0), [fill("Buy", "A", 10, 100.0, D1), fill("Buy", "A", 5, 20.0, D2),
                                    ev("Split", D2, key="sp", ticker="A", ratio=5.0, source="STORE_ACTION")])
    p = b.position("A")
    assert [(lot.qty, lot.price, lot.acquired) for lot in p.lots] == [(50, 20.0, D1), (5, 20.0, D2)]
    assert (p.qty, round(p.avg * p.qty, 6)) == (55, 1100.0)  # the holding's cost is unchanged
    b = fold(Book("p", 100_000.0), [fill("Buy", "A", 10, 100.0, D1), fill("Buy", "A", 4, 50.0, D3),
                                    ev("Bonus", D2, key="bn", ticker="A", ratio=2.0, source="STORE_ACTION")])
    assert [(lot.qty, lot.acquired) for lot in b.position("A").lots] == [(10, D1), (10, D2), (4, D3)]  # bonus lot before the later buy


def test_shares_sold_on_or_after_the_ex_date_earn_its_dividend():
    """Held the evening before, so entitled: the record paid only the shares still held (campaign suite 6)."""
    b = fold(Book("p", 100_000.0), [fill("Buy", "A", 10, 100.0, D1), fill("Buy", "A", 5, 100.0, D2), fill("Sell", "A", 12, 100.0, D2)])
    b.apply(ev("Dividend", D2, ticker="A", perShare=2.0, source="STORE_ACTION"))
    assert b.income == [(D2, "strategy", "A", 20.0)]  # the ten of D1; the five bought on the ex-date earn none
    b.apply(ev("Dividend", D3, ticker="A", perShare=1.0, source="STORE_ACTION"))
    assert b.income[-1] == (D3, "strategy", "A", 3.0)  # sold before this ex-date: nothing for them


@pytest.mark.parametrize("sale", [None, D2, D3], ids=["kept", "sold before the split", "sold after the split"])
@pytest.mark.parametrize("ratio", [5.0, 1.5, 0.1])
def test_a_dividend_learned_after_a_later_split_pays_on_the_shares_of_its_day(ratio, sale):
    """It paid on the split's shares: 1:5 paid five times the money (campaign suite 7)."""
    first = [fill("Buy", "A", 101, 100.0, D1)]
    split = ev("Split", D3, key="sp", ticker="A", ratio=ratio, source="STORE_ACTION")
    dividend = ev("Dividend", D2, key="dv", ticker="A", perShare=2.0, source="STORE_ACTION")
    if sale == D2:
        first.append(fill("Sell", "A", 21, 100.0, D2))
    later = [fill("Sell", "A", int(101 * ratio), 20.0, D3)] if sale == D3 else []
    told = fold(Book("p", 100_000.0), [*first, dividend, split, *later])
    late = fold(Book("p", 100_000.0), [*first, split, *later, dividend])
    assert late.income == told.income == [(D2, "strategy", "A", 202.0)]
    assert late.cash == told.cash
    again = Book.restore(late.snapshot())
    assert again.snapshot() == late.snapshot() and again.earning("A", "strategy", D2) == 101


def test_a_demerger_learned_after_a_later_split_takes_out_the_value_of_its_day():
    bought, split = fill("Buy", "A", 10, 100.0, D1), ev("Split", D3, key="sp", ticker="A", ratio=5.0, source="STORE_ACTION")
    demerger = ev("Demerger", D2, key="dm", ticker="A", ratio=1.25, valuePerShare=20.0, source="STORE_ACTION")
    told, late = (fold(Book("p", 100_000.0), [bought, *x]) for x in ([demerger, split], [split, demerger]))
    assert told.flows == late.flows == [(D2, -200.0)]


LATE = {"bonus": ev("Bonus", D2, key="x", ticker="A", ratio=2.0, source="STORE_ACTION"),
        "demerger": ev("Demerger", D2, key="x", ticker="A", ratio=1.25, valuePerShare=20.0, source="STORE_ACTION"),
        "dividend": ev("Dividend", D2, key="x", ticker="A", perShare=2.0, source="STORE_ACTION")}
SINCE = {"some sold": [fill("Sell", "A", 4, 90.0, D2)], "all sold": [fill("Sell", "A", 10, 90.0, D2)],
         "the new shares sold too": [fill("Sell", "A", 20, 50.0, D3)],
         "bought, then sold past the old": [fill("Buy", "A", 6, 60.0, D2), fill("Sell", "A", 13, 90.0, D3)],
         "some moved": [ev("Move", D3, key="m", ticker="A", qty=4, to="own", closeValue=200.0)],
         "sold, moved, sold by the owner": [fill("Sell", "A", 2, 90.0, D2, key="s1"),
                                            ev("Move", D2, key="m", ticker="A", qty=5, to="own", closeValue=200.0),
                                            fill("Sell", "A", 3, 90.0, D2, "own", key="s2")]}


@pytest.mark.parametrize("saved", [False, True], ids=["ran on", "saved in between"])
@pytest.mark.parametrize("later", SINCE)
@pytest.mark.parametrize("action", LATE)
def test_an_action_learned_after_later_trades_leaves_the_book_told_in_time(action, later, saved):
    """It counted only the shares still held, and for whoever holds them now (campaign suite 8)."""
    if later == "the new shares sold too" and action != "bonus":
        return  # only a bonus gives the ten shares more
    first, late = [fill("Buy", "A", 10, 100.0, D1)], LATE[action]
    told, heard = fold(Book("p", 100_000.0), [*first, late, *SINCE[later]]), fold(Book("p", 100_000.0), [*first, *SINCE[later]])
    if saved:
        heard = Book.restore(json.loads(json.dumps(heard.snapshot())))
    heard.apply(late)
    assert heard.cash == told.cash and sorted(heard.flows) == sorted(told.flows) and heard.income == told.income
    assert heard.pieces == told.pieces and heard.oversold == told.oversold and heard.sell_opened == told.sell_opened
    for part in told.parts:
        ours, theirs = heard.positions(part), told.positions(part)
        assert {t: (p.qty, p.opened, list(p.lots)) for t, p in ours.items()} == {t: (p.qty, p.opened, list(p.lots)) for t, p in theirs.items()}
        assert [p.avg for p in ours.values()] == pytest.approx([p.avg for p in theirs.values()])


@pytest.mark.parametrize("kind", ["Split", "Bonus"])
def test_a_dividend_booked_before_an_earlier_split_or_bonus_is_paid_on_its_shares(kind):
    first = [fill("Buy", "A", 10, 100.0, D1), fill("Buy", "A", 4, 100.0, D1, "own", key="o")]
    action = ev(kind, D2, key="x", ticker="A", ratio=5.0, source="STORE_ACTION")
    dividend = ev("Dividend", D3, key="d", ticker="A", perShare=2.0, source="STORE_ACTION")
    told, late = fold(Book("p", 1000.0), [*first, action, dividend]), fold(Book("p", 1000.0), [*first, dividend, action])
    assert late.income == told.income == [(D3, "strategy", "A", 100.0), (D3, "own", "A", 40.0)] and late.cash == told.cash


def test_a_part_that_had_sold_out_gets_the_dividend_of_its_late_bonus_shares():
    first = [fill("Buy", "A", 10, 100.0, D1), fill("Buy", "A", 4, 100.0, D1, "own", key="o")]
    sale = fill("Sell", "A", 10, 90.0, D2)
    bonus = ev("Bonus", D2, key="x", ticker="A", ratio=2.0, source="STORE_ACTION")
    dividend = ev("Dividend", D3, key="d", ticker="A", perShare=2.0, source="STORE_ACTION")
    told, late = fold(Book("p", 1000.0), [*first, bonus, sale, dividend]), fold(Book("p", 1000.0), [*first, sale, dividend, bonus])
    assert sorted(late.income) == sorted(told.income) == [(D3, "own", "A", 16.0), (D3, "strategy", "A", 20.0)] and late.cash == told.cash


def test_a_late_bonus_keeps_the_start_of_a_holding_sold_out_and_filled_again_by_a_move():
    first = [fill("Buy", "A", 10, 100.0, D1), fill("Buy", "A", 8, 100.0, D2, "own", key="o")]
    later = [fill("Sell", "A", 12, 90.0, D3), ev("Move", "2026-01-08", "own", key="m", ticker="A", qty=4, to="strategy", closeValue=1.0)]
    bonus = ev("Bonus", D3, key="x", ticker="A", ratio=2.0, source="STORE_ACTION")
    told, late = fold(Book("p", 10_000.0), [*first, bonus, *later]), fold(Book("p", 10_000.0), [*first, *later, bonus])
    assert late.position("A").opened == told.position("A").opened == D1
    assert late.positions() == told.positions() and late.positions("own") == told.positions("own")


def test_a_book_without_splits_keeps_the_snapshot_it_had():
    assert "splits" not in fold(Book("p", 100_000.0), [fill("Buy", "A", 10, 100.0, D1)]).snapshot()
