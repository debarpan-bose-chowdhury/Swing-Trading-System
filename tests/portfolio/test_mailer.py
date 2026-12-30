"""portfolio.services.mailer: who gets the sync's digest, and a send that never fails the sync. A fake SMTP class stands in for
smtplib, so no mail leaves the machine."""

import logging
import unittest

from portfolio.services import mailer

MAIL = {"smtpHost": "smtp.example.invalid", "smtpPort": 2525, "sender": "me@example.invalid",
        "recipients": ["a@example.invalid", "<set at deployment>", ""]}


class FakeSMTP:
    sent: list = []

    def __init__(self, host, port, timeout):
        self.host, self.port, self.timeout, self.log = host, port, timeout, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context):
        self.log.append(("tls", context.minimum_version))

    def login(self, user, password):
        self.log.append(("login", user))

    def send_message(self, msg):
        FakeSMTP.sent.append((self.host, self.port, msg["To"], msg["Subject"], self.log))


class Broken(FakeSMTP):
    def send_message(self, msg):
        raise OSError("refused: secret-in-text")


class MailerTests(unittest.TestCase):
    def setUp(self):
        FakeSMTP.sent = []

    def test_recipients_skip_placeholders_and_need_a_host_and_sender(self):
        self.assertEqual(mailer.recipients(MAIL), ["a@example.invalid"])
        self.assertEqual(mailer.recipients(None), [])
        self.assertEqual(mailer.recipients({**MAIL, "smtpHost": "<set at deployment>"}), [])
        self.assertEqual(mailer.recipients({**MAIL, "sender": None}), [])

    def test_an_unset_mail_sends_nothing(self):
        self.assertFalse(mailer.send(None, "s", "b", {}, smtp=FakeSMTP))
        self.assertEqual(FakeSMTP.sent, [])

    def test_a_send_uses_tls_and_logs_in_only_with_a_user(self):
        self.assertTrue(mailer.send(MAIL, "Sync ok", "body", {"SMTP_USER": "u", "SMTP_PASSWORD": "p"}, smtp=FakeSMTP))
        self.assertTrue(mailer.send({**MAIL, "smtpPort": None}, "Sync ok", "body", {}, smtp=FakeSMTP))
        (host, port, to, subject, log), (_, port2, _, _, log2) = FakeSMTP.sent
        self.assertEqual((host, port, to, subject), ("smtp.example.invalid", 2525, "a@example.invalid", "Sync ok"))
        self.assertEqual(log[0][0], "tls")
        self.assertIn(("login", "u"), log)
        self.assertEqual((port2, [e[0] for e in log2]), (587, ["tls"]))

    def test_an_address_with_a_line_break_is_a_failed_send_not_a_failed_sync(self):
        self.assertFalse(mailer.send({**MAIL, "sender": "a@example.invalid\nBcc: b@example.invalid"}, "s", "b", {}, smtp=FakeSMTP))
        self.assertEqual(FakeSMTP.sent, [])

    def test_a_failed_send_returns_false_and_logs_only_the_error_type(self):
        with self.assertLogs("portfolio.mail", logging.WARNING) as logs:
            self.assertFalse(mailer.send(MAIL, "s", "b", {}, smtp=Broken))
        self.assertEqual(logs.output, ["WARNING:portfolio.mail:summary mail failed: OSError"])


if __name__ == "__main__":
    unittest.main()
