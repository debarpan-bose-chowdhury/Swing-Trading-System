"""Fakes for the NSE provider tests: a real HttpClient over a session that serves fixture bytes by URL. No socket opens."""

import io
import json
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from marketdata.providers.http import HttpClient
from marketdata.services.ratelimit import Breaker

FIXTURES = Path(__file__).parent / "fixtures" / "nse"
IST = timezone(timedelta(hours=5, minutes=30))


def fixture(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def zipped(name: str, data: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(name, data)
    return buf.getvalue()


class Response:
    def __init__(self, status: int, content: bytes):
        self.status_code = status
        self.content = content

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self):
        return json.loads(self.content)


class UrlSession:
    """Serves urls -> bytes (or an int: that HTTP status); any other URL is a 404. Every requested URL lands in calls."""

    def __init__(self, urls: dict | None = None):
        self.urls = dict(urls or {})
        self.calls: list[str] = []

    def request(self, method, url, params=None, json=None, headers=None, timeout=None):
        self.calls.append(url)
        got = self.urls.get(url, 404)
        return Response(got, b"") if isinstance(got, int) else Response(200, got)


class NoBucket:
    def take(self, cost: int = 1) -> None:
        pass

    def done(self) -> None:
        pass


def http(session: UrlSession, source: str = "nse_files", records: list | None = None) -> HttpClient:
    return HttpClient(source, bucket=NoBucket(), breaker=Breaker(), recorder=(records.append if records is not None else None), headers={}, session=session)


def at_ist(text: str):
    """A clock fixed at an IST wall time, e.g. "2024-07-08 21:59"."""
    moment = datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=IST)
    return lambda: moment
