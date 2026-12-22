"""Config validation (the TDD table: live.json and the strategy's risk settings), --check on every live stage, run_stage exit codes,
lock, status and calendar helpers."""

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
from app.live import common as live_common
from app.live import run as risk_run
from app.live import surveillance
from app.report import evaluate
from app.risk import common
from app.risk.common import Report
from app.shared import market
from app.shared.clock import IST
from app.strategy import configs
from app.strategy.live_rules import LiveRules
from marketdata.errors import Busy
from portfolio.core.lots import anniversary
from tests.app.risk_helpers import Env
from tests.pids import dead_pid

LIVE = json.loads(Path("app/config/live.json").read_text(encoding="utf-8"))  # read before the tests change the working directory


class ShippedConfigTests(unittest.TestCase):
    """Run in the repository root: the config that ships in the image (live.json, analyst.json's shared settings, live_rules'
    default values)."""

    def test_shipped_config_loads_for_run_evaluate_and_surveillance(self):
        cfg = live_common.load_config("run")
        self.assertEqual(cfg["buckets"], ["LargeCap", "MidCap", "SmallCap"])
        self.assertIn("brokerage", cfg["costs"])  # the Analyst's cost model, read-only
        live_common.load_config("evaluate")
        live_common.load_config("surveillance")

    def test_every_stage_check(self):
        for stage, expected in (("run", 0), ("evaluate", 0), ("surveillance", 0)):
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = stage_module.check_stage(live_common.COMPONENT, stage)
            self.assertEqual(code, expected, stage)
            self.assertIn("check ok" if expected == 0 else "check FAILED", out.getvalue() + err.getvalue())

    def test_check_flag_runs_no_stage_and_writes_nothing(self):
        ran = []
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
            patch("app.stage._logger", side_effect=AssertionError("no log")),
            patch.object(live_common, "run_lock", side_effect=AssertionError("no lock")),
            self.assertRaises(SystemExit) as cm,
        ):
            live_common.run_stage("run", lambda *a: ran.append(a), argv=["--check"])
        self.assertEqual((cm.exception.code, ran), (0, []))

    def test_check_fails_on_a_missing_config(self):
        with patch.object(live_common, "CONFIG_PATH", "app/config/missing.json"), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(stage_module.check_stage(live_common.COMPONENT, "run"), 1)

    def test_check_fails_on_a_market_data_config_that_does_not_load(self):
        with patch.dict(os.environ, {"MARKETDATA_CONFIG": "app/config/missing.json"}), contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(stage_module.check_stage(live_common.COMPONENT, "run"), 1)
        self.assertIn("check FAILED", err.getvalue())

    def test_the_shipped_cash_flow_template_is_header_only(self):
        self.assertEqual(Path("app/config/cash_flows.csv").read_text().strip(), "date,type,amount_inr,note")

    def test_the_shipped_defaults_match_the_tdd(self):
        c = configs.default_values(LiveRules)["risk"]
        self.assertEqual((c["sizing"]["riskPerPositionPct"], c["stops"]["atrMultiplier"]), (0.0125, 3.5))
        self.assertEqual(set(c["exposure"]["regimeCap"].values()), {1.0})
        self.assertEqual(c["tax"]["deferral"]["trendDays"], 150)  # the 150-day trend test the strategy used before the Risk Manager owned it
        self.assertFalse(json.loads(Path("app/config/analyst.json").read_text())["placeholders"])
        self.assertEqual(c["stops"]["clampPct"], {"LargeCap": [0.10, 0.18], "MidCap": [0.14, 0.22], "SmallCap": [0.18, 0.28]})

    def test_the_account_limits_are_neither_the_strategys_nor_live_jsons(self):
        """Name caps, cash buffer, minimum orders, heat, the drawdown rule, liquidity and the surveillance rules are account.json's
        (risk.core.account): each setting lives in one place (tests/test_one_place.py checks every path)."""
        c, live = configs.default_values(LiveRules)["risk"], json.loads(Path("app/config/live.json").read_text())
        self.assertFalse({"heat", "ladder", "liquidity", "drawdown"} & (set(c) | set(live)))
        self.assertEqual(set(c["sizing"]), {"riskPerPositionPct", "noTradeBand"})
        self.assertEqual(set(live["surveillance"]), {"maxRetries", "backoffSeconds"})  # the list fetch's retries only


class ValidationTests(Env):
    """live.json's settings (app.live.common.validate) and the strategy's risk settings (app.strategy.configs.validate_risk) on the
    one cfg the tests run with."""

    def bad(self, mutate, message, stage="run"):
        cfg = copy.deepcopy(self.cfg)
        mutate(cfg)
        with self.assertRaisesRegex(ValueError, message):
            live_common.validate(cfg, stage)
            configs.validate_risk(cfg)

    def test_valid_config_passes(self):
        live_common.validate(copy.deepcopy(self.cfg), "run")
        configs.validate_risk(copy.deepcopy(self.cfg))

    def test_placeholders_block_run_only(self):
        self.bad(lambda c: c.update(placeholders=True), "analyst.json still has placeholders", "run")
        cfg = copy.deepcopy(self.cfg)
        cfg["placeholders"] = True
        live_common.validate(cfg, "evaluate")

    def test_sizing(self):
        self.bad(lambda c: c["sizing"].update(riskPerPositionPct=0), "sizing")
        self.bad(lambda c: c["sizing"]["noTradeBand"].update(relative=1.5), "sizing")

    def test_stops(self):
        self.bad(lambda c: c["stops"].update(atrPeriod=1), "atrPeriod")
        self.bad(lambda c: c["stops"].update(atrMultiplier=0), "atrMultiplier")
        self.bad(lambda c: c["stops"].update(bucketFallback="NanoCap"), "bucketFallback")
        self.bad(lambda c: c["stops"]["clampPct"].update(SmallCap=[0.3, 0.2]), "clampPct")
        self.bad(lambda c: c["stops"]["clampPct"].update(SmallCap=[0.1, 1.0]), "clampPct")
        self.bad(lambda c: c["stops"]["clampPct"].pop("MidCap"), "clampPct")

    def test_exposed_numbers_are_range_checked_and_default_to_the_old_values(self):
        c = self.cfg
        self.assertEqual(c["sizing"]["noTradeBand"]["floorPct"], 0.025)
        self.assertEqual((c["shadow"]["carryOverDays"], c["evaluator"]["tradingDaysPerYear"]), (7, 252))
        self.bad(lambda c: c["sizing"]["noTradeBand"].update(floorPct=1.5), "floorPct")
        self.bad(lambda c: c["sizing"]["noTradeBand"].update(floorPct="x"), "floorPct")
        self.bad(lambda c: c["shadow"].update(carryOverDays=-1), "carryOverDays")
        self.bad(lambda c: c["evaluator"].update(tradingDaysPerYear=0), "tradingDaysPerYear")

    def test_dead_stop_keys_must_hold_the_only_implemented_values(self):
        self.bad(lambda c: c["stops"].update(atrMethod="ema"), "atrMethod")
        self.bad(lambda c: c["stops"].update(priceBasis="Close"), "priceBasis")

    def test_exposure(self):
        self.bad(lambda c: c["exposure"]["regimeCap"].update(SIDEWAYS=1.0), "exposure.regimeCap")
        self.bad(lambda c: c["exposure"]["regimeCap"].update(BULL=1.5), "exposure.regimeCap")

    def test_the_config_has_no_surveillance_sources(self):
        """The lists come from the market data store, so the stage downloads nothing and the config names no source."""
        self.assertNotIn("sources", self.cfg["surveillance"])
        for stage in ("run", "evaluate", "surveillance"):
            live_common.validate(copy.deepcopy(self.cfg), stage)

    def test_surveillance_fetch_retries(self):
        self.bad(lambda c: c["surveillance"].update(maxRetries=-1), "maxRetries")
        self.bad(lambda c: c["surveillance"].update(backoffSeconds=[2, -1]), "backoffSeconds")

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

    def test_live_json_may_not_hold_what_analyst_json_holds(self):
        """The live stage's shared settings (log and data folders, lock, mail, placeholders, costs) have one place: analyst.json."""
        for key, value in (("mail", {}), ("lock", {"staleAfterHours": 1}), ("placeholders", False)):
            doc = LIVE | {key: value}
            with self.subTest(key), self.assertRaisesRegex(ValueError, f"live.json: {key} set here and in analyst.json"):
                live_common.shared(doc, json.loads(Path("config/analyst.json").read_text(encoding="utf-8")))
        doc = LIVE | {"paths": LIVE["paths"] | {"logs": "x"}}
        with self.assertRaisesRegex(ValueError, "live.json: logs set here"):
            live_common.shared(doc, json.loads(Path("config/analyst.json").read_text(encoding="utf-8")))


class RunStageTests(Env):
    """run_stage: exit codes, lock, status block and digest."""

    def setUp(self):
        super().setUp()
        Path("config/live.json").write_text(json.dumps(LIVE | {"paths": {"risk": "data/risk", "analystConfig": "config/analyst.json"}}))
        self.mails = []
        for patcher in (patch.object(live_common, "CONFIG_PATH", "config/live.json"), patch("app.shared.mailer.send", side_effect=self.mail)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def mail(self, cfg, subject, body, log):
        self.mails.append((subject, body))

    def stage(self, fn, argv=()):
        with self.assertRaises(SystemExit) as cm:
            live_common.run_stage("run", fn, argv=list(argv))
        return cm.exception.code

    def status(self):
        return json.loads((self.risk / "risk_status.json").read_text())

    def test_ok_run_writes_status_sends_digest_and_exits_normally(self):
        def fn(cfg, now, log, report, args):
            report.block.update(asOf="2026-09-25", signals=3)
            report.lines.append("hello")
        live_common.run_stage("run", fn, argv=[])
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
        live_common.run_stage("run", lambda *a: ran.append(1), argv=[])
        self.assertEqual(ran, [1])
        self.assertFalse(lock.exists())

    def test_a_quiet_run_writes_nothing(self):
        def fn(cfg, now, log, report, args):
            report.quiet = True
        live_common.run_stage("run", fn, argv=[])
        self.assertEqual((self.mails, (self.risk / "risk_status.json").exists()), ([], False))

    def test_invalid_config_exits_1_with_a_digest(self):
        bad = json.loads(Path("config/analyst.json").read_text(encoding="utf-8")) | {"placeholders": True}
        Path("config/analyst.json").write_text(json.dumps(bad))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.stage(lambda *a: None), 1)
        self.assertIn("placeholders", self.mails[0][1])

    def test_force_flag_reaches_the_stage(self):
        seen = []
        live_common.run_stage("run", lambda cfg, now, log, report, args: seen.append(args.force), argv=["--force"])
        self.assertEqual(seen, [True])

    def test_status_blocks_of_the_stages_coexist(self):
        for stage in ("surveillance", "run", "evaluate"):
            r = Report(stage)
            r.block["x"] = stage
            common.write_status(self.cfg, r, datetime(2026, 9, 25, 21, 45, tzinfo=IST))
        self.assertEqual(set(self.status()), {"surveillance", "run", "evaluate"})

    def test_the_state_holds_no_ladder(self):
        """The drawdown cap is the risk manager's, replayed from the NAV history: no ladder state is read or written."""
        (self.risk / "state").mkdir(parents=True)
        (self.risk / "state/ladder_state.json").write_text("{broken")
        st = common.load_state(self.risk / "state")
        self.assertEqual(set(st), set(common.TABLES))
        common.save_state(self.risk / "state", st)
        self.assertEqual((self.risk / "state/ladder_state.json").read_text(), "{broken")


class DateHelperTests(Env):
    def test_trading_day_arithmetic(self):
        cal = self.context().cal
        self.assertEqual(common.next_trading_day(cal, date(2026, 10, 1)), date(2026, 10, 5))  # 2 Oct holiday, then the weekend
        self.assertEqual(common.add_trading_days(cal, date(2026, 9, 24), 10), date(2026, 10, 9))
        self.assertEqual(common.trading_days_between(cal, "2026-09-21", "2026-09-25"), 4)
        self.assertEqual(common.trading_days_between(cal, "2026-09-25", "2026-09-25"), 0)
        self.assertEqual(common.trading_days_between(cal, "2026-09-26", "2026-09-25"), 0)

    def test_anniversary(self):
        self.assertEqual(anniversary(date(2025, 10, 10)), date(2026, 10, 10))
        self.assertEqual(anniversary(date(2024, 2, 29)), date(2025, 2, 28))


if __name__ == "__main__":
    unittest.main()
