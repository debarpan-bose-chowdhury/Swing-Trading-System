"""The engine's execution models: with every model off, execute is fills.fill_action exactly; size-based slippage, a volume
cap that spills the rest to later sessions, and circuit locks inferred from a flat bar at the band."""

import math
import random
import unittest

import pandas as pd

from backtest.engine.execution import CircuitLock, Models, SqrtSlippage, VolumeCap, execute
from portfolio.core import charges as charge_model
from portfolio.core import fills
from tests.backtest.helpers import COSTS  # the one cost model (portfolio/config/costs.json)

BUCKETS = ["LargeCap", "MidCap", "SmallCap"]


def order(side: str, qty: int, bucket: str = "LargeCap", ticker: str = "T") -> dict:
    return {"ticker": ticker, "bucket": bucket, "side": side, "qty": qty}


def bar(o: float, h: float | None = None, low: float | None = None, c: float | None = None, v: float = 1e6) -> dict:
    return {"Open": o, "High": o if h is None else h, "Low": o if low is None else low, "Close": o if c is None else c, "Volume": v}


class ModelsOffTests(unittest.TestCase):
    def test_models_off_equal_fill_action(self):
        rng = random.Random(9)
        off = Models(COSTS)
        fixed = Models(COSTS, slippage=SqrtSlippage(COSTS, {}))  # a model giving the fixed bps (no k) is the same as no model
        for _ in range(200):
            side = rng.choice(["BUY", "SELL"])
            o = order(side, rng.randint(0, 600), rng.choice(BUCKETS + ["Unknown"]))
            op = rng.choice([None, float("nan"), 0.0] + [round(rng.uniform(1, 5000), 2)] * 12)
            cash, held = round(rng.uniform(0, 1_000_000), 2), rng.randint(0, 400)
            b = bar(op if op is not None else float("nan"), v=rng.uniform(0, 1e7))
            prev, adv = rng.uniform(1, 5000), rng.uniform(0, 1e9)
            fill, warning = fills.fill_action(COSTS, o, op, cash, held)
            self.assertEqual(execute(o, b, prev, adv, cash, held, off), (fill, 0, warning))
            self.assertEqual(execute(o, b, prev, adv, cash, held, fixed), (fill, 0, warning))


class SlippageTests(unittest.TestCase):
    def test_sqrt_slippage_values(self):
        s = SqrtSlippage(COSTS, {"LargeCap": 40, "SmallCap": 100})  # k in basis points, as slippageBpsPerSide
        fixed = charge_model.slippage(COSTS, "LargeCap", 1.0)
        self.assertAlmostEqual(s.bps("LargeCap", 5e6, 5e6), fixed + 40 / 10000)  # order = ADV: fixed + k
        self.assertAlmostEqual(s.bps("LargeCap", 1.25e6, 5e6), fixed + 40 / 10000 * 0.5)  # a quarter of ADV: half of k
        self.assertAlmostEqual(s.bps("SmallCap", 4e6, 1e6), charge_model.slippage(COSTS, "SmallCap", 1.0) + 100 / 10000 * 2)
        self.assertEqual(s.bps("MidCap", 5e6, 5e6), charge_model.slippage(COSTS, "MidCap", 1.0))  # no k for the bucket: fixed only
        for adv in (0.0, -1.0, float("nan")):
            self.assertEqual(s.bps("LargeCap", 5e6, adv), fixed)  # no ADV: fixed only

    def test_sqrt_slippage_sets_the_fill_price_at_the_requested_size(self):
        m = Models(COSTS, slippage=SqrtSlippage(COSTS, {"LargeCap": 40}))
        fill, remaining, warning = execute(order("BUY", 100), bar(500.0), 490.0, 50_000.0, 1e7, 0, m)
        frac = charge_model.slippage(COSTS, "LargeCap", 1.0) + 40 / 10000  # 100 x 500 = the ADV value
        self.assertEqual((fill["qty"], fill["price"], remaining, warning), (100, round(500.0 * (1 + frac), 4), 0, None))
        fill, _, _ = execute(order("SELL", 100), bar(500.0), 490.0, 50_000.0, 0.0, 100, m)
        self.assertEqual(fill["price"], round(500.0 * (1 - frac), 4))

    def test_buy_never_overdraws_with_sqrt_slippage(self):
        """a buy whose size-based slippage pushes cost over cash shrinks to what cash covers after charges."""
        m = Models(COSTS, slippage=SqrtSlippage(COSTS, dict.fromkeys(BUCKETS, 500)))
        # 1000 x 100 = 100,000 at the open would fit in 100,500 cash; ADV = order value adds 5% + 10 bps, so it must shrink
        fill, remaining, warning = execute(order("BUY", 1000), bar(100.0), 100.0, 100_000.0, 100_500.0, 0, m)
        price = 100.0 * (1 + charge_model.slippage(COSTS, "LargeCap", 1.0) + 500 / 10000)
        self.assertLess(fill["qty"], 1000)
        self.assertEqual((fill["price"], remaining, warning), (round(price, 4), 0, "SHADOW_SHORTFALL:T"))
        self.assertGreaterEqual(100_500.0 + fill["cash_delta"], 0)
        more = (fill["qty"] + 1) * price
        self.assertGreater(more + charge_model.buy_charges(COSTS, more), 100_500.0)  # one more share would not fit
        rng, shrunk = random.Random(5), 0
        for _ in range(500):
            qty, op = rng.randint(1, 3000), rng.uniform(5, 3000)
            cash, adv = rng.uniform(0, 2e6), rng.choice([0.0, rng.uniform(1e3, 1e8)])
            fill, remaining, warning = execute(order("BUY", qty, rng.choice(BUCKETS)), bar(op), op, adv, cash, 0, m)
            self.assertEqual(remaining, 0)
            if fill:
                self.assertGreaterEqual(cash + fill["cash_delta"], 0)
                shrunk += fill["qty"] < qty
        self.assertGreater(shrunk, 0)


class CircuitLockTests(unittest.TestCase):
    def test_upper_lock_blocks_buy_allows_sell(self):
        m = Models(COSTS, circuit=CircuitLock({"LargeCap": 20}, lambda t: None))
        up = bar(120.0)  # flat at +20% from a 100 close
        self.assertEqual(execute(order("BUY", 10), up, 100.0, 1e9, 1e6, 0, m), (None, 10, "CIRCUIT_LOCK:T"))
        fill, remaining, warning = execute(order("SELL", 10), up, 100.0, 1e9, 0.0, 10, m)
        self.assertEqual((fill, remaining, warning), fills.fill_action(COSTS, order("SELL", 10), 120.0, 0.0, 10)[:1] + (0, None))

    def test_lower_lock_blocks_sell_allows_buy(self):
        m = Models(COSTS, circuit=CircuitLock({"LargeCap": 20}, lambda t: None))
        down = bar(80.0)
        self.assertEqual(execute(order("SELL", 10), down, 100.0, 1e9, 0.0, 10, m), (None, 10, "CIRCUIT_LOCK:T"))
        self.assertEqual(execute(order("BUY", 10), down, 100.0, 1e9, 1e6, 0, m)[0]["qty"], 10)

    def test_lock_needs_a_flat_bar_at_the_band(self):
        lock = CircuitLock({"LargeCap": 20, "SmallCap": 5}, {"TIGHT": 2.0}.get)
        self.assertTrue(lock.locked("BUY", bar(120.0), 100.0, "T", "LargeCap"))
        self.assertFalse(lock.locked("BUY", bar(120.0, h=121.0), 100.0, "T", "LargeCap"))  # traded through the day: not flat
        self.assertFalse(lock.locked("BUY", bar(119.0), 100.0, "T", "LargeCap"))  # flat but short of the band
        self.assertFalse(lock.locked("SELL", bar(120.0), 100.0, "T", "LargeCap"))  # an up lock does not block a sell
        self.assertTrue(lock.locked("BUY", bar(102.0), 100.0, "TIGHT", "LargeCap"))  # the name's own band wins over the bucket's
        self.assertTrue(lock.locked("SELL", bar(95.0), 100.0, "T", "SmallCap"))
        self.assertFalse(lock.locked("BUY", bar(150.0), 100.0, "T", "MidCap"))  # no band for the bucket or name: off
        for prev in (None, float("nan"), 0.0):
            self.assertFalse(lock.locked("BUY", bar(120.0), prev, "T", "LargeCap"))
        for missing in (float("nan"), pd.NA):  # an unknown High or Low is not a flat bar, and never an error
            self.assertFalse(lock.locked("BUY", bar(120.0, h=missing), 100.0, "T", "LargeCap"))
            self.assertFalse(lock.locked("SELL", bar(80.0, low=missing), 100.0, "T", "LargeCap"))

    def test_bands_are_percent_as_the_surveillance_file_stores_them(self):
        lock = CircuitLock({}, lambda t: 10.0)
        self.assertTrue(lock.locked("BUY", bar(110.0), 100.0, "T", "LargeCap"))
        self.assertFalse(lock.locked("BUY", bar(109.9), 100.0, "T", "LargeCap"))

    def test_lock_at_a_tick_rounded_limit_from_a_non_round_close(self):
        """The limit lands on the 0.05 tick, so a real lock usually moves a little less than the band: one tick of tolerance."""
        lock = CircuitLock({"LargeCap": 20}, lambda t: None)
        self.assertTrue(lock.locked("BUY", bar(121.60), 101.37, "T", "LargeCap"))  # limit 121.644 trades at 121.60: a 19.96% move
        self.assertTrue(lock.locked("SELL", bar(81.10), 101.37, "T", "LargeCap"))  # limit 81.096 trades at 81.10
        self.assertFalse(lock.locked("BUY", bar(121.50), 101.37, "T", "LargeCap"))  # flat, but more than a tick short of the band
        self.assertFalse(lock.locked("BUY", bar(115.00), 101.37, "T", "LargeCap"))  # flat and clearly short of the band
        self.assertFalse(lock.locked("SELL", bar(121.60), 101.37, "T", "LargeCap"))  # an up lock still does not block a sell

    def test_every_tick_rounded_limit_is_a_lock(self):
        rng = random.Random(11)
        for _ in range(2000):
            prev, band = round(rng.uniform(10, 5000) * 20) / 20, rng.choice([2.0, 5.0, 10.0, 20.0])
            lock = CircuitLock({"LargeCap": band}, lambda t: None)
            up, down = prev * (1 + band / 100), prev * (1 - band / 100)
            for price in (round(up * 20) / 20, math.floor(up * 20) / 20):  # nearest tick and rounded inward
                self.assertTrue(lock.locked("BUY", bar(price), prev, "T", "LargeCap"), (prev, band, price))
            for price in (round(down * 20) / 20, math.ceil(down * 20) / 20):
                self.assertTrue(lock.locked("SELL", bar(price), prev, "T", "LargeCap"), (prev, band, price))
            self.assertFalse(lock.locked("BUY", bar(math.floor(up * 20) / 20 - 0.10), prev, "T", "LargeCap"), (prev, band))
            self.assertFalse(lock.locked("SELL", bar(math.ceil(down * 20) / 20 + 0.10), prev, "T", "LargeCap"), (prev, band))

    def test_no_positive_band_is_no_lock(self):
        for bucket_band in (0.0, -5.0, float("nan"), None):
            self.assertFalse(CircuitLock({"LargeCap": bucket_band}, lambda t: None).locked("BUY", bar(150.0), 100.0, "T", "LargeCap"))
        for name_band in (0.0, -5.0):  # the name's own band says no band: the bucket's does not apply
            self.assertFalse(CircuitLock({"LargeCap": 20}, lambda t, b=name_band: b).locked("BUY", bar(150.0), 100.0, "T", "LargeCap"))
        self.assertTrue(CircuitLock({"LargeCap": 20}, lambda t: float("nan")).locked("BUY", bar(120.0), 100.0, "T", "LargeCap"))

    def test_sell_at_a_lock_carries_at_most_what_is_held(self):
        m = Models(COSTS, circuit=CircuitLock({"LargeCap": 20}, lambda t: None))
        self.assertEqual(execute(order("SELL", 10), bar(80.0), 100.0, 1e9, 0.0, 3, m), (None, 3, "CIRCUIT_LOCK:T"))


class VolumeCapTests(unittest.TestCase):
    def test_max_qty(self):
        cap = VolumeCap({"LargeCap": 0.01, "SmallCap": 0.005})
        self.assertEqual(cap.max_qty("LargeCap", 12_345), 123)
        self.assertEqual([VolumeCap({"LargeCap": p / 100}).max_qty("LargeCap", 100) for p in range(1, 101)], list(range(1, 101)))  # 29% gave 28
        self.assertEqual(cap.max_qty("SmallCap", 12_345), 61)
        self.assertIsNone(cap.max_qty("MidCap", 12_345))  # no cap for the bucket: off
        self.assertEqual(cap.max_qty("LargeCap", float("nan")), 0)  # no known volume: nothing fills
        self.assertIsNone(VolumeCap(None).max_qty("LargeCap", 12_345))

    def test_volume_cap_returns_remainder(self):
        m = Models(COSTS, volume_cap=VolumeCap({"LargeCap": 0.01}))
        fill, remaining, warning = execute(order("BUY", 100), bar(50.0, v=4_000), 50.0, 1e9, 1e6, 0, m)
        self.assertEqual((fill, remaining, warning), (fills.fill_action(COSTS, order("BUY", 40), 50.0, 1e6, 0)[0], 60, None))
        fill, remaining, _ = execute(order("SELL", 100), bar(50.0, v=4_000), 50.0, 1e9, 0.0, 100, m)
        self.assertEqual((fill["qty"], remaining), (40, 60))
        self.assertEqual(execute(order("BUY", 100), bar(50.0, v=0), 50.0, 1e9, 1e6, 0, m), (None, 100, None))
        fill, remaining, _ = execute(order("BUY", 30), bar(50.0, v=4_000), 50.0, 1e9, 1e6, 0, m)
        self.assertEqual((fill["qty"], remaining), (30, 0))  # under the cap: all of it

    def test_cash_shrink_is_a_shortfall_not_a_remainder(self):
        m = Models(COSTS, volume_cap=VolumeCap({"LargeCap": 0.01}))
        fill, remaining, warning = execute(order("BUY", 100), bar(50.0, v=4_000), 50.0, 1e9, 1_000.0, 0, m)
        self.assertEqual((remaining, warning), (60, "SHADOW_SHORTFALL:T"))  # 40 capped, then cash shrinks it further
        self.assertLess(fill["qty"], 40)

    def test_sqrt_bps_use_the_capped_size(self):
        m = Models(COSTS, slippage=SqrtSlippage(COSTS, {"LargeCap": 40}), volume_cap=VolumeCap({"LargeCap": 0.01}))
        fill, remaining, _ = execute(order("BUY", 400), bar(100.0, v=10_000), 100.0, 10_000.0, 1e7, 0, m)
        frac = charge_model.slippage(COSTS, "LargeCap", 1.0) + 40 / 10000  # 100 capped x 100 = the ADV value
        self.assertEqual((fill["qty"], fill["price"], remaining), (100, round(100.0 * (1 + frac), 4), 300))

    def test_unknown_volume_fills_nothing_and_carries_the_order(self):
        m = Models(COSTS, volume_cap=VolumeCap({"LargeCap": 0.01}))
        for v in (float("nan"), None, pd.NA):
            self.assertEqual(VolumeCap({"LargeCap": 0.01}).max_qty("LargeCap", v), 0)
            self.assertEqual(execute(order("BUY", 100), bar(50.0, v=v), 50.0, 1e9, 1e6, 0, m), (None, 100, None))

    def test_no_open_with_the_cap_on_carries_nothing(self):
        """A missing open is the broker's retry, so remaining is 0 in every mode, as with every model off."""
        everything = Models(COSTS, slippage=SqrtSlippage(COSTS, {"LargeCap": 40}), volume_cap=VolumeCap({"LargeCap": 0.01}),
                            circuit=CircuitLock({"LargeCap": 20}, lambda t: None))
        for m in (Models(COSTS, volume_cap=VolumeCap({"LargeCap": 0.01})), everything):
            for op in (float("nan"), None, 0.0, pd.NA):
                b = {**bar(50.0, v=4_000), "Open": op}
                self.assertEqual(execute(order("BUY", 100), b, 50.0, 1e9, 1e6, 0, m), (None, 0, "SHADOW_NO_OPEN:T"))
                self.assertEqual(execute(order("SELL", 100), b, 50.0, 1e9, 0.0, 100, m), (None, 0, "SHADOW_NO_OPEN:T"))

    def test_sell_remaining_and_slippage_use_what_is_held(self):
        m = Models(COSTS, volume_cap=VolumeCap({"LargeCap": 0.01}))
        fill, remaining, _ = execute(order("SELL", 400), bar(50.0, v=5_000), 50.0, 1e9, 0.0, 100, m)
        self.assertEqual((fill["qty"], remaining), (50, 50))  # 100 held, 50 capped: 50 left, not 350
        self.assertEqual(execute(order("SELL", 400), bar(50.0, v=0), 50.0, 1e9, 0.0, 100, m), (None, 100, None))
        self.assertEqual(execute(order("SELL", 400), bar(50.0, v=5_000), 50.0, 1e9, 0.0, 0, m), (None, 0, None))  # nothing held
        s = Models(COSTS, slippage=SqrtSlippage(COSTS, {"LargeCap": 40}))
        fill, remaining, _ = execute(order("SELL", 400), bar(100.0), 100.0, 10_000.0, 0.0, 100, s)
        frac = charge_model.slippage(COSTS, "LargeCap", 1.0) + 40 / 10000  # 100 held x 100 = the ADV value, not 400 x 100
        self.assertEqual((fill["qty"], fill["price"], remaining), (100, round(100.0 * (1 - frac), 4), 0))

    def test_lock_wins_over_cap(self):
        m = Models(COSTS, volume_cap=VolumeCap({"LargeCap": 0.01}), circuit=CircuitLock({"LargeCap": 20}, lambda t: None))
        self.assertEqual(execute(order("BUY", 100, ticker="X"), bar(120.0, v=4_000), 100.0, 1e9, 1e6, 0, m), (None, 100, "CIRCUIT_LOCK:X"))


class FillActionOverrideTests(unittest.TestCase):
    def test_bps_override_none_is_todays_slippage(self):
        o = order("BUY", 10, "MidCap")
        self.assertEqual(fills.fill_action(COSTS, o, 100.0, 1e6, 0, bps=None), fills.fill_action(COSTS, o, 100.0, 1e6, 0))
        fill, _ = fills.fill_action(COSTS, o, 100.0, 1e6, 0, bps=0.01)
        self.assertEqual(fill["price"], 101.0)
        self.assertTrue(math.isclose(fill["cash_delta"], -(1010.0 + charge_model.buy_charges(COSTS, 10 * 100.0 * 1.01))))


if __name__ == "__main__":
    unittest.main()
