"""Rounding of cash: when the book rounds to paise.

PER_FILL rounds cash to 2 decimals after every fill, as a contract note does (live and shadow). PER_SESSION rounds once, when
the session closes (the backtest's compat profile, `ledger.paise` false): the old engine's book-keeping, kept bit for bit.
Dividends and write-offs round at once under both policies, as the old engine did.
"""

from enum import StrEnum


class Rounding(StrEnum):
    PER_FILL = "per_fill"
    PER_SESSION = "per_session"


def cents(x: float) -> float:
    """x rounded to paise (Python's round half to even on the binary value, as every earlier book did)."""
    return round(x, 2)
