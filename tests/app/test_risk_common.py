"""Config validation (the TDD table), --check on every stage, run_stage exit codes, lock, status and calendar helpers."""

import contextlib
import copy
import io
import json
import os
import time
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from app import stage as stage_module
from app.cli import Gate
from app.risk import common, evaluate, surveillance
from app.risk import run as risk_run
from app.risk.common import Report
from app.shared import market
from app.shared.clock import IST
from marketdata.errors import Busy
from portfolio.core.lots import anniversary
from tests.app.risk_helpers import Env
from tests.pids import dead_pid


class ShippedConfigTests(unittest.TestCase):
    """Run in the repository root: the config that ships in the image."""

    def test_shipped_config_loads_for_run_evaluate_and_surveillance(self):
        cfg = common.load_config("run")
        self.assertEqual(cfg["buckets"], ["LargeCap", "MidCap", "SmallCap"])
        self.assertIn("brokerage", cfg["costs"])  # the Analyst's cost model, read-only
        common.load_config("evaluate")
        common.load_config("surveillance")  # sources are now pre-configured with correct object format

    def test_every_stage_check(self):
        for stage, expected in (("run", 0), ("evaluate", 0), ("surveillance", 0)):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = stage_module.check_stage(common.COMPONENT, stage)
            self.assertEqual(code, expected, stage)
            self.assertIn("check ok" if expected == 0 else "check FAILED", out.getvalue() + err.getvalue())

    def test_check_flag_runs_no_stage_and_writes_nothing(self):
        ran = []
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
            patch("app.stage._logger", side_effect=AssertionError("no log")),
            patch.object(common, "run_lock", side_effect=AssertionError("no lock")),
            self.assertRaises(SystemExit) as cm,
        ):
            common.run_stage("run", lambda *a: ran.append(a), argv=["--check"])
        self.assertEqual((cm.exception.code, ran), (0, []))

    def test_check_fails_on_a_missing_config(self):
        with patch.object(common, "CONFIG_PATH", "app/config/missing.json"), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(stage_module.check_stage(common.COMPONENT, "run"), 1)

    def test_check_fails_on_a_market_data_config_that_does_not_load(self):
        with patch.dict(os.environ, {"MARKETDATA_CONFIG": "app/config/missing.json"}), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(stage_module.check_stage(common.COMPONENT, "run"), 1)
        self.assertIn("check FAILED", err.getvalue())

    def test_the_shipped_cash_flow_template_is_header_only(self):
        self.assertEqual(Path("app/config/cash_flows.csv").read_text().strip(), "date,type,amount_inr,note")

    def test_the_shipped_defaults_match_the_tdd(self):
        c = json.loads(Path("app/config/risk.json").read_text())
        self.assertEqual((c["sizing"]["riskPerPositionPct"], c["sizing"]["nameCapPct"], c["stops"]["atrMultiplier"], c["heat"]["capPct"]),
                         (0.0125, {"LargeCap": 0.10, "MidCap": 0.08, "SmallCap": 0.06}, 3.5, 0.12))
        self.assertEqual([(lv["drawdownPct"], lv["maxInvestedPct"]) for lv in c["ladder"]["levels"]], [(0.10, 0.75), (0.15, 0.5), (0.20, 0.25), (0.25, 0.0)])
        self.assertEqual(set(c["exposure"]["regimeCap"].values()), {1.0})
        self.assertEqual(c["tax"]["deferral"]["trendDays"], 150)  # the 150-day trend test the strategy used before the Risk Manager owned it
        self.assertFalse(c["placeholders"])
        self.assertEqual(c["stops"]["clampPct"], {"LargeCap": [0.10, 0.18], "MidCap": [0.14, 0.22], "SmallCap": [0.18, 0.28]})

    def test_the_shipped_minimum_order_never_exceeds_a_name_cap(self):
        """Stuck in cash: with a fixed Rs 25,000 minimum, every name cap was below it under Rs 2.5 lakh of NAV, so no buy could pass.
        The minimum is now the lower of the rupee floor and a share of NAV, and that share is below every bucket's name cap."""
        sz = json.loads(Path("app/config/risk.json").read_text())["sizing"]
        self.assertEqual((sz["minNewOrderInr"], sz["minAdjustmentInr"], sz["minNewOrderPct"], sz["minAdjustmentPct"]), (25000, 10000, 0.03, 0.015))
        self.assertLess(sz["minNewOrderPct"], min(sz["nameCapPct"].values()))
        for nav in (100000, 249356, 300000, 1000000):
            self.assertTrue(all(common.min_order(sz, nav, "NewOrder") < cap * nav for cap in sz["nameCapPct"].values()), nav)


class ValidationTests(Env):
    def bad(self, mutate, message, stage="run"):
        cfg = copy.deepcopy(self.cfg)
        mutate(cfg)
        with self.assertRaisesRegex(ValueError, message):
            common.validate(cfg, stage)

    def test_valid_config_passes(self):
        common.validate(copy.deepcopy(self.cfg), "run")

    def test_placeholders_block_run_only(self):
        self.bad(lambda c: c.update(placeholders=True), "placeholders", "run")
        cfg = copy.deepcopy(self.cfg)
        cfg["placeholders"] = True
        common.validate(cfg, "evaluate")

    def test_sizing(self):
        self.bad(lambda c: c["sizing"].update(riskPerPositionPct=0), "sizing")
        self.bad(lambda c: c["sizing"].update(cashBufferPct=1.5), "sizing")
        self.bad(lambda c: c["sizing"].update(minNewOrderInr=0), "sizing")
        self.bad(lambda c: c["sizing"].update(minAdjustmentPct=1.5), "sizing")
        self.bad(lambda c: c["sizing"]["nameCapPct"].update(SmallCap=0), "sizing")
        self.bad(lambda c: c["sizing"]["nameCapPct"].pop("SmallCap"), "nameCapPct needs an entry")  # a bucket of the Analyst's composition

    def test_stops(self):
        self.bad(lambda c: c["stops"].update(atrPeriod=1), "atrPeriod")
        self.bad(lambda c: c["stops"].update(atrMultiplier=0), "atrMultiplier")
        self.bad(lambda c: c["stops"].update(bucketFallback="NanoCap"), "bucketFallback")
        self.bad(lambda c: c["stops"]["clampPct"].update(SmallCap=[0.3, 0.2]), "clampPct")
        self.bad(lambda c: c["stops"]["clampPct"].update(SmallCap=[0.1, 1.0]), "clampPct")
        self.bad(lambda c: c["stops"]["clampPct"].pop("MidCap"), "clampPct")

    def test_ladder(self):
        self.bad(lambda c: c["ladder"].update(levels=[]), "ladder.levels")
        self.bad(
            lambda c: c["ladder"].update(levels=[{"drawdownPct": 0.2, "maxInvestedPct": 0.5}, {"drawdownPct": 0.1, "maxInvestedPct": 0.2}]), "ladder.levels"
        )  # not ascending
        self.bad(
            lambda c: c["ladder"].update(levels=[{"drawdownPct": 0.1, "maxInvestedPct": 0.2}, {"drawdownPct": 0.2, "maxInvestedPct": 0.5}]), "ladder.levels"
        )  # not descending
        self.bad(
            lambda c: c["ladder"].update(levels=[{"drawdownPct": 0.1 * i, "maxInvestedPct": 0.9 - 0.1 * i} for i in range(1, 8)]), "ladder.levels"
        )  # 7 levels
        self.bad(
            lambda c: c["ladder"].update(levels=[{"drawdownPct": 0.1, "maxInvestedPct": 0.0}, {"drawdownPct": 0.2, "maxInvestedPct": 0.0}]), "ladder.levels"
        )  # only the last may be 0
        self.bad(lambda c: c["ladder"].update(restartFrom="soon"), "restartFrom")
        self.bad(lambda c: c["ladder"]["reRisk"].update(consecutiveWeeks=0), "reRisk")
        cfg = copy.deepcopy(self.cfg)
        cfg["ladder"]["restartFrom"] = "2026-10-05"
        common.validate(cfg, "run")

    def test_exposed_numbers_are_range_checked_and_default_to_the_old_values(self):
        c = self.cfg
        self.assertEqual((c["sizing"]["noTradeBand"]["floorPct"], c["ladder"]["reRisk"]["rungsPerWeek"], c["ladder"]["restartRungOffset"]), (0.025, 1, 1))
        self.assertEqual((c["shadow"]["carryOverDays"], c["evaluator"]["tradingDaysPerYear"]), (7, 252))
        self.bad(lambda c: c["sizing"]["noTradeBand"].update(floorPct=1.5), "floorPct")
        self.bad(lambda c: c["sizing"]["noTradeBand"].update(floorPct="x"), "floorPct")
        self.bad(lambda c: c["ladder"]["reRisk"].update(rungsPerWeek=0), "rungsPerWeek")
        self.bad(lambda c: c["ladder"].update(restartRungOffset=0), "restartRungOffset")
        self.bad(lambda c: c["ladder"].update(restartRungOffset=5), "restartRungOffset")  # four levels
        self.bad(lambda c: c["shadow"].update(carryOverDays=-1), "carryOverDays")
        self.bad(lambda c: c["evaluator"].update(tradingDaysPerYear=0), "tradingDaysPerYear")
        cfg = copy.deepcopy(self.cfg)
        cfg["ladder"]["restartRungOffset"] = 4
        common.validate(cfg, "run")

    def test_dead_stop_keys_must_hold_the_only_implemented_values(self):
        self.bad(lambda c: c["stops"].update(atrMethod="ema"), "atrMethod")
        self.bad(lambda c: c["stops"].update(priceBasis="Close"), "priceBasis")

    def test_exposure_heat_and_liquidity(self):
        self.bad(lambda c: c["exposure"]["regimeCap"].update(SIDEWAYS=1.0), "exposure.regimeCap")
        self.bad(lambda c: c["exposure"]["regimeCap"].update(BULL=1.5), "exposure.regimeCap")
        self.bad(lambda c: c["heat"].update(capPct=0), "heat")
        self.bad(lambda c: c["liquidity"]["maxParticipationPct"].update(SmallCap=2), "liquidity")
        self.bad(lambda c: c["liquidity"].update(advDays=0), "liquidity")

    def test_surveillance_sources_are_required_by_no_stage(self):
        cfg = copy.deepcopy(self.cfg)  # the lists come from the market data store: the stage no longer downloads them
        cfg["surveillance"]["sources"] = dict.fromkeys(("asm", "gsm", "t2t", "bands"), "<set after probe>")
        for stage in ("run", "evaluate", "surveillance"):
            common.validate(cfg, stage)

    def test_surveillance_rules(self):
        self.bad(lambda c: c["surveillance"].update(staleExitDays=-1), "staleExitDays")
        self.bad(lambda c: c["surveillance"].update(exitOn=["ASM"]), "exitOn")

    def test_tax(self):
        self.bad(lambda c: c["tax"]["rates"].update(stcgPct=-0.1), "tax")
        self.bad(lambda c: c["tax"]["deferral"].update(windowDays=0), "tax")

    def test_gate(self):
        self.bad(lambda c: c["gate"].update(maxMissingShare=1.5), "gate")
        self.bad(lambda c: c["gate"].update(targetsWaitUntil="Someday 22:00"), "gate")
        self.bad(lambda c: c["gate"].update(targetsWaitUntil="22:00"), "gate")
        self.bad(lambda c: c["gate"].update(maxLedgerLagTradingDays=-1), "gate")

    def test_evaluator(self):
        self.bad(lambda c: c["evaluator"].update(benchmark="^NOPE"), "benchmark")  # not an index the market data store holds
        self.bad(lambda c: c["evaluator"].update(riskFreeRatePct=-1), "riskFreeRatePct")


class RunStageTests(Env):
    """run_stage: exit codes, lock, status block and digest."""

    def setUp(self):
        super().setUp()
        Path("config/risk.json").write_text(json.dumps(self.cfg))
        self.mails = []
        for patcher in (patch.object(common, "CONFIG_PATH", "config/risk.json"), patch("app.shared.mailer.send", side_effect=self.mail)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def mail(self, cfg, subject, body, log):
        self.mails.append((subject, body))

    def stage(self, fn, argv=()):
        with self.assertRaises(SystemExit) as cm:
            common.run_stage("run", fn, argv=list(argv))
        return cm.exception.code

    def status(self):
        return json.loads((self.risk / "risk_status.json").read_text())

    def test_ok_run_writes_status_sends_digest_and_exits_normally(self):
        def fn(cfg, now, log, report, args):
            report.block.update(asOf="2026-09-25", signals=3)
            report.lines.append("hello")
        common.run_stage("run", fn, argv=[])
        block = self.status()["run"]
        self.assertEqual((block["status"], block["asOf"], block["signals"]), ("ok", "2026-09-25", 3))
        self.assertTrue(self.mails[0][0].startswith("[Risk] run OK"))
        self.assertIn("hello", self.mails[0][1])
        self.assertFalse((self.risk / ".lock").exists())

    def test_failure_exits_1_with_a_failed_status_and_digest(self):
        def fn(*a):
            raise RuntimeError("boom")
        self.assertEqual(self.stage(fn), 1)
        self.assertEqual(self.status()["run"]["status"], "failed")
        self.assertIn("FATAL: boom", self.mails[0][1])
        self.assertFalse((self.risk / ".lock").exists())

    def test_gate_exits_3_without_status_or_email(self):
        def fn(*a):
            raise Gate("not yet")
        self.assertEqual(self.stage(fn), 3)
        self.assertEqual((self.mails, (self.risk / "risk_status.json").exists()), ([], False))
        self.assertFalse((self.risk / ".lock").exists())

    def test_a_store_the_update_holds_is_a_gate_in_every_stage(self):
        """marketdata's Busy on a stage's first read exits 3 (retried) without a status or mail, never 1 (review I5)."""
        md = self.md
        for fn in (surveillance.run, risk_run.run, evaluate.run):
            with self.subTest(fn.__module__), patch.object(type(md), "calendar", side_effect=Busy("held")):
                self.assertEqual(self.stage(lambda cfg, now, log, report, args, fn=fn: fn(cfg, now, log, report, args, md=md)), 3)
        self.assertEqual((self.mails, (self.risk / "risk_status.json").exists()), ([], False))

    def test_no_store_exits_1_with_one_line_naming_the_path_and_the_backfill(self):
        """A missing store is one plain line in the digest and on the console, still exit 1: no scheduler retry fixes it (review
        I3); the traceback goes to the log file alone (CONVENTIONS §4)."""
        home = self.root / "no-store-yet"
        home.mkdir()
        market.open_market.cache_clear()
        self.addCleanup(market.open_market.cache_clear)
        out = io.StringIO()
        with patch.dict(os.environ, {"MARKETDATA_HOME": str(home)}), contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(self.stage(surveillance.run), 1)
        line = f"no market data store at {home / 'marketdata.duckdb'}: run python -m marketdata backfill first"
        self.assertIn(f"FATAL: {line}", self.mails[0][1])
        self.assertIn(line, out.getvalue())
        logs = "".join(f.read_text(encoding="utf-8") for f in Path(self.cfg["paths"]["logs"]).glob("*.log"))
        self.assertIn(line, logs)
        self.assertNotIn("Traceback", out.getvalue())

    def test_busy_exits_2_and_leaves_the_other_lock_alone(self):
        """A live lock is never taken over, even 7 hours old (P1-1: the age alone used to decide)."""
        self.risk.mkdir(parents=True, exist_ok=True)
        lock = self.risk / ".lock"
        lock.write_text(str(os.getppid()))
        old = time.time() - 7 * 3600
        os.utime(lock, (old, old))
        with patch("app.fileio._boot_time", return_value=time.time() - 30 * 86400), patch("app.fileio._started", return_value=time.time() - 30 * 86400):
            self.assertEqual(self.stage(lambda *a: None), 2)
        self.assertEqual(lock.read_text(), str(os.getppid()))

    def test_a_dead_lock_is_taken_over(self):
        self.risk.mkdir(parents=True, exist_ok=True)
        lock = self.risk / ".lock"
        lock.write_text(str(dead_pid()))
        ran = []
        common.run_stage("run", lambda *a: ran.append(1), argv=[])
        self.assertEqual(ran, [1])
        self.assertFalse(lock.exists())

    def test_a_quiet_run_writes_nothing(self):
        def fn(cfg, now, log, report, args):
            report.quiet = True
        common.run_stage("run", fn, argv=[])
        self.assertEqual((self.mails, (self.risk / "risk_status.json").exists()), ([], False))

    def test_invalid_config_exits_1_with_a_digest(self):
        bad = copy.deepcopy(self.cfg)
        bad["placeholders"] = True
        Path("config/risk.json").write_text(json.dumps(bad))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.stage(lambda *a: None), 1)
        self.assertIn("placeholders", self.mails[0][1])

    def test_force_flag_reaches_the_stage(self):
        seen = []
        common.run_stage("run", lambda cfg, now, log, report, args: seen.append(args.force), argv=["--force"])
        self.assertEqual(seen, [True])

    def test_status_blocks_of_the_stages_coexist(self):
        for stage in ("surveillance", "run", "evaluate"):
            r = Report(stage)
            r.block["x"] = stage
            common.write_status(self.cfg, r, datetime(2026, 9, 25, 21, 45, tzinfo=IST))
        self.assertEqual(set(self.status()), {"surveillance", "run", "evaluate"})

    def test_corrupt_ladder_state_fails_the_run(self):
        (self.risk / "state").mkdir(parents=True)
        (self.risk / "state/ladder_state.json").write_text("{broken")
        with self.assertRaisesRegex(ValueError, "corrupt"):
            common.load_state(self.risk / "state")


class DateHelperTests(Env):
    def test_trading_day_arithmetic(self):
        cal = self.context().cal
        self.assertEqual(common.next_trading_day(cal, date(2026, 10, 1)), date(2026, 10, 5))  # 2 Oct holiday, then the weekend
        self.assertEqual(common.add_trading_days(cal, date(2026, 9, 24), 10), date(2026, 10, 9))
        self.assertEqual(common.trading_days_between(cal, "2026-09-21", "2026-09-25"), 4)
        self.assertEqual(common.trading_days_between(cal, "2026-09-25", "2026-09-25"), 0)
        self.assertEqual(common.trading_days_between(cal, "2026-09-26", "2026-09-25"), 0)

    def test_anniversary_and_iso_week(self):
        self.assertEqual(anniversary(date(2025, 10, 10)), date(2026, 10, 10))
        self.assertEqual(anniversary(date(2024, 2, 29)), date(2025, 2, 28))
        self.assertEqual(common.iso_week("2026-09-25"), "2026-W39")
        self.assertEqual(common.iso_week("2026-01-01"), "2026-W01")


if __name__ == "__main__":
    unittest.main()
