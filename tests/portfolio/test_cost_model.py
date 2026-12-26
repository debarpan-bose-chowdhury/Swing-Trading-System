"""The one cost model (portfolio.core.charges with app/config/costs.json): Angel One's worked example, the brokerage floor, slippage
per side and group, and the check every loader runs before a rate is used (the daily run, the backtest and the portfolio)."""

import copy
import json
import unittest
from pathlib import Path

from portfolio.core import charges

REPO = Path(__file__).resolve().parents[2]
COSTS = json.loads((REPO / "app/config/costs.json").read_text(encoding="utf-8"))["costs"]


class KnownValues(unittest.TestCase):
    def test_one_lakh_round_trip(self):
        """₹1 lakh of NSE delivery: 142.34 to buy and 150.94 to sell (the worked example the old analyst tests carried)."""
        self.assertAlmostEqual(charges.buy_charges(COSTS, 100000), 142.34, places=2)
        self.assertAlmostEqual(charges.sell_charges(COSTS, 100000), 150.94, places=2)

    def test_brokerage_floor_on_a_tiny_order(self):
        self.assertGreater(charges.buy_charges(COSTS, 100), COSTS["brokerage"]["minInr"])

    def test_slippage_is_per_side_and_per_group(self):
        self.assertAlmostEqual(charges.slippage(COSTS, "SmallCap", 100000), 50 / 10000 * 100000)
        self.assertEqual(charges.slippage(COSTS, "Other", 100000), 0)


class Check(unittest.TestCase):
    def test_the_shipped_model_passes(self):
        charges.check_costs(COSTS, "costs.json")

    def test_every_fault_is_named(self):
        bad = copy.deepcopy(COSTS)
        bad["sttPct"] = -0.001
        bad["gstPct"] = "18%"
        bad["brokerage"]["minInr"] = True
        bad["slippageBpsPerSide"]["MidCap"] = None
        bad["sebiPct"] = float("inf")  # json.loads reads Infinity
        del bad["dpSellInr"]
        bad["extra"] = 1
        with self.assertRaises(ValueError) as e:
            charges.check_costs(bad, "costs.json")
        msg = str(e.exception)
        for part in ("costs.json", "sttPct=-0.001", "gstPct='18%'", "brokerage.minInr=True", "slippageBpsPerSide.MidCap=None",
                     "dpSellInr missing", "extra: unknown key", "sebiPct=inf"):
            self.assertIn(part, msg)

    def test_shapes(self):
        for bad, part in ((None, "must be an object"), ({**COSTS, "brokerage": 5}, "brokerage missing"),
                          ({**COSTS, "slippageBpsPerSide": []}, "slippageBpsPerSide missing"), ({**COSTS, "asOf": 2026}, "asOf=2026"),
                          ({**COSTS, "brokerage": {**COSTS["brokerage"], "cap": 1}}, "brokerage.cap: unknown key")):
            with self.subTest(part=part), self.assertRaisesRegex(ValueError, part):
                charges.check_costs(bad, "costs.json")


if __name__ == "__main__":
    unittest.main()
