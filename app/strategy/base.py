"""Strategy interface shared by the backtest engine and the live run: a strategy sees one session and returns a decision."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal, Protocol

import pandas as pd

from app.shared.market import Calendar
from portfolio.core.view import PortfolioView


@dataclass(frozen=True)
class Order:
    """One order a strategy wants placed: ticker, sizing bucket, side, whole-share quantity, why, priority (lower first), and
    its stop in raw price (rupees, the Close basis; None when the strategy has none, which the risk manager refuses on a buy)."""

    ticker: str
    bucket: str
    side: Literal["BUY", "SELL"]
    qty: int
    reason: str
    priority: int = 9
    stop: float | None = None


@dataclass
class Decision:
    """What a strategy returns for one session: its orders, the NAV row it records, warnings, an optional signal record, and
    the raw-price stop of every held ticker that has one (the risk manager's heat)."""

    orders: list[Order]
    nav_row: dict
    warnings: list[str]
    signal: dict | None = None
    stops: dict[str, float] = field(default_factory=dict)


class LimitsLike(Protocol):
    """The room the risk manager leaves a portfolio before any strategy order (risk.core.manager.LimitsView; a strategy never
    imports risk, so it reads these fields only). Amounts in rupees; base_inr is min(NAV, capitalCapInr)."""

    base_inr: float
    invested_cap_pct: float
    name_cap_inr: Mapping[str, float]
    heat_room_inr: float
    cash_room_inr: float
    min_new_inr: float
    min_adjust_inr: float
    blocked: frozenset[str]
    trading_state: str


class StoreLike(Protocol):
    """The two storage tiers app.strategy.context.history reads: the live Store, or the backtest's as-of view of it."""

    def read_fresh(self, key: str) -> pd.DataFrame:
        """Recent rows of one key."""
        ...

    def read_archive(self, key: str) -> pd.DataFrame:
        """Older rows of one key."""
        ...


class View(Protocol):
    """Read-only, as-of view of one session handed to a strategy; nothing in it reaches past `asof`."""

    asof: str
    rebalance: bool
    store: StoreLike
    cash: float
    cal: Calendar
    surveillance: dict

    def members(self) -> dict[str, set[str]]:
        """Index membership as of the session: index name to its tickers."""
        ...

    def panels(self) -> tuple[pd.DataFrame, pd.DataFrame]:
        """Price panels sliced to the session."""
        ...

    def bench_close(self) -> float | None:
        """The benchmark's close on the session, None when the index has no row for it."""
        ...

    def index_closes(self) -> pd.Series:
        """Index closes up to and including the session."""
        ...

    def book(self) -> pd.DataFrame:
        """Open positions, with the columns of app.shared.record.BOOK_COLS (the strategy part of the portfolio record)."""
        ...

    def open_orders(self) -> list[Order]:
        """Orders placed earlier that have not filled yet."""
        ...

    def portfolio(self) -> PortfolioView:
        """The portfolio core's read-only view of the session (portfolio.core.view): holdings with lots, unrealised P&L and days
        held, cash (rounded to paise), realised P&L and fees, exposure by bucket, open orders, Deba's own holdings apart. In a
        backtest its twr_index and drawdown are None (the NAV rows are the strategy's own)."""
        ...

    def limits(self) -> LimitsLike | None:
        """The risk manager's room for this portfolio today; None where none is wired yet (a strategy must cope)."""
        ...


class Strategy(Protocol):
    """A named, versioned strategy: called once per session with a View, it returns a Decision.

    A strategy that can be tuned also has these classmethods (optional; one without them can't be tuned):
    - tunables() -> (tuple[TunableParam, ...], tuple[LinearConstraint, ...]): its settings with hard limits, and the constraints
      between them (app.strategy.tunable).
    - read_params(risk, analyst) -> dict: each setting's value in the configs.
    - apply_params(values, risk, analyst) -> (risk, analyst): copies of the configs with the given settings written, checked
      against the constraints and by app.analyst.common.validate and app.strategy.configs.validate_risk; ValueError if invalid.
      It may also raise settings the values imply, as live_rules raises regime.minRows to what its slowest regime window needs.
    """

    name: str
    version: str

    def on_session(self, view: View) -> Decision:
        """Decide this session's orders from the view."""
        ...
