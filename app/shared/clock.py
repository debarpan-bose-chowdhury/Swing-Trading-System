"""India Standard Time and ISO dates."""

from datetime import date

from app.stage import IST as IST  # defined once in app.stage; app/ imports it from here


def iso(d: date) -> str:
    return d.isoformat()
