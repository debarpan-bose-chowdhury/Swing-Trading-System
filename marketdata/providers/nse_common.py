"""What the two NSE providers share: the publish cut-off, the kept series, CSV rows and zips."""

import csv
import io
import math
import zipfile
import zlib
from collections.abc import Callable
from datetime import UTC, date, datetime, time

from marketdata.core.calendar import IST, Calendar
from marketdata.errors import NotPublished, SourceError

SERIES_KEEP = ("EQ", "BE", "BZ")  # in order of preference when a symbol trades in two of them on one day
PUBLISHED_BY = time(22, 0)  # NSE marks a session final at 20:00 IST; its files get two hours more
# what reading a cut-off or corrupt download raises: each becomes a SourceError, and nothing is cached.
# KeyError is left out on purpose: the parsers raise ValueError for a missing column, so a KeyError is a bug and must surface.
UNREADABLE = (ValueError, UnicodeDecodeError, csv.Error, zipfile.BadZipFile, EOFError, zlib.error)


def utc_now() -> datetime:
    return datetime.now(UTC)


def not_published(error: SourceError, day: str, calendar: Calendar, now: Callable[[], datetime] | None) -> SourceError:
    """NotPublished for a 404 (or a file for an earlier day) on a calendar trading day before 22:00 IST that day; otherwise the error.

    now() must return a timezone-aware datetime; None reads the clock at call time."""
    moment = (now or utc_now)()
    if moment.tzinfo is None or moment.utcoffset() is None:
        raise ValueError("now() must return a timezone-aware datetime")
    if calendar.is_trading_day(day) and moment < datetime.combine(date.fromisoformat(day), PUBLISHED_BY, IST):
        return NotPublished(error.source, f"{day}: not published yet ({error.reason})", error.status)
    return error


def unzip(payload: bytes, pick: Callable[[str], bool] | None = None) -> bytes:
    """The bytes of the first member of a zip (the first `pick` accepts), or the payload itself when it is not a zip."""
    if payload[:2] != b"PK":
        return payload
    with zipfile.ZipFile(io.BytesIO(payload)) as z:
        names = [n for n in z.namelist() if pick is None or pick(n)]
        if not names:
            raise ValueError(f"no wanted file in the zip (it holds {z.namelist()[:5]})")
        return z.read(names[0])


def csv_table(payload: bytes) -> tuple[list[str], list[dict[str, str]]]:
    """(header, rows) of CSV text, rows as {column: text}, header and cell whitespace stripped (a port of the old live surveillance stage's parse_rows)."""
    reader = csv.DictReader(io.StringIO(payload.decode("utf-8-sig")))
    rows = [{(k or "").strip(): (v or "").strip() for k, v in row.items() if k is not None} for row in reader]
    return [(c or "").strip() for c in reader.fieldnames or []], rows


def csv_rows(payload: bytes) -> list[dict[str, str]]:
    """The rows of csv_table."""
    return csv_table(payload)[1]


def number(text: str) -> float | None:
    """A number from NSE text ("1,234.5", "5%"), or None for "-", "", words, "nan" or "inf"."""
    try:
        value = float(text.replace(",", "").replace("%", "").strip())
    except ValueError:
        return None
    return value if math.isfinite(value) else None

