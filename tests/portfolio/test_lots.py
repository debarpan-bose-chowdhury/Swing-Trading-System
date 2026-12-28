"""Lots: oldest sold first, a piece per lot touched, splits and bonus issues on lots."""

from collections import deque

import pytest

from portfolio.core.lots import Lot, bonus, holding_is_long, reduce_fifo, split


def three() -> deque[Lot]:
    return deque([Lot("b1", 10, 100.0, 0.5, "2024-01-02", "FILL"), Lot("b2", 5, 110.0, 0.4, "2024-02-02", "FILL"),
                  Lot("b3", 5, 120.0, 0.3, "2024-03-04", "FILL")])


def test_fifo_across_three_lots():
    lots = three()
    pieces = reduce_fifo(lots, 12, "TCS", "s1", 130.0, 0.2, "2024-06-03")
    assert [(p.lot_id, p.qty) for p in pieces] == [("b1", 10), ("b2", 2)]
    assert [(lot.lot_id, lot.qty) for lot in lots] == [("b2", 3), ("b3", 5)]


def test_pnl_matches_backtest_tax_expression():
    lots = three()
    p1, p2 = reduce_fifo(lots, 12, "TCS", "s1", 130.0, 0.2, "2024-06-03")
    assert p1.pnl == (130.0 - 100.0) * 10 - (0.5 + 0.2) * 10
    assert p2.pnl == (130.0 - 110.0) * 2 - (0.4 + 0.2) * 2


def test_long_flag_uses_each_lots_date():
    lots = deque([Lot("b1", 5, 100.0, 0.0, "2024-01-02", "FILL"), Lot("b2", 5, 100.0, 0.0, "2024-11-01", "FILL")])
    p1, p2 = reduce_fifo(lots, 10, "TCS", "s1", 120.0, 0.0, "2025-01-10")
    assert (p1.long, p2.long) == (True, False)
    assert not holding_is_long("2025-05-01", "2026-05-01") and holding_is_long("2025-05-01", "2026-05-02")


def test_oversell_raises():
    with pytest.raises(ValueError, match="exceeds the 20 held"):
        reduce_fifo(three(), 21, "TCS", "s1", 130.0, 0.0, "2024-06-03")


def test_split_keeps_dates_and_total_cost():
    lots = three()
    before = [(lot.acquired, lot.qty * lot.price, lot.qty * lot.cps) for lot in lots]
    assert split(lots, 5.0) == 0.0
    assert [lot.qty for lot in lots] == [50, 25, 25]
    after = [(lot.acquired, lot.qty * lot.price, lot.qty * lot.cps) for lot in lots]
    assert [a[0] for a in after] == [b[0] for b in before]
    assert [x for a in after for x in a[1:]] == pytest.approx([x for b in before for x in b[1:]])


def test_split_fraction_paid_in_cash():
    lots = deque([Lot("b1", 3, 100.0, 0.0, "2024-01-02", "FILL"), Lot("b2", 4, 100.0, 0.0, "2024-01-03", "FILL")])
    fraction = split(lots, 1.5)
    assert sum(lot.qty for lot in lots) == 10 and fraction == pytest.approx(0.5)
    assert [lot.qty for lot in lots] == [4, 6]  # 4.5 and 6 floored; the holding's floor (10) adds no share
    assert sum(lot.qty * lot.price for lot in lots) == pytest.approx(700.0)


def test_bonus_is_zero_cost_lot_dated_ex_date():
    lots = three()
    lot, fraction = bonus(lots, 2.0, "2024-07-01", "ACT-TCS-2024-07-01-bonus")
    assert (lot.qty, lot.price, lot.cps, lot.acquired, lot.source) == (20, 0.0, 0.0, "2024-07-01", "STORE_ACTION")
    assert lots[-1] is lot and fraction == 0.0
    small, fraction = bonus(deque([Lot("b", 1, 10.0, 0.0, "2024-01-02", "FILL")]), 1.5, "2024-07-01", "k")
    assert small is None and fraction == pytest.approx(0.5)


def test_split_leftover_shares_go_to_oldest_lots():
    lots = deque([Lot("b1", 1, 90.0, 0.0, "2024-01-02", "FILL"), Lot("b2", 1, 90.0, 0.0, "2024-01-03", "FILL")])
    assert split(lots, 1.5) == pytest.approx(0.0)  # 3 shares in all: 1 + 1 floored, the third to the oldest lot
    assert [lot.qty for lot in lots] == [2, 1]


def test_reverse_split_keeps_total_cost():
    lots = deque([Lot("b1", 5, 100.0, 1.0, "2024-01-02", "FILL"), Lot("b2", 5, 200.0, 1.0, "2024-01-03", "FILL")])
    assert split(lots, 0.1) == pytest.approx(0.0)
    assert [(lot.lot_id, lot.qty, lot.acquired) for lot in lots] == [("b1", 1, "2024-01-02")]
    assert lots[0].qty * lots[0].price == pytest.approx(1500.0) and lots[0].qty * lots[0].cps == pytest.approx(10.0)


def test_bad_ratios_and_quantities_refused():
    with pytest.raises(ValueError, match="split ratio"):
        split(three(), -2.0)
    with pytest.raises(ValueError, match="bonus ratio"):
        bonus(three(), 0.5, "2024-07-01", "k")
    with pytest.raises(ValueError, match="1 or more"):
        reduce_fifo(three(), 0, "TCS", "s", 1.0, 0.0, "2024-06-03")


def test_split_never_hands_out_more_than_the_holding():
    lots = deque([Lot(f"b{i}", 1, 10.0, 0.0, "2024-01-02", "FILL") for i in range(3)])
    split(lots, 3.0 - 5e-10)  # each lot rounds up to 3, but the holding (9 - 1.5e-9) floors to 8
    assert [lot.qty for lot in lots] == [3, 3, 2]


def test_fifo_pieces_of_a_fill_list_and_their_net_pnl():
    """portfolio.api.fifo_pieces (moved from backtest/tax.py lots on 28 Dec 2026): one row per (buy lot, sale), oldest lot first."""
    import pandas as pd

    from portfolio.api import fifo_pieces

    def fill(day, side, qty, price, charges):
        return {"trade_date": day, "ticker": "A", "bucket": "LargeCap", "side": side, "qty": qty, "price": price, "charges": charges,
                "book_entry_date": ""}

    p = fifo_pieces(pd.DataFrame([fill("2024-01-02", "BUY", 10, 100.0, 10.0), fill("2024-06-03", "BUY", 10, 110.0, 10.0),
                                  fill("2025-01-10", "SELL", 15, 120.0, 15.0)]))
    assert list(p.qty) == [10, 5]
    assert [round(x, 6) for x in p.pnl] == [180.0, 40.0]  # (20 - 1 - 1) * 10 and (10 - 1 - 1) * 5
    assert list(p.long) == [True, False]
    assert (list(p.buy_row), list(p.sell_row)) == ([0, 1], [2, 2])
    assert fifo_pieces(pd.DataFrame(columns=["trade_date", "ticker", "side", "qty", "price", "charges"])).empty
