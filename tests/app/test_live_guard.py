"""app/services/guard.py: the daily run's process ends before the run does (N02), its exit codes pass through, and it dies with its parent.
The second process is a real one in every test."""

import contextlib
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from app import fileio
from app.services import guard
from tests.app.test_stage_runner import REPO, ShippedConfig, tree
from tests.pids import dead_pid

# a strategy that ends the process once the file named is there (a file: the strategy's process sees no variable of the test's)
EXITS = "import os\nif os.path.exists({marker!r}):\n    os._exit(0)\n"


def python(code: str) -> tuple[str, ...]:
    return sys.executable, "-c", code


class Guard(ShippedConfig):
    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, {"PYTHONPATH": str(REPO), "MARKETDATA_HOME": str(self.root / "no_store")})
        env.start()
        self.addCleanup(env.stop)

    def supervise(self, code: str, *argv: str) -> tuple[int, list, str]:
        """(the exit code, the mails sent, stderr) of a run whose work is the Python text code."""
        err = io.StringIO()
        with patch("app.adapters.mailer.send") as send, contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            result = guard.supervise(argv, python(code))
        return result, [c.args[1:3] for c in send.call_args_list], err.getvalue()

    def test_every_exit_code_of_a_run_that_finished_passes_through(self):
        for code in (0, 1, 2, 3):
            with self.subTest(code):
                work = f"import sys\nfrom app.services import guard\nguard.finish(lambda: sys.exit({code}))"
                self.assertEqual(self.supervise(work)[:2], (code, []))
        self.assertEqual(self.supervise("from app.services import guard\nguard.finish(lambda: None)")[:2], (0, []))
        self.assertFalse((self.root / "engine").exists())

    def test_a_process_that_ends_before_the_run_is_a_failed_run(self):
        """N02: a strategy calling os._exit(0) ended the daily run with exit 0, no signal file, no digest and no message, so Task
        Scheduler saw a success. Its busy and gate codes would have read as a retry just as silently."""
        for code in (0, 2, 3):
            with self.subTest(code):
                result, mails, _ = self.supervise(f"import os; os._exit({code})")
                self.assertEqual(result, 1)
                ((subject, body),) = mails
                self.assertIn("run FAILED", subject)
                self.assertIn(f"FATAL: the run did not finish: its process ended before the run did (exit code {code})", body)
                self.assertIn("Written before it ended: no signal file", body)
        log = next((self.root / "engine/logs").glob("live_run_*.log")).read_text(encoding="utf-8")
        self.assertIn("ERROR live.run: run failed: the run did not finish", log)

    def test_a_process_that_ends_with_the_code_of_a_finished_run_is_a_failed_run(self):
        """N02, the gap left: a strategy calling os._exit(100) read as a finished run with exit 0, and 101 to 103 as a false 1, 2 or 3."""
        for code in (100, 101, 102, 103):
            with self.subTest(code):
                work = f"import os\nfrom app.services import guard\nguard.finish(lambda: (print(os.environ.get(guard.DONE_FILE)), os._exit({code})))"
                result, mails, _ = self.supervise(work)
                self.assertEqual((result, len(mails)), (1, 1))
                self.assertIn(f"its process ended before the run did (exit code {code})", mails[0][1])

    def test_an_exit_handler_that_changes_the_code_after_the_run_is_a_failed_run(self):
        work = "import atexit, os\nfrom app.services import guard\natexit.register(os._exit, 100)\nguard.finish(lambda: __import__('sys').exit(1))"
        self.assertEqual(self.supervise(work)[0], 1)

    def test_the_failed_run_keeps_the_last_good_day_clears_its_lock_and_names_what_it_wrote(self):
        risk = self.root / "engine"
        (risk / "signals").mkdir(parents=True)
        (risk / "risk_status.json").write_text(json.dumps({"run": {"status": "ok", "lastGoodAsOf": "2026-10-01"}}), encoding="utf-8")
        (risk / "signals/signals_2026-10-01.json").write_text("{}", encoding="utf-8")
        os.utime(risk / "signals/signals_2026-10-01.json", (1, 1))
        (risk / ".lock").write_text(str(dead_pid()), encoding="utf-8")
        _, ((_, body),), _ = self.supervise("import os\nopen('engine/signals/signals_2026-10-02.json', 'w').close()\nos._exit(0)")
        self.assertIn("Written before it ended: signals/signals_2026-10-02.json\n", body)
        status = json.loads((risk / "risk_status.json").read_text(encoding="utf-8"))["run"]
        self.assertEqual((status["status"], status["lastGoodAsOf"]), ("failed", "2026-10-01"))
        self.assertFalse((risk / ".lock").exists())

    def test_another_runs_status_stands_while_it_holds_the_lock(self):
        risk = self.root / "engine"
        risk.mkdir(parents=True)
        with fileio.exclusive_lock(risk / ".lock"):
            result, mails, _ = self.supervise("import os; os._exit(0)")
        self.assertEqual((result, mails), (1, []))
        self.assertFalse((risk / "risk_status.json").exists())

    def command(self, *argv: str, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-m", "app", "run", *argv], env=os.environ | env, capture_output=True, text=True, timeout=300, check=False)

    @pytest.mark.slow
    def test_the_real_command_with_a_strategy_that_ends_the_process(self):
        """`python -m app run --check` as Task Scheduler's python runs it; the strategy's module ends the process when loaded."""
        strategies = Path(os.environ["STRATEGY_HOME"])
        module = next(strategies.glob("*/strategy.py"))
        text = module.read_text(encoding="utf-8")
        cut = text.index("\nimport ") if "\nimport " in text else text.index("\nfrom ")
        marker = self.root / "hard_exit"
        module.write_text(text[: cut + 1] + EXITS.format(marker=str(marker)) + text[cut + 1 :], encoding="utf-8")
        from tests.strategy_home import accept_sample

        accept_sample(self.root / "riskhome2", strategies)
        before = tree(self.root / "app")
        done = self.command("--check", RISK_HOME=str(self.root / "riskhome2"))
        self.assertEqual((done.returncode, done.stdout.strip()), (0, "run: check ok"), done.stderr)
        marker.touch()
        done = self.command("--check", RISK_HOME=str(self.root / "riskhome2"))
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertIn("run: check FAILED: ", done.stderr)
        self.assertIn("loading ended with its process (exit code 0)", done.stderr)
        self.assertEqual(tree(self.root / "app"), before)

    @pytest.mark.slow
    def test_the_real_commands_own_failure_is_reported_once(self):
        """A run that fails and says so itself passes its exit 1 through, with its own digest and not the guard's."""
        done = self.command()
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("no market data store", done.stdout)
        self.assertEqual((done.stdout.count("FATAL"), done.stdout.count("did not finish")), (1, 0))

    def test_a_killed_run_takes_its_work_with_it(self):
        """D1's recovery: a work left running after its parent was killed would hold the run lock, and every retry would be busy."""
        pid = self.root / "pid"
        work = f"import os, time\nfrom app.services import guard\nguard.finish(lambda: (open({str(pid)!r}, 'w').write(str(os.getpid())), time.sleep(120)))"
        parent = subprocess.Popen(python(f"from app.services import guard\nguard.supervise([], ({sys.executable!r}, '-c', {work!r}))"))
        self.addCleanup(parent.kill)
        self.wait(lambda: pid.exists() and pid.read_text())
        child = int(pid.read_text())
        self.assertTrue(fileio._running(child))
        parent.kill()
        parent.wait()
        self.wait(lambda: not fileio._running(child))

    def wait(self, true) -> None:
        end = time.monotonic() + 180  # a loaded machine takes 40 s to start two Pythons
        while not true():
            self.assertLess(time.monotonic(), end, "nothing happened in 180 s")
            time.sleep(0.05)
