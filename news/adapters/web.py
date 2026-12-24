"""GET for the sources: a pause between two calls to one host, a size limit, and no second call to a host that refused one."""

import time

import requests

from news.errors import Unavailable

TIMEOUT = 20
MAX_BYTES = 5_000_000
REFUSED = {403, 429, 503}  # the host is turning us away: asking on would only prolong it
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
           "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"}
_last: dict[str, float] = {}
_refused: dict[str, int] = {}  # host -> the status it refused with, for the rest of this process


def get(url: str, pause: float) -> requests.Response:
    """GET url, at the soonest pause seconds after the last call to its host. Unavailable: any answer but 200, an answer over
    MAX_BYTES, or a host that refused a call before (it is not asked again)."""
    host = url.split("/")[2]
    if host in _refused:
        raise Unavailable(f"{host} refused an earlier call (HTTP {_refused[host]})")
    if (wait := _last.get(host, float("-inf")) + pause - time.monotonic()) > 0:
        time.sleep(wait)
    try:
        reply = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
    finally:
        _last[host] = time.monotonic()
    if reply.status_code in REFUSED:
        _refused[host] = reply.status_code
    if reply.status_code != 200:
        raise Unavailable(f"{host}: HTTP {reply.status_code}")
    if len(reply.content) > MAX_BYTES:
        raise Unavailable(f"{host}: answer of {len(reply.content)} bytes")
    return reply
