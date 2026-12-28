"""Config validation (the TDD table: live.json and the strategy's risk settings), --check on every live stage, run_stage exit codes,
lock, status and calendar helpers."""

import contextlib
import copy
import io
import json
import os
import tempfile
import time
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from app.adapters import market
from app.cli import Gate
from app.core.clock import IST
from app.report import evaluate
from app.services import common as live_common
from app.services import run as live_run
from app.services import stage as stage_module
from app.services import surveillance
from app.services.common import Report
from marketdata.errors import Busy
from portfolio.core.lots import anniversary
from tests.app.live_helpers import Env
from tests.pids import dead_pid

LIVE = json.loads(Path("app/config/live.json").read_text(encoding="utf-8"))  # read before the tests change the working directory
ENGINE = json.loads(Path("app/config/engine.json").read_text(encoding="utf-8"))
TEST_PATHS = {"metadataConfig": "config/config.json", "costs": "config/costs.json"}


def write_config(engine: dict | None = None, live: dict | None = None) -> None:
    """config/engine.json and config/live.json in the test's tree (the shipped ones, engine.json's paths in the tree)."""
    Path("config/engine.json").write_text(json.dumps(ENGINE | {"paths": TEST_PATHS} if engine is None else engine))
    Path("config/live.json").write_text(json.dumps(LIVE if live is None else live))


def tree_config() -> contextlib.ExitStack:
    """load_config reads the test tree's config/engine.json and config/live.json."""
    stack = contextlib.ExitStack()
    stack.enter_context(patch.object(live_common, "CONFIG_PATH", "config/live.json"))
    stack.enter_context(patch.object(live_common, "ENGINE_CONFIG", "config/engine.json"))
    return stack
BUCKET_RULES = json.loads(Path("app/config/config.json").read_text(encoding="utf-8"))["filter"]


class ShippedConfigTests(unittest.TestCase):
    """Run in the repository root: the config that ships in the image (engine.json, live.json, the cost model in costs.json, the cap
    buckets), with ENGINE_HOME a folder outside the repository."""

    def setUp(self):
        home = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(home.cleanup)
        env = patch.dict(os.environ, {"ENGINE_HOME": home.name})
        env.start()
        self.addCleanup(env.stop)

    def test_shipped_config_loads_for_run_evaluate_and_surveillance(self):
        cfg = live_common.load_config("run")
        self.assertEqual(cfg["buckets"], ["LargeCap", "MidCap", "SmallCap"])
        self.assertIn("brokerage", cfg["costs"])  # the one cost model (app/config/costs.json), read-only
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
            patch("app.services.stage._logger", side_effect=AssertionError("no log")),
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

    def test_the_shipped_live_json_has_no_placeholders_and_no_account_limits(self):
        """Name caps, cash buffer, minimum orders, heat, the drawdown rule, liquidity and the surveillance rules are account.json's
        (risk.core.account), a strategy's settings its settings file: each setting lives in one place (tests/test_one_place.py)."""
        live = json.loads(Path("app/config/live.json").read_text())
        self.assertFalse(live["placeholders"])
        self.assertFalse({"heat", "ladder", "liquidity", "drawdown", "sizing", "stops", "exposure"} & set(live))

    def test_the_engines_keys_are_in_engine_json_only(self):
        """The one-time move (values unchanged): live.json keeps what other layers read too (evaluator, tax, mail); the probe's
        surveillance retries are gone with the probe; ENGINE_HOME replaces paths.risk and paths.logs."""
        live, engine = json.loads(Path("app/config/live.json").read_text()), json.loads(Path("app/config/engine.json").read_text())
        self.assertEqual(set(live), {"placeholders", "evaluator", "tax", "mail"})
        self.assertEqual(set(engine), {"gate", "shadow", "signals", "lock", "paths"})
        self.assertEqual(engine["paths"], {"metadataConfig": "app/config/config.json", "costs": "app/config/costs.json"})


class ValidationTests(Env):
    """live.json's settings (app.services.common.validate) on the cfg the tests run with."""

    def bad(self, mutate, message, stage="run"):
        cfg = copy.deepcopy(self.cfg)
        mutate(cfg)
        with self.assertRaisesRegex(ValueError, message):
            live_common.validate(cfg, stage)

    def test_valid_config_passes(self):
        live_common.validate(copy.deepcopy(self.cfg), "run")

    def test_placeholders_block_run_only(self):
        self.bad(lambda c: c.update(placeholders=True), "live.json still has placeholders", "run")
        cfg = copy.deepcopy(self.cfg)
        cfg["placeholders"] = True
        live_common.validate(cfg, "evaluate")

    def test_exposed_numbers_are_range_checked_and_default_to_the_old_values(self):
        c = self.cfg
        self.assertEqual((c["shadow"]["carryOverDays"], c["evaluator"]["tradingDaysPerYear"]), (7, 252))
        self.bad(lambda c: c["shadow"].update(carryOverDays=-1), "carryOverDays")
        self.bad(lambda c: c["evaluator"].update(tradingDaysPerYear=0), "tradingDaysPerYear")

    def test_the_config_has_no_surveillance_block(self):
        """The lists come from the market data store, so the stage downloads nothing and the config names no source or retry."""
        self.assertNotIn("surveillance", self.cfg)
        for stage in ("run", "evaluate", "surveillance"):
            live_common.validate(copy.deepcopy(self.cfg), stage)
        self.bad(lambda c: c.update(surveillance={"maxRetries": 3}), "live.json: unknown key surveillance")

    def test_tax(self):
        self.bad(lambda c: c["tax"]["rates"].update(stcgPct=-0.1), "tax")
        self.bad(lambda c: c["tax"]["rates"].update(stcgPct=20), "tax.rates: stcgPct must be a fraction below 1")

    def test_gate(self):
        self.bad(lambda c: c["gate"].update(maxMissingShare=1.5), "gate")
        self.bad(lambda c: c["gate"].update(retryUntil="8am"), "gate")
        self.bad(lambda c: c["gate"].update(maxLedgerLagTradingDays=-1), "gate")

    def test_evaluator(self):
        self.bad(lambda c: c["evaluator"].update(benchmark="^NOPE"), "benchmark")  # not an index the market data store holds
        self.bad(lambda c: c["evaluator"].update(riskFreeRatePct=-1), "riskFreeRatePct")
        self.bad(lambda c: c["evaluator"].update(riskFreeRatePct=5.5), r"like 0.055 for 5.5% \(it is 5.5\)")  # N06: read as 550%

    def test_mail(self):
        """N06: recipients as plain text (each letter an address) and a port no server has passed --check; the digest was then lost."""
        self.bad(lambda c: c["mail"].update(recipients="you@example.com"), r'mail.recipients must be a list of addresses')
        self.bad(lambda c: c["mail"].update(recipients=["you"]), "mail.recipients")
        self.bad(lambda c: c["mail"].update(smtpPort=99999), "mail.smtpPort=99999")
        self.bad(lambda c: c["mail"].update(smtpHost=None), "mail.smtpHost=None")
        self.bad(lambda c: c.pop("mail"), "mail: missing")
        cfg = copy.deepcopy(self.cfg)
        cfg["mail"] = {"smtpHost": "smtp.example.com", "smtpPort": 465, "sender": "a@example.com", "recipients": ["b@example.com", "<set later>"]}
        live_common.validate(cfg, "run")

    def test_an_engine_json_without_a_path_it_needs_is_refused_naming_it(self):
        write_config(ENGINE | {"paths": {"metadataConfig": "config/config.json"}})
        with tree_config(), self.assertRaisesRegex(ValueError, "engine.json paths: missing costs"):
            live_common.load_config("run")

    def test_each_file_refuses_a_key_of_the_other_or_a_block_it_lacks(self):
        """A key left in live.json after the move is refused, never read twice; a block missing in either file is named."""
        for engine, live, message in ((None, LIVE | {"gate": ENGINE["gate"]}, "live.json: unknown key gate"),
                                      (ENGINE | {"mail": LIVE["mail"], "paths": TEST_PATHS}, None, "engine.json: unknown key mail"),
                                      ({k: v for k, v in ENGINE.items() if k != "lock"} | {"paths": TEST_PATHS}, None, "engine.json: missing lock"),
                                      (None, {k: v for k, v in LIVE.items() if k != "tax"}, "live.json: missing tax"),
                                      (None, [LIVE], "live.json: must be one JSON object")):
            write_config(engine, live)
            with self.subTest(message), tree_config(), self.assertRaisesRegex(ValueError, message):
                live_common.load_config("run")

    def test_engine_home_is_where_the_engine_writes_and_logs(self):
        write_config()
        with tree_config():
            cfg = live_common.load_config("run")
        self.assertEqual((cfg["paths"]["risk"], cfg["paths"]["logs"]), (self.cfg["paths"]["risk"], str(Path(self.cfg["paths"]["risk"]) / "logs")))
        for env, message in (({}, "ENGINE_HOME is not set"), ({"ENGINE_HOME": "relative/home"}, "ENGINE_HOME must be an absolute path")):
            with self.subTest(message), tree_config(), patch.dict(os.environ, env, clear=True), self.assertRaisesRegex(ValueError, message):
                live_common.load_config("run")


    def load_with_costs(self, change=lambda c: None, filter_=None) -> None:  # noqa: ANN001 - a function that changes the costs block in place
        """load_config with costs.json changed by change (and a metadata config naming the three size groups)."""
        costs = json.loads(Path("config/costs.json").read_text())
        change(costs["costs"])
        Path("config/costs.json").write_text(json.dumps(costs))
        Path("config/config.json").write_text(json.dumps({"filter": filter_ or BUCKET_RULES}))
        write_config()
        with tree_config():
            live_common.load_config("run")

    def test_a_bad_cap_bucket_is_refused_naming_the_file_and_key(self):
        """N06: each of these passed --check; the run then failed on the universe, or traded a bucket with no names in it."""
        first, *rest = BUCKET_RULES["capBuckets"]
        self.load_with_costs()
        for filter_, message in (({"capBuckets": [{**first, "topN": 0}, *rest]}, r"config.json: filter.capBuckets\[0\].topN=0"),
                                 ({"capBuckets": [{**first, "topN": -5}, *rest]}, r"capBuckets\[0\].topN=-5"),
                                 ({"capBuckets": [first, {**rest[0], "minMarketCap": "5e11"}, rest[1]]}, r"capBuckets\[1\].minMarketCap='5e11'"),
                                 ({"capBuckets": [first, first, *rest]}, r"capBuckets\[1\].name='LargeCap'"),
                                 ({"capBuckets": []}, "capBuckets must be a list with at least one bucket"),
                                 ({"minInceptionDays": -1}, "filter.minInceptionDays=-1")):
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                self.load_with_costs(filter_=BUCKET_RULES | filter_)

    def test_a_cost_model_with_a_bad_rate_is_refused_naming_the_file_and_key(self):
        for change, message in ((lambda c: c.update(sttPct=-0.001), r"costs.json: costs: sttPct=-0.001"),
                                (lambda c: c.update(sttPct=10), r"sttPct=10 \(a rate below 1, which is 100%\)"),
                                (lambda c: c["brokerage"].update(pct=1.5), r"brokerage.pct=1.5 \(a rate below 1"),
                                (lambda c: c["slippageBpsPerSide"].pop("MidCap"), r"slippageBpsPerSide.MidCap missing \(bps for every size group\)")):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.load_with_costs(change)

    def test_a_bad_time_an_unknown_key_or_an_infinite_number_is_refused(self):
        self.bad(lambda c: c["gate"].update(retryUntil="25:99"), "retryUntil a time of day like '08:00'")
        self.bad(lambda c: c["gate"].update(retryUntil="08:60"), "retryUntil a time of day")
        self.bad(lambda c: c["gate"].update(maxMissingShares=0.1), r"engine.json: unknown key gate.maxMissingShares")
        self.bad(lambda c: c.update(gates={}), r"live.json: unknown key gates")
        self.bad(lambda c: c["lock"].update(staleAfterHours=float("inf")), "lock.staleAfterHours must be a finite number")
        self.bad(lambda c: c["gate"].update(maxMissingShare=float("nan")), "maxMissingShare in")


class RunStageTests(Env):
    """run_stage: exit codes, lock, status block and digest."""

    def setUp(self):
        super().setUp()
        write_config()
        self.mails = []
        self.enterContext(tree_config())
        self.enterContext(patch("app.adapters.mailer.send", side_effect=self.mail))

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
        for fn in (surveillance.run, live_run.run, evaluate.run):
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
        bad = json.loads(Path("config/live.json").read_text(encoding="utf-8")) | {"placeholders": True}
        Path("config/live.json").write_text(json.dumps(bad))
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
            live_common.write_status(self.cfg, r, datetime(2026, 9, 25, 21, 45, tzinfo=IST))
        self.assertEqual(set(self.status()), {"surveillance", "run", "evaluate"})

    def test_a_line_break_in_any_digest_entry_cannot_add_a_line(self):
        """A strategy's warning or error text reaches the digest as it is: a line break in it (any kind) becomes a space."""
        r = Report("run")
        r.lines += ["Strategy warning: ok\nFATAL: forged line", "two\r\nlines\u2028here"]
        r.error = "bad\nFATAL: another"
        body = r.digest(datetime(2026, 9, 25, 21, 45, tzinfo=IST))[1].split("\n")
        self.assertEqual(body[1:], ["Strategy warning: ok FATAL: forged line", "two lines here", "FATAL: bad FATAL: another"])


class DateHelperTests(Env):
    def test_trading_day_arithmetic(self):
        cal = market.calendar(self.md)
        self.assertEqual(market.next_trading_day(cal, date(2026, 10, 1)), date(2026, 10, 5))  # 2 Oct holiday, then the weekend
        self.assertEqual(market.add_trading_days(cal, date(2026, 9, 24), 10), date(2026, 10, 9))
        self.assertEqual(market.trading_days_between(cal, "2026-09-21", "2026-09-25"), 4)
        self.assertEqual(market.trading_days_between(cal, "2026-09-25", "2026-09-25"), 0)
        self.assertEqual(market.trading_days_between(cal, "2026-09-26", "2026-09-25"), 0)

    def test_anniversary(self):
        self.assertEqual(anniversary(date(2025, 10, 10)), date(2026, 10, 10))
        self.assertEqual(anniversary(date(2024, 2, 29)), date(2025, 2, 28))


if __name__ == "__main__":
    unittest.main()
