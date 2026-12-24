"""Ports: one small interface per data set, so a source implements only what it really has.

Frame-returning methods give a pandas DataFrame with the columns named in models (BAR_COLS, CAP_COLS, SURV_COLS, TRI_COLS).
"""

from typing import Protocol, runtime_checkable

import pandas as pd

from marketdata.core.models import Action, Instrument, SourceLimits


@runtime_checkable
class Source(Protocol):
    """What every source declares: its name, its limits and the environment variables it needs."""

    name: str
    limits: SourceLimits
    credentials: tuple[str, ...]


@runtime_checkable
class DailyBars(Source, Protocol):
    """Raw daily OHLCV and traded value (BAR_COLS). whole_market says bars() is cheap (one call for the market) rather than history();
    on a source that is also Instruments it also says instruments(as_of) serves a past day's list (each day's file), not today's only,
    so a backfill and the day pass ask only such sources for a day before the newest final session."""

    whole_market: bool

    def bars(self, day: str, symbols: list[str] | None) -> pd.DataFrame:
        """BAR_COLS for one session; symbols=None means every stock the source has."""
        ...

    def history(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        """BAR_COLS for one symbol, start to end inclusive."""
        ...


@runtime_checkable
class IndexBars(Source, Protocol):
    def index_bars(self, name: str, start: str, end: str) -> pd.DataFrame:
        """BAR_COLS for one index (symbol is the index name), start to end inclusive."""
        ...


@runtime_checkable
class CorporateActions(Source, Protocol):
    def actions(self, start: str, end: str, symbols: list[str] | None) -> list[Action]:
        """Splits, bonuses and dividends with ex-dates from start to end inclusive."""
        ...


@runtime_checkable
class Instruments(Source, Protocol):
    def instruments(self, as_of: str) -> list[Instrument]:
        """The instruments listed on as_of. A source that serves today's list whatever as_of is must not set whole_market True (DailyBars)."""
        ...


@runtime_checkable
class SymbolChanges(Source, Protocol):
    def symbol_changes(self, as_of: str) -> pd.DataFrame:
        """old, new, date (ISO): each rename the source lists that applies on or before as_of, dated on the day the new symbol applies
        from (the old symbol's last session is the one before)."""
        ...


@runtime_checkable
class MarketCaps(Source, Protocol):
    def caps(self, day: str) -> pd.DataFrame:
        """CAP_COLS for one session."""
        ...


@runtime_checkable
class Holidays(Source, Protocol):
    def holidays(self, year: int) -> dict[str, str]:
        """ISO date to "holiday" (market shut on a weekday) or "special" (a session on a non-trading day, e.g. Muhurat)."""
        ...


@runtime_checkable
class Surveillance(Source, Protocol):
    def lists(self, day: str) -> pd.DataFrame:
        """SURV_COLS for one session: ASM, GSM, trade-for-trade and price-band lists."""
        ...


@runtime_checkable
class TotalReturn(Source, Protocol):
    def tri(self, name: str, start: str, end: str) -> pd.DataFrame:
        """TRI_COLS for one total return index, start to end inclusive."""
        ...


@runtime_checkable
class ContractMaster(Source, Protocol):
    """The futures and options listed on as_of with their terms (kind future or option, underlying named as the source
    names it, expiry, strike, option type, lot and tick size). A contract's day bars come through DailyBars (data set contractBars). See architecture.md §9."""

    def contracts(self, as_of: str) -> list[Instrument]:
        """The contracts listed on as_of."""
        ...
