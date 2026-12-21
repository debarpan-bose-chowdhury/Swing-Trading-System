"""The ports of the portfolio: what the core needs from the outside world, as protocols (dependency inversion). A new store,
broker or price source is a new adapter behind one of these, with no change to the core.

EventStore keeps the record: the events of each portfolio in order, one run row per command and the book's snapshots. The
live store is SQLite (portfolio.store.sqlite); the backtest and the tests use the memory store (portfolio.store.memory).
"""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Protocol

from portfolio.core.events import Event


@dataclass(frozen=True)
class RunRecord:
    """One command run: what ran, when, how it ended and a short summary (JSON-ready values)."""

    id: str
    command: str
    started: str
    finished: str
    status: str  # "ok", "partial", "failed"
    summary: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class VerifyResult:
    """What verify found: ok, or the first bad seq (0 when the fault is not one row) and why."""

    ok: bool
    events: int
    snapshots: int
    bad_seq: int = 0
    reason: str = ""

    def __str__(self) -> str:
        if self.ok:
            return f"verified: {self.events} events, {self.snapshots} snapshots"
        where = f" at seq {self.bad_seq}" if self.bad_seq else ""
        return f"the record fails verify{where}: {self.reason}"


class EventStore(Protocol):
    def append(self, events: Sequence[Event], run: RunRecord, snapshot: Mapping | None = None) -> list[Event]:
        """Write events, the run row and an optional snapshot ({"day": str, "state": Book.snapshot()}) in one transaction: all
        or nothing. An event whose key its portfolio already holds is skipped; returns the events actually added."""
        ...

    def events(self, portfolio: str, after_seq: int = 0) -> Iterator[tuple[int, Event]]:
        """The events of portfolio after after_seq, in store order, with their seq."""
        ...

    def latest_snapshot(self, portfolio: str) -> tuple[int, dict] | None:
        """(seq, state) of portfolio's newest snapshot, or None."""
        ...

    def runs(self, command: str | None = None) -> list[RunRecord]:
        """The run rows, oldest first (only command's when given)."""
        ...

    def verify(self) -> VerifyResult:
        """Whether the record is whole: every row as written and every snapshot equal to a replay of the log."""
        ...
