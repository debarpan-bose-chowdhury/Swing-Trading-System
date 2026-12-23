"""What a strategy sees during one session (design 6.5, 6.6): SessionContext, a read-only view of the day.

Every read is cut at ctx.day: the market port is reachable only through the context's own methods, which ask for rows on or before
the day and refuse a frame or series that comes back with a later row (LookaheadRefused), so a strategy cannot see the future even
through a faulty adapter. The context is frozen: a strategy cannot move ctx.day or swap the port. It also holds the portfolio's
holdings, cash and NAV (from the portfolio layer: the strategy never computes NAV, design S2), the risk manager's room (limits)
when the caller has it, the strategy's saved memory (state) and what earlier sections of the same session decided (plan,
exits_plan, which only the pipeline sets). The ports are Protocols, so the core imports nothing but the standard library and pandas."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Protocol

import pandas as pd

from strategy_sdk.core.errors import LookaheadRefused
from strategy_sdk.core.state import StrategyState
from strategy_sdk.core.types import ExitPlan, RunPlan


class CalendarLike(Protocol):
    """The trading calendar the market data layer owns (marketdata.core.calendar.Calendar)."""

    def is_trading_day(self, day: object) -> bool: ...
    def sessions_between(self, after: str | None, through: str) -> list[str]: ...


class MarketPort(Protocol):
    """The day's market data, asked of the market data layer (design S2). Every method takes the end day and must return nothing
    after it; the context checks."""

    def panel(self, field_name: str, tickers: Sequence[str] | None, start: str | None, end: str) -> pd.DataFrame:
        """Dates (ISO text index, ascending) by ticker for one field: close, adj_close, open, high, low, volume, value."""
        ...

    def index_closes(self, name: str, start: str | None, end: str) -> pd.Series:
        """An index's closes, ISO text index, ascending."""
        ...

    def universe(self, kind: str, rules: Mapping[str, Any], day: str) -> Mapping[str, Sequence[str]]:
        """A store-built universe on the day: group -> tickers (the market data layer builds it)."""
        ...


class HoldingLike(Protocol):
    """One holding of the strategy's part of the portfolio (portfolio.core.view.Holding)."""

    ticker: str
    qty: int
    avg_cost: float
    opened: str
    close: float | None
    value: float


def _iso(value: object) -> str:
    """An index label as ISO day text (a Timestamp or a date becomes YYYY-MM-DD; text stays as it is)."""
    if isinstance(value, str):
        return value
    iso = getattr(value, "isoformat", None)
    return iso()[:10] if iso else str(value)


@dataclass(frozen=True)
class SessionContext:
    """One session's world for one strategy and one portfolio. Built by the SDK's pipeline; a strategy reads it, writes its own
    memory through ctx.state and its own notes through ctx.warn."""

    day: str
    _calendar: CalendarLike
    _market: MarketPort
    portfolio: str
    holdings: tuple[HoldingLike, ...]
    cash: float
    nav: float
    limits: Any = None  # the risk manager's room (risk.core.manager.LimitsView), None when the caller has none
    state: StrategyState = field(default_factory=StrategyState)
    extras: Mapping[str, Any] = field(default_factory=dict)  # read-only facts a caller adds (surveillance lists, ...)
    warnings: list[str] = field(default_factory=list)
    _session: dict = field(default_factory=dict, repr=False)  # what earlier sections decided: set only through _record

    def __post_init__(self) -> None:
        object.__setattr__(self, "holdings", tuple(self.holdings))
        object.__setattr__(self, "extras", MappingProxyType(dict(self.extras)))

    @property
    def calendar(self) -> CalendarLike:
        """The trading calendar (read-only use: is_trading_day, sessions_between and the market data layer's other methods)."""
        return self._calendar

    @property
    def plan(self) -> RunPlan | None:
        """The schedule section's answer for this session (None before it ran)."""
        return self._session.get("plan")

    @property
    def exits_plan(self) -> ExitPlan | None:
        """The exits section's answer for this session (None before it ran)."""
        return self._session.get("exits")

    def _record(self, key: str, value: object) -> None:
        """The pipeline's hook: keep what a section decided for the later sections."""
        self._session[key] = value

    def warn(self, text: str) -> None:
        """A note for the trail and the email (each once)."""
        if text not in self.warnings:
            self.warnings.append(text)

    def held(self) -> dict[str, HoldingLike]:
        """Holdings by ticker."""
        return {h.ticker: h for h in self.holdings}

    def prices(self, field_name: str = "close", tickers: Sequence[str] | None = None, days: int | None = None) -> pd.DataFrame:
        """A price panel up to and including the day (the last `days` sessions when given). LookaheadRefused if the port gives a
        later row."""
        frame = self._market.panel(field_name, tickers, self._start(days), self.day)
        self._cut(frame.index, f"panel {field_name}")
        return frame if days is None else frame.iloc[-days:]

    def index(self, name: str, days: int | None = None) -> pd.Series:
        """An index's closes up to and including the day (the last `days` sessions when given)."""
        series = self._market.index_closes(name, self._start(days), self.day)
        self._cut(series.index, f"index {name}")
        return series if days is None else series.iloc[-days:]

    def universe(self, kind: str, rules: Mapping[str, Any] | None = None) -> dict[str, list[str]]:
        """A universe the market data layer builds for the day: group -> tickers (sorted)."""
        got = self._market.universe(kind, dict(rules or {}), self.day)
        return {g: sorted(ts) for g, ts in got.items()}

    def sessions(self) -> list[str]:
        """Trading days up to and including the day, oldest first (computed once per session)."""
        got = self._session.get("sessions")
        if got is None:
            got = self._session["sessions"] = list(self._calendar.sessions_between(None, self.day))
        return got

    def _start(self, days: int | None) -> str | None:
        if days is None:
            return None
        if not isinstance(days, int) or isinstance(days, bool) or days < 1:
            raise ValueError(f"days must be a whole number of sessions from 1 (got {days!r})")
        sessions = self.sessions()
        return sessions[-days] if len(sessions) >= days else (sessions[0] if sessions else None)

    def _cut(self, index: pd.Index, what: str) -> None:
        if len(index):
            last = max(_iso(v) for v in index)
            if last > self.day:
                raise LookaheadRefused(f"{what}: a row after {self.day} ({last}) reached the strategy")
