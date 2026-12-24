"""Asking the sources (news.api.verify, news.adapters): what is sent, what is read back, and what happens when one fails."""

import logging

import pytest

from news import api
from news.adapters import web
from news.api import Claim, Item, verify
from news.errors import Unavailable

VEDL = Claim("VEDL", "Vedanta Limited", "2026-04-30", 2.67)


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    """No pause left over and no host refused from another test; sleeps are listed, not slept."""
    slept = []
    monkeypatch.setattr(web, "_last", {})
    monkeypatch.setattr(web, "_refused", {})
    monkeypatch.setattr(web.time, "sleep", slept.append)
    return slept


def test_a_failed_source_is_named_and_the_other_still_read():
    def broken(claim):
        raise ValueError("no")

    v = verify(VEDL, {"nse": broken, "google": lambda c: [Item(c.day, "Vedanta demerger", who) for who in "AB"]})
    assert v.confirmed and v.failed == ("nse",) and "not asked: nse" in v.line()
    assert verify(VEDL, {"nse": broken}).line() == "news: nothing found; not asked: nse"


class Reply:
    def __init__(self, content=b"", rows=None, status=200):
        self.content, self.rows, self.status_code = content, rows, status

    def json(self):
        return self.rows


RSS = (b"<rss><channel><item><title>Vedanta demerger: what to know</title><link>https://x/1</link><source url='u'>Mint</source>"
       b"<pubDate>Thu, 30 Apr 2026 04:00:00 GMT</pubDate></item></channel></rss>")


def test_the_two_sources_are_read_and_the_calls_name_only_the_stock_and_days(monkeypatch):
    urls = []

    def get(url, headers, timeout):
        urls.append(url)
        row = {"an_dt": "28-Apr-2026 18:01:02", "desc": "Scheme of Arrangement", "attchmntText": "Demerger record date", "attchmntFile": "f.pdf"}
        return Reply(RSS) if "google" in url else Reply(rows=[row])

    monkeypatch.setattr(web.requests, "get", get)
    v = verify(VEDL)
    assert (v.kind, v.confidence) == ("demerger", 0.75)
    assert {(i.day, i.publisher) for i in v.evidence} == {("2026-04-28", "NSE"), (VEDL.day, "Mint")}
    assert "symbol=VEDL&from_date=23-04-2026&to_date=04-05-2026" in urls[0] and "Vedanta" in urls[1]


def test_calls_to_one_host_are_a_pause_apart_and_a_huge_answer_is_refused(monkeypatch, fresh):
    monkeypatch.setattr(web.requests, "get", lambda *a, **k: Reply(b"x" * 10))
    web.get("https://h/a", 5)
    web.get("https://h/b", 5)
    web.get("https://other/a", 5)
    assert len(fresh) == 1 and 0 < fresh[0] <= 5
    monkeypatch.setattr(web, "MAX_BYTES", 5)
    with pytest.raises(Unavailable, match="10 bytes"):
        web.get("https://third/a", 5)


def test_a_host_that_refuses_is_not_asked_again_and_the_other_still_is(monkeypatch, caplog):
    """Google answered 503 after some 80 questions and was asked every remaining one, which only prolongs the block."""
    asked = []

    def get(url, **_):
        asked.append(url.split("/")[2])
        return Reply(status=503) if "google" in url else Reply(rows=[])

    monkeypatch.setattr(web.requests, "get", get)
    with caplog.at_level(logging.WARNING):
        assert [verify(VEDL).failed for _ in range(3)] == [("google",)] * 3
    assert asked == ["www.nseindia.com", "news.google.com", "www.nseindia.com", "www.nseindia.com"]
    assert "HTTP 503" in caplog.text


def test_a_plain_error_is_named_and_asked_again(monkeypatch):
    replies = [Reply(status=404), Reply()]
    monkeypatch.setattr(web.requests, "get", lambda *a, **k: replies.pop(0))
    with pytest.raises(Unavailable, match="HTTP 404"):
        web.get("https://h/a", 0)
    assert web.get("https://h/a", 0).status_code == 200


def test_the_sources_are_nse_and_google():
    assert list(api.SOURCES) == ["nse", "google"]
