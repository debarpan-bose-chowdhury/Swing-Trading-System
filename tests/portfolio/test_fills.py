"""fills.fill_action: the pure fill maths shared by the shadow book and the backtest broker."""

import copy
import math
import unittest

from portfolio.core import charges as charge_model
from portfolio.core.fills import fill_action

C = {"brokerage": {"flatInr": 20, "pct": 0.001, "minInr": 5}, "sttPct": 0.001, "nseTxnPct": 3.0699e-05, "ipftPct": 1e-09,
     "sebiPct": 1e-06, "stampBuyPct": 0.00015, "gstPct": 0.18, "dpSellInr": 20, "dpGstPct": 0.18,
     "slippageBpsPerSide": {"LargeCap": 10, "MidCap": 25, "SmallCap": 50}}


def act(side, qty, bucket="LargeCap", ticker="T"):
    return {"ticker": ticker, "bucket": bucket, "side": side, "qty": qty}


class FillActionTests(unittest.TestCase):
    def test_buy_shrinks_to_cash_after_charges(self):
        fill, warn = fill_action(C, act("BUY", 20), 999.0, 10000.0, 0)
        price = 999.0 * (1 + 10 / 10000)  # 10 fit before charges; charges push the 10th over cash
        self.assertEqual(math.floor(10000.0 / price), 10)
        self.assertGreater(10 * price + charge_model.buy_charges(C, 10 * price), 10000.0)
        self.assertEqual(fill["qty"], 9)
        self.assertEqual(warn, "SHADOW_SHORTFALL:T")
        self.assertEqual(fill["charges"], charge_model.buy_charges(C, 9 * price))
        self.assertAlmostEqual(fill["charges"], 21.306632693346, places=9)  # pinned: a change to the charge schedule shows here
        self.assertEqual(fill["cash_delta"], -(9 * price + charge_model.buy_charges(C, 9 * price)))
        self.assertGreaterEqual(10000.0 + fill["cash_delta"], 0)

    def test_buy_of_nothing_affordable_warns_without_a_fill(self):
        self.assertEqual(fill_action(C, act("BUY", 5), 999.0, 500.0, 0), (None, "SHADOW_SHORTFALL:T"))

    def test_full_buy_has_no_warning(self):
        fill, warn = fill_action(C, act("BUY", 5, "SmallCap"), 100.0, 100000.0, 0)
        self.assertEqual((fill["qty"], fill["price"], warn), (5, 100.5, None))

    def test_sell_capped_at_held(self):
        fill, warn = fill_action(C, act("SELL", 10), 200.0, 0.0, 4)
        n = 4 * 200.0 * (1 - 10 / 10000)
        self.assertEqual((fill["qty"], warn), (4, None))
        self.assertEqual(fill["charges"], charge_model.sell_charges(C, n))
        self.assertAlmostEqual(fill["charges"], 30.3290948752, places=9)  # pinned, with the DP charge on a sell
        self.assertEqual(fill["cash_delta"], n - charge_model.sell_charges(C, n))

    def test_sell_with_nothing_held_is_no_fill(self):
        self.assertEqual(fill_action(C, act("SELL", 10), 200.0, 0.0, 0), (None, None))

    def test_no_open_returns_warning(self):
        for op in (None, float("nan"), 0.0, -1.0):
            self.assertEqual(fill_action(C, act("BUY", 1), op, 1e6, 0), (None, "SHADOW_NO_OPEN:T"))

    def test_price_rounded_to_4_cash_unrounded(self):
        fill, _ = fill_action(C, act("BUY", 3), 101.123456, 1e6, 0, bps=0.0)  # no slippage: the price is the open
        self.assertEqual(fill["price"], 101.1235)
        n = 3 * 101.123456
        self.assertEqual(fill["cash_delta"], -(n + charge_model.buy_charges(C, n)))

    def test_an_unknown_bucket_has_no_slippage(self):
        fill, _ = fill_action(C, act("BUY", 3, "NoSlippage"), 100.0, 1e6, 0)
        self.assertEqual(fill["price"], 100.0)

    def test_inputs_are_not_mutated(self):
        c, a = copy.deepcopy(C), act("BUY", 20)
        fill_action(c, a, 999.0, 10000.0, 0)
        self.assertEqual((c, a), (C, act("BUY", 20)))


if __name__ == "__main__":
    unittest.main()
