"""The portfolio's public API: what the live app, the shadow run and any strategy use. A portfolio is a named event log in a
store; its book is rebuilt from the newest snapshot plus the events after it, and its view is the read-only PortfolioView.

    with open_portfolio("live") as p:          # read-only by default
        view = p.view("2026-09-21", closes)
    with open_portfolio("shadow", readonly=False) as p:
        p.record(events, run)                  # under the writer lock, one transaction, with a snapshot

`store` lets a caller use its own store (MemoryStore for tests and the backtest); it is not closed here.
"""

from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path

from portfolio import config
from portfolio.core.book import Book, fold
from portfolio.core.events import Event
from portfolio.core.money import Rounding
from portfolio.core.ports import EventStore, RunRecord
from portfolio.core.view import PortfolioView, view_of
from portfolio.store import replay
from portfolio.store.sqlite import SqliteStore, writer_lock


class Portfolio:
    def __init__(self, name: str, store: EventStore, home: Path | None, readonly: bool, owned: bool,
                 rounding: Rounding = Rounding.PER_FILL):
        self.name, self.store, self.home, self.readonly, self._owned, self.rounding = name, store, home, readonly, owned, rounding

    def close(self) -> None:
        if self._owned:
            self.store.close()

    def __enter__(self) -> "Portfolio":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def book(self) -> Book:
        """The book now (newest snapshot plus the events after it)."""
        return replay.load(self.store, self.name, rounding=self.rounding)

    def view(self, asof: str, closes: Mapping[str, float], last: Mapping[str, float] | None = None) -> PortfolioView:
        """The read-only view on asof at closes (ticker -> close); a holding without one is valued at last, else at cost."""
        book = self.book()
        valuations = [{"twr_index": float(e.get("twrIndex"))} for day, e in sorted(book.valuations.items()) if day <= asof]
        return view_of(book, asof, closes, valuations, last)

    def record(self, events: Sequence[Event], run: RunRecord) -> list[Event]:
        """Append events (keys already recorded are skipped) with the run's row and a snapshot of the book after them, in one
        transaction, under the home's writer lock. Returns the events added."""
        if self.readonly:
            raise PermissionError(f"portfolio {self.name!r} is open read-only: open it with readonly=False to record")
        if any(e.portfolio != self.name for e in events):
            raise ValueError(f"every event must belong to portfolio {self.name!r}")
        with writer_lock(self.home) if self.home is not None else nullcontext():
            known = {e.key for _, e in self.store.events(self.name)}
            events = [e if e.run_id else replace(e, run_id=run.id) for e in events]  # as the store stamps them
            new = [e for e in events if e.key not in known and not known.add(e.key)]  # each key once, as the store keeps it
            book = replay.load(self.store, self.name, rounding=self.rounding, then=new)
            fold(book, new)
            day = max((e.day for e in new), default=None)
            snapshot = {"day": day, "state": book.snapshot()} if day else None
            return self.store.append(events, run, snapshot)

    def last_sync(self) -> RunRecord | None:
        """The newest sync run row (ok, partial or failed), or None: the risk gate's input."""
        runs = self.store.runs("sync")
        return runs[-1] if runs else None


def open_portfolio(name: str = "live", home: Path | None = None, readonly: bool = True, store: EventStore | None = None,
                   rounding: Rounding = Rounding.PER_FILL) -> Portfolio:
    """The portfolio name in the record at home (default: the configured home), or in store when given."""
    if store is not None:
        return Portfolio(name, store, None, readonly, False, rounding)
    home = Path(home) if home is not None else Path(config.load_config()["home"])
    return Portfolio(name, SqliteStore.open(home, readonly=readonly), home, readonly, True, rounding)
