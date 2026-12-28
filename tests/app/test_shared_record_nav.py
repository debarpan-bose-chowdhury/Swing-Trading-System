"""Cash from the portfolio record, NAV, the time-weighted index, the jump check and the NAV file."""

import unittest

import pandas as pd

from app.adapters import record
from portfolio.core import charges as charge_model
from portfolio.core.valuation import nav_row
from tests.app.live_helpers import Env


class CashTests(Env):
    """The strategy part's cash in the portfolio record: the opening cash, external flows and the fills with their charges."""

    def cash(self, flow_rows, fill_rows):
        self.flows(flow_rows)
        self.fills(fill_rows)
        with record.open_record() as live:
            book = live.book()
        return book.cash, record.flows(book)

    def test_opening_plus_deposits_minus_withdrawals_and_buys(self):
        c, flows = self.cash([("2026-01-01", "OPENING", 100000), ("2026-02-01", "DEPOSIT", 50000), ("2026-04-01", "WITHDRAWAL", 30000),
                              ("2026-05-01", "OTHER", -500)], [("2026-01-02", "X", "BUY", 1, 1.0)])
        self.assertAlmostEqual(c, round(100000 + 50000 - 30000 - 500 - 1.0 - charge_model.buy_charges(self.cfg["costs"], 1.0), 2), places=2)
        self.assertEqual(flows, [("2026-02-01", 50000.0), ("2026-04-01", -30000.0), ("2026-05-01", -500.0)])  # opening cash is no flow

    def test_buys_cost_the_price_plus_charges_and_sells_return_it_minus_charges(self):
        c, _ = self.cash([("2026-01-01", "OPENING", 100000)], [("2026-02-02", "ABC", "BUY", 100, 200.0), ("2026-03-02", "ABC", "SELL", 100, 250.0)])
        buy, sell = 20000, 25000
        expected = 100000 - (buy + charge_model.buy_charges(self.cfg["costs"], buy)) + (sell - charge_model.sell_charges(self.cfg["costs"], sell))
        self.assertAlmostEqual(c, expected, delta=0.02)  # the record rounds cash to paise at each fill

    def test_seed_rows_do_not_count(self):
        c, _ = self.cash([("2026-01-01", "OPENING", 100000)], [("2026-01-15", "ABC", "BUY", 10, 100.0, "SEED")])
        self.assertAlmostEqual(c, 100000)

    def test_same_ticker_same_day_fills_pay_one_dp_charge(self):
        c, _ = self.cash([("2026-01-01", "OPENING", 0)], [("2026-01-02", "ABC", "BUY", 10, 100.0), ("2026-02-02", "ABC", "SELL", 5, 100.0),
                                                          ("2026-02-02", "ABC", "SELL", 5, 100.0)])
        expected = -(1000 + charge_model.buy_charges(self.cfg["costs"], 1000)) + 1000 - charge_model.sell_charges(self.cfg["costs"], 1000)
        self.assertAlmostEqual(c, expected, delta=0.02)  # the record rounds cash to paise at each fill


class NavRowTests(Env):
    def prev(self, nav_value=1000.0, twr=1.0):
        return pd.Series({"nav": nav_value, "twr_index": twr, "date": "2026-09-24"})

    def test_first_row_starts_the_index_at_one(self):
        row, jump = nav_row("2026-09-25", 400.0, 600.0, 0.0, None)
        self.assertEqual((row["nav"], row["twr_index"], jump), (1000.0, 1.0, False))

    def test_deposit_and_withdrawal_do_not_move_the_index(self):
        row, _ = nav_row("2026-09-25", 500.0, 1500.0, 1000.0, self.prev(1000.0))  # NAV doubled by a deposit alone
        self.assertAlmostEqual(row["twr_index"], 1.0)
        row, _ = nav_row("2026-09-25", 300.0, 200.0, -500.0, self.prev(1000.0))  # NAV halved by a withdrawal alone
        self.assertAlmostEqual(row["twr_index"], 1.0)

    def test_market_gain_moves_the_index(self):
        row, _ = nav_row("2026-09-25", 550.0, 550.0, 0.0, self.prev(1000.0, 1.0))
        self.assertAlmostEqual(row["twr_index"], 1.1)

    def test_nav_jump_warns_only_without_a_flow(self):
        self.assertTrue(nav_row("d", 800.0, 400.0, 0.0, self.prev(1000.0))[1])  # +20%
        self.assertFalse(nav_row("d", 800.0, 400.0, 200.0, self.prev(1000.0))[1])  # explained by a flow
        self.assertFalse(nav_row("d", 700.0, 400.0, 0.0, self.prev(1000.0))[1])  # +10%


if __name__ == "__main__":
    unittest.main()
