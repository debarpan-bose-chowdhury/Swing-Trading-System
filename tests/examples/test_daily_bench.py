"""tests.examples.daily_bench on the daily run's test store: it runs both settings of the sample, empty and holding, and writes
what it timed."""

import json
from unittest import mock

import numpy as np

from tests.app.daily_helpers import DailyEnv
from tests.app.live_helpers import FRIDAY
from tests.examples import daily_bench

NAMES = {"LargeCap": [f"L{i}" for i in range(6)], "MidCap": [f"M{i}" for i in range(4)], "SmallCap": [f"S{i}" for i in range(4)]}


class DailyBenchTests(DailyEnv):
    def setUp(self):
        super().setUp()
        n = len(self.days)
        self.index(closes=20000.0 * np.exp(0.0008 * np.arange(n)))  # a rising market: the sample's regime is not a bear
        for i, t in enumerate(t for ts in NAMES.values() for t in ts):  # each stock rising at its own pace, so the sample ranks and buys
            self.price(t, closes=(100.0 + 10 * i) * np.exp((0.0005 + i / 10000) * np.arange(n)), rng=2.0)
        self.buckets(**NAMES)
        self.surveillance()

    def bench(self, *argv: str) -> tuple[int, dict]:
        with mock.patch.object(daily_bench, "load_config", return_value=self.cfg), \
             mock.patch.object(daily_bench.market, "open_market", return_value=self.md), \
             mock.patch("builtins.print"):
            code = daily_bench.main(["--out", str(self.root), *argv])
        return code, json.loads((self.root / "daily_bench.json").read_text(encoding="utf-8"))

    def test_both_settings_run_empty_and_holding_and_the_estimate_is_reported(self):
        code, got = self.bench("--day", FRIDAY)
        self.assertEqual(code, 0)
        self.assertEqual((got["day"], got["universe"]), (FRIDAY, 14))
        self.assertEqual(set(got["sessions"]), {"regime_weekly", "vol_adjusted_monthly"})
        for runs in got["sessions"].values():
            self.assertEqual(set(runs), {"emptyBook", "holding"})
            self.assertEqual({r["status"] for r in runs.values()}, {"ok"})
            self.assertEqual(runs["emptyBook"]["held"], 0)
            self.assertGreater(len(runs["emptyBook"]["buys"]), 0)
            self.assertEqual(runs["holding"]["held"], len(runs["emptyBook"]["buys"]))
        self.assertEqual(set(got["shared"]), {"openStore", "calendar", "capBuckets", "surveillance", "benchmarkClose"})
        slowest = max(r["seconds"] for runs in got["sessions"].values() for r in runs.values())
        self.assertAlmostEqual(got["estimateSeconds"], sum(got["shared"].values()) + daily_bench.SESSIONS_A_DAY * slowest, places=0)

    def test_an_estimate_over_the_budget_exits_1(self):
        with mock.patch.object(daily_bench, "BUDGET_S", 0.0):
            code, got = self.bench("--day", FRIDAY)
        self.assertEqual(code, 1)
        self.assertEqual(got["budgetSeconds"], 0.0)

    def test_a_day_that_is_not_a_trading_day_exits_2(self):
        with mock.patch.object(daily_bench, "load_config", return_value=self.cfg), \
             mock.patch.object(daily_bench.market, "open_market", return_value=self.md), mock.patch("builtins.print"):
            self.assertEqual(daily_bench.main(["--day", "2026-09-26", "--out", str(self.root)]), 2)
