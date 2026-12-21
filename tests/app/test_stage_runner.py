"""app/stage.py, the one runner of the app stages, through the stages' own `python -m` entry points (runpy): a replay writes
nothing and takes no lock (D-5), logging starts before the config loads and uses the IST date, an unhealthy notifier and a gate
in any package exit 3 (SE-10), and `--check` runs the stage's own config check (SE-11, D-12)."""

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

from app.cli import Gate
from app.market import common as market_common
from app.stage import IST
from tests.app.test_analyst_signals import FRIDAY
from tests.app.test_analyst_signals import Env as SignalsEnv
from tests.pids import dead_pid

REPO = Path(__file__).resolve().parents[2]
SHIPPED = ["analyst.json", "config.json", "nse_calendar.json", "risk.json", "indices.json", "market.json", "cash_flows.csv", "seed_positions.csv"]


def main(module: str, *argv: str, now: datetime | None = None) -> tuple[int, str, str]:
    """Run `python -m module argv` in this process: (exit code, stdout, stderr)."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.ExitStack() as stack:
        stack.enter_context(warnings.catch_warnings())
        warnings.filterwarnings("ignore", r".* found in sys.modules after import of package", RuntimeWarning)  # runpy re-runs the module
        stack.enter_context(patch.object(sys, "argv", [module, *argv]))
        stack.enter_context(patch("app.market.mailer.send"))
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

    def test_risk_run_check_reads_cash_flows(self):
        """The shipped ledger is header-only: the run would fail "must have exactly one OPENING row", so --check does too."""
        flows = self.root / "app/config/cash_flows.csv"
        code, _, err = main("app.risk.run", "--check")
        self.assertEqual(code, 1)
        self.assertIn("exactly one OPENING row", err)
        flows.write_text("date,type,amount_inr,note\n2026-01-01,OPENING,100000,start\n", encoding="utf-8")
        self.assertEqual(main("app.risk.run", "--check")[0], 0)
        flows.write_text("date,type,amount_inr,note\n2026-01-01,OPENNING,100000,start\n", encoding="utf-8")  # the D12-3 row
        self.assertEqual(main("app.risk.run", "--check")[0], 1)
        self.assertEqual(main("app.risk.evaluate", "--check")[0], 0)  # the other risk stages do not read the ledger

    def test_ledger_check_reads_the_seed(self):
        seed = self.root / "app/config/seed_positions.csv"
        self.assertEqual(main("app.analyst.ledger", "--check")[0], 0)
        seed.write_text("ticker,qty,entry_date,entry_price\nAAA,ten,2026-01-01,100\n", encoding="utf-8")
        code, _, err = main("app.analyst.ledger", "--check")
        self.assertEqual(code, 1)
        self.assertIn("seed_positions.csv: AAA: qty and entry_price must be numbers", err)

    def test_check_writes_nothing(self):
        before = tree(self.root)
        for module in ("app.analyst.signals", "app.analyst.ledger", "app.risk.run", "app.market.updator", "app.metadata.notifier"):
            main(module, "--check")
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
        with patch("app.market.mailer.send"), patch("app.stage.datetime") as dt, contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            dt.now.return_value = datetime(2026, 10, 2, 21, 30, tzinfo=IST)
            market_common.run_stage("updator", boom, [])
        self.assertEqual([line.split(" ", 2)[2] for line in out.getvalue().splitlines()], ["ERROR market.updator: updator failed: boom"])
        self.assertIn("Traceback", (self.root / "app/data/logs/market_updator_2026-10-02.log").read_text(encoding="utf-8"))

    def test_a_stale_lock_taken_over_is_logged_naming_its_process(self):
        """Support S-1 (review round 5): taking over a dead run's lock logged nothing, so a run that died holding it went unseen;
        app.fileio's warning now reaches the stage's console and log file."""
        dead, lock = dead_pid(), self.root / "app/data/market/.lock"
        lock.parent.mkdir(parents=True)
        lock.write_text(str(dead), encoding="utf-8")
        out = io.StringIO()
        with patch("app.market.mailer.send"), patch("app.stage.datetime") as dt, contextlib.redirect_stdout(out):
            dt.now.return_value = datetime(2026, 10, 2, 21, 30, tzinfo=IST)
            market_common.run_stage("updator", lambda *a: None, [])
        line = f"WARNING app.fileio: took over stale lock {lock} of process {dead}"
        self.assertIn(line, [row.split(" ", 2)[2] for row in out.getvalue().splitlines()])
        self.assertIn(line, (self.root / "app/data/logs/market_updator_2026-10-02.log").read_text(encoding="utf-8"))
        self.assertFalse(lock.exists())

    def test_the_log_is_named_by_the_ist_date(self):
        """00:30 IST is still the previous day in UTC; the metadata stages used the host's date."""
        code, _, _ = main("app.metadata.notifier", now=datetime(2026, 10, 2, 0, 30, tzinfo=IST))
        self.assertEqual(code, 3)  # nothing to check yet: unhealthy
        self.assertEqual([p.name for p in (self.root / "app/data/logs").iterdir()], ["metadata_notifier_2026-10-02.log"])


class GatesExit3(ShippedConfig):
    """SE-10: an unhealthy notifier and an updator with an empty registry exited 0."""

    def test_unhealthy_notifier_exits_3_after_writing_health(self):
        code, out, _ = main("app.metadata.notifier")
        self.assertEqual(code, 3)
        self.assertIn("gate not met: unhealthy", out)
        self.assertEqual(json.loads((self.root / "app/data/health.json").read_text(encoding="utf-8"))["status"], "unhealthy")

    def test_a_market_gate_exits_3_without_status_or_digest(self):
        def gate(*a):
            raise Gate("registry is empty")

        with patch("app.market.mailer.send") as send, contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as cm:
            market_common.run_stage("updator", gate, [])
        self.assertEqual(cm.exception.code, 3)
        send.assert_not_called()
        self.assertFalse((self.root / "app/data/market/status.json").exists())
        self.assertFalse((self.root / "app/data/market/.lock").exists())


class ReplayIsReadOnly(SignalsEnv):
    """D-5: `--as-of` wrote a log, analyst_status.json (failed) and a digest, and waited on the run lock."""

    def setUp(self):
        super().setUp()
        self.small_cap({"FAST": (3.0, 1e7, FRIDAY), "MID": (2.0, 1e7, FRIDAY)})
        (self.root / "app/config").mkdir(parents=True)
        (self.root / "app/config/analyst.json").write_text(json.dumps(self.cfg), encoding="utf-8")
        lock = self.analyst / ".lock"  # a live Signals run holds the lock
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text(str(os.getppid()), encoding="utf-8")

    def test_replays_change_nothing_and_ignore_the_lock(self):
        before = tree(self.root)
        for as_of, expect in (("2022-02-30", 1), ("2020-01-03", 1), ("2026-09-26", 0)):
            with patch("app.market.mailer.send") as send, patch("app.fileio.exclusive_lock", side_effect=AssertionError("no lock")):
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
        with patch("app.fileio._boot_time", return_value=time.time() - 86400):
            self.assertEqual(main("app.analyst.signals")[0], 2)


if __name__ == "__main__":
    unittest.main()
