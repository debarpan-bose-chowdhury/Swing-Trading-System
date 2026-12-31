"""Asking the sources (news.api.verify, news.adapters): what is sent, what is read back, and what happens when one fails."""

import logging

import pytest

from news import api
from news.adapters import nse as nse_source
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
    monkeypatch.setattr(web, "_cookies", web.requests.cookies.RequestsCookieJar())
    monkeypatch.setattr(web.time, "sleep", slept.append)
    return slept


def test_a_failed_source_is_named_and_the_other_still_read():
    def broken(claim):
        raise ValueError("no")

    v = verify(VEDL, {"nse": broken, "google": lambda c: [Item(c.day, "Vedanta demerger", who) for who in "AB"]})
    assert v.confirmed and v.failed == ("nse",) and "not asked: nse" in v.line()
    assert verify(VEDL, {"nse": broken}).line() == "news: nothing found; not asked: nse"


class Reply:
    def __init__(self, content=b"", rows=None, status=200, cookies=None):
        self.content, self.rows, self.status_code, self.cookies = content, rows, status, cookies or {}

    def json(self):
        return self.rows


RSS = (b"<rss><channel><item><title>Vedanta demerger: what to know</title><link>https://x/1</link><source url='u'>Mint</source>"
       b"<pubDate>Thu, 30 Apr 2026 04:00:00 GMT</pubDate></item></channel></rss>")


def test_the_two_sources_are_read_and_the_calls_name_only_the_stock_and_days(monkeypatch):
    urls = []

    def get(url, headers, timeout, cookies):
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


def test_nse_gets_the_cookies_of_its_home_page_first(monkeypatch):
    """NSE's API answers 401 or 403 until its home page has set cookies. The news layer asked without them, so NSE never answered and
    every verdict rested on the papers alone; a 403 also marked www.nseindia.com refused for the rest of the run."""
    calls = []

    def get(url, headers, timeout, cookies):
        calls.append((url.split("?")[0], dict(cookies)))
        if url == nse_source.HOME:
            return Reply(b"home", status=403, cookies={"nsit": "abc"})  # the home page itself often answers 403: its cookies still count
        return Reply(rows=[]) if cookies.get("nsit") == "abc" else Reply(status=403)

    monkeypatch.setattr(web.requests, "get", get)
    assert nse_source.nse(VEDL) == [] and web._refused == {}
    assert [url for url, _ in calls] == [nse_source.URL[:-1], nse_source.HOME, nse_source.URL[:-1]]
    assert nse_source.nse(VEDL) == [] and len(calls) == 4  # the cookies are kept: no second warm-up
    monkeypatch.setattr(web, "_cookies", web.requests.cookies.RequestsCookieJar())
    monkeypatch.setattr(web.requests, "get", lambda url, **_: Reply(status=403))
    with pytest.raises(Unavailable, match="HTTP 403"):
        nse_source.nse(VEDL)
    assert web._refused == {"www.nseindia.com": 403}  # refused only when the call after the warm-up is refused too


def test_a_401_that_outlasts_the_warm_up_stops_nse_and_a_failed_home_page_is_ignored(monkeypatch):
    """A 401 that never cleared cost three calls a claim for a whole recheck, and a home page that timed out failed the claim."""
    calls = []

    def get(url, **_):
        calls.append(url)
        if url == nse_source.HOME:
            raise web.requests.Timeout("home")
        return Reply(status=401)

    monkeypatch.setattr(web.requests, "get", get)
    for _ in range(2):
        with pytest.raises(Unavailable, match="HTTP 401|refused an earlier call"):
            nse_source.nse(VEDL)
    assert len(calls) == 3 and web._refused == {"www.nseindia.com": 401}


def test_cookies_go_only_to_a_source_that_names_a_home_page(monkeypatch):
    sent = []
    monkeypatch.setattr(web, "_cookies", web.requests.cookies.RequestsCookieJar())
    web._cookies.set("nsit", "abc")
    monkeypatch.setattr(web.requests, "get", lambda url, headers, timeout, cookies: (sent.append(cookies), Reply())[1])
    web.get("https://news.google.com/rss", 0)
    assert sent == [None]


def test_a_plain_error_is_named_and_asked_again(monkeypatch):
    replies = [Reply(status=404), Reply()]
    monkeypatch.setattr(web.requests, "get", lambda *a, **k: replies.pop(0))
    with pytest.raises(Unavailable, match="HTTP 404"):
        web.get("https://h/a", 0)
    assert web.get("https://h/a", 0).status_code == 200


def test_the_sources_are_nse_and_google():
    assert list(api.SOURCES) == ["nse", "google"]


def test_one_bad_date_hides_no_other_item_and_an_answer_without_a_list_is_an_error(monkeypatch):
    """Suite 4: one headline whose date did not read lost all of them; an empty object read as "nothing found"."""
    assert web.readable(["1", "x", "3"], int) == [1, 3]
    assert web.readable([], int) == []
    with pytest.raises(ValueError):
        web.readable(["x"], int)
    monkeypatch.setattr(web, "get", lambda *a: type("Reply", (), {"json": lambda self: {}})())
    with pytest.raises(Unavailable, match="no list of announcements"):
        nse_source.nse(Claim("AAA", None, "2026-12-29", 2.0))
