"""GET for the sources: a pause between two calls to one host, a size limit, no second call to a host that refused one, and the
cookie warm-up NSE's API asks for.

NSE's API answers 401 or 403 to a caller that has not first loaded its home page for cookies (market data's own client,
marketdata/providers/http.py, does the same): on such an answer the home page is fetched once, its status ignored (it answers 403 as
often as not, and a failed call to it is ignored), and the call is made again with the cookies; a 401 or 403 to that second call, as
any other refusal, marks the host refused. The cookies go only to a source that names a home page."""

import contextlib
import time
from collections.abc import Callable, Iterable
from typing import Any

import requests

from news.core.models import Item
from news.errors import Unavailable

TIMEOUT = 20
MAX_BYTES = 5_000_000
REFUSED = {403, 429, 503}  # the host is turning us away: asking on would only prolong it
WARM_UP = {401, 403}  # NSE's API before its home page has set cookies (and after, when it turns us away)
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
           "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"}
_last: dict[str, float] = {}
_refused: dict[str, int] = {}  # host -> the status it refused with, for the rest of this process
_cookies = requests.cookies.RequestsCookieJar()  # what a home page set, sent back on every later call of this process


def readable(rows: Iterable, read: Callable[[Any], Item]) -> list[Item]:
    """read(row) of each row that reads: one bad date must not hide the others. When none does, the last row's error."""
    out, error = [], None
    for row in rows:
        try:
            out.append(read(row))
        except (KeyError, TypeError, ValueError) as e:
            error = e
    if error and not out:
        raise error
    return out


def _call(url: str, pause: float, cookies: requests.cookies.RequestsCookieJar | None) -> requests.Response:
    host = url.split("/")[2]
    if (wait := _last.get(host, float("-inf")) + pause - time.monotonic()) > 0:
        time.sleep(wait)
    try:
        reply = requests.get(url, headers=HEADERS, timeout=TIMEOUT, cookies=cookies)
    finally:
        _last[host] = time.monotonic()
    if cookies is not None:
        cookies.update(reply.cookies)
    return reply


def get(url: str, pause: float, home: str | None = None) -> requests.Response:
    """GET url, at the soonest pause seconds after the last call to its host. home: the page whose cookies the host wants first (NSE);
    on a 401 or 403 it is fetched once and url asked again. Unavailable: any answer but 200, an answer over MAX_BYTES, or a host that
    refused a call before (it is not asked again)."""
    host = url.split("/")[2]
    if host in _refused:
        raise Unavailable(f"{host} refused an earlier call (HTTP {_refused[host]})")
    jar = _cookies if home else None
    reply = _call(url, pause, jar)
    if home and reply.status_code in WARM_UP:
        with contextlib.suppress(requests.RequestException):  # the call below says whether the host answers
            _call(home, pause, jar)
        reply = _call(url, pause, jar)
        if reply.status_code in WARM_UP:
            _refused[host] = reply.status_code
    if reply.status_code in REFUSED:
        _refused[host] = reply.status_code
    if reply.status_code != 200:
        raise Unavailable(f"{host}: HTTP {reply.status_code}")
    if len(reply.content) > MAX_BYTES:
        raise Unavailable(f"{host}: answer of {len(reply.content)} bytes")
    return reply
