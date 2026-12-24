"""India Standard Time and ISO dates."""

from datetime import date

from app.stage import IST as IST  # defined once in app.stage; app/ imports it from here


def iso(d: date) -> str:
    return d.isoformat()


def is_date(v) -> bool:
    """Whether v (any value, read as text) is an ISO date."""
    try:
        date.fromisoformat(str(v))
        return True
    except ValueError:
        return False
