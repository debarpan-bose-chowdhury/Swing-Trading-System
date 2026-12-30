"""app.files (paths kept inside the working directory, the CSV writer, the state-file reader, the run lock) and app.adapters.mailer
(the digest email)."""

import logging
import os
import smtplib
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from app import files
from app.adapters import mailer
from app.cli import Busy
from tests.pids import dead_pid

LOG = logging.getLogger("test")
MAIL = {"smtpHost": "smtp.test", "smtpPort": 587, "sender": "a@test", "recipients": ["b@test"]}


class InTempDir(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        previous = os.getcwd()
        os.chdir(self.root)  # paths are relative to the working directory, like /app in the container
        self.addCleanup(os.chdir, previous)
        self.cfg = {"mail": dict(MAIL)}


class FilesTests(InTempDir):
    def test_safe_path_keeps_paths_inside_the_working_directory(self):
        self.assertEqual(files.safe_path("a/b.csv"), self.root / "a" / "b.csv")
        self.assertEqual(files.safe_path(self.root / "x"), self.root / "x")
        for bad in ("../outside", "/etc/passwd", "a/../../outside"):
            with self.assertRaises(ValueError):
                files.safe_path(bad)

    def test_write_csv_refuses_paths_outside(self):
        with self.assertRaises(ValueError):
            files.write_csv(pd.DataFrame({"a": [1]}), Path("../escape.csv"))

    def test_atomic_leaves_no_temp_file(self):
        target = self.root / "x" / "f.csv"
        files.write_csv(pd.DataFrame({"a": [1]}), target)
        self.assertEqual([p.name for p in target.parent.iterdir()], ["f.csv"])

    def test_read_json_or_none_gives_none_for_a_missing_or_unreadable_state_file(self):
        (self.root / "bad.json").write_text("{", encoding="utf-8")
        (self.root / "ok.json").write_text('{"a": 1}', encoding="utf-8")
        self.assertEqual([files.read_json_or_none(self.root / n) for n in ("none.json", "bad.json", "ok.json")], [None, None, {"a": 1}])


class RunLockTests(InTempDir):
    """files.run_lock is app.fileio.exclusive_lock on `<paths[folder]>/.lock` (the run lock cases the deleted market stages' tests held, P1-1)."""

    def setUp(self) -> None:
        super().setUp()
        self.cfg.update(paths={"analyst": "data/analyst"}, lock={"staleAfterHours": 6})
        self.lock = self.root / "data/analyst/.lock"

    def test_lock_is_exclusive_and_released_after_an_error(self):
        with files.run_lock(self.cfg, "analyst"):
            self.assertEqual(self.lock.read_text(), str(os.getpid()))
            with self.assertRaises(Busy), files.run_lock(self.cfg, "analyst"):
                pass
        self.assertFalse(self.lock.exists())
        with self.assertRaises(ValueError), files.run_lock(self.cfg, "analyst"):
            raise ValueError
        self.assertFalse(self.lock.exists())

    def test_a_live_lock_is_never_taken_over_and_a_dead_one_is(self):
        self.lock.parent.mkdir(parents=True)
        self.lock.write_text(str(os.getppid()))
        old = time.time() - 7 * 3600
        os.utime(self.lock, (old, old))
        booted = patch("app.fileio._boot_time", return_value=time.time() - 30 * 86400)  # the machine has run for longer
        started = patch("app.fileio._started", return_value=time.time() - 30 * 86400)  # the holder started before its lock
        with booted, started, self.assertRaisesRegex(Busy, rf"held by process {os.getppid()}, for 7.0 hours \(more than staleAfterHours 6\)"):
            with files.run_lock(self.cfg, "analyst"):
                pass
        self.lock.write_text(str(dead_pid()))
        with files.run_lock(self.cfg, "analyst"):
            self.assertEqual(self.lock.read_text(), str(os.getpid()))

    def test_runs_started_together_are_busy_not_crashed(self):
        """N04: of four live runs started together two ended with a traceback (ValueError: Paths don't have the same drive), exit 1: the
        lock file itself was resolved while another run created or deleted it, and Windows then answers with a \\\\?\\ path."""
        real = os.path.realpath

        def as_windows(path, **kw):
            return "\\\\?\\" + real(path, **kw) if str(path).endswith(".lock") else real(path, **kw)

        with patch("app.files.os.path.realpath", as_windows), files.run_lock(self.cfg, "analyst"):
            self.assertEqual(self.lock.read_text(), str(os.getpid()))
            with self.assertRaises(Busy), files.run_lock(self.cfg, "analyst"):
                pass

    def test_a_lock_outside_the_working_directory_is_refused(self):
        self.cfg["paths"]["analyst"] = "../escape"
        with self.assertRaises(ValueError), files.run_lock(self.cfg, "analyst"):
            pass


class MailerTests(InTempDir):
    def test_unconfigured_is_skipped(self):
        self.cfg["mail"]["smtpHost"] = "<set at deployment>"
        self.assertFalse(mailer.send(self.cfg, "s", "b", LOG))

    def test_placeholder_recipients_skipped(self):
        self.cfg["mail"]["recipients"] = ["<set at deployment>"]
        self.assertFalse(mailer.send(self.cfg, "s", "b", LOG))

    def test_sends_with_starttls_and_env_credentials(self):
        user, secret = os.urandom(4).hex(), os.urandom(4).hex()  # generated, so no credential literal in the repo
        with patch("app.adapters.mailer.smtplib.SMTP") as smtp, patch.dict(os.environ, {"SMTP_USER": user, "SMTP_PASSWORD": secret}):
            self.assertTrue(mailer.send(self.cfg, "subj", "body", LOG))
        server = smtp.return_value.__enter__.return_value
        server.starttls.assert_called_once()
        self.assertTrue(server.starttls.call_args.kwargs["context"].check_hostname)  # certificate is verified
        server.login.assert_called_once_with(user, secret)
        self.assertEqual(server.send_message.call_args.args[0]["Subject"], "subj")

    def test_an_address_with_a_line_break_is_a_failed_send_not_a_failed_stage(self):
        self.cfg["mail"]["sender"] = "a@example.com\nBcc: b@example.com"
        with patch("app.adapters.mailer.smtplib.SMTP") as smtp:
            self.assertFalse(mailer.send(self.cfg, "s", "b", LOG))
        smtp.assert_not_called()

    def test_send_failure_is_swallowed(self):
        with patch("app.adapters.mailer.smtplib.SMTP", side_effect=smtplib.SMTPException("down")):
            self.assertFalse(mailer.send(self.cfg, "s", "b", LOG))
