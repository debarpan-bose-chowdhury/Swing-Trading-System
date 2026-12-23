"""The Strategy base class: the ten sections every strategy must fill in (design S3). Standard library only, plus the core types.

A strategy is a subclass that sets four class attributes (name, version, params, warmup_days) and writes six methods (schedule,
universe, score, rank, exits, weights). There is no free-form method: the SDK runs the sections in order (design 6.6) and refuses a
class that leaves any of them out. check_class names every problem at once, so one load shows them all.

Order of a session's sections: schedule -> universe -> score -> rank -> exits -> weights. Exits come before weights so a strategy
sizes what it keeps after its own sells (the live rules sell first, then size, and the sample keeps their trades exactly)."""

from __future__ import annotations

import inspect
import re
from abc import ABC, abstractmethod
from collections.abc import Mapping
from typing import TYPE_CHECKING, ClassVar

from strategy_sdk.core.errors import StrategyInvalid
from strategy_sdk.core.params import Param, Settings

if TYPE_CHECKING:  # pragma: no cover - names for the method signatures only
    import pandas as pd

    from strategy_sdk.core.context import SessionContext
    from strategy_sdk.core.types import ExitPlan, Ranked, RunPlan, Targets, Universe

INTERFACE_VERSION = 1  # bumped when a section's contract changes; a strategy built for another version is refused
ATTRIBUTES = ("name", "version", "params", "warmup_days")
METHODS = ("schedule", "universe", "score", "rank", "exits", "weights")
SECTIONS = ATTRIBUTES + METHODS  # "settings" is params; "exits and stops" is exits
NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
VERSION = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
MAX_WARMUP_DAYS = 5000  # about 20 years of sessions: more is a mistake, not a strategy
ARITY = {"schedule": 1, "universe": 1, "score": 2, "rank": 3, "exits": 1, "weights": 3}  # arguments after self
RESERVED = frozenset(n for n in dir(Settings) if not n.startswith("_"))  # a setting by these names would read as the method


class Strategy(ABC):
    """Base class of every strategy. Fill in all ten sections; the SDK does the rest."""

    name: ClassVar[str]
    version: ClassVar[str]
    params: ClassVar[Mapping[str, Param]]
    warmup_days: ClassVar[int]
    interface_version: ClassVar[int] = INTERFACE_VERSION

    def __new__(cls, *args: object, **kwargs: object) -> Strategy:
        check_class(cls)  # before object.__new__, so a missing section reads as StrategyInvalid naming every gap, not a TypeError
        return super().__new__(cls)

    def __init__(self, settings: Mapping[str, object] | None = None) -> None:
        self.p = Settings.build(self.params, settings, where=self.name)

    def history_sessions(self) -> int:
        """The most sessions of history this strategy, built with its settings, reads before a day: HPO keeps this many sessions
        between the days a try is fitted on and the days it is checked on, so no check reads a fitted day. Not a section: the
        default is warmup_days, and a strategy whose settings reach further back (a longer look-back, a slower average) returns
        more. strategy_sdk.api.history_sessions checks the answer."""
        return self.warmup_days

    @abstractmethod
    def schedule(self, ctx: SessionContext) -> RunPlan:
        """Whether the strategy runs on ctx.day, whether that day rebalances, and when its orders execute (schedules blocks help)."""

    @abstractmethod
    def universe(self, ctx: SessionContext) -> Universe:
        """The eligible stocks and their groups, and the ones left out with a reason (universe blocks help)."""

    @abstractmethod
    def score(self, ctx: SessionContext, universe: Universe) -> pd.Series:
        """One score per eligible stock (a float Series indexed by ticker; higher is better), computed for all at once."""

    @abstractmethod
    def rank(self, ctx: SessionContext, scores: pd.Series, universe: Universe) -> Ranked:
        """The scored stocks in rank order per group, each marked new, kept or out (ranking blocks help)."""

    @abstractmethod
    def exits(self, ctx: SessionContext) -> ExitPlan:
        """Sells of holdings, and the stop of every holding (raw price). Runs every day the strategy runs, before weights."""

    @abstractmethod
    def weights(self, ctx: SessionContext, ranked: Ranked | None, exits: ExitPlan) -> Targets:
        """Targets for what to hold after the session, as weights or whole shares, with a stop for each buy. ranked is None on a
        day that does not rebalance (the strategy may still top up or trim)."""


def check_class(cls: type) -> None:
    """StrategyInvalid naming every way cls breaks the contract (design S3); None when it is a complete strategy."""
    label = getattr(cls, "name", None) or getattr(cls, "__name__", repr(cls))
    if not (isinstance(cls, type) and issubclass(cls, Strategy)):
        raise StrategyInvalid(f"{label}: not a Strategy subclass")
    problems = [f"missing section {a}" for a in ATTRIBUTES if not hasattr(cls, a)]
    problems += [f"missing section {m}" for m in METHODS if m in getattr(cls, "__abstractmethods__", ())]
    problems += _method_problems(cls)
    if hasattr(cls, "name") and not (isinstance(cls.name, str) and NAME.match(cls.name)):
        problems.append(f"name {cls.name!r} must be lower case letters, digits and _ (starting with a letter, at most 64)")
    if hasattr(cls, "version") and not (isinstance(cls.version, str) and VERSION.match(cls.version)):
        problems.append(f"version {cls.version!r} must be x.y.z (whole numbers)")
    if hasattr(cls, "params"):
        if not isinstance(cls.params, Mapping):
            problems.append("params must be a mapping of setting name to Param")
        else:
            for k, v in cls.params.items():
                if not (isinstance(k, str) and NAME.match(k)):
                    problems.append(f"setting name {k!r} must be lower case letters, digits and _")
                elif k in RESERVED:
                    problems.append(f"setting name {k!r} is taken by the settings object ({', '.join(sorted(RESERVED))})")
                if not isinstance(v, Param):
                    problems.append(f"setting {k!r} must be a Param (Param.int, .float, .choice or .bool)")
    if hasattr(cls, "warmup_days"):
        w = cls.warmup_days
        if not (isinstance(w, int) and not isinstance(w, bool) and 1 <= w <= MAX_WARMUP_DAYS):
            problems.append(f"warmup_days must be a whole number from 1 to {MAX_WARMUP_DAYS} (got {w!r})")
    if getattr(cls, "interface_version", None) != INTERFACE_VERSION:
        problems.append(f"interface_version {getattr(cls, 'interface_version', None)!r} is not this SDK's ({INTERFACE_VERSION})")
    if problems:
        raise StrategyInvalid(f"{label}: " + "; ".join(problems))


def _method_problems(cls: type) -> list[str]:
    """Sections that are filled in but are not methods taking the section's arguments (ctx, then ARITY - 1 more)."""
    problems = []
    for m, n in ARITY.items():
        if m in getattr(cls, "__abstractmethods__", ()):
            continue
        fn = inspect.getattr_static(cls, m, None)
        if not inspect.isfunction(fn):
            problems.append(f"section {m} must be a method (got {type(fn).__name__})")
            continue
        params = list(inspect.signature(fn).parameters.values())[1:]
        if any(p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD) for p in params):
            continue
        required = [p for p in params if p.default is p.empty]
        if not len(required) <= n <= len(params):
            problems.append(f"section {m} must take {n} argument{'s' if n > 1 else ''} after self (got {len(params)})")
    return problems


def missing_sections(cls: type) -> list[str]:
    """The required sections cls lacks, in SECTIONS order (empty for a complete strategy): for `python -m strategy_sdk check`."""
    return [s for s in ATTRIBUTES if not hasattr(cls, s)] + [m for m in METHODS if m in getattr(cls, "__abstractmethods__", ())]
