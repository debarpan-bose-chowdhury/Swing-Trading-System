"""The HTTP client every provider uses: rate limited, breaker aware, and recorded without secrets."""

import logging
import re
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

from marketdata.errors import Paused, RateLimited, SourceError

log = logging.getLogger(__name__)

SECRET_WORDS = ("auth", "key", "token", "password")
NSE_HOME = "https://www.nseindia.com"
NSE_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    "Accept": "application/json,text/csv,text/html,application/zip,*/*",
    "Accept-Language": "en-US,en;q=0.9",
}
_RATE_CODES = re.compile(r"\bAB10(21|04)\b")


@dataclass(frozen=True)
class CallRecord:
    """One source call as the recorder sees it: the URL has its secrets redacted, and no header is kept."""

    source: str
    url: str
    status: int | None
    bytes: int
    seconds: float
    outcome: str  # ok, rate_limited, error or warm_up


def is_secret(name: str) -> bool:
    low = name.lower()
    return any(word in low for word in SECRET_WORDS)


def redact_headers(headers: dict) -> dict:
    return {name: ("redacted" if is_secret(name) else value) for name, value in headers.items()}


def redact_url(url: str, params: dict | None = None) -> str:
    """The URL with params merged in, user info dropped and secret query values replaced."""
    parts = urlsplit(url)
    query = parse_qsl(parts.query, keep_blank_values=True)
    for name, value in (params or {}).items():
        query.extend((name, v) for v in (value if isinstance(value, list | tuple) else [value]))
    query = [(name, "redacted" if is_secret(name) else value) for name, value in query]
    host = (parts.hostname or "") + (f":{parts.port}" if parts.port else "")
    return urlunsplit((parts.scheme, host, parts.path, urlencode(query, safe="/:"), ""))


def is_rate_limited(status: int | None, text: str = "") -> bool:
    """HTTP 429, SmartAPI's AB1021 / AB1004 codes, or its "exceeding access rate" text."""
    return status == 429 or bool(_RATE_CODES.search(text)) or "exceeding access rate" in text.lower()


def _is_nse(url: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    return host == "nseindia.com" or host.endswith(".nseindia.com")


class HttpClient:
    """GET and POST for one source through its bucket and breaker; every call goes to `recorder` as a CallRecord.

    NSE hosts get a browser user agent, and a cookie warm-up on home_url only when a 401/403 asks for it (the NSE home page
    itself answers 403, so the warm-up's own status is ignored). A None session is a requests.Session made at first use.
    """

    def __init__(self, source: str, bucket, breaker, recorder, headers: dict, timeout: float = 30, session=None, home_url: str = NSE_HOME, clock=None):
        self.source = source
        self.bucket = bucket
        self.breaker = breaker
        self.recorder = recorder
        self.headers = dict(headers)
        self.timeout = timeout
        self.home_url = home_url
        self._session = session
        self._clock = clock

    @property
    def session(self):
        if self._session is None:
            self._session = requests.Session()
        return self._session

    def get(self, url: str, params: dict | None = None) -> bytes:
        return self._call("GET", url, params=params).content

    def post_json(self, url: str, body, headers: dict) -> dict:
        resp = self._call("POST", url, body=body, headers=headers, check_body=True)
        try:
            return resp.json()
        except ValueError:
            raise SourceError(self.source, f"POST {redact_url(url)}: answer is not JSON", resp.status_code) from None

    def _call(self, method: str, url: str, params=None, body=None, headers=None, check_body=False):
        safe = redact_url(url, params)
        if self.breaker.open:
            raise Paused(self.source, "paused: too many rate-limit refusals this run")
        sent = {**(NSE_HEADERS if _is_nse(url) else {}), **self.headers, **(headers or {})}
        resp, seconds = self._send(method, url, safe, params, body, sent)
        if resp.status_code in (401, 403) and _is_nse(url) and not is_rate_limited(resp.status_code, resp.text):
            self._record(resp, safe, seconds, "error")
            self._warm_up(sent)
            resp, seconds = self._send(method, url, safe, params, body, sent)
        text = resp.text if (check_body or resp.status_code >= 400) else ""
        if is_rate_limited(resp.status_code, text):
            self.breaker.record(ok=False, rate_limited=True)
            self._record(resp, safe, seconds, "rate_limited")
            raise RateLimited(self.source, f"{method} {safe}: rate limited (HTTP {resp.status_code})", resp.status_code)
        if resp.status_code >= 400:
            self.breaker.record(ok=False)
            self._record(resp, safe, seconds, "error")
            raise SourceError(self.source, f"{method} {safe}: HTTP {resp.status_code}", resp.status_code)
        self.breaker.record(ok=True)
        self._record(resp, safe, seconds, "ok")
        return resp

    def _send(self, method, url, safe, params, body, headers):
        """One request through the bucket: (response, seconds). A transport error is recorded and raised without its message."""
        clock = self._clock or time.monotonic
        self.bucket.take()
        start = clock()
        log.debug("%s %s %s headers=%s", self.source, method, safe, redact_headers(headers))
        try:
            resp = self.session.request(method, url, params=params, json=body, headers=headers, timeout=self.timeout)
        except requests.RequestException as exc:
            self._emit(CallRecord(self.source, safe, None, 0, clock() - start, "error"))
            self.breaker.record(ok=False)
            raise SourceError(self.source, f"{method} {safe}: {type(exc).__name__}") from None
        return resp, clock() - start

    def _warm_up(self, headers: dict) -> None:
        """Fetch the NSE home page for its cookies; its status (403 as often as not) doesn't matter."""
        safe = redact_url(self.home_url)
        try:
            resp, seconds = self._send("GET", self.home_url, safe, None, None, headers)
        except SourceError:
            return
        self._record(resp, safe, seconds, "warm_up")

    def _record(self, resp, safe: str, seconds: float, outcome: str) -> None:
        self._emit(CallRecord(self.source, safe, resp.status_code, len(resp.content or b""), seconds, outcome))

    def _emit(self, record: CallRecord) -> None:
        log.debug("%s %s HTTP %s %s bytes %.3f s %s", record.source, record.url, record.status, record.bytes, record.seconds, record.outcome)
        if self.recorder is not None:
            self.recorder(record)
