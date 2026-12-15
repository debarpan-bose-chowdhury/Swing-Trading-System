"""app.shared.files (paths kept inside the working directory, atomic writes) and app.shared.mailer (the digest email)."""

import logging
import os
import smtplib
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from app.shared import files, mailer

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

    def test_atomic_retries_a_transiently_locked_destination(self):
        target, real = self.root / "f.txt", files.os.replace
        calls = []

        def flaky(src, dst):
            calls.append(src)
            if len(calls) < 3:
                raise PermissionError(13, "Access is denied")
            real(src, dst)

        with patch("app.shared.files.os.replace", side_effect=flaky), patch("app.shared.files.time.sleep"):
            files.atomic(target, lambda tmp: tmp.write_text("ok"))
        self.assertEqual((len(calls), target.read_text()), (3, "ok"))

    def test_atomic_gives_up_when_the_destination_stays_locked(self):
        with patch("app.shared.files.os.replace", side_effect=PermissionError(13, "denied")) as rep, patch("app.shared.files.time.sleep"):
            with self.assertRaises(PermissionError):
                files.atomic(self.root / "f.txt", lambda tmp: tmp.write_text("x"))
        self.assertEqual(rep.call_count, files.REPLACE_ATTEMPTS)


class MailerTests(InTempDir):
    def test_unconfigured_is_skipped(self):
        self.cfg["mail"]["smtpHost"] = "<set at deployment>"
        self.assertFalse(mailer.send(self.cfg, "s", "b", LOG))

    def test_placeholder_recipients_skipped(self):
        self.cfg["mail"]["recipients"] = ["<set at deployment>"]
        self.assertFalse(mailer.send(self.cfg, "s", "b", LOG))

    def test_sends_with_starttls_and_env_credentials(self):
        user, secret = os.urandom(4).hex(), os.urandom(4).hex()  # generated, so no credential literal in the repo
        with patch("app.shared.mailer.smtplib.SMTP") as smtp, patch.dict(os.environ, {"SMTP_USER": user, "SMTP_PASSWORD": secret}):
            self.assertTrue(mailer.send(self.cfg, "subj", "body", LOG))
        server = smtp.return_value.__enter__.return_value
        server.starttls.assert_called_once()
        self.assertTrue(server.starttls.call_args.kwargs["context"].check_hostname)  # certificate is verified
        server.login.assert_called_once_with(user, secret)
        self.assertEqual(server.send_message.call_args.args[0]["Subject"], "subj")

    def test_send_failure_is_swallowed(self):
        with patch("app.shared.mailer.smtplib.SMTP", side_effect=smtplib.SMTPException("down")):
            self.assertFalse(mailer.send(self.cfg, "s", "b", LOG))
