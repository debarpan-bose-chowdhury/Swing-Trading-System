"""India Standard Time and ISO dates."""

from datetime import date, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))  # India has no DST


def iso(d: date) -> str:
    return d.isoformat()


def is_date(v) -> bool:
    """Whether v (any value, read as text) is an ISO date."""
    try:
        date.fromisoformat(str(v))
        return True
    except ValueError:
        return False
