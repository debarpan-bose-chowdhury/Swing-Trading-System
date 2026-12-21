"""Rebuilding a book from a store, and checking stored snapshots against a replay of the log. Shared by both stores.

A snapshot is the book's state after the portfolio's events up to its seq. Loading starts from the newest snapshot and applies
the events after it; verify replays the whole log from an empty book and compares the state at every snapshot's seq.
"""

import json
from collections.abc import Iterable, Mapping

from portfolio.core.book import Book, fold
from portfolio.core.events import Event
from portfolio.core.money import Rounding
from portfolio.core.ports import EventStore


def state_text(state: Mapping) -> str:
    """The stored text of a snapshot: sorted keys, compact, no NaN (a NaN in the book is a bug, not a value to keep)."""
    return json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def load(store: EventStore, portfolio: str, cash: float = 0.0, rounding: Rounding = Rounding.PER_FILL) -> Book:
    """The book of portfolio now: its newest snapshot plus the events after it, or the whole log from an empty book (cash and
    rounding are used only when no snapshot exists). Keeps its log, so a later Reverse can rebuild."""
    found = store.latest_snapshot(portfolio)
    if found is None:
        return fold(Book(portfolio, cash, rounding, keep_log=True), (e for _, e in store.events(portfolio)))
    seq, state = found
    tail = [e for _, e in store.events(portfolio, seq)]
    return fold(Book.restore(state, keep_log=True), tail)


def first_mismatch(portfolio: str, events: Iterable[tuple[int, Event]], snapshots: list[tuple[int, dict]]) -> tuple[int, str] | None:
    """Replay portfolio's events from an empty book and compare the state at each snapshot's seq (snapshots oldest first);
    (seq, reason) of the first snapshot that differs, or None. The empty book takes the start cash and rounding the snapshots
    record (the same in all of them)."""
    if not snapshots:
        return None
    start = snapshots[0][1]
    book = Book(portfolio, start["startCash"], Rounding(start["rounding"]), keep_log=True)
    pending = list(snapshots)
    day, seq = None, 0
    try:
        for seq, e in events:
            while pending and pending[0][0] < seq:
                found = _compare(book, *pending.pop(0))
                if found:
                    return found
            if day is not None and e.day != day and book.pending:
                book.close_session()
            day = e.day
            book.apply(e)
        while pending:
            found = _compare(book, *pending.pop(0))
            if found:
                return found
    except (ValueError, KeyError, RuntimeError) as exc:
        return seq, f"portfolio {portfolio!r}: the log does not replay: {exc}"
    return None


def _compare(book: Book, seq: int, stored: dict) -> tuple[int, str] | None:
    if book.pending:
        book.close_session()
    replayed = json.loads(state_text(book.snapshot()))
    if replayed == stored:
        return None
    keys = sorted(k for k in set(replayed) | set(stored) if replayed.get(k) != stored.get(k))
    return seq, f"portfolio {book.portfolio!r}: the snapshot at seq {seq} differs from a replay of the log ({', '.join(keys)})"
