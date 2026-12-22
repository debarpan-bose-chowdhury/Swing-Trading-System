"""backtest.parity: the comparison logic, on the synthetic world whose live replay the live_rules tests already match."""

import contextlib
import copy
import io
import json
import shutil
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

from app.cli import Gate
from app.risk.common import iso
from backtest import data as bt_data
from backtest import parity
from marketdata.core.models import Action
from tests.backtest.helpers import BUCKETS, REPO, World, bt_config, bucket_caps


class Helpers(unittest.TestCase):
    def test_sample_dates_takes_the_newest_and_an_even_spread_of_the_rest(self):
        dates = [f"d{i:03d}" for i in range(100)]
        got = parity.sample_dates(dates, 3, 4)
        self.assertEqual([d for d, k in got if k == "recent"], ["d097", "d098", "d099"])
        spread = [d for d, k in got if k == "history"]
        self.assertEqual(len(spread), 4)
        self.assertEqual(spread[0], "d000")
        self.assertLess(spread[-1], "d097")
        self.assertEqual(parity.sample_dates(dates[:2], 5, 5), [("d000", "recent"), ("d001", "recent")])
        self.assertEqual(parity.sample_dates([], 3, 3), [])

    def test_diff_names_what_differs(self):
        a = {"regime": {"raw": "BULL", "active": "BULL"}, "composition": {"LargeCap": 1.0},
             "buckets": {"LargeCap": {"strategy": {"x": 1}, "selected": [{"ticker": "A", "rank": 1, "score": 1.0}, {"ticker": "B", "rank": 2, "score": 0.5}]}}}
        self.assertEqual(parity.diff(a, copy.deepcopy(a), 1e-9), ([], 0.0))
        b = copy.deepcopy(a)
        b["regime"]["active"] = "BEAR"
        b["buckets"]["LargeCap"]["selected"][1] = {"ticker": "C", "rank": 2, "score": 0.5}
        out, _ = parity.diff(a, b, 1e-9)
        self.assertTrue(any("regime" in x for x in out))
        self.assertTrue(any("only backtest ['B'], only live ['C']" in x for x in out))
        c = copy.deepcopy(a)
        c["buckets"]["LargeCap"]["selected"][0]["score"] = 1.01
        self.assertTrue(parity.diff(a, c, 1e-9)[0])
        out, worst = parity.diff(a, c, 0.02, numbers_fail=False)
        self.assertEqual(out, [])
        d = copy.deepcopy(a)
        d["buckets"]["LargeCap"]["selected"].reverse()
        self.assertTrue(any("different order" in x for x in parity.diff(a, d, 1e-9)[0]))


class OnTheSyntheticWorld(World):
    def setUp(self):
        super().setUp()
        self.tg = parity.Backtest(self.data, self.cfg, self.md.calendar())
        self.replay = lambda acfg, d: self.live(d)

    def test_the_backtest_matches_the_apps_replay_on_recent_and_older_dates(self):
        part = parity.check_targets(self.cfg, self.tg, 4, 4, self.replay)
        self.assertEqual(len(part["rows"]), 8)
        self.assertEqual({r["status"] for r in part["rows"]}, {"MATCH"}, part["rows"])

    def test_a_dividend_or_split_after_the_replayed_dates_is_not_a_difference(self):
        """Regression: the replay compared absolute price and trendMa, but the app adjusts as known on the rebalance date and the
        backtest's data as known on the store's newest day, so any pick with a later dividend or split was a DIFF (exit 1)."""
        late = self.days[-1]  # after every replayed rebalance date but the newest, which knows it too
        acts = []
        for i, s in enumerate(sorted(self.data.series)):
            close = float(self.frames[s].Close.iloc[-2])
            acts.append(Action(s, late, "split", 2.0, None, "test") if i % 2 else Action(s, late, "dividend", None, round(0.05 * close, 2), "test"))
        self.market.write(actions=acts)
        tg = parity.Backtest(bt_data.load_pit(self.md, bt_config("config"), None), self.cfg, self.md.calendar())
        d = [x for x, a in zip(tg.dates, tg.active, strict=True) if a != "Unknown"][-2]
        mine, live = tg.build(d), self.live(d)
        picked = [(p, q) for b in mine["buckets"] for p, q in zip(mine["buckets"][b]["selected"], live["buckets"][b]["selected"], strict=True)]
        self.assertTrue(picked and all(p["price"] != q["price"] for p, q in picked))  # the levels do differ: the test bites
        part = parity.check_targets(self.cfg, tg, 4, 4, self.replay)
        self.assertEqual({r["status"] for r in part["rows"]}, {"MATCH"}, part["rows"])

    def test_the_price_to_trend_ratio_still_catches_a_real_difference(self):
        a = {"regime": {"raw": "BULL", "active": "BULL"}, "composition": {"LargeCap": 1.0},
             "buckets": {"LargeCap": {"strategy": {}, "selected": [{"ticker": "A", "rank": 1, "momentum": 0.2, "price": 110.0, "trendMa": 100.0}]}}}
        b = copy.deepcopy(a)
        b["buckets"]["LargeCap"]["selected"][0].update(price=55.0, trendMa=50.0)  # the same ratio on another scale
        self.assertEqual(parity.diff(a, b, parity.REPLAY_TOL), ([], 0.0))
        b["buckets"]["LargeCap"]["selected"][0]["trendMa"] = 50.01
        out, _ = parity.diff(a, b, parity.REPLAY_TOL)
        self.assertEqual(len(out), 1)
        self.assertIn("A price/trendMa", out[0])
        c = copy.deepcopy(a)
        c["buckets"]["LargeCap"]["selected"][0].update(price=1.0, trendMa=0.0)  # no trend test: the price is not compared
        d = copy.deepcopy(c)
        d["buckets"]["LargeCap"]["selected"][0]["price"] = 2.0
        self.assertEqual(parity.diff(c, d, parity.REPLAY_TOL)[0], [])

    def test_a_different_config_is_caught(self):
        other = copy.deepcopy(self.cfg)
        other["strategies"]["BULL"]["LargeCap"]["top_n"] = 1
        part = parity.check_targets(self.cfg, parity.Backtest(self.data, other, self.md.calendar()), 6, 0, self.replay)
        self.assertIn("DIFF", {r["status"] for r in part["rows"]})

    def test_a_refused_replay_is_reported_not_counted_as_a_mismatch(self):
        def refuse(acfg, d):
            raise Gate("Ticker Data has not finished")
        part = parity.check_targets(self.cfg, self.tg, 2, 0, refuse)
        self.assertEqual({r["status"] for r in part["rows"]}, {"LIVE_REFUSED"})
        self.assertIn("Ticker Data has not finished", part["rows"][0]["detail"])

    def test_parity_reports_a_crash_as_a_failure(self):
        """Only the app's Gate is a refusal: any other error from the replay stops the check, and the CLI exits 1 saying FAILED."""
        def crash(acfg, d):
            raise KeyError("strategies")
        with self.assertRaises(KeyError):
            parity.check_targets(self.cfg, self.tg, 2, 0, crash)
        err = io.StringIO()
        out = self.root / "out"  # the temp directory, never the checkout
        with (patch.object(parity.config, "load", return_value={"paths": {"data": str(out)}, "universe": {}}),
              patch.object(parity.analyst_common, "load_config", return_value=self.cfg),
              patch.object(parity.risk_common, "load_config", return_value={"paths": {"risk": str(self.root / "data/risk")}}),
              patch.object(parity.bt_data, "load_pit", return_value=self.data), patch.object(parity, "live_replay", side_effect=KeyError("x")),
              contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err)):
            code = parity.main(["--targets", "--recent", "1", "--spread", "0"])
        self.assertEqual(code, 1)
        self.assertIn("parity: FAILED: KeyError", err.getvalue())
        self.assertFalse((out / "parity/report.json").exists())  # nothing written: a crash is not a report

    def test_stored_target_files_are_compared_and_numbers_get_a_tolerance(self):
        d = [x for x, a in zip(self.tg.dates, self.tg.active, strict=True) if a != "Unknown"][-1]
        live = self.live(d)
        folder = Path(self.cfg["paths"]["analyst"]) / "targets"
        folder.mkdir(parents=True)
        pick = next(e["selected"][0] for e in live["buckets"].values() if e["selected"])
        pick["momentum"] = pick["momentum"] * 1.001  # a revised adjusted close: within the stored tolerance
        (folder / f"targets_{d}.json").write_text(json.dumps(live), encoding="utf-8")
        rows = [r for r in parity.check_targets(self.cfg, self.tg, 0, 0, self.replay)["rows"] if r["source"] == "stored"]
        self.assertEqual([r["status"] for r in rows], ["MATCH"])
        pick["ticker"] = "ZZZ"  # a different pick is never tolerated
        (folder / f"targets_{d}.json").write_text(json.dumps(live), encoding="utf-8")
        rows = [r for r in parity.check_targets(self.cfg, self.tg, 0, 0, self.replay)["rows"] if r["source"] == "stored"]
        self.assertEqual([r["status"] for r in rows], ["DIFF"])

    def test_stored_signals_are_checked_for_regime_rebalance_rule_execution_date_and_caps(self):
        cal = self.md.calendar()
        d = [x for x, a in zip(self.tg.dates, self.tg.active, strict=True) if a != "Unknown" and date.fromisoformat(x).weekday() == 4][-1]  # a full week
        mine, _ = self.tg.regimes(d)
        rcfg = {"paths": {"risk": str(self.root / "data/risk")}, "exposure": {"regimeCap": {mine["active"]: 0.8}}}
        sig = {"asOf": d, "regime": dict(mine), "weekly": {"included": True}, "executionDate": iso(cal.execution_date(date.fromisoformat(d))),
               "exposure": {"regimeCap": 0.8, "ladderCap": 1.0, "finalCap": 0.8}}
        folder = self.root / "data/risk/signals"
        folder.mkdir(parents=True)
        (folder / f"signals_{d}.json").write_text(json.dumps(sig), encoding="utf-8")
        rows = parity.check_signals(rcfg, self.tg, cal)["rows"]
        self.assertEqual([r["status"] for r in rows], ["MATCH"], rows)
        sig["regime"]["active"] = "BEAR" if mine["active"] != "BEAR" else "BULL"
        sig["executionDate"] = "1999-01-01"
        sig["exposure"]["finalCap"] = 0.9
        (folder / f"signals_{d}.json").write_text(json.dumps(sig), encoding="utf-8")
        row = parity.check_signals(rcfg, self.tg, cal)["rows"][0]
        self.assertEqual(row["status"], "DIFF")
        self.assertGreaterEqual(len(row["detail"]), 3)

    def test_caps_of_schema_1_files_with_no_ladder_cap_and_of_schema_2_files(self):
        """A schema-1 file written while the live run had no risk manager carries ladderCap null (it was a TypeError); a schema-2
        file's finalCap is the lower of regimeCap and the review's invested cap, never above the drawdown cap."""
        self.assertEqual(parity.cap_problems({"exposure": {"regimeCap": 0.8, "ladderCap": None, "finalCap": 0.8}}), [])
        self.assertEqual(len(parity.cap_problems({"exposure": {"regimeCap": 0.8, "ladderCap": None, "finalCap": 0.7}})), 1)
        two = {"schemaVersion": 2, "exposure": {"regimeCap": 1.0, "ladderCap": 0.9, "finalCap": 0.6}, "limits": {"investedCapPct": 0.6}}
        self.assertEqual(parity.cap_problems(two), [])
        self.assertEqual(len(parity.cap_problems({**two, "exposure": {**two["exposure"], "finalCap": 0.9}})), 1)
        self.assertEqual(len(parity.cap_problems({**two, "limits": {"investedCapPct": 0.95}, "exposure": {**two["exposure"], "finalCap": 0.95}})), 1)
        self.assertEqual(len(parity.cap_problems({"schemaVersion": 2, "exposure": {"regimeCap": 1.0, "ladderCap": None, "finalCap": 1.0}})), 1)

    def test_summarize_lists_only_the_non_matches(self):
        lines = parity.summarize(
            "targets",
            {"rows": [{"date": "a", "status": "MATCH", "detail": []}, {"date": "b", "status": "DIFF", "detail": ["x"], "kind": "recent", "source": "replay"}]},
        )
        self.assertIn("2 checked", lines[0])
        self.assertEqual(len(lines), 2)
        self.assertIn("b DIFF", lines[1])


class Cli(World):
    def test_check_lists_the_inputs_and_returns_ok_without_comparing(self):
        shutil.copytree(REPO / "backtest/config", "backtest/config")
        shutil.copytree(REPO / "app/config", "app/config", dirs_exist_ok=True)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = parity.main(["--check"])
        self.assertEqual(code, 0)
        self.assertIn("stored live targets 0, stored live signals 0", out.getvalue())


class Universe(World):
    def test_a_replay_uses_the_newest_bucket_file_unless_the_apps_own_date_rule_is_asked_for(self):
        tg = parity.Backtest(self.data, self.cfg, self.md.calendar())
        d = [x for x, a in zip(tg.dates, tg.active, strict=True) if a != "Unknown"][-1]
        self.market.clear("market_caps").write(caps=bucket_caps(BUCKETS, self.days[-1]))  # the only caps are dated after d
        md = self.market.open()
        self.assertLess(d, self.days[-1])
        got = parity.live_replay(md, self.cfg, d)
        self.assertEqual(parity.diff(tg.build(d), got, 1e-9)[0], [])
        with self.assertRaisesRegex(ValueError, "no market caps on or before"):
            parity.live_replay(md, self.cfg, d, app_universe=True)

    def test_pick_gaps_and_their_explanation_name_the_cause(self):
        tg = parity.Backtest(self.data, self.cfg, self.md.calendar())
        d = [x for x, a in zip(tg.dates, tg.active, strict=True) if a != "Unknown"][-1]
        mine = tg.build(d)
        live = copy.deepcopy(mine)
        bucket = next(b for b, e in live["buckets"].items() if e["selected"])
        live["buckets"][bucket]["selected"][0]["ticker"] = "GONE"
        gaps = parity.pick_gaps(mine, live)
        self.assertEqual(list(gaps), [bucket])
        only_mine, only_live = gaps[bucket]
        self.assertEqual(only_live, ["GONE"])
        lines = parity.explain_gaps(gaps, tg, self.md, bt_data.live_rules("config"), d)
        self.assertTrue(any("live-only GONE: in the backtest universe NO; store unknown" in x for x in lines), lines)
        self.assertTrue(any(f"backtest-only {only_mine[0]}: in the buckets of the day yes; store active" in x for x in lines), lines)
        self.assertTrue(any(f"newest market caps {self.days[0]}; newest on or before {d}: {self.days[0]}" in x for x in lines), lines)
