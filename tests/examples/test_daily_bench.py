"""tests.examples.daily_bench on the daily run's test store: two real daily runs in its own sandbox, the first a rebalance day of
both settings, the second holding what it bought; what it timed and why a run would not count."""

import json
import os
from pathlib import Path
from unittest import mock

import numpy as np

from tests.app.daily_helpers import DailyEnv
from tests.examples import daily_bench

NAMES = {"LargeCap": [f"L{i}" for i in range(6)], "MidCap": [f"M{i}" for i in range(4)], "SmallCap": [f"S{i}" for i in range(4)]}
ONE_DAY = {"day": "2026-09-18", "status": "ok", "error": None, "runSeconds": 1.0, "steps": {},
           "portfolios": {p: {"status": "ok", "rebalance": True, "buys": 2} for p in ("live", "shadow", "paper-x")}}


class DailyBenchTests(DailyEnv):
    def setUp(self):
        super().setUp()
        n = len(self.days)
        self.index(closes=20000.0 * np.exp(0.0008 * np.arange(n)))  # a rising market: the sample's regime is not a bear
        for i, t in enumerate(t for ts in NAMES.values() for t in ts):  # each stock rising at its own pace, so the sample ranks and buys
            self.price(t, closes=(100.0 + 10 * i) * np.exp((0.0005 + i / 10000) * np.arange(n)), rng=2.0)
        self.buckets(day=self.days[0], **NAMES)  # the cap buckets from the start, so any day of the search has them
        for day in self.days[-30:]:
            self.surveillance(day=day)

    def bench(self, *argv: str) -> tuple[int, dict | None]:
        before, here = dict(os.environ), Path.cwd()
        with mock.patch.object(daily_bench, "load_config", side_effect=lambda stage, env=None: json.loads(json.dumps(self.cfg))), \
             mock.patch.object(daily_bench.market, "open_market", return_value=self.md), \
             mock.patch.object(daily_bench, "now", return_value=daily_bench.evening(self.days[-1])), mock.patch("builtins.print"):
            code = daily_bench.main(["--out", "out", *argv])
        self.assertEqual((dict(os.environ), Path.cwd()), (before, here))  # the sandbox's environment and folder are gone
        path = self.root / "out" / "daily_bench.json"
        return code, json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def test_two_real_runs_the_first_rebalancing_every_entry_and_the_second_holding(self):
        code, got = self.bench()
        self.assertEqual(got["problems"], [])
        self.assertEqual(code, 0)
        first, second = got["days"]
        self.assertLess(first["day"], second["day"])
        self.assertEqual(set(first["portfolios"]), {"live", "shadow", "paper-momentum_rotation.vol_adjusted_monthly"})
        self.assertTrue(all(p["rebalance"] and p["buys"] for p in first["portfolios"].values()))
        self.assertGreater(got["liveBuysFilled"], 0)
        self.assertEqual(second["portfolios"]["live"]["held"], got["liveBuysFilled"])
        for d in got["days"]:
            self.assertEqual(d["status"], "ok")
            self.assertTrue(any(line.startswith("Run time:") for line in d["digest"]))
            self.assertGreaterEqual(set(d["steps"]), {"check_gate", "run_day", "risk_facts", "commit", "run_shadow", "run_paper", "housekeeping"})
        self.assertEqual(got["slowestRunSeconds"], max(d["runSeconds"] for d in got["days"]))
        self.assertEqual(sorted(p.name for p in self.root.iterdir() if p.name == "out"), ["out"])
        self.assertFalse((self.risk / "signals").exists())  # nothing written to the test world's own risk folder

    def test_a_day_older_than_every_cap_snapshot_runs_on_the_newest_snapshots_buckets_and_says_so(self):
        self.cap_days.clear()
        self.buckets(day=self.days[-1], **NAMES)  # the store's first snapshot is its last day, as on a store filled recently
        code, got = self.bench()
        self.assertEqual((code, got["problems"]), (0, []))
        self.assertEqual((got["universeDay"], got["universe"]), (self.days[-1], 14))
        self.assertLess(got["days"][0]["day"], self.days[-1])

    def test_a_run_over_the_budget_exits_1(self):
        with mock.patch.object(daily_bench, "BUDGET_S", 0.0):
            code, got = self.bench()
        self.assertEqual((code, got["problems"]), (1, []))

    def test_a_day_that_is_not_a_trading_day_or_not_before_the_last_session_exits_2(self):
        self.assertEqual(self.bench("--day", "2026-09-19")[0], 2)  # a Saturday
        self.assertEqual(self.bench("--day", self.days[-1])[0], 2)  # no session after it

    def test_a_first_day_without_a_rebalance_exits_3_and_says_why(self):
        code, got = self.bench("--day", self.days[-3])  # a Wednesday: stops and sells only
        self.assertEqual(code, 3)
        self.assertTrue(any("no rebalance with buys on the first day" in p for p in got["problems"]))

    def test_no_rebalance_day_in_the_search_exits_3(self):
        with mock.patch.object(daily_bench, "rebalance_days", return_value=[]):
            self.assertEqual(self.bench(), (3, None))


def test_problems_name_a_failed_run_a_missing_portfolio_and_a_failed_check():
    failed = ONE_DAY | {"status": "error", "error": "boom", "runSeconds": None}
    short = ONE_DAY | {"portfolios": {"live": {"status": "check_failed", "rebalance": False, "buys": 0}}}
    got = daily_bench.problems([failed, short], 14)
    assert got == ["2026-09-18: the run did not write ok signals (error: boom)",
                   "2026-09-18: 1 portfolios ran, not the live, the shadow and the paper entry", "2026-09-18 live: check_failed"]
    assert daily_bench.problems([ONE_DAY, ONE_DAY], 14) == []


def test_problems_name_an_empty_universe_and_spare_a_paper_entry_that_only_watched_its_stops():
    watched = ONE_DAY | {"portfolios": ONE_DAY["portfolios"] | {"paper-x": {"status": "ok", "rebalance": False, "buys": 0}}}
    assert daily_bench.problems([watched, ONE_DAY], 14) == []
    assert daily_bench.problems([ONE_DAY, ONE_DAY], 0) == ["2026-09-18: no stock in the cap buckets (the store holds no market-cap snapshot)"]


def test_the_first_day_is_one_where_every_settings_file_rebalances_else_the_live_ones():
    with mock.patch.object(daily_bench, "now", return_value=daily_bench.evening("2026-09-25")), \
         mock.patch.object(daily_bench, "rebalance_days", return_value=[("2026-09-25", True), ("2026-09-18", False), ("2026-08-28", True)]):
        cal = mock.Mock(**{"last_final_session.return_value": daily_bench.date(2026, 9, 25)})
        assert daily_bench.first_day(None, {}, cal, None) == ("2026-08-28", "2026-09-25", 0)  # the last session has none after it
    with mock.patch.object(daily_bench, "now", return_value=daily_bench.evening("2026-09-25")), \
         mock.patch.object(daily_bench, "rebalance_days", return_value=[("2026-09-18", False), ("2026-09-11", False)]):
        assert daily_bench.first_day(None, {}, cal, None) == ("2026-09-18", "2026-09-25", 0)
