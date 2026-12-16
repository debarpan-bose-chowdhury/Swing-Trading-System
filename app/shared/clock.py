"""India Standard Time and ISO day arithmetic."""

from datetime import date, timedelta

from app.stage import IST as IST  # defined once in app.stage; app/ imports it from here


def iso(d: date) -> str:
    return d.isoformat()


def shift(day: str, days: int) -> str:
    return iso(date.fromisoformat(day) + timedelta(days=days))
