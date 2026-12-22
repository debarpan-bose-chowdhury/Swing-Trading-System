"""Analyst config validation, cost model (TDD worked example), run lock, status file, --check."""

import argparse
import contextlib
import io
import json
import logging
import os
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.analyst import common, costs, signals
from app.cli import Gate
from app.shared import market
from app.shared.clock import IST
from app.strategy import configs
from app.strategy.live_rules import LiveRules
from marketdata.errors import Busy
from risk import api as risk_api
from tests.app.store_helpers import bars, make_store, weekdays
from tests.app.strategy_helpers import accept_live, live_configs
from tests.pids import dead_pid

LOG = logging.getLogger("test.analyst")
NOW = datetime(2026, 10, 2, 21, 30, tzinfo=IST)
META = Path("app/config/config.json").read_text(encoding="utf-8")  # read before the tests change the working directory


def cfg() -> dict:
    return live_configs()[1]


def accepted(strategy: str = "live_rules", pin: str = "1.0.x", values: dict | None = None) -> SimpleNamespace:
    """What risk.api.accepted() gives, as far as live_values reads it."""
    ref = SimpleNamespace(strategy=strategy, pin=pin, values="values/x.json")
    vals = values if values is not None else configs.default_values(LiveRules)
    return SimpleNamespace(account=SimpleNamespace(live=ref), values={"values/x.json": vals})


class ValidationTests(unittest.TestCase):
    def bad(self, mutate):
        c = cfg()
        mutate(c)
        with self.assertRaises(ValueError):
            common.validate(c)

    def test_shipped_config_is_valid(self):
        common.validate(cfg())

    def test_composition_rules(self):
        self.bad(lambda c: c["composition"].update(LargeCap=0.9))
        self.bad(lambda c: c["composition"].update(Mystery=0.0))

    def test_limits_regime_and_strategies(self):
        self.bad(lambda c: c["limits"].update(maxPositionDrawdownPct=0))
        self.bad(lambda c: c["limits"].update(maxPortfolioDrawdownPct=1.5))
        self.bad(lambda c: c["regime"].update(persistenceWeeks=0))
        self.bad(lambda c: c["strategies"].pop("BEAR"))
        self.bad(lambda c: c["strategies"]["BULL"].pop("MidCap"))
        self.bad(lambda c: c["strategies"]["BULL"]["MidCap"].update(top_n=-1))
        self.bad(lambda c: c["strategies"]["BULL"]["MidCap"].update(lookback=0))

    def test_signals_selector_and_regime_numbers_are_checked_at_load(self):
        self.bad(lambda c: c["selector"].update(maxMissingShare="0.1"))
        self.bad(lambda c: c["selector"].update(maxMissingShare=1.5))
        self.bad(lambda c: c["selector"].update(maxBucketFileAgeDays=-1))
        self.bad(lambda c: c["selector"].update(maxStaleTradingDays=1))
        self.bad(lambda c: c["selector"].update(momentumSkipDays=-1))
        self.bad(lambda c: c["selector"]["liquidity"].update(statistic="max"))
        self.bad(lambda c: c["selector"]["bearScore"].pop("dd63"))
        self.bad(lambda c: c["regime"].update(minRows=0))
        self.bad(lambda c: c["regime"].update(smaFast=200))
        self.bad(lambda c: c["regime"].update(momentumDays=0))
        self.bad(lambda c: c["regime"].update(smaSlow=400))  # minRows 210 is too short
        self.bad(lambda c: c["signals"].update(retryEveryMinutes=0))
        self.bad(lambda c: c["signals"].update(retryUntil="Sunday 10pm"))

    def test_rebalance_capital_and_costs(self):
        self.bad(lambda c: c["rebalance"].update(schedule="daily"))
        self.bad(lambda c: c["costs"].update(sttPct=-0.1))
        self.bad(lambda c: c["costs"]["brokerage"].update(pct="x"))


class LiveValuesTests(unittest.TestCase):
    def test_the_accepted_live_values_with_a_matching_pin(self):
        cls, values = common.live_values(accepted())
        self.assertIs(cls, LiveRules)
        self.assertEqual(values, configs.default_values(LiveRules))

    def test_a_pin_another_version_or_an_unknown_strategy_is_refused(self):
        with self.assertRaisesRegex(ValueError, r"live\.pin 2\.0\.x does not match live_rules version 1\.0\.0"):
            common.live_values(accepted(pin="2.0.x"))
        with self.assertRaisesRegex(ValueError, "live.strategy: unknown strategy 'nope'"):
            common.live_values(accepted(strategy="nope"))

    def test_a_values_file_of_another_shape_is_refused_naming_it(self):
        values = json.loads(json.dumps(configs.default_values(LiveRules)))
        values["risk"]["maxOrderInr"] = 1
        with self.assertRaisesRegex(ValueError, r"^values/x\.json \(live\): values\.risk\.maxOrderInr"):
            common.live_values(accepted(values=values))


class CostTests(unittest.TestCase):
    def test_worked_example_one_lakh_round_trip(self):
        c = cfg()["costs"]
        self.assertAlmostEqual(costs.buy_charges(c, 100000), 142.34, places=2)
        self.assertAlmostEqual(costs.sell_charges(c, 100000), 150.94, places=2)
        self.assertAlmostEqual(costs.round_trip({**c, "slippageBpsPerSide": {}}, "LargeCap", 100000), 293.28, places=2)

    def test_slippage_is_per_side_and_per_bucket(self):
        c = cfg()["costs"]
        base = costs.round_trip(c, "Other", 100000)
        self.assertAlmostEqual(costs.round_trip(c, "SmallCap", 100000) - base, 2 * 50 / 10000 * 100000)

    def test_brokerage_floor_and_exit_cost(self):
        c = cfg()["costs"]
        self.assertGreater(costs.buy_charges(c, 100), 5)  # minimum brokerage applies on tiny orders
        self.assertAlmostEqual(costs.exit_cost(c, "LargeCap", 10, 10000), costs.sell_charges(c, 100000) + 100.0)
        self.assertAlmostEqual(costs.exit_cost(c, None, 10, 10000), costs.sell_charges(c, 100000))


class RunStageTests(unittest.TestCase):
    def setUp(self):
        self._cwd, self.tmp = os.getcwd(), tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.chdir, self._cwd)
        root = Path(self.tmp.name)
        (root / "app/config").mkdir(parents=True)
        for f in ("analyst.json", "config.json"):
            (root / "app/config" / f).write_text((Path(self._cwd) / "app/config" / f).read_text(encoding="utf-8"), encoding="utf-8")
        os.chdir(root)
        self.root = root
        self.risk_home = root / "riskhome"
        accept_live(self.risk_home)
        env = patch.dict(os.environ, {"RISK_HOME": str(self.risk_home)})
        env.start()
        self.addCleanup(env.stop)

    def run_stage(self, run, argv=()):
        with patch("app.stage.datetime") as dt, patch("app.shared.mailer.send") as send:
            dt.now.return_value = NOW
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as cm:
                common.run_stage("signals", run, argv=list(argv))
                raise SystemExit(0)
        return cm.exception.code, send

    def status(self) -> dict:
        return json.loads((self.root / "app/data/analyst/analyst_status.json").read_text(encoding="utf-8"))

    def test_check_touches_nothing(self):
        with patch("app.stage._logger", side_effect=AssertionError("no log")), patch.object(
            common, "run_lock", side_effect=AssertionError("no lock")
        ):
            code, _ = self.run_stage(lambda *a: None, ["--check"])
        self.assertEqual(code, 0)
        self.assertFalse((self.root / "app/data").exists())

    def test_check_fails_on_bad_config_naming_the_file(self):
        """D-13: a missing or broken analyst.json is one line that names the file (it used to be a bare FileNotFoundError or
        JSONDecodeError)."""
        with patch.object(common, "CONFIG_PATH", "app/config/missing.json"), contextlib.redirect_stderr(io.StringIO()) as err:
            code, _ = self.run_stage(lambda *a: None, ["--check"])
        self.assertEqual((code, len(err.getvalue().splitlines())), (1, 1))
        self.assertIn("missing.json: no such file", err.getvalue())  # the resolved path: backslashes on Windows
        Path("app/config/analyst.json").write_text('{"placeholders": ', encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code, _ = self.run_stage(lambda *a: None, ["--check"])
        self.assertEqual(code, 1)
        self.assertEqual(len(err.getvalue().splitlines()), 1)
        self.assertIn("analyst.json: invalid JSON: Expecting value (line 1 column 18)", err.getvalue())

    def test_signals_builds_from_the_accepted_live_values(self):
        """The live targets come from the values accepted in RISK_HOME, never from analyst.json (which holds no selection setting)."""
        accepted = accept_live(self.risk_home, None)
        accepted["analyst"]["strategies"]["BULL"]["LargeCap"]["top_n"] = 5
        accept_live(self.risk_home, accepted)
        seen = {}
        code, _ = self.run_stage(lambda c, *a: seen.update(c), [])
        self.assertEqual(code, 0)
        self.assertEqual(seen["strategies"]["BULL"]["LargeCap"]["top_n"], 5)
        now = risk_api.accepted(self.risk_home)
        self.assertEqual(seen["account"], {"version": now.version_no, "sha256": now.sha256})  # recorded in the targets file
        self.assertEqual(now.version_no, 2)
        self.assertNotIn("strategies", json.loads(Path("app/config/analyst.json").read_text(encoding="utf-8")))

    def test_signals_refuses_values_not_accepted_or_without_risk_home(self):
        (self.risk_home / "values/live_rules.json").write_text("{}", encoding="utf-8")  # changed since accepted
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code, _ = self.run_stage(lambda *a: None, ["--check"])
        self.assertEqual(code, 1)
        self.assertIn("changed since accepted version", err.getvalue())
        with patch.dict(os.environ, {"RISK_HOME": ""}), contextlib.redirect_stderr(io.StringIO()) as err:
            code, _ = self.run_stage(lambda *a: None, ["--check"])
        self.assertEqual(code, 1)
        self.assertIn("RISK_HOME is not set", err.getvalue())

    def test_check_fails_on_a_market_data_config_that_does_not_load(self):
        with patch.dict(os.environ, {"MARKETDATA_CONFIG": str(self.root / "missing.json")}):
            code, _ = self.run_stage(lambda *a: None, ["--check"])
        self.assertEqual(code, 1)

    def test_success_writes_status_and_sends_digest(self):
        def run(c, now, log, report, args):
            report.block["selectedCount"] = 3
            report.lines.append("hello")

        code, send = self.run_stage(run)
        self.assertEqual(code, 0)
        block = self.status()["signals"]
        self.assertEqual((block["status"], block["selectedCount"], block["lastGoodRunDate"]), ("ok", 3, "2026-10-02"))
        self.assertIn("hello", send.call_args.args[2])
        self.assertFalse((self.root / "app/data/analyst/.lock").exists())

    def test_failure_exits_1_and_keeps_last_good_date(self):
        self.run_stage(lambda *a: None)
        def boom(*a):
            raise RuntimeError("x")
        code, _ = self.run_stage(boom)
        block = self.status()["signals"]
        self.assertEqual((code, block["status"], block["lastGoodRunDate"]), (1, "failed", "2026-10-02"))

    def test_gate_exits_3_without_status_or_mail(self):
        def gate(*a):
            raise Gate("not yet")
        code, send = self.run_stage(gate)
        self.assertEqual(code, 3)
        send.assert_not_called()
        self.assertFalse((self.root / "app/data/analyst/analyst_status.json").exists())

    def test_quiet_run_writes_nothing(self):
        def run(c, now, log, report, args):
            report.quiet = True
        code, send = self.run_stage(run)
        self.assertEqual(code, 0)
        send.assert_not_called()

    def test_a_store_the_update_holds_is_a_gate(self):
        """marketdata's Busy on a stage's first read exits 3 (retried) without a status or mail, never 1 (review I5)."""
        md = make_store(self.root, [bars("AAA", weekdays("2026-09-01", "2026-10-01"))], holidays=["2026-10-02"])
        self.addCleanup(md.close)
        stage = lambda c, now, log, report, a: signals.run(c, now, log, report, argparse.Namespace(as_of=None, force=False), md)  # noqa: E731 - the stage as run_stage takes it
        with patch.object(type(md), "calendar", side_effect=Busy("held")):
            code, send = self.run_stage(stage)
        self.assertEqual(code, 3)
        send.assert_not_called()
        self.assertFalse((self.root / "app/data/analyst/analyst_status.json").exists())

    def test_no_store_exits_1_with_one_line_naming_the_path_and_the_backfill(self):
        """A missing store is one plain line in the digest and on the console, still exit 1: no scheduler retry fixes it (review
        I3); the traceback goes to the log file alone (CONVENTIONS §4)."""
        home = self.root / "no-store-yet"
        home.mkdir()
        market.open_market.cache_clear()
        self.addCleanup(market.open_market.cache_clear)
        out = io.StringIO()
        with patch.dict(os.environ, {"MARKETDATA_HOME": str(home)}), patch("app.stage.datetime") as dt, \
                patch("app.shared.mailer.send") as send, contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as cm:  # fmt: skip
            dt.now.return_value = NOW
            common.run_stage("signals", lambda c, now, log, report, a: market.open_market().calendar(), argv=[])
        line = f"no market data store at {home / 'marketdata.duckdb'}: run python -m marketdata backfill first"
        self.assertEqual(cm.exception.code, 1)
        self.assertIn(f"FATAL: {line}", send.call_args.args[2])
        self.assertIn(line, out.getvalue())
        logs = "".join(f.read_text(encoding="utf-8") for f in (self.root / "app/data/logs").glob("*.log"))
        self.assertIn(line, logs)
        self.assertNotIn("Traceback", out.getvalue())

    def test_busy_exits_2_naming_the_holder_and_a_dead_lock_is_taken_over(self):
        """A live lock is never taken over, even 7 hours old, and exit 2 logs its process id; a lock whose process is gone is
        taken over (P1-1: the age alone used to decide)."""
        lock = self.root / "app/data/analyst/.lock"
        lock.parent.mkdir(parents=True)
        lock.write_text(str(os.getppid()))
        old = time.time() - 7 * 3600
        os.utime(lock, (old, old))
        with patch("app.fileio._boot_time", return_value=time.time() - 30 * 86400), patch("app.fileio._started", return_value=time.time() - 30 * 86400):
            code, _ = self.run_stage(lambda *a: None)
        self.assertEqual(code, 2)
        log = (self.root / "app/data/logs/analyst_signals_2026-10-02.log").read_text(encoding="utf-8")
        self.assertIn(f"is held by process {os.getppid()}, for 7.0 hours (more than staleAfterHours 6)", log)
        lock.write_text(str(dead_pid()))
        code, _ = self.run_stage(lambda *a: None)
        self.assertEqual(code, 0)



class ExposedNumberValidation(unittest.TestCase):
    def bad(self, mutate):
        c = cfg()
        mutate(c)
        with self.assertRaises(ValueError):
            common.validate(c)

    def test_shipped_defaults_equal_the_previously_hardcoded_values(self):
        c = cfg()
        self.assertEqual(c["selector"]["bearScore"]["windows"], {"shortDays": 20, "longDays": 63, "hitDays": 20, "volDays": 20, "ddDays": 63})
        self.assertEqual((c["selector"]["minMomentum"], c["selector"]["trendBuffer"], c["selector"]["bearScore"]["confirmThreshold"]), (0.0, 0.0, 0.0))
        self.assertEqual((c["regime"]["momentumThreshold"], c["regime"]["unknownExtra"]), (0.0, 9))

    def test_new_keys_are_range_and_type_checked(self):
        self.bad(lambda c: c["selector"]["bearScore"]["windows"].update(longDays=1))
        self.bad(lambda c: c["selector"]["bearScore"]["windows"].update(hitDays=2.5))
        self.bad(lambda c: c["selector"]["bearScore"]["windows"].update(extraDays=20))
        self.bad(lambda c: c["selector"]["bearScore"].update(confirmThreshold="0"))
        self.bad(lambda c: c["selector"].update(minMomentum=-2))
        self.bad(lambda c: c["selector"].update(trendBuffer="x"))
        self.bad(lambda c: c["regime"].update(unknownExtra=-1))
        self.bad(lambda c: c["regime"].update(unknownExtra=True))
        self.bad(lambda c: c["regime"].update(momentumThreshold=None))

    def test_min_rows_follows_unknown_extra(self):
        self.bad(lambda c: c["regime"].update(unknownExtra=10))  # 200 + 10 + 1 > 210
        c = cfg()
        c["regime"].update(unknownExtra=0, minRows=201)
        common.validate(c)

    def test_a_missing_new_key_is_valid(self):
        c = cfg()
        for k in ("minMomentum", "trendBuffer"):
            c["selector"].pop(k)
        for k in ("windows", "confirmThreshold"):
            c["selector"]["bearScore"].pop(k)
        for k in ("momentumThreshold", "unknownExtra"):
            c["regime"].pop(k)
        common.validate(c)


if __name__ == "__main__":
    unittest.main()
