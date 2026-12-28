"""app/services/stage.py, the one runner of the app stages, through the stages' own `python -m` entry points (runpy): logging starts before
the config loads and uses the IST date, a gate exits 3 (SE-10), and `--check` runs the stage's own config check (SE-11, D-12). The
market data stages are marketdata's own CLI now."""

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
import unittest
import warnings
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from app.cli import Gate
from app.services import common as live_common
from app.services import run as live_run
from app.services.stage import IST
from portfolio.api import Busy as RecordBusy
from tests.pids import dead_pid
from tests.strategy_home import accept_sample, home_with_sample

REPO = Path(__file__).resolve().parents[2]
SHIPPED = ["config.json", "costs.json", "engine.json", "live.json", "indices.json", "cash_flows.csv", "seed_positions.csv"]


def main(module: str, *argv: str, now: datetime | None = None) -> tuple[int, str, str]:
    """Run `python -m module argv` in this process: (exit code, stdout, stderr). The daily run's work runs here too, not in the second
    process app.services.guard starts (tests/app/test_live_guard.py)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.ExitStack() as stack:
        stack.enter_context(warnings.catch_warnings())
        warnings.filterwarnings("ignore", r".* found in sys.modules after import of package", RuntimeWarning)  # runpy re-runs the module
        stack.enter_context(patch.object(sys, "argv", [module, *argv]))
        stack.enter_context(patch("app.adapters.mailer.send"))
        stack.enter_context(patch("app.services.guard.supervise", lambda: live_common.run_stage("run", live_run.run, check_config=live_run.check_config)))
        if now:
            stack.enter_context(patch("app.services.stage.datetime")).now.return_value = now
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
                                       "costsFile": str(conf / "costs.json"), "mailFile": str(conf / "live.json")}), encoding="utf-8")
        strategies = home_with_sample(self.root)
        accept_sample(self.root / "riskhome", strategies)  # the daily run loads the account's strategies from STRATEGY_HOME
        env = patch.dict(os.environ, {"PORTFOLIO_CONFIG": str(overlay), "PORTFOLIO_HOME": str(self.root / "pf"),
                                      "RISK_HOME": str(self.root / "riskhome"), "STRATEGY_HOME": str(strategies),
                                      "ENGINE_HOME": str(self.root / "engine")})
        env.start()
        self.addCleanup(env.stop)

    def edit(self, name: str, change) -> None:
        path = self.root / "app/config" / name
        data = json.loads(path.read_text(encoding="utf-8"))
        change(data)
        path.write_text(json.dumps(data), encoding="utf-8")


class CheckRunsTheStagesOwnCheck(ShippedConfig):
    """D-12 / SE-11: `--check` passed where the run then failed; it now calls the code the run uses."""

    def test_run_check_refuses_placeholders(self):
        self.assertEqual(main("app.services.run", "--check")[0], 0)
        self.edit("live.json", lambda c: c.update(placeholders=True))
        code, _, err = main("app.services.run", "--check")
        self.assertEqual(code, 1)
        self.assertIn("live.json still has placeholders: true", err)

    def test_live_run_check_reads_cash_flows(self):
        """--check reads the portfolio's cash-flow file as its sync will (a header-only file is fine until the first sync)."""
        flows = self.root / "app/config/cash_flows.csv"
        overlay = self.root / "portfolio.json"
        overlay.write_text(json.dumps({"cashFlowsFile": str(flows)}), encoding="utf-8")
        with patch.dict(os.environ, {"PORTFOLIO_CONFIG": str(overlay)}):
            self.assertEqual(main("app.services.run", "--check")[0], 0)
            flows.write_text("date,type,amount_inr,note\n2026-01-01,OPENING,100000,start\n", encoding="utf-8")
            self.assertEqual(main("app.services.run", "--check")[0], 0)
            flows.write_text("date,type,amount_inr,note\n2026-01-01,OPENNING,100000,start\n", encoding="utf-8")  # the D12-3 row
            code, _, err = main("app.services.run", "--check")
            self.assertEqual(code, 1)
            self.assertIn("OPENNING", err)
            self.assertEqual(main("app.report.evaluate", "--check")[0], 0)  # the other risk stages do not read it

    def test_check_writes_nothing(self):
        before = tree(self.root)
        for module in ("app.services.run", "app.report.evaluate", "app.services.surveillance"):
            main(module, "--check")
        self.assertEqual(tree(self.root), before)


class LoggingStartsBeforeTheConfig(ShippedConfig):
    """SE-10: a config that does not load was a traceback before logging started, so the log folder showed nothing."""

    def test_an_invalid_config_is_logged_in_the_log_folder(self):
        (self.root / "app/config/live.json").write_text('{"placeholders": ', encoding="utf-8")
        code, out, _ = main("app.services.run", now=datetime(2026, 10, 2, 21, 30, tzinfo=IST))
        self.assertEqual(code, 1)
        log = (self.root / "engine/logs/live_run_2026-10-02.log").read_text(encoding="utf-8")
        self.assertIn("config invalid: ", log)
        self.assertIn("live.json: invalid JSON", log)
        self.assertNotIn("Traceback", out + log)

    def test_a_failure_is_one_console_line_and_a_traceback_in_the_log(self):
        def boom(*a):
            raise RuntimeError("boom")

        out = io.StringIO()
        with patch("app.adapters.mailer.send"), patch("app.services.stage.datetime") as dt, contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            dt.now.return_value = datetime(2026, 10, 2, 21, 30, tzinfo=IST)
            live_common.run_stage("run", boom, [])
        self.assertEqual([line.split(" ", 2)[2] for line in out.getvalue().splitlines()], ["ERROR live.run: run failed: boom"])
        self.assertIn("Traceback", (self.root / "engine/logs/live_run_2026-10-02.log").read_text(encoding="utf-8"))

    def test_a_stale_lock_taken_over_is_logged_naming_its_process(self):
        """Support S-1 (review round 5): taking over a dead run's lock logged nothing, so a run that died holding it went unseen;
        app.fileio's warning now reaches the stage's console and log file."""
        dead, lock = dead_pid(), self.root / "engine/.lock"
        lock.parent.mkdir(parents=True)
        lock.write_text(str(dead), encoding="utf-8")
        out = io.StringIO()
        with patch("app.adapters.mailer.send"), patch("app.services.stage.datetime") as dt, contextlib.redirect_stdout(out):
            dt.now.return_value = datetime(2026, 10, 2, 21, 30, tzinfo=IST)
            live_common.run_stage("run", lambda c, now, log, report, args: setattr(report, "quiet", True), [])
        line = f"WARNING app.fileio: took over stale lock {lock} of process {dead}"
        self.assertIn(line, [row.split(" ", 2)[2] for row in out.getvalue().splitlines()])
        self.assertIn(line, (self.root / "engine/logs/live_run_2026-10-02.log").read_text(encoding="utf-8"))
        self.assertFalse(lock.exists())

    def test_the_log_is_named_by_the_ist_date(self):
        """00:30 IST is still the previous day in UTC; the metadata stages used the host's date (the runner now names every log)."""
        def run(c, now, log, report, args):
            log.info("ran")
            report.quiet = True

        with patch("app.adapters.mailer.send"), patch("app.services.stage.datetime") as dt, contextlib.redirect_stdout(io.StringIO()):
            dt.now.return_value = datetime(2026, 10, 2, 0, 30, tzinfo=IST)
            live_common.run_stage("run", run, [])
        self.assertEqual([p.name for p in (self.root / "engine/logs").iterdir()], ["live_run_2026-10-02.log"])


class GatesExit3(ShippedConfig):
    """SE-10: a gate exits 3 with no status file, digest or lock left (the notifier and the updator, which exited 0, are
    marketdata's to carry)."""

    def test_a_gate_exits_3_without_status_or_digest(self):
        def gate(*a):
            raise Gate("not ready")

        for common, stage, status in ((live_common, "run", "risk_status.json"),):
            with self.subTest(stage), patch("app.adapters.mailer.send") as send, contextlib.redirect_stdout(io.StringIO()), \
                    self.assertRaises(SystemExit) as cm:  # fmt: skip
                common.run_stage(stage, gate, [])
            self.assertEqual(cm.exception.code, 3)
            send.assert_not_called()
            self.assertFalse((self.root / "engine" / status).exists())
            self.assertFalse((self.root / "engine" / ".lock").exists())


class TheRecordsLockIsBusy(ShippedConfig):
    """The portfolio is its own package now, with its own Busy: a stage whose work finds the record's writer lock held still
    exits 2 (busy) with no digest, as when it found its own lock held."""

    def test_the_records_busy_exits_2_without_a_digest(self):
        def busy(*a):
            raise RecordBusy("the portfolio record is busy")

        for common, stage in ((live_common, "run"),):
            with self.subTest(stage), patch("app.adapters.mailer.send") as send, contextlib.redirect_stdout(io.StringIO()), \
                    self.assertRaises(SystemExit) as cm:  # fmt: skip
                common.run_stage(stage, busy, [])
            self.assertEqual(cm.exception.code, 2)
            send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
