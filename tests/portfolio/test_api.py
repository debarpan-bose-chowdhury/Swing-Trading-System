"""The public API: open a portfolio, record events with a snapshot under the writer lock, read its book and view."""

import pytest

from app.cli import Busy
from app.fileio import exclusive_lock
from portfolio.api import open_portfolio
from portfolio.core.events import Event
from portfolio.core.ports import RunRecord
from portfolio.store.memory import MemoryStore
from portfolio.store.sqlite import LOCK


def run(n: int) -> RunRecord:
    return RunRecord(f"r{n}", "risk", "t", "t", "ok", {})


def events(name: str = "shadow") -> list[Event]:
    return [Event(name, "strategy", "2026-09-01", "CashFlow", "OPEN", {"type": "OPENING", "amount": 1000.0}, "MANUAL"),
            Event(name, "strategy", "2026-09-02", "Buy", "B1", {"ticker": "A", "qty": 2, "price": 100.0, "charges": 1.0, "cashDelta": -201.0}, "SIMULATED"),
            Event(name, "strategy", "2026-09-02", "Valued", "V1", {"closes": {"A": 110.0}, "positionsValue": 220.0, "nav": 1019.0, "flow": 0.0,
                                                                     "twrIndex": 1.019}, "SIMULATED")]


def test_record_then_view(tmp_path):
    with open_portfolio("shadow", tmp_path / "home", readonly=False) as p:
        assert [e.key for e in p.record(events(), run(1))] == ["OPEN", "B1", "V1"]
        assert p.record(events(), run(2)) == []  # every key already recorded
        view = p.view("2026-09-02", {"A": 110.0})
    assert (view.cash, view.positions_value, view.twr_index) == (799.0, 220.0, 1.019)
    with open_portfolio("shadow", tmp_path / "home") as ro:
        assert ro.store.latest_snapshot("shadow")[0] == 3 and ro.store.verify().ok
        with pytest.raises(PermissionError, match="read-only"):
            ro.record([], run(3))


def test_record_takes_the_writer_lock(tmp_path):
    with open_portfolio("shadow", tmp_path / "home", readonly=False) as p, exclusive_lock(tmp_path / "home" / LOCK), pytest.raises(Busy):
        p.record(events(), run(1))


def test_events_of_another_portfolio_refused():
    p = open_portfolio("shadow", store=MemoryStore(), readonly=False)
    with pytest.raises(ValueError, match="portfolio 'shadow'"):
        p.record(events("live"), run(1))


def test_memory_store_and_last_sync():
    store = MemoryStore()
    p = open_portfolio("live", store=store, readonly=False)
    assert p.last_sync() is None
    store.append([], RunRecord("s1", "sync", "t", "t", "partial", {"day": "2026-09-02"}))
    assert p.last_sync().status == "partial"


def test_reverse_of_an_event_recorded_earlier(tmp_path):
    with open_portfolio("shadow", tmp_path / "home", readonly=False) as p:
        p.record(events(), run(1))
        rev = Event("shadow", "strategy", "2026-09-03", "Reverse", "R1", {"keys": ["B1"]}, "SIMULATED")
        assert [e.key for e in p.record([rev], run(2))] == ["R1"]
        assert p.book().position("A") is None and p.book().cash == 1000.0
        assert p.store.verify().ok


def test_a_key_recorded_with_other_values_refused():
    p = open_portfolio("shadow", store=MemoryStore(), readonly=False)
    p.record(events(), run(1))
    changed = Event("shadow", "strategy", "2026-09-02", "Buy", "B1", {"ticker": "A", "qty": 3, "price": 100.0, "charges": 1.0, "cashDelta": -301.0},
                    "SIMULATED")
    with pytest.raises(ValueError, match="already recorded with other values"):
        p.record([changed], run(2))
