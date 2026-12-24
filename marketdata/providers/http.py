"""The HTTP client every provider uses: rate limited, breaker aware, and recorded without secrets."""

import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

from marketdata.errors import BodyError, Paused, RateLimited, SourceError

if TYPE_CHECKING:
    from marketdata.services.ratelimit import Breaker, TokenBucket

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


def redact_url(url: str, params: dict | list[tuple] | None = None) -> str:
    """The URL with params (a dict or (name, value) pairs) merged in as requests sends them (None values skipped), user info dropped
    and secret query values replaced."""
    parts = urlsplit(url)
    query = parse_qsl(parts.query, keep_blank_values=True)
    for name, value in params.items() if isinstance(params, dict) else params or []:
        query.extend((name, v) for v in (value if isinstance(value, list | tuple) else [value]) if v is not None)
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
    itself answers 403, so the warm-up's own status is ignored); the warm-up carries no secret header. A None session is a
    requests.Session made at first use.

    `body_error(json)` names an error a source reports inside its answer (SmartAPI's {"status": false, "errorcode": ...}), or returns
    None. It reads a POST's JSON answer and any HTTP 4xx/5xx answer whose body is JSON; what it names is raised as BodyError. Its text
    goes into the error, so it must return only codes and messages taken from the body, never a secret.
    """

    def __init__(
        self,
        source: str,
        bucket: "TokenBucket",
        breaker: "Breaker",
        recorder: "Callable[[CallRecord], None] | None",
        headers: dict,
        timeout: float = 30,
        session: requests.Session | None = None,
        home_url: str = NSE_HOME,
        clock: Callable[[], float] | None = None,
        body_error: Callable[[object], str | None] | None = None,
    ):
        self.source = source
        self.bucket = bucket
        self.breaker = breaker
        self.recorder = recorder
        self.headers = dict(headers)
        self.timeout = timeout
        self.home_url = home_url
        self.body_error = body_error
        self._session = session
        self._session_lock = threading.Lock()
        self._clock = clock

    @property
    def session(self) -> requests.Session:
        """The requests.Session the calls go through, made at first use (one per client, shared by its threads)."""
        with self._session_lock:
            if self._session is None:
                self._session = requests.Session()
            return self._session

    def get(self, url: str, params: dict | list[tuple] | None = None) -> bytes:
        resp, safe, seconds = self._call("GET", url, params=params)
        self._succeeded(resp, safe, seconds)
        return resp.content

    def post_json(self, url: str, body: object, headers: dict) -> dict | list:
        resp, safe, seconds = self._call("POST", url, body=body, headers=headers, check_body=True)
        try:
            data = resp.json()
        except ValueError:
            error = f"POST {safe}: answer is not JSON"  # raised below, so the parse error (which quotes the body) isn't chained
        else:
            error = self.body_error(data) if self.body_error else None
        if error:
            self._record(resp, safe, seconds, "error")  # an error, but not a rate limit: the breaker's streak stays as it is
            raise BodyError(self.source, error, resp.status_code)
        self._succeeded(resp, safe, seconds)
        return data

    def _call(self, method: str, url: str, params: dict | list[tuple] | None = None, body: object = None, headers: dict | None = None,
              check_body: bool = False) -> tuple[requests.Response, str, float]:
        """Send through the breaker and bucket: (response, safe URL, seconds) for an HTTP answer below 400 that isn't a rate limit.

        Rate limits and HTTP errors are recorded and raised here; the caller records the outcome of an answer it accepts.
        """
        safe = redact_url(url, params)
        if self.breaker.open:
            raise Paused(self.source, "paused: too many rate-limit refusals this run")
        sent = {**(NSE_HEADERS if _is_nse(url) else {}), **self.headers, **(headers or {})}
        resp, seconds = self._send(method, url, safe, params, body, sent)
        if resp.status_code in (401, 403) and _is_nse(url) and not is_rate_limited(resp.status_code, resp.text):
            self._record(resp, safe, seconds, "error")
            self._warm_up()
            resp, seconds = self._send(method, url, safe, params, body, sent)
        text = resp.text if (check_body or resp.status_code >= 400) else ""
        if is_rate_limited(resp.status_code, text):
            self.breaker.record(ok=False, rate_limited=True)
            self._record(resp, safe, seconds, "rate_limited")
            raise RateLimited(self.source, f"{method} {safe}: rate limited (HTTP {resp.status_code})", resp.status_code)
        if resp.status_code >= 400:
            self.breaker.record(ok=False)
            self._record(resp, safe, seconds, "error")
            error = self._json_error(resp)
            if error:
                raise BodyError(self.source, error, resp.status_code)
            raise SourceError(self.source, f"{method} {safe}: HTTP {resp.status_code}", resp.status_code)
        return resp, safe, seconds

    def _json_error(self, resp: requests.Response) -> str | None:
        """body_error's name for an error answer's JSON body; None without the hook or when the body isn't JSON."""
        if self.body_error is None:
            return None
        try:
            data = resp.json()
        except ValueError:
            return None
        return self.body_error(data)

    def _succeeded(self, resp: requests.Response, safe: str, seconds: float) -> None:
        self.breaker.record(ok=True)
        self._record(resp, safe, seconds, "ok")

    def _send(self, method: str, url: str, safe: str, params: dict | list[tuple] | None, body: object,
              headers: dict) -> tuple[requests.Response, float]:
        """One request through the bucket: (response, seconds). A transport error is recorded and raised without its message.

        The breaker is checked again once the token comes, as another thread may have opened it meanwhile. The bucket hears when the
        request ends, failed or not, so the source's gap runs from the end of each call.
        """
        clock = self._clock or time.monotonic
        self.bucket.take()
        if self.breaker.open:
            raise Paused(self.source, "paused: too many rate-limit refusals this run")
        start = clock()
        log.debug("%s %s %s headers=%s", self.source, method, safe, redact_headers(headers))
        failure = None
        try:
            resp = self.session.request(method, url, params=params, json=body, headers=headers, timeout=self.timeout)
        except requests.RequestException as exc:
            failure = type(exc).__name__  # only the name: the message may hold the URL and its secrets
        finally:
            self.bucket.done()
        if failure is not None:  # raised outside the except, so the transport error is neither cause nor context
            self._emit(CallRecord(self.source, safe, None, 0, clock() - start, "error"))
            self.breaker.record(ok=False)
            raise SourceError(self.source, f"{method} {safe}: {failure}")
        return resp, clock() - start

    def _warm_up(self) -> None:
        """Fetch the NSE home page for its cookies, with browser headers and only the non-secret client headers; its status
        (403 as often as not) doesn't matter."""
        safe = redact_url(self.home_url)
        headers = {**NSE_HEADERS, **{name: value for name, value in self.headers.items() if not is_secret(name)}}
        try:
            resp, seconds = self._send("GET", self.home_url, safe, None, None, headers)
        except SourceError:
            return
        self._record(resp, safe, seconds, "warm_up")

    def _record(self, resp: requests.Response, safe: str, seconds: float, outcome: str) -> None:
        self._emit(CallRecord(self.source, safe, resp.status_code, len(resp.content or b""), seconds, outcome))

    def _emit(self, record: CallRecord) -> None:
        log.debug("%s %s HTTP %s %s bytes %.3f s %s", record.source, record.url, record.status, record.bytes, record.seconds, record.outcome)
        if self.recorder is not None:
            self.recorder(record)
