"""What a strategy sees during one session (design 6.5, 6.6): SessionContext, a read-only view of the day.

Every read is cut at ctx.day: the market port is reachable only through the context's own methods, which ask for rows on or before
the day and refuse a frame or series that comes back with a later row (LookaheadRefused), so a strategy cannot see the future even
through a faulty adapter. That guards against mistakes, not against a strategy that reaches round it to the private port
(ctx._market): the owner reads a strategy's code before accepting it. The context is frozen: a strategy cannot move ctx.day or
swap the port. It also holds the portfolio's
holdings, cash and NAV (from the portfolio layer: the strategy never computes NAV, design S2), the risk manager's room (limits)
when the caller has it, the caller's charge estimate (charge), the strategy's saved memory (state), what earlier sections of the
same session decided (plan, eligible, ranked, exits_plan, which only the pipeline sets), the day's facts for the record (report,
facts: plain JSON) and a scratch space a section leaves working values in for a later section of the same session (scratch,
never saved). Reads: prices (a panel by field), bars (one stock's own rows), index, universe, sessions. The ports are Protocols,
so the core imports nothing but the standard library and pandas."""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any, Literal, Protocol

import pandas as pd

from strategy_sdk.core.errors import LookaheadRefused
from strategy_sdk.core.state import StrategyState
from strategy_sdk.core.types import ExitPlan, Ranked, RunPlan, Universe

Mode = Literal["live", "paper", "shadow", "backtest"]
MODES = ("live", "paper", "shadow", "backtest")
BARS = ("open", "high", "low", "close", "adj_close", "volume")  # a bar's columns (ctx.bars)
SIDES = ("BUY", "SELL")
EARLIEST = date(1990, 1, 1)  # the oldest day a session window reaches back to


class CalendarLike(Protocol):
    """The trading calendar the market data layer owns (marketdata.core.calendar.Calendar). The SDK keeps no calendar rule of
    its own (conventions 7: one implementation per rule): the schedule blocks call these."""

    def is_trading_day(self, day: date | str) -> bool: ...
    def sessions_between(self, after: str | None, through: str) -> list[str]:
        """Trading days after `after` up to and including `through` (ISO text)."""
        ...
    def live_rebalance_date(self, today: date) -> date | None:
        """The last Monday-Friday trading day of today's ISO week; None when the week has none."""
        ...
    def scheduled(self, day: date | str, schedule: str) -> bool:
        """Is the week's rebalance day `day` one a weekly / monthly schedule rebalances on?"""
        ...
    def execution_date(self, rebalance: date) -> date:
        """The first Monday-Friday trading day after `rebalance`."""
        ...


class MarketPort(Protocol):
    """The day's market data, asked of the market data layer (design S2). Every method takes the end day and must return nothing
    after it; the context checks."""

    def panel(self, field_name: str, tickers: Sequence[str] | None, start: str | None, end: str) -> pd.DataFrame:
        """Dates (ISO text index, ascending) by ticker for one field: close, adj_close, open, high, low, volume, value."""
        ...

    def bars(self, ticker: str, start: str | None, end: str) -> pd.DataFrame:
        """One stock's own daily rows (only the days it has a row), ISO text index, ascending, with the columns BARS."""
        ...

    def index_closes(self, name: str, start: str | None, end: str) -> pd.Series:
        """An index's closes, ISO text index, ascending."""
        ...

    def universe(self, kind: str, rules: Mapping[str, Any], day: str) -> Mapping[str, Sequence[str]]:
        """A store-built universe on the day: group -> tickers (the market data layer builds it)."""
        ...

    def symbols(self) -> Collection[str]:
        """Every stock symbol the store knows, past or present."""
        ...

    def first_day(self) -> str | None:
        """The first day the store holds prices for (ISO text); None when it holds none. The warm-up check and ctx.sessions never
        count a calendar day before it."""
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
    mode: Mode = "live"  # live, paper, shadow (the daily runs) or backtest (backtests and HPO tries)
    limits: Any = None  # the risk manager's room (risk.core.manager.LimitsView), None when the caller has none
    state: StrategyState = field(default_factory=StrategyState)
    charges: Callable[[str, float], float] | None = None  # the portfolio layer's estimate of one order's charges (ctx.charge)
    scratch: dict = field(default_factory=dict, repr=False)  # working values one section leaves for a later one this session (never saved)
    warnings: list[str] = field(default_factory=list)
    _session: dict = field(default_factory=dict, repr=False)  # what earlier sections decided: set only through _record

    def __post_init__(self) -> None:
        if self.mode not in MODES:
            raise ValueError(f"mode must be one of {', '.join(MODES)} (got {self.mode!r})")
        object.__setattr__(self, "holdings", tuple(self.holdings))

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

    @property
    def eligible(self) -> Universe | None:
        """The universe section's answer for this session (None before it ran, and on a day without a rebalance)."""
        return self._session.get("universe")

    @property
    def ranked(self) -> Ranked | None:
        """The rank section's answer for this session (None before it ran, and on a day without a rebalance): the exits section
        reads it to sell what is no longer picked."""
        return self._session.get("ranked")

    def report(self, key: str, value: object) -> None:
        """A fact of the day for the record and the report (the market regime, for one): plain JSON, one value per key."""
        if not isinstance(key, str) or not key:
            raise ValueError(f"report: key must be text (got {key!r})")
        try:
            plain = json.loads(json.dumps(value, allow_nan=False))
        except (TypeError, ValueError) as e:
            raise ValueError(f"report {key}: the value must be plain JSON ({e})") from None
        self._session.setdefault("facts", {})[key] = plain

    @property
    def facts(self) -> dict[str, object]:
        """What the sections reported this session (a copy)."""
        return json.loads(json.dumps(self._session.get("facts", {})))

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

    def prices(self, field_name: str = "close", tickers: Sequence[str] | None = None, days: int | None = None,
               since: str | None = None) -> pd.DataFrame:
        """A price panel up to and including the day: the last `days` sessions, or the rows from `since` (an ISO day), or all.
        Fields: close, open, high, low (each day's own price), adj_close (adjusted for every split and dividend known on the
        day), volume, value (the rupees traded, close x volume as they were that day). LookaheadRefused if the port gives a later row."""
        if days is not None and since is not None:
            raise ValueError("prices: give days or since, not both")
        frame = self._market.panel(field_name, tickers, since if since is not None else self._start(days), self.day)
        self._cut(frame.index, f"panel {field_name}")
        return frame if days is None else frame.iloc[-days:]

    def bars(self, ticker: str, days: int | None = None, since: str | None = None) -> pd.DataFrame:
        """One stock's own daily rows up to and including the day (open, high, low, close, adj_close, volume; ISO text index): the
        last `days` of its rows, or its rows from `since`, or all. Unlike prices(), a day the stock has no row is not in it."""
        if days is not None and since is not None:
            raise ValueError("bars: give days or since, not both")
        if days is not None and (not isinstance(days, int) or isinstance(days, bool) or days < 1):
            raise ValueError(f"bars: days must be a whole number from 1 (got {days!r})")
        frame = self._market.bars(ticker, since, self.day)
        if frame.empty and not len(frame.columns):
            frame = pd.DataFrame(columns=list(BARS), index=pd.Index([], dtype=object))
        self._cut(frame.index, f"bars {ticker}")
        missing = [c for c in BARS if c not in frame.columns]
        if missing:
            raise ValueError(f"bars {ticker}: the market data gave no {', '.join(missing)}")
        return frame if days is None else frame.iloc[-days:]

    def charge(self, side: str, value: float) -> float:
        """The portfolio layer's estimate of the charges on one order of `value` rupees (0 when the caller gave no estimate)."""
        if side not in SIDES:
            raise ValueError(f"charge: side must be BUY or SELL (got {side!r})")
        return 0.0 if self.charges is None else float(self.charges(side, float(value)))

    def index(self, name: str, days: int | None = None) -> pd.Series:
        """An index's closes up to and including the day (the last `days` sessions when given)."""
        series = self._market.index_closes(name, self._start(days), self.day)
        self._cut(series.index, f"index {name}")
        return series if days is None else series.iloc[-days:]

    def universe(self, kind: str, rules: Mapping[str, Any] | None = None) -> dict[str, list[str]]:
        """A universe the market data layer builds for the day: group -> tickers (sorted)."""
        got = self._market.universe(kind, dict(rules or {}), self.day)
        return {g: sorted(ts) for g, ts in got.items()}

    def unknown(self, tickers: Sequence[str]) -> list[str]:
        """The tickers the market data layer has never heard of, sorted."""
        known = self._session.get("symbols")
        if known is None:
            known = self._session["symbols"] = frozenset(self._market.symbols())
        return sorted(set(tickers) - known)

    def sessions(self, n: int) -> list[str]:
        """The last n trading days up to and including the day, oldest first (fewer when the calendar, or the store's prices
        (MarketPort.first_day), start later). Cached."""
        if not isinstance(n, int) or isinstance(n, bool) or n < 1:
            raise ValueError(f"days must be a whole number of sessions from 1 (got {n!r})")
        cache = self._session.setdefault("sessions", {})
        if n not in cache:
            end, span = date.fromisoformat(self.day), n * 7 // 5 + 30
            while True:  # widen the window until it holds n sessions or reaches EARLIEST
                after = max(end - timedelta(days=span), EARLIEST - timedelta(days=1))
                got = list(self._calendar.sessions_between(after.isoformat(), self.day))
                if len(got) >= n or after < EARLIEST:
                    break
                span *= 2
            if "first" not in self._session:
                first = getattr(self._market, "first_day", None)
                self._session["first"] = first() if callable(first) else None
            if self._session["first"] is not None:
                got = [d for d in got if d >= self._session["first"]]
            cache[n] = got[-n:]
        return cache[n]

    def _start(self, days: int | None) -> str | None:
        if days is None:
            return None
        sessions = self.sessions(days)
        return sessions[0] if sessions else None

    def _cut(self, index: pd.Index, what: str) -> None:
        if len(index):
            last = _iso(index[-1]) if index.is_monotonic_increasing else max(_iso(v) for v in index)
            if last > self.day:
                raise LookaheadRefused(f"{what}: a row after {self.day} ({last}) reached the strategy")
