"""The sync's digest by mail: SMTP with STARTTLS, credentials only from SMTP_USER and SMTP_PASSWORD in the environment, never
logged. Best effort: a failed or unconfigured send is logged and never fails the sync. Its own copy of market data's mailer
(marketdata/services/mailer.py: the portfolio imports nothing but marketdata.api from marketdata, ADR 0011)."""

import logging
import smtplib
import ssl
from collections.abc import Callable, Mapping
from email.message import EmailMessage

log = logging.getLogger("portfolio.mail")


def _placeholder(value: object) -> bool:
    return not isinstance(value, str) or not value.strip() or value.strip().startswith("<")


def recipients(mail: dict | None) -> list[str]:
    """The recipients when mail is set (host, sender and at least one recipient that isn't a placeholder), else []."""
    if not mail or _placeholder(mail.get("smtpHost")) or _placeholder(mail.get("sender")):
        return []
    return [r for r in mail.get("recipients") or [] if not _placeholder(r)]


def _tls_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()  # verifies the certificate and the host name
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def send(mail: dict | None, subject: str, body: str, env: Mapping[str, str], smtp: Callable | None = None) -> bool:
    """Send body to mail's recipients; False (logged) when mail isn't set or the send fails. smtp is smtplib.SMTP unless a test
    passes its own."""
    to = recipients(mail)
    if not to:
        log.info("mail not set; summary not sent")
        return False
    try:
        msg = EmailMessage()
        msg["Subject"], msg["From"], msg["To"] = subject, mail["sender"], ", ".join(to)  # a line break raises
        msg.set_content(body)
        with (smtp or smtplib.SMTP)(mail["smtpHost"], int(mail.get("smtpPort") or 587), timeout=30) as conn:
            conn.starttls(context=_tls_context())
            if env.get("SMTP_USER"):
                conn.login(env["SMTP_USER"], env.get("SMTP_PASSWORD", ""))
            conn.send_message(msg)
        return True
    except Exception as exc:  # best effort; only the error's type is logged, since an SMTP error may echo what was sent
        log.warning("summary mail failed: %s", type(exc).__name__)
        return False
