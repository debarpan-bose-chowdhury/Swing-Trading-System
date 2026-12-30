"""The summary mail: sent when a run has something to say (it stored something, or its status differs from the previous update or
backfill's), so the scheduled task's evening retries send one digest a night plus one when things change, not one every 30 minutes."""

import pytest

from marketdata.config import load_config
from marketdata.errors import NotPublished
from marketdata.services import mailer
from marketdata.services.backfill import run_backfill
from marketdata.services.update import run_update
from marketdata.storage.duckdb_store import Store
from tests.marketdata.fakes import FIRST, INDICES, LAST, Market, ist, seed, sources
from tests.marketdata.test_update import raiser

MAIL = {"smtpHost": "smtp.example.test", "smtpPort": 587, "sender": "md@example.test", "recipients": ["me@example.test"]}


@pytest.fixture
def cfg():
    c = load_config(env={})
    c["quality"]["minStocksPerDay"] = 10
    c["sampleCheck"]["stocks"] = 5
    c["indices"] = list(INDICES)
    c["historyStart"] = FIRST
    c["mail"] = dict(MAIL)
    return c


class Outbox:
    """A fake smtplib.SMTP class that keeps the subjects sent; no socket."""

    def __init__(self):
        self.subjects: list[str] = []

    def __call__(self, host, port, timeout):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self, context):
        pass

    def send_message(self, msg):
        self.subjects.append(msg["Subject"])


def setup(tmp_path, through="2026-12-11"):
    store = Store.open(tmp_path / "home", read_only=False)
    market = Market(ist(LAST))
    seed(store, market, through)
    return store, sources(market)


def test_an_address_with_a_line_break_is_a_failed_send_not_a_failed_update():
    outbox = Outbox()
    assert mailer.send({**MAIL, "sender": "md@example.test\nBcc: b@example.test"}, "s", "b", {}, smtp=outbox) is False
    assert outbox.subjects == []


def test_current_then_current_sends_one_mail(tmp_path, cfg):
    store, src = setup(tmp_path)
    outbox = Outbox()
    for hhmm in ("20:30", "21:00", "21:30"):
        assert run_update(cfg, ist(LAST, hhmm), src, store, env={}, smtp=outbox).status == "ok"
    assert outbox.subjects == [f"[Market Data] update OK {LAST}"]  # the retries had nothing new and the same status


def test_behind_then_behind_sends_one_then_ok_sends_another(tmp_path, cfg):
    store, src = setup(tmp_path)
    outbox = Outbox()
    src["nse_files"].fail = raiser(NotPublished("nse_files", "not out yet"), "bars", LAST)
    src["smartapi"].hide = src["yahoo"].hide = {LAST}
    assert [run_update(cfg, ist(LAST, t), src, store, env={}, smtp=outbox).status for t in ("20:30", "21:00")] == ["behind", "behind"]
    assert outbox.subjects == ["[Market Data] update BEHIND"]
    src["nse_files"].fail = None
    src["smartapi"].hide = src["yahoo"].hide = set()
    assert run_update(cfg, ist(LAST, "21:30"), src, store, env={}, smtp=outbox).status == "ok"
    assert outbox.subjects == ["[Market Data] update BEHIND", f"[Market Data] update OK {LAST}"]


def test_a_status_change_with_nothing_stored_is_mailed(tmp_path, cfg):
    store, src = setup(tmp_path, through=LAST)
    store.finish_run(5, "failed", "dailyBars: every source failed")  # the previous update failed; this one has nothing to store
    outbox = Outbox()
    assert run_update(cfg, ist(LAST, "22:00"), src, store, env={}, smtp=outbox).status == "ok"
    assert outbox.subjects == ["[Market Data] update OK"]


def test_a_backfill_mails_once_for_the_same_range(tmp_path, cfg):
    store = Store.open(tmp_path / "home", read_only=False)
    src = sources(Market(ist(LAST)))
    outbox = Outbox()
    start = "2026-12-01"
    for _ in range(2):
        run_backfill(cfg, start, LAST, src, store, now=ist(LAST), env={}, smtp=outbox)
    assert len(outbox.subjects) == 1 and outbox.subjects[0].startswith("[Market Data] backfill")
