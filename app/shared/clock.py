"""India Standard Time and ISO day arithmetic."""

from datetime import date, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))  # India has no DST


def iso(d: date) -> str:
    return d.isoformat()


def shift(day: str, days: int) -> str:
    return iso(date.fromisoformat(day) + timedelta(days=days))
