"""Rebuilding a book from a store, and checking stored snapshots against a replay of the log, for the one store
(store.sqlite.SqliteStore).

A snapshot is the book's state after the portfolio's events up to its seq. Loading starts from the newest snapshot and applies
the events after it; verify replays the whole log from an empty book and compares the state at every snapshot's seq. A snapshot of
an older layout lacks lists the book keeps now (splits, moves, oversold sales, go-lives), so a load replays the whole log instead and
verify compares the rest of it.
"""

import json
from collections.abc import Iterable, Mapping
from dataclasses import replace

from portfolio.core.book import SINCE_LAYOUT_2, SNAPSHOT_LAYOUT, Book, fold
from portfolio.core.events import Event, canonical
from portfolio.core.money import Rounding
from portfolio.core.ports import EventStore


def state_text(state: Mapping) -> str:
    """The stored text of a snapshot: sorted keys, compact, no NaN (a NaN in the book is a bug, not a value to keep)."""
    return json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def load(store: EventStore, portfolio: str, cash: float = 0.0, rounding: Rounding = Rounding.PER_FILL, then: Iterable[Event] = ()) -> Book:
    """The book of portfolio now: its newest snapshot plus the events after it, or the whole log from an empty book (cash and
    rounding are used only when no snapshot exists). Keeps its log, so a later Reverse can rebuild. A Reverse after the snapshot
    that names an event from before it needs that event in the log, so then the whole log is replayed from an empty book; so it is
    after a snapshot of an older layout, which lacks what a late event needs. then:
    events about to be applied to the book (a Reverse among them counts too)."""
    then = list(then)
    found = store.latest_snapshot(portfolio)
    if found is not None:
        seq, state = found
        tail = [e for _, e in store.events(portfolio, seq)]
        if state.get("layout") == SNAPSHOT_LAYOUT and not _reaches_back(tail + then):
            return fold(Book.restore(state, keep_log=True), tail)
        cash, rounding = state["startCash"], Rounding(state["rounding"])
    return fold(Book(portfolio, cash, rounding, keep_log=True), (e for _, e in store.events(portfolio)))


def load_upto(store: EventStore, portfolio: str, upto: str, cash: float = 0.0, rounding: Rounding = Rounding.PER_FILL) -> Book:
    """The book of portfolio as of the end of day upto: the whole log replayed from an empty book, keeping only events dated on or
    before upto (an event recorded later but dated earlier counts; one dated after upto, or a Reverse dated after it, does not).
    The start cash and rounding come from the newest snapshot when there is one."""
    found = store.latest_snapshot(portfolio)
    if found is not None:
        cash, rounding = found[1]["startCash"], Rounding(found[1]["rounding"])
    return fold(Book(portfolio, cash, rounding, keep_log=True), (e for _, e in store.events(portfolio) if e.day <= upto))


def _reaches_back(tail: list[Event]) -> bool:
    """Whether a Reverse in tail names a key that is not in tail (an event from before the snapshot)."""
    keys = {e.key for e in tail}
    return any(e.kind == "Reverse" and not set(e.get("keys")) <= keys for e in tail)


def check_snapshot(store: EventStore, portfolio: str, state: Mapping) -> None:
    """ValueError unless state equals the book a replay of portfolio's stored log gives (before the snapshot is stored), so a
    snapshot that disagrees with the log is never written."""
    start = (state.get("startCash", 0.0), Rounding(state.get("rounding", Rounding.PER_FILL)))  # the empty book a first snapshot grew from
    replayed = json.loads(state_text(load(store, portfolio, *start).snapshot()))
    given = json.loads(state_text(state))
    if replayed != given:
        keys = sorted(k for k in set(replayed) | set(given) if replayed.get(k) != given.get(k))
        raise ValueError(f"the snapshot of {portfolio!r} differs from a replay of its log ({', '.join(keys)}): nothing written")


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
    if "layout" not in stored:  # an older version wrote it, without (all of) these
        replayed, stored = ({k: v for k, v in s.items() if k not in SINCE_LAYOUT_2} for s in (replayed, stored))
    if replayed == stored:
        return None
    keys = sorted(k for k in set(replayed) | set(stored) if replayed.get(k) != stored.get(k))
    return seq, f"portfolio {book.portfolio!r}: the snapshot at seq {seq} differs from a replay of the log ({', '.join(keys)})"


def same_or_refuse(stored: Event, e: Event) -> None:
    """A key already stored is skipped only when it is the same fact (the run that wrote it aside): a broker that reuses a fill
    id, or a cost model changed between a run and its rerun, is refused by name instead of being dropped without a word."""
    if canonical(replace(stored, run_id="")) != canonical(replace(e, run_id="")):
        raise ValueError(f"event {e.key!r} of {e.portfolio!r} is already recorded with other values: nothing written "
                         f"(stored {canonical(replace(stored, run_id=''))}, new {canonical(replace(e, run_id=''))})")
