"""app/stage.py, the one runner of the app stages, through the stages' own `python -m` entry points (runpy): a replay writes
nothing and takes no lock (D-5), logging starts before the config loads and uses the IST date, a gate in either package exits 3
(SE-10), and `--check` runs the stage's own config check (SE-11, D-12). The market data stages are marketdata's own CLI now."""

import contextlib
import hashlib
import io
import json
import logging
import os
import runpy
import shutil
import sys
import tempfile
import time
import unittest
import warnings
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from app.analyst import common as analyst_common
from app.cli import Gate
from app.live import common as live_common
from app.shared import market
from app.stage import IST
from app.strategy import configs
from app.strategy import values as strategy_values
from app.strategy.live_rules import LiveRules
from portfolio.api import Busy as RecordBusy
from tests.app.strategy_helpers import accept_live
from tests.app.test_analyst_signals import FRIDAY
from tests.app.test_analyst_signals import Env as SignalsEnv
from tests.pids import dead_pid

REPO = Path(__file__).resolve().parents[2]
SHIPPED = ["analyst.json", "config.json", "live.json", "indices.json", "cash_flows.csv", "seed_positions.csv"]


def main(module: str, *argv: str, now: datetime | None = None) -> tuple[int, str, str]:
    """Run `python -m module argv` in this process: (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.ExitStack() as stack:
        stack.enter_context(warnings.catch_warnings())
        warnings.filterwarnings("ignore", r".* found in sys.modules after import of package", RuntimeWarning)  # runpy re-runs the module
        stack.enter_context(patch.object(sys, "argv", [module, *argv]))
        stack.enter_context(patch("app.shared.mailer.send"))
        if now:
            stack.enter_context(patch("app.stage.datetime")).now.return_value = now
        stack.enter_context(contextlib.redirect_stdout(out))
        stack.enter_context(contextlib.redirect_stderr(err))
        try:
            runpy.run_module(module, run_name="__main__", alter_sys=False)
            code = 0
        except SystemExit as e:
            code = e.code
        finally:  # a stage keeps its log file open until its process ends; release it so Windows can remove the temp folder
            for name in (module.removeprefix("app."), "app.fileio"):  # app.fileio's logger shares the stage's handlers
                logger = logging.getLogger(name)
                for handler in logger.handlers:
                    handler.close()
                logger.handlers.clear()
    return code, out.getvalue(), err.getvalue()


def tree(root: Path) -> str:
    """A digest of every file name and its bytes under root."""
    h = hashlib.sha256()
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(root)).encode() + p.read_bytes())
    return h.hexdigest()


class ShippedConfig(unittest.TestCase):
    """A working directory holding a copy of the shipped app/config."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root / "app/config").mkdir(parents=True)
        for name in SHIPPED:
            shutil.copy(REPO / "app/config" / name, self.root / "app/config" / name)
        previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        overlay = self.root / "portfolio_overlay.json"  # the portfolio reads this copy's files, never the repo's own
        conf = self.root / "app/config"
        overlay.write_text(json.dumps({"seedFile": str(conf / "seed_positions.csv"), "cashFlowsFile": str(conf / "cash_flows.csv"),
                                       "costsFile": str(conf / "analyst.json")}), encoding="utf-8")
        accept_live(self.root / "riskhome")  # the Analyst's signals stage reads the accepted live values
        env = patch.dict(os.environ, {"PORTFOLIO_CONFIG": str(overlay), "PORTFOLIO_HOME": str(self.root / "pf"),
                                      "RISK_HOME": str(self.root / "riskhome")})
        env.start()
        self.addCleanup(env.stop)

    def edit(self, name: str, change) -> None:
        path = self.root / "app/config" / name
        data = json.loads(path.read_text(encoding="utf-8"))
        change(data)
        path.write_text(json.dumps(data), encoding="utf-8")


class CheckRunsTheStagesOwnCheck(ShippedConfig):
    """D-12 / SE-11: `--check` passed where the run then failed; it now calls the code the run uses."""

    def test_signals_check_refuses_placeholders(self):
        self.assertEqual(main("app.analyst.signals", "--check")[0], 0)
        self.edit("analyst.json", lambda c: c.update(placeholders=True))
        code, _, err = main("app.analyst.signals", "--check")
        self.assertEqual(code, 1)
        self.assertIn("analyst.json still has placeholders: true", err)

    def test_live_run_check_reads_cash_flows(self):
        """--check reads the portfolio's cash-flow file as its sync will (a header-only file is fine until the first sync)."""
        flows = self.root / "app/config/cash_flows.csv"
        overlay = self.root / "portfolio.json"
        overlay.write_text(json.dumps({"cashFlowsFile": str(flows)}), encoding="utf-8")
        with patch.dict(os.environ, {"PORTFOLIO_CONFIG": str(overlay), "PORTFOLIO_HOME": str(self.root / "pf")}):
            self.assertEqual(main("app.live.run", "--check")[0], 0)
            flows.write_text("date,type,amount_inr,note\n2026-01-01,OPENING,100000,start\n", encoding="utf-8")
            self.assertEqual(main("app.live.run", "--check")[0], 0)
            flows.write_text("date,type,amount_inr,note\n2026-01-01,OPENNING,100000,start\n", encoding="utf-8")  # the D12-3 row
            code, _, err = main("app.live.run", "--check")
            self.assertEqual(code, 1)
            self.assertIn("OPENNING", err)
            self.assertEqual(main("app.report.evaluate", "--check")[0], 0)  # the other risk stages do not read it

    def test_check_writes_nothing(self):
        before = tree(self.root)
        for module in ("app.analyst.signals", "app.risk.run", "app.live.run", "app.report.evaluate", "app.live.surveillance"):
            main(module, "--check")
        self.assertEqual(tree(self.root), before)


class OldLiveEntryPointRefuses(ShippedConfig):
    """The live run is app.live.run (risk plan Task 9); `python -m app.risk.run` refuses: exit 1, one line naming the new entry
    point, no market data opened and nothing written (its --check still runs, above)."""

    def test_the_old_entry_point_refuses_before_any_fetch_or_write(self):
        before = tree(self.root)
        with patch("app.shared.market.open_market", side_effect=AssertionError("fetched")) as opened:
            code, out, err = main("app.risk.run", "--force")
        self.assertEqual(code, 1)
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertIn("python -m app.live.run", err)
        self.assertEqual(out, "")
        opened.assert_not_called()
        self.assertEqual(tree(self.root), before)


class LoggingStartsBeforeTheConfig(ShippedConfig):
    """SE-10: a config that does not load was a traceback before logging started, so the log folder showed nothing."""

    def test_an_invalid_config_is_logged_in_the_log_folder(self):
        (self.root / "app/config/analyst.json").write_text('{"placeholders": ', encoding="utf-8")
        code, out, _ = main("app.analyst.signals", now=datetime(2026, 10, 2, 21, 30, tzinfo=IST))
        self.assertEqual(code, 1)
        log = (self.root / "app/data/logs/analyst_signals_2026-10-02.log").read_text(encoding="utf-8")
        self.assertIn("config invalid: ", log)
        self.assertIn("analyst.json: invalid JSON", log)
        self.assertNotIn("Traceback", out + log)

    def test_a_failure_is_one_console_line_and_a_traceback_in_the_log(self):
        def boom(*a):
            raise RuntimeError("boom")

        out = io.StringIO()
        with patch("app.shared.mailer.send"), patch("app.stage.datetime") as dt, contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            dt.now.return_value = datetime(2026, 10, 2, 21, 30, tzinfo=IST)
            analyst_common.run_stage("signals", boom, [])
        self.assertEqual([line.split(" ", 2)[2] for line in out.getvalue().splitlines()], ["ERROR analyst.signals: signals failed: boom"])
        self.assertIn("Traceback", (self.root / "app/data/logs/analyst_signals_2026-10-02.log").read_text(encoding="utf-8"))

    def test_a_stale_lock_taken_over_is_logged_naming_its_process(self):
        """Support S-1 (review round 5): taking over a dead run's lock logged nothing, so a run that died holding it went unseen;
        app.fileio's warning now reaches the stage's console and log file."""
        dead, lock = dead_pid(), self.root / "app/data/analyst/.lock"
        lock.parent.mkdir(parents=True)
        lock.write_text(str(dead), encoding="utf-8")
        out = io.StringIO()
        with patch("app.shared.mailer.send"), patch("app.stage.datetime") as dt, contextlib.redirect_stdout(out):
            dt.now.return_value = datetime(2026, 10, 2, 21, 30, tzinfo=IST)
            analyst_common.run_stage("signals", lambda c, now, log, report, args: setattr(report, "quiet", True), [])
        line = f"WARNING app.fileio: took over stale lock {lock} of process {dead}"
        self.assertIn(line, [row.split(" ", 2)[2] for row in out.getvalue().splitlines()])
        self.assertIn(line, (self.root / "app/data/logs/analyst_signals_2026-10-02.log").read_text(encoding="utf-8"))
        self.assertFalse(lock.exists())

    def test_the_log_is_named_by_the_ist_date(self):
        """00:30 IST is still the previous day in UTC; the metadata stages used the host's date (the runner now names every log)."""
        def run(c, now, log, report, args):
            log.info("ran")
            report.quiet = True

        with patch("app.shared.mailer.send"), patch("app.stage.datetime") as dt, contextlib.redirect_stdout(io.StringIO()):
            dt.now.return_value = datetime(2026, 10, 2, 0, 30, tzinfo=IST)
            analyst_common.run_stage("signals", run, [])
        self.assertEqual([p.name for p in (self.root / "app/data/logs").iterdir()], ["analyst_signals_2026-10-02.log"])


class GatesExit3(ShippedConfig):
    """SE-10: a gate exits 3 in either package, with no status file, digest or lock left (the notifier and the updator, which
    exited 0, are marketdata's to carry)."""

    def test_a_gate_exits_3_without_status_or_digest(self):
        def gate(*a):
            raise Gate("not ready")

        for common, stage, folder, status in ((analyst_common, "signals", "analyst", "analyst_status.json"),
                                              (live_common, "run", "risk", "risk_status.json")):  # fmt: skip
            with self.subTest(stage), patch("app.shared.mailer.send") as send, contextlib.redirect_stdout(io.StringIO()), \
                    self.assertRaises(SystemExit) as cm:  # fmt: skip
                common.run_stage(stage, gate, [])
            self.assertEqual(cm.exception.code, 3)
            send.assert_not_called()
            self.assertFalse((self.root / "app/data" / folder / status).exists())
            self.assertFalse((self.root / "app/data" / folder / ".lock").exists())


class TheRecordsLockIsBusy(ShippedConfig):
    """The portfolio is its own package now, with its own Busy: a stage whose work finds the record's writer lock held still
    exits 2 (busy) with no digest, as when it found its own lock held."""

    def test_the_records_busy_exits_2_without_a_digest(self):
        def busy(*a):
            raise RecordBusy("the portfolio record is busy")

        for common, stage in ((analyst_common, "signals"), (live_common, "run")):
            with self.subTest(stage), patch("app.shared.mailer.send") as send, contextlib.redirect_stdout(io.StringIO()), \
                    self.assertRaises(SystemExit) as cm:  # fmt: skip
                common.run_stage(stage, busy, [])
            self.assertEqual(cm.exception.code, 2)
            send.assert_not_called()


class ReplayIsReadOnly(SignalsEnv):
    """D-5: `--as-of` wrote a log, analyst_status.json (failed) and a digest, and waited on the run lock."""

    def setUp(self):
        super().setUp()
        self.small_cap({"FAST": (3.0, 1e7, FRIDAY), "MID": (2.0, 1e7, FRIDAY)})
        (self.root / "app/config").mkdir(parents=True)
        risk = configs.default_values(LiveRules)["risk"]  # live_rules' risk settings (a replay reads only the selection)
        base = strategy_values.remove(risk, self.cfg, LiveRules)[1]
        (self.root / "app/config/analyst.json").write_text(json.dumps(base), encoding="utf-8")  # analyst.json's own settings
        accept_live(self.root / "riskhome", strategy_values.split(risk, self.cfg, LiveRules))  # the test's selection, accepted
        home = patch.dict(os.environ, {"RISK_HOME": str(self.root / "riskhome")})
        home.start()
        self.addCleanup(home.stop)
        md = self.store()  # the replay opens the default store: point MARKETDATA_HOME at this one
        env = patch.dict(os.environ, {"MARKETDATA_HOME": str(md._shared.home)})
        env.start()
        self.addCleanup(env.stop)
        market.open_market.cache_clear()
        self.addCleanup(market.open_market.cache_clear)
        lock = self.analyst / ".lock"  # a live Signals run holds the lock
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(str(os.getppid()), encoding="utf-8")

    def test_replays_change_nothing_and_ignore_the_lock(self):
        before = tree(self.root)
        for as_of, expect in (("2022-02-30", 1), ("2020-01-03", 1), ("2026-09-26", 0)):
            with patch("app.shared.mailer.send") as send, patch("app.fileio.exclusive_lock", side_effect=AssertionError("no lock")):
                code, out, err = main("app.analyst.signals", "--as-of", as_of)
            self.assertEqual(code, expect, err)
            if as_of == "2022-02-30":  # the message names the flag (D5-1 said only "day is out of range for month")
                self.assertIn("signals failed: --as-of 2022-02-30: day is out of range for month", err)
            send.assert_not_called()
            self.assertEqual(tree(self.root), before, as_of)
        self.assertEqual(json.loads(out)["rebalanceDate"], FRIDAY)  # stdout holds only the targets; the log went to stderr

    def test_a_live_run_still_waits_for_the_lock(self):
        old = time.time() - 3600
        os.utime(self.analyst / ".lock", (old, old))
        with patch("app.fileio._boot_time", return_value=time.time() - 86400), patch("app.fileio._started", return_value=time.time() - 30 * 86400):
            self.assertEqual(main("app.analyst.signals")[0], 2)


if __name__ == "__main__":
    unittest.main()
