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


def test_book_upto_a_day_leaves_out_later_events():
    p = open_portfolio("shadow", store=MemoryStore(), readonly=False)
    p.record(events(), run(1))
    later = [Event("shadow", "strategy", "2026-09-05", "CashFlow", "D1", {"type": "DEPOSIT", "amount": 500.0}, "MANUAL"),
             Event("shadow", "strategy", "2026-09-05", "Reverse", "R1", {"keys": ["B1"]}, "SIMULATED"),
             Event("shadow", "strategy", "2026-09-01", "CashFlow", "D0", {"type": "DEPOSIT", "amount": 7.0}, "MANUAL")]  # recorded late, dated early
    p.record(later, run(2))
    assert (p.book("2026-09-02").cash, sorted(p.book("2026-09-02").positions("strategy"))) == (806.0, ["A"])
    assert (p.book().cash, p.book().positions("strategy")) == (1507.0, {})


def test_record_with_builds_inside_the_lock_and_preview_records_nothing(tmp_path):
    with open_portfolio("shadow", tmp_path / "home", readonly=False) as p:
        p.record(events()[:1], run(1))
        assert p.preview(events()[1:2]).cash == 799.0 and p.book().cash == 1000.0
        seen = []

        def build(q):
            with pytest.raises(Busy):  # the lock is held while build reads
                with exclusive_lock(tmp_path / "home" / LOCK):
                    pass
            seen.append(q.book().cash)
            return events()[1:]

        assert [e.key for e in p.record_with(build, run(2))] == ["B1", "V1"]
        assert seen == [1000.0] and [r.id for r in p.runs("risk")] == ["r1", "r2"] and len(p.events()) == 3
        assert p.journal_rows() == [] and p.last_good_sync_day() is None



def test_record_with_refuses_another_portfolios_events_and_a_read_only_record(tmp_path):
    p = open_portfolio("shadow", store=MemoryStore(), readonly=False)
    with pytest.raises(ValueError, match="portfolio 'shadow'"):
        p.record_with(lambda q: events("live"), run(1))
    assert p.events() == []
    with open_portfolio("shadow", tmp_path / "home", readonly=False) as w:
        w.record(events()[:1], run(1))
    with open_portfolio("shadow", tmp_path / "home") as ro, pytest.raises(PermissionError, match="read-only"):
        ro.record_with(lambda q: pytest.fail("build ran"), run(2))


def test_book_upto_starts_from_the_snapshots_start_cash_and_rounding(tmp_path):
    from portfolio.core.money import Rounding

    store = MemoryStore()
    p = open_portfolio("shadow", store=store, readonly=False, rounding=Rounding.PER_SESSION)
    p.record(events(), run(1))
    assert p.book("2026-09-01").rounding == Rounding.PER_SESSION and p.book("2026-08-01").cash == 0.0


def test_importing_the_api_loads_no_sqlite():
    """The backtest imports the live app's strategies, which import the API: a backtest worker loads no SQLite (review)."""
    import subprocess
    import sys

    code = "import sys, app.strategy.registry, portfolio.api; sys.exit('portfolio.store.sqlite' in sys.modules or 'sqlite3' in sys.modules)"
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0
