"""What the ten sections return and what a session gives back (design 6.5, 6.6). Frozen dataclasses over the standard library, so
a trail or a decision can be written as JSON without the SDK, and every one survives pickling (HPO's worker processes).

Section by section: schedule -> RunPlan; universe -> Universe; score -> a pandas Series of scores by ticker (checked by the
pipeline); rank -> Ranked; exits -> ExitPlan; weights -> Targets. The pipeline turns Targets into Orders and returns a Decision.
Each type refuses a value that breaks its own rule when it is built (a run that does not run cannot rebalance, a target is a weight
or shares but not both, an order is whole positive shares), so a broken section fails at once, naming the field."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from numbers import Real
from types import MappingProxyType
from typing import Literal

Side = Literal["BUY", "SELL"]
ExecuteAt = Literal["open", "close"]
STATUSES = ("new", "kept", "out")


def _frozen(m: Mapping | None) -> Mapping:
    return MappingProxyType(dict(m or {}))


def _whole(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


class _Reduce:
    """Pickle a frozen dataclass whose mappings are read-only proxies: rebuild it from plain copies of its fields."""

    def __reduce__(self) -> tuple:
        values = tuple(dict(v) if isinstance(v, MappingProxyType) else v for v in (getattr(self, f.name) for f in fields(self)))
        return (type(self), values)


@dataclass(frozen=True)
class RunPlan(_Reduce):
    """The schedule section's answer for one day: whether the strategy runs, whether the day rebalances, and when its orders
    execute (execute_on: an ISO trading day; execute_at: the open or the close). A day that does not run cannot rebalance.
    ready says whether the strategy has what it needs to trade (its warm-up is over: momentum_rotation's market regime is known,
    for one); a backtest with no start of its own begins on the first ready day, and refuses a start before it. The contract of
    ready: it depends only on history up to ctx.day that the index and the calendar give (a backtest asks it with an empty book
    and no stock prices), and once true it stays true on every later day (the first ready day is found by bisection). A session
    after the start whose plan is not ready is reported (NOT_READY)."""

    runs: bool
    rebalance: bool
    execute_on: str | None
    execute_at: ExecuteAt = "open"
    reason: str = ""
    ready: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.ready, bool):
            raise ValueError(f"RunPlan: ready must be true or false (got {self.ready!r})")
        if not isinstance(self.runs, bool) or not isinstance(self.rebalance, bool):
            raise ValueError(f"RunPlan: runs and rebalance must be true or false (got {self.runs!r}, {self.rebalance!r})")
        if self.rebalance and not self.runs:
            raise ValueError("RunPlan: a day that does not run cannot rebalance")
        if self.execute_at not in ("open", "close"):
            raise ValueError(f"RunPlan: execute_at must be open or close (got {self.execute_at!r})")
        if self.runs and not self.execute_on:
            raise ValueError("RunPlan: a day that runs needs execute_on (the trading day its orders execute)")


@dataclass(frozen=True)
class Universe(_Reduce):
    """The universe section's answer: eligible tickers with their group (a size group such as LargeCap, or any label the
    strategy uses), and every ticker it considered but left out, with the reason (the trail shows both). An empty universe fails
    EMPTY_UNIVERSE unless empty_reason says why none is eligible: what a rebalance day does then is each strategy's choice (Deba,
    Dec 23), so score and rank are skipped and the exits and weights run with nothing ranked."""

    members: Mapping[str, str]
    left_out: Mapping[str, str] = field(default_factory=dict)
    source: str = ""
    empty_reason: str = ""  # why no stock is eligible today, when that is the strategy's own answer (Deba, Dec 23: per strategy)

    def __post_init__(self) -> None:
        object.__setattr__(self, "members", _frozen(self.members))
        object.__setattr__(self, "left_out", _frozen(self.left_out))
        if not isinstance(self.empty_reason, str):
            raise ValueError(f"Universe: empty_reason must be text (got {self.empty_reason!r})")
        if self.members and self.empty_reason:
            raise ValueError("Universe: empty_reason is for a universe with no stock in it")
        both = sorted(set(self.members) & set(self.left_out))
        if both:
            raise ValueError(f"Universe: {', '.join(both)} both in and left out")

    def groups(self) -> dict[str, list[str]]:
        """Group -> its tickers, sorted."""
        out: dict[str, list[str]] = {}
        for t, g in sorted(self.members.items()):
            out.setdefault(g, []).append(t)
        return out


@dataclass(frozen=True)
class RankRow(_Reduce):
    """One ranked stock: its group, score, rank within its group (1 is best), and whether it is picked to hold ('new' or 'kept')
    or not ('out'), with the reason."""

    ticker: str
    group: str
    score: float
    rank: int
    status: Literal["new", "kept", "out"]
    reason: str = ""

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise ValueError(f"RankRow {self.ticker}: status must be one of {', '.join(STATUSES)} (got {self.status!r})")
        if not _whole(self.rank) or self.rank < 1:
            raise ValueError(f"RankRow {self.ticker}: rank must be a whole number from 1 (got {self.rank!r})")


@dataclass(frozen=True)
class Ranked(_Reduce):
    """The rank section's answer: every scored stock in rank order within each group."""

    rows: tuple[RankRow, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "rows", tuple(self.rows))

    def picked(self) -> tuple[RankRow, ...]:
        """The rows to hold ('new' or 'kept')."""
        return tuple(r for r in self.rows if r.status != "out")


@dataclass(frozen=True)
class Exit(_Reduce):
    """A sell of a holding: qty None sells it all; reason is the strategy's code (STOP, DROP, ...); lower priority goes first;
    group is the holding's group for the order (empty: the group the session gave it, else 'held')."""

    reason: str
    qty: int | None = None
    priority: int = 9
    detail: Mapping[str, object] = field(default_factory=dict)
    group: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "detail", _frozen(self.detail))
        if self.qty is not None and (not _whole(self.qty) or self.qty < 1):
            raise ValueError(f"Exit {self.reason}: qty must be a whole number from 1, or None for all (got {self.qty!r})")
        if not self.reason:
            raise ValueError("Exit: a reason is required")


@dataclass(frozen=True)
class ExitPlan(_Reduce):
    """The exits section's answer: sells by ticker, the stop (raw price, rupees) of every holding that has one, and a note per
    ticker for the trail on what the exits decided but did not sell (a tax-deferral hold, for one)."""

    sells: Mapping[str, Exit] = field(default_factory=dict)
    stops: Mapping[str, float] = field(default_factory=dict)
    notes: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "sells", _frozen(self.sells))
        object.__setattr__(self, "stops", _frozen(self.stops))
        object.__setattr__(self, "notes", _frozen(self.notes))


@dataclass(frozen=True)
class Target(_Reduce):
    """The weights section's target for one ticker, as a weight of the portfolio's value or as whole shares (exactly one of the
    two), with the reason, the priority of the order it leads to (lower first) and the stop for a buy (raw price, rupees)."""

    ticker: str
    group: str
    weight: float | None = None
    shares: int | None = None
    reason: str = ""
    priority: int = 9
    stop: float | None = None
    detail: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "detail", _frozen(self.detail))
        if (self.weight is None) == (self.shares is None):
            raise ValueError(f"Target {self.ticker}: give a weight or shares, not both or neither")
        if self.shares is not None and (not _whole(self.shares) or self.shares < 0):
            raise ValueError(f"Target {self.ticker}: shares must be a whole number from 0 (got {self.shares!r})")


@dataclass(frozen=True)
class NoTradeBand(_Reduce):
    """Leave a held stock as it is when the change its target asks for is at most max(relative x target weight, absolute_pct,
    floor_pct) of the portfolio's value. All three are fractions; 0 turns that part off. A new stock and a target of 0 shares are
    never banded (minimum order sizes are the risk manager's)."""

    relative: float = 0.0
    absolute_pct: float = 0.0
    floor_pct: float = 0.0

    def __post_init__(self) -> None:
        for f in fields(self):
            v = getattr(self, f.name)
            if isinstance(v, bool) or not isinstance(v, Real) or not 0 <= v < math.inf:  # NaN would switch the band off unseen
                raise ValueError(f"NoTradeBand: {f.name} must be a number from 0 (got {v!r})")


@dataclass(frozen=True)
class Targets(_Reduce):
    """The weights section's answer: a target for every stock the strategy wants to hold after the session. A rebalance day that
    ends with no orders and nothing held fails EMPTY_DECISION unless cash_reason says why holding only cash is the strategy's
    choice (Deba, Dec 23: allow cash with a reason). A holding the targets
    leave out is kept as it is (the exits section sells; the weights section only sizes). band: None trades every change. notes: a
    note per ticker for the trail on why a stock has no target (a cooldown, for one)."""

    items: tuple[Target, ...]
    band: NoTradeBand | None = None
    notes: Mapping[str, str] = field(default_factory=dict)
    cash_reason: str = ""  # why the strategy holds only cash today (a regime with no allowance, every pick in cooldown, ...)

    def __post_init__(self) -> None:
        object.__setattr__(self, "items", tuple(self.items))
        object.__setattr__(self, "notes", _frozen(self.notes))
        if not isinstance(self.cash_reason, str):
            raise ValueError(f"Targets: cash_reason must be text (got {self.cash_reason!r})")
        seen = [t.ticker for t in self.items]
        twice = sorted({t for t in seen if seen.count(t) > 1})
        if twice:
            raise ValueError(f"Targets: {', '.join(twice)} targeted more than once")


@dataclass(frozen=True)
class Order(_Reduce):
    """One order the SDK proposes to the risk manager: whole shares, a reason, a priority (lower first), a stop for a buy."""

    ticker: str
    group: str
    side: Side
    qty: int
    reason: str
    priority: int = 9
    stop: float | None = None

    def __post_init__(self) -> None:
        if self.side not in ("BUY", "SELL"):
            raise ValueError(f"Order {self.ticker}: side must be BUY or SELL (got {self.side!r})")
        if not _whole(self.qty) or self.qty < 1:
            raise ValueError(f"Order {self.ticker}: qty must be a whole number from 1 (got {self.qty!r})")


@dataclass(frozen=True)
class Check(_Reduce):
    """One check the pipeline ran: its code, whether it passed, and what it looked at."""

    code: str
    passed: bool
    detail: str = ""


@dataclass(frozen=True)
class Decision(_Reduce):
    """A session's result: the run plan, the orders (sells first, then buys, each by priority, ties in the strategy's own order),
    the stop of every holding that has one, the trail (one entry per stock the session touched), the checks and the seconds each
    step took."""

    plan: RunPlan
    orders: tuple[Order, ...] = ()
    stops: Mapping[str, float] = field(default_factory=dict)
    trail: tuple[Mapping[str, object], ...] = ()
    checks: tuple[Check, ...] = ()
    durations: Mapping[str, float] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    cash_reason: str = ""  # set when a rebalance day ends in cash by the strategy's choice (the report shows it)
    facts: Mapping[str, object] = field(default_factory=dict)  # what the sections reported (ctx.report), for the record and the report

    def __post_init__(self) -> None:
        object.__setattr__(self, "stops", _frozen(self.stops))
        object.__setattr__(self, "durations", _frozen(self.durations))
        object.__setattr__(self, "facts", _frozen(self.facts))
        for name in ("orders", "trail", "checks", "warnings"):
            object.__setattr__(self, name, tuple(getattr(self, name)))
