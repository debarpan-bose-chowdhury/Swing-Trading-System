"""The memory store keeps the SQLite store's contract: all-or-nothing appends, skipped keys, snapshots checked by replay."""

import pytest

from portfolio.core.book import Book, fold
from portfolio.store import replay
from portfolio.store.memory import MemoryStore
from tests.portfolio.test_store_sqlite import buy, opening, run, sell, snap


def seeded() -> MemoryStore:
    s = MemoryStore()
    s.append([opening(100_000.0), buy("F1", "A", 10, 100.0), buy("F2", "B", 5, 200.0)], run(1))
    s.append([sell("F3", "A", 4, 110.0, "2026-01-06")], run(2))
    return s


def test_duplicate_key_skipped_and_run_id_stamped():
    s = seeded()
    added = s.append([buy("F1", "A", 10, 100.0), buy("F4", "C", 1, 50.0), buy("F4", "C", 1, 50.0)], run(3))
    assert [e.key for e in added] == ["F4"]
    assert [(seq, e.key, e.run_id) for seq, e in s.events("live", 3)] == [(4, "F3", "run-2"), (5, "F4", "run-3")]


def test_bad_append_writes_nothing():
    s = seeded()
    with pytest.raises(ValueError):
        s.append([buy("F4", "C", 1, 50.0)], run(3), {"day": "2026-01-07", "state": {"portfolio": "live", "cash": float("nan")}})
    with pytest.raises(ValueError, match="already recorded"):
        s.append([buy("F5", "C", 1, 50.0)], run(2))
    assert [e.key for _, e in s.events("live")] == ["OPEN", "F1", "F2", "F3"]
    assert [r.id for r in s.runs()] == ["run-1", "run-2"]


def test_snapshot_then_tail_equals_full_replay():
    s = seeded()
    s.append([], run(3), snap(s, "live", "2026-01-06"))
    s.append([buy("F5", "A", 3, 105.0, "2026-01-07")], run(4))
    full = fold(Book("live", keep_log=True), (e for _, e in s.events("live")))
    assert s.latest_snapshot("live")[0] == 4
    assert replay.load(s, "live").snapshot() == full.snapshot()
    assert s.verify().ok


def test_snapshot_that_disagrees_with_the_log_refused():
    s = seeded()
    state = replay.load(s, "live").snapshot()
    state["positions"]["strategy"]["A"]["qty"] = 60
    with pytest.raises(ValueError, match="differs from a replay"):
        s.append([buy("F4", "C", 1, 50.0, "2026-01-07")], run(3), {"day": "2026-01-06", "state": state})
    assert ([e.key for _, e in s.events("live")], s.latest_snapshot("live"), len(s.runs())) == (["OPEN", "F1", "F2", "F3"], None, 2)
    assert [e.key for e in s.append([buy("F4", "C", 1, 50.0, "2026-01-07")], run(3))] == ["F4"]


def test_verify_replays_the_snapshots():
    s = seeded()
    s.append([], run(3), snap(s, "live", "2026-01-06"))
    s._snapshots["live"][0][2]["cash"] = 0.0
    result = s.verify()
    assert (result.ok, result.bad_seq) == (False, 4)


def test_same_key_with_other_values_refused():
    s = seeded()
    with pytest.raises(ValueError, match="already recorded with other values"):
        s.append([buy("F1", "A", 10, 101.0)], run(3))
    assert len(s.runs()) == 2


def test_latest_snapshot_is_a_copy():
    s = seeded()
    s.append([], run(3), snap(s, "live", "2026-01-06"))
    s.latest_snapshot("live")[1]["cash"] = 0.0
    assert s.verify().ok
