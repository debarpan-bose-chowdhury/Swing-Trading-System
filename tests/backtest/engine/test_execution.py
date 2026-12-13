"""The engine's execution models: with every model off, execute is shadow.fill_action exactly; size-based slippage, a volume
cap that spills the rest to later sessions, and circuit locks inferred from a flat bar at the band."""

import math
import random
import unittest

from app.analyst import common, costs
from app.risk import shadow
from backtest.engine.execution import CircuitLock, FixedSlippage, Models, SqrtSlippage, VolumeCap, execute

COSTS = common.load_config()["costs"]
BUCKETS = ["LargeCap", "MidCap", "SmallCap"]


def order(side: str, qty: int, bucket: str = "LargeCap", ticker: str = "T") -> dict:
    return {"ticker": ticker, "bucket": bucket, "side": side, "qty": qty}


def bar(o: float, h: float | None = None, low: float | None = None, c: float | None = None, v: float = 1e6) -> dict:
    return {"Open": o, "High": o if h is None else h, "Low": o if low is None else low, "Close": o if c is None else c, "Volume": v}


class ModelsOffTests(unittest.TestCase):
    def test_models_off_equal_fill_action(self):
        rng = random.Random(9)
        off = Models(COSTS)
        fixed = Models(COSTS, slippage=FixedSlippage(COSTS))  # explicit fixed bps is the same as no model
        for _ in range(200):
            side = rng.choice(["BUY", "SELL"])
            o = order(side, rng.randint(0, 600), rng.choice(BUCKETS + ["Unknown"]))
            op = rng.choice([None, float("nan"), 0.0] + [round(rng.uniform(1, 5000), 2)] * 12)
            cash, held = round(rng.uniform(0, 1_000_000), 2), rng.randint(0, 400)
            b = bar(op if op is not None else float("nan"), v=rng.uniform(0, 1e7))
            prev, adv = rng.uniform(1, 5000), rng.uniform(0, 1e9)
            fill, warning = shadow.fill_action(COSTS, o, op, cash, held)
            self.assertEqual(execute(o, b, prev, adv, cash, held, off), (fill, 0, warning))
            self.assertEqual(execute(o, b, prev, adv, cash, held, fixed), (fill, 0, warning))


class SlippageTests(unittest.TestCase):
    def test_fixed_slippage_is_todays_bucket_bps(self):
        s = FixedSlippage(COSTS)
        for b in BUCKETS + ["Unknown"]:
            self.assertEqual(s.bps(b, 1e6, 1e7), costs.slippage(COSTS, b, 1.0))

    def test_sqrt_slippage_values(self):
        s = SqrtSlippage(COSTS, {"LargeCap": 40, "SmallCap": 100})  # k in basis points, as slippageBpsPerSide
        fixed = costs.slippage(COSTS, "LargeCap", 1.0)
        self.assertAlmostEqual(s.bps("LargeCap", 5e6, 5e6), fixed + 40 / 10000)  # order = ADV: fixed + k
        self.assertAlmostEqual(s.bps("LargeCap", 1.25e6, 5e6), fixed + 40 / 10000 * 0.5)  # a quarter of ADV: half of k
        self.assertAlmostEqual(s.bps("SmallCap", 4e6, 1e6), costs.slippage(COSTS, "SmallCap", 1.0) + 100 / 10000 * 2)
        self.assertEqual(s.bps("MidCap", 5e6, 5e6), costs.slippage(COSTS, "MidCap", 1.0))  # no k for the bucket: fixed only
        for adv in (0.0, -1.0, float("nan")):
            self.assertEqual(s.bps("LargeCap", 5e6, adv), fixed)  # no ADV: fixed only

    def test_sqrt_slippage_sets_the_fill_price_at_the_requested_size(self):
        m = Models(COSTS, slippage=SqrtSlippage(COSTS, {"LargeCap": 40}))
        fill, remaining, warning = execute(order("BUY", 100), bar(500.0), 490.0, 50_000.0, 1e7, 0, m)
        frac = costs.slippage(COSTS, "LargeCap", 1.0) + 40 / 10000  # 100 x 500 = the ADV value
        self.assertEqual((fill["qty"], fill["price"], remaining, warning), (100, round(500.0 * (1 + frac), 4), 0, None))
        fill, _, _ = execute(order("SELL", 100), bar(500.0), 490.0, 50_000.0, 0.0, 100, m)
        self.assertEqual(fill["price"], round(500.0 * (1 - frac), 4))

    def test_buy_never_overdraws_with_sqrt_slippage(self):
        """Review Focus 5: a buy whose size-based slippage pushes cost over cash shrinks to what cash covers after charges."""
        m = Models(COSTS, slippage=SqrtSlippage(COSTS, dict.fromkeys(BUCKETS, 500)))
        # 1000 x 100 = 100,000 at the open would fit in 100,500 cash; ADV = order value adds 5% + 10 bps, so it must shrink
        fill, remaining, warning = execute(order("BUY", 1000), bar(100.0), 100.0, 100_000.0, 100_500.0, 0, m)
        price = 100.0 * (1 + costs.slippage(COSTS, "LargeCap", 1.0) + 500 / 10000)
        self.assertLess(fill["qty"], 1000)
        self.assertEqual((fill["price"], remaining, warning), (round(price, 4), 0, "SHADOW_SHORTFALL:T"))
        self.assertGreaterEqual(100_500.0 + fill["cash_delta"], 0)
        more = (fill["qty"] + 1) * price
        self.assertGreater(more + costs.buy_charges(COSTS, more), 100_500.0)  # one more share would not fit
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
        self.assertEqual((fill, remaining, warning), shadow.fill_action(COSTS, order("SELL", 10), 120.0, 0.0, 10)[:1] + (0, None))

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

    def test_bands_are_percent_as_the_surveillance_file_stores_them(self):
        lock = CircuitLock({}, lambda t: 10.0)
        self.assertTrue(lock.locked("BUY", bar(110.0), 100.0, "T", "LargeCap"))
        self.assertFalse(lock.locked("BUY", bar(109.9), 100.0, "T", "LargeCap"))


class VolumeCapTests(unittest.TestCase):
    def test_max_qty(self):
        cap = VolumeCap({"LargeCap": 0.01, "SmallCap": 0.005})
        self.assertEqual(cap.max_qty("LargeCap", 12_345), 123)
        self.assertEqual(cap.max_qty("SmallCap", 12_345), 61)
        self.assertIsNone(cap.max_qty("MidCap", 12_345))  # no cap for the bucket: off
        self.assertEqual(cap.max_qty("LargeCap", float("nan")), 0)  # no known volume: nothing fills
        self.assertIsNone(VolumeCap(None).max_qty("LargeCap", 12_345))

    def test_volume_cap_returns_remainder(self):
        m = Models(COSTS, volume_cap=VolumeCap({"LargeCap": 0.01}))
        fill, remaining, warning = execute(order("BUY", 100), bar(50.0, v=4_000), 50.0, 1e9, 1e6, 0, m)
        self.assertEqual((fill, remaining, warning), (shadow.fill_action(COSTS, order("BUY", 40), 50.0, 1e6, 0)[0], 60, None))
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
        frac = costs.slippage(COSTS, "LargeCap", 1.0) + 40 / 10000  # 100 capped x 100 = the ADV value
        self.assertEqual((fill["qty"], fill["price"], remaining), (100, round(100.0 * (1 + frac), 4), 300))

    def test_lock_wins_over_cap(self):
        m = Models(COSTS, volume_cap=VolumeCap({"LargeCap": 0.01}), circuit=CircuitLock({"LargeCap": 20}, lambda t: None))
        self.assertEqual(execute(order("BUY", 100, ticker="X"), bar(120.0, v=4_000), 100.0, 1e9, 1e6, 0, m), (None, 100, "CIRCUIT_LOCK:X"))


class FillActionOverrideTests(unittest.TestCase):
    def test_bps_override_none_is_todays_slippage(self):
        o = order("BUY", 10, "MidCap")
        self.assertEqual(shadow.fill_action(COSTS, o, 100.0, 1e6, 0, bps=None), shadow.fill_action(COSTS, o, 100.0, 1e6, 0))
        fill, _ = shadow.fill_action(COSTS, o, 100.0, 1e6, 0, bps=0.01)
        self.assertEqual(fill["price"], 101.0)
        self.assertTrue(math.isclose(fill["cash_delta"], -(1010.0 + costs.buy_charges(COSTS, 10 * 100.0 * 1.01))))


if __name__ == "__main__":
    unittest.main()
