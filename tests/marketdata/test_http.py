"""The HTTP client: rate limited, recorded without secrets, NSE cookie warm-up only when asked. A fake session: no socket opens."""

import json
import logging

import pytest
import requests

from marketdata.errors import Paused, RateLimited, SourceError
from marketdata.providers import http as http_mod
from marketdata.providers.http import HttpClient, is_rate_limited, redact_url
from marketdata.services.ratelimit import Breaker

SECRETS = ("FAKE-BEARER-111", "FAKE-PRIVATEKEY-222", "FAKE-QUERYKEY-333", "FAKE-PARAMTOKEN-444", "FAKE-PASSWORD-555")


class FakeResponse:
    def __init__(self, status: int = 200, content: bytes | str = b""):
        self.status_code = status
        self.content = content.encode() if isinstance(content, str) else content

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.content)


class FakeSession:
    """Answers each request with the next canned response (or raises it)."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def request(self, method, url, params=None, json=None, headers=None, timeout=None):
        self.calls.append({"method": method, "url": url, "params": params, "json": json, "headers": dict(headers or {}), "timeout": timeout})
        out = self.responses.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


class CountingBucket:
    def __init__(self):
        self.taken = 0

    def take(self, cost: int = 1) -> None:
        self.taken += 1


def client(session, source="test", headers=None, breaker=None, records=None, **kw) -> HttpClient:
    return HttpClient(
        source,
        bucket=kw.pop("bucket", CountingBucket()),
        breaker=breaker if breaker is not None else Breaker(),
        recorder=(records.append if records is not None else None),
        headers=headers or {},
        session=session,
        **kw,
    )


def test_recorder_redacts_secrets(caplog):
    records = []
    session = FakeSession(FakeResponse(200, b"a,b\n1,2\n"), FakeResponse(500, "server echoed FAKE-PASSWORD-555"))
    headers = {"Authorization": "Bearer FAKE-BEARER-111", "X-PrivateKey": "FAKE-PRIVATEKEY-222", "Accept": "text/csv"}
    http = client(session, source="smartapi", headers=headers, records=records)
    url = "https://api.example.test/data?api_key=FAKE-QUERYKEY-333&x=1"
    with caplog.at_level(logging.DEBUG, logger="marketdata"):
        assert http.get(url, params={"access_token": "FAKE-PARAMTOKEN-444", "symbol": "ABC"}) == b"a,b\n1,2\n"
        with pytest.raises(SourceError) as err:
            http.get(url, params={"Password": "FAKE-PASSWORD-555"})
    assert session.calls[0]["headers"]["Authorization"] == "Bearer FAKE-BEARER-111", "the real header still goes out"
    text = repr(records) + caplog.text + str(err.value) + repr(err.value.reason)
    for secret in SECRETS:
        assert secret not in text
    first = records[0]
    assert (first.source, first.status, first.bytes, first.outcome) == ("smartapi", 200, 8, "ok")
    assert "x=1" in first.url and "symbol=ABC" in first.url and "api_key=" in first.url and "access_token=" in first.url
    assert records[1].status == 500 and records[1].outcome == "error" and err.value.status == 500


def test_transport_error_message_has_no_secrets():
    records = []
    boom = requests.ConnectionError("cannot reach https://api.example.test/data?api_key=FAKE-QUERYKEY-333")
    http = client(FakeSession(boom), records=records)
    with pytest.raises(SourceError) as err:
        http.get("https://api.example.test/data?api_key=FAKE-QUERYKEY-333")
    assert "FAKE-QUERYKEY-333" not in str(err.value) and "ConnectionError" in str(err.value)
    assert err.value.__suppress_context__
    assert records[0].outcome == "error" and records[0].status is None


def test_redact_url():
    assert redact_url("https://user:FAKE-PASSWORD-555@h.test/p?apiKey=FAKE-QUERYKEY-333&a=1", {"b": 2}) == "https://h.test/p?apiKey=redacted&a=1&b=2"
    assert redact_url("https://h.test/p") == "https://h.test/p"
    assert redact_url("http://h.test:8080/p?Auth=FAKE-BEARER-111#frag") == "http://h.test:8080/p?Auth=redacted"


def test_rate_limit_signals():
    assert is_rate_limited(429, "")
    assert is_rate_limited(200, '{"status": false, "errorcode": "AB1004", "message": "Something went wrong"}')
    assert is_rate_limited(200, '{"errorcode":"AB1021"}')
    assert is_rate_limited(403, "Access denied because of EXCEEDING ACCESS RATE")
    assert not is_rate_limited(200, '{"status": true, "data": []}')
    assert not is_rate_limited(403, "Forbidden")
    assert not is_rate_limited(200, "AB10040")


def test_rate_limits_trip_breaker_then_fail_fast():
    records, breaker, bucket = [], Breaker(), CountingBucket()
    answers = [FakeResponse(429, "slow down")] * 3 + [FakeResponse(200, '{"status": false, "errorcode": "AB1004", "message": "x"}')] * 2
    session = FakeSession(*answers)
    http = client(session, source="smartapi", breaker=breaker, records=records, bucket=bucket)
    for _ in range(3):
        with pytest.raises(RateLimited):
            http.get("https://api.example.test/candles")
    for _ in range(2):
        with pytest.raises(RateLimited):
            http.post_json("https://api.example.test/candles", {"symboltoken": "1"}, {})
    assert breaker.open and [r.outcome for r in records] == ["rate_limited"] * 5
    with pytest.raises(Paused, match="paused"):
        http.get("https://api.example.test/candles")
    assert len(session.calls) == 5 and bucket.taken == 5, "a paused source is not called and takes no token"


def test_post_json_merges_headers_and_returns_dict():
    session = FakeSession(FakeResponse(200, '{"status": true, "data": [[1, 2]]}'), FakeResponse(200, "<html>not json</html>"))
    http = client(session, headers={"Accept": "application/json"}, timeout=12)
    assert http.post_json("https://api.example.test/x", {"a": 1}, {"X-PrivateKey": "FAKE-PRIVATEKEY-222"}) == {"status": True, "data": [[1, 2]]}
    sent = session.calls[0]
    assert sent["method"] == "POST" and sent["json"] == {"a": 1} and sent["timeout"] == 12
    assert sent["headers"] == {"Accept": "application/json", "X-PrivateKey": "FAKE-PRIVATEKEY-222"}
    with pytest.raises(SourceError, match="not JSON"):
        http.post_json("https://api.example.test/x", {}, {})


def test_nse_warm_up_only_when_asked():
    records = []
    session = FakeSession(FakeResponse(200, b"ok"), FakeResponse(403, "no cookie"), FakeResponse(403, "home is 403 too"), FakeResponse(200, b"file"))
    http = client(session, source="nse_files", records=records, home_url="https://www.nseindia.com")
    assert http.get("https://nsearchives.nseindia.com/content/a.csv") == b"ok"
    assert "Mozilla" in session.calls[0]["headers"]["User-Agent"]
    assert http.get("https://nsearchives.nseindia.com/content/b.csv") == b"file"
    assert [c["url"] for c in session.calls] == [
        "https://nsearchives.nseindia.com/content/a.csv",
        "https://nsearchives.nseindia.com/content/b.csv",
        "https://www.nseindia.com",
        "https://nsearchives.nseindia.com/content/b.csv",
    ]
    assert [r.outcome for r in records] == ["ok", "error", "warm_up", "ok"]

    session = FakeSession(FakeResponse(404, "missing"))
    with pytest.raises(SourceError) as err:
        client(session, source="nse_files").get("https://nsearchives.nseindia.com/content/c.csv")
    assert err.value.status == 404 and len(session.calls) == 1

    session = FakeSession(FakeResponse(403, "nope"))
    with pytest.raises(SourceError):
        client(session, source="yahoo").get("https://query1.example.test/v8")
    assert len(session.calls) == 1 and "User-Agent" not in session.calls[0]["headers"]


def test_default_session_created_at_call_time(monkeypatch):
    fake = FakeSession(FakeResponse(200, b"x"))
    monkeypatch.setattr(http_mod.requests, "Session", lambda: fake)
    http = HttpClient("test", bucket=CountingBucket(), breaker=Breaker(), recorder=None, headers={})
    assert http.get("https://api.example.test/") == b"x" and len(fake.calls) == 1
