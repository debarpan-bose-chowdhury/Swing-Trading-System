"""Loss report and independent cross-checks on the synthetic world of the replay tests."""

import unittest

import pandas as pd

from backtest import diagnose, xcheck
from tests.backtest.test_replay import CAPITAL, Replay


class Diagnose(Replay):
    def setUp(self):
        super().setUp()
        self.r = self.sim()
        self.c = self.risk["costs"]

    def test_every_fill_has_a_reason(self):
        self.assertEqual(len(self.r.reasons), len(self.r.fills))
        self.assertTrue(all(self.r.reasons))

    def test_the_lots_explain_the_nav_change(self):
        df = diagnose.trades(self.r, self.data, self.c)
        self.assertGreater(len(df), 5)
        rec = diagnose.reconcile(self.r, df, CAPITAL)
        self.assertLess(abs(rec["unexplained"]), 1.0, rec)  # fills and closes are the whole story

    def test_report_has_the_tables(self):
        _, text = diagnose.report(self.r, self.data, self.c, CAPITAL)
        for part in ("by exitReason", "by bucket", "by regime and ladder rung", "unexplained"):
            self.assertIn(part, text)


class Account(Replay):
    def test_nav_rebuilt_from_fills_matches_the_engine(self):
        r = self.sim()
        got = xcheck.account(r, self.data, self.risk["costs"], CAPITAL)
        self.assertGreater(got["days"], 100)
        self.assertLess(got["maxNavGapInr"], 1.0, got)
        self.assertLess(got["maxChargeGapInr"], 0.01, got)

    def test_independent_charges_match_the_app(self):
        from app.analyst import costs
        c = self.risk["costs"]
        for n in (500.0, 9000.0, 50000.0, 2e6):
            self.assertAlmostEqual(xcheck.charges(c, "BUY", n), costs.buy_charges(c, n), places=6)
            self.assertAlmostEqual(xcheck.charges(c, "SELL", n), costs.sell_charges(c, n), places=6)


class Momentum(Replay):
    def test_plain_momentum_runs_and_stays_positive(self):
        nav = xcheck.momentum(self.data, self.targets.history, self.cfg["composition"], self.risk["costs"], self.start, self.end, CAPITAL,
                              xcheck.Spec("t", top_n=2, lookback=60, skip=5, min_adv_cr=0.0))
        self.assertEqual(len(nav), len([d for d in self.days if self.start <= d <= self.end]))
        self.assertTrue((nav > 0).all())
        self.assertAlmostEqual(nav.iloc[0], CAPITAL, delta=CAPITAL * 0.02)
        self.assertIn("cagr", xcheck.stats(nav))
        self.assertIsInstance(nav.index, pd.DatetimeIndex)



class Ablate(unittest.TestCase):
    def test_every_variant_is_a_valid_config(self):
        from app.analyst import common as analyst_common
        from app.risk import common as risk_common
        from backtest import ablate, world
        risk, analyst = risk_common.load_config("run"), analyst_common.load_config()
        for name, (r, a) in ablate.VARIANTS.items():
            with self.subTest(name):
                risk_common.validate(world.deep_merge(risk, r), "run")
                analyst_common.validate(world.deep_merge(analyst, a))


if __name__ == "__main__":
    unittest.main()
