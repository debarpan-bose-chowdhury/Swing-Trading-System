"""Domain records and frame schemas, and the checks every layer shares at its trust boundary. Dates are ISO YYYY-MM-DD text
everywhere."""

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import TYPE_CHECKING, Literal, get_args

if TYPE_CHECKING:
    import pandas as pd

Kind = Literal["equity", "index", "future", "option"]
ActionKind = Literal["split", "bonus", "dividend", "demerger"]
OptionType = Literal["CE", "PE"]
KINDS = get_args(Kind)
OWNER_SOURCE = "owner"  # an action the owner stored with add-action: it outranks every source
CONTRACT_KINDS = ("future", "option")  # the derivatives: their bars carry open_interest; each has an underlying

# Frame schemas: the columns a frame of each data set carries, in order.
BAR_COLS = ("symbol", "date", "open", "high", "low", "close", "prev_close", "volume", "value", "open_interest")
CAP_COLS = ("symbol", "date", "market_cap")
SURV_COLS = ("date", "list", "symbol", "stage")
TRI_COLS = ("index", "date", "value")


def check_iso(field: str, value: str | None, *, optional: bool = True) -> str | None:
    """value, when it is an ISO date YYYY-MM-DD (or None while optional); else ValueError naming field. The round trip refuses every
    other form fromisoformat takes (20260101, 2026-W01-1)."""
    if value is None and optional:
        return None
    try:
        ok = isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        ok = False
    if not ok:
        raise ValueError(f"{field} must be an ISO date YYYY-MM-DD, got {value!r}")
    return value


def need_columns(frame: "pd.DataFrame", cols: Iterable[str], what: str) -> None:
    """ValueError naming what and the columns of cols that frame lacks."""
    missing = [c for c in cols if c not in frame.columns]
    if missing:
        raise ValueError(f"{what} lacks columns {missing}")


def check_kind(kind: str) -> str:
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}, got {kind!r}")
    return kind


def day_before(day: str) -> str:
    return (date.fromisoformat(day) - timedelta(days=1)).isoformat()


def next_day(day: str) -> str:
    return (date.fromisoformat(day) + timedelta(days=1)).isoformat()


@dataclass(frozen=True)
class Instrument:
    """A tradable instrument; futures and options carry their contract terms."""

    symbol: str
    kind: Kind
    segment: str = "CM"
    isin: str | None = None
    series: str | None = None
    name: str | None = None
    listed: str | None = None
    delisted: str | None = None
    underlying: str | None = None
    expiry: str | None = None
    strike: float | None = None
    option_type: OptionType | None = None
    lot_size: int | None = None
    tick_size: float | None = None

    def __post_init__(self):
        check_kind(self.kind)
        for field in ("listed", "delisted", "expiry"):
            check_iso(field, getattr(self, field))
        if self.kind in ("future", "option") and (self.underlying is None or self.expiry is None):
            raise ValueError(f"a {self.kind} needs underlying and expiry: {self.symbol}")
        if self.kind == "option":
            if self.strike is None or self.strike <= 0:
                raise ValueError(f"an option needs a positive strike: {self.symbol}")
            if self.option_type not in get_args(OptionType):
                raise ValueError(f"an option needs option_type CE or PE: {self.symbol}")


@dataclass(frozen=True)
class Action:
    """A corporate action. A split or bonus ratio is new shares for each old one (a 1:5 split is 5.0); a dividend has an amount
    for each share held before the ex-date, so before a split or bonus of that day. A demerger's ratio is the price before over
    the price after the business left (always above 1): the share count stays the same. A source that only names a demerger
    leaves its ratio None, and the store measures it from the bars (services.actions.measured)."""

    symbol: str
    ex_date: str
    kind: ActionKind
    ratio: float | None
    amount: float | None
    source: str

    def __post_init__(self):
        if self.kind not in get_args(ActionKind):
            raise ValueError(f"kind must be one of {get_args(ActionKind)}, got {self.kind!r}")
        check_iso("ex_date", self.ex_date)
        if any(size is not None and not math.isfinite(size) for size in (self.ratio, self.amount)):  # NaN is neither <= 0 nor > 0
            got = self.ratio if self.amount is None else self.amount
            raise ValueError(f"a {self.kind}'s size must be a finite number, got {got}: {self.symbol} {self.ex_date}")
        if self.kind == "dividend":
            if self.ratio is not None or self.amount is None or self.amount <= 0:
                raise ValueError(f"a dividend needs amount > 0 and no ratio: {self.symbol} {self.ex_date}")
        elif self.kind == "demerger":
            if self.amount is not None or not (self.ratio is None or self.ratio > 1):
                raise ValueError(f"a demerger needs ratio > 1 (or None: not measured yet) and no amount: {self.symbol} {self.ex_date}")
        elif self.ratio is None or self.ratio <= 0 or self.amount is not None:
            raise ValueError(f"a {self.kind} needs ratio > 0 and no amount: {self.symbol} {self.ex_date}")


@dataclass(frozen=True)
class SourceLimits:
    """What a source allows: calls a second, the smallest gap between calls, history start, calls an hour, and the symbols a
    per-stock source takes in one call (the router asks in chunks of that size)."""

    calls_per_second: float
    min_gap_seconds: float = 0.0
    history_start: str = "2007-09-17"
    hourly_budget: int | None = None
    symbols_per_call: int = 1

    def __post_init__(self):
        if self.calls_per_second <= 0:
            raise ValueError(f"calls_per_second must be > 0, got {self.calls_per_second}")
        if self.min_gap_seconds < 0:
            raise ValueError(f"min_gap_seconds must be >= 0, got {self.min_gap_seconds}")
        for field in ("hourly_budget", "symbols_per_call"):
            value = getattr(self, field)
            if value is not None and value <= 0:
                raise ValueError(f"{field} must be > 0, got {value}")
        check_iso("history_start", self.history_start)
