"""India Standard Time and ISO dates."""

from datetime import date, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))  # India has no DST


def iso(d: date) -> str:
    return d.isoformat()


def is_date(v) -> bool:
    """Whether v (any value, read as text) is a YYYY-MM-DD date (fromisoformat alone also reads 20261230 and week dates)."""
    try:
        return date.fromisoformat(str(v)).isoformat() == str(v)
    except ValueError:
        return False
