"""The SQLite event store: one transaction per append, idempotent keys, append-only, the hash chain, home refusals,
snapshots and backups."""

import re
import sqlite3
from pathlib import Path

import pytest

from portfolio.core.book import SINCE_LAYOUT_2, Book, fold
from portfolio.core.events import Event
from portfolio.core.ports import RunRecord
from portfolio.errors import Refused
from portfolio.store import replay, sqlite
from portfolio.store.sqlite import SqliteStore
from tests.full_disk import full_disk

PACKAGE = Path(__file__).resolve().parents[2] / "portfolio"


def buy(key: str, ticker: str, qty: int, price: float, day: str = "2026-01-05", portfolio: str = "live") -> Event:
    return Event(portfolio, "strategy", day, "Buy", key, {"ticker": ticker, "qty": qty, "price": price, "charges": 1.0,
                                                          "cashDelta": -(qty * price + 1.0)}, "FILL")


def sell(key: str, ticker: str, qty: int, price: float, day: str, portfolio: str = "live") -> Event:
    return Event(portfolio, "strategy", day, "Sell", key, {"ticker": ticker, "qty": qty, "price": price, "charges": 1.0,
                                                           "cashDelta": qty * price - 1.0}, "FILL")


def opening(amount: float, portfolio: str = "live") -> Event:
    return Event(portfolio, "strategy", "2026-01-02", "CashFlow", "OPEN", {"type": "OPENING", "amount": amount}, "MANUAL")


def run(n: int, command: str = "sync") -> RunRecord:
    return RunRecord(f"run-{n}", command, f"2026-01-0{n}T10:00:00", f"2026-01-0{n}T10:01:00", "ok", {"n": n})


def snap(store, portfolio: str, day: str) -> dict:
    return {"day": day, "state": replay.load(store, portfolio).snapshot()}


@pytest.fixture
def store(tmp_path):
    with SqliteStore.open(tmp_path / "home") as s:
        yield s


def seeded(store) -> None:
    store.append([opening(100_000.0), buy("F1", "A", 10, 100.0), buy("F2", "B", 5, 200.0)], run(1))
    store.append([sell("F3", "A", 4, 110.0, "2026-01-06")], run(2))


def raw(store) -> sqlite3.Connection:
    return sqlite3.connect(store.path, isolation_level=None)


def test_append_is_atomic(store):
    seeded(store)
    bad_snapshot = {"day": "2026-01-07", "state": {"portfolio": "live", "cash": float("nan")}}  # NaN is refused mid-transaction
    with pytest.raises(ValueError):
        store.append([buy("F4", "C", 1, 50.0, "2026-01-07")], run(3), bad_snapshot)
    assert [e.key for _, e in store.events("live")] == ["OPEN", "F1", "F2", "F3"]
    assert [r.id for r in store.runs()] == ["run-1", "run-2"]
    assert store.verify().ok


def test_duplicate_key_skipped(store):
    seeded(store)
    added = store.append([buy("F1", "A", 10, 100.0), buy("F4", "C", 1, 50.0), buy("F4", "C", 1, 50.0)], run(3))
    assert [e.key for e in added] == ["F4"]
    assert [e.key for _, e in store.events("live")] == ["OPEN", "F1", "F2", "F3", "F4"]


def test_same_key_in_another_portfolio_is_its_own(store):
    store.append([buy("F1", "A", 1, 10.0), buy("F1", "A", 1, 10.0, portfolio="shadow")], run(1))
    assert [e.portfolio for _, e in store.events("shadow")] == ["shadow"]


def test_events_carry_the_run_id(store):
    seeded(store)
    assert {e.key: e.run_id for _, e in store.events("live")} == {"OPEN": "run-1", "F1": "run-1", "F2": "run-1", "F3": "run-2"}


def test_rerun_of_a_run_id_refused(store):
    seeded(store)
    with pytest.raises(ValueError, match="already recorded"):
        store.append([buy("F9", "Z", 1, 1.0)], run(2))
    assert "F9" not in [e.key for _, e in store.events("live")]


def test_events_round_trip_exactly(store):
    sent = [opening(100_000.0), buy("F1", "A", 10, 100.1), Event("live", "strategy", "2026-01-05", "Intent", "I1",
            {"ticker": "A", "side": "BUY", "qty": 3, "reason": "rank 1", "executionDate": "2026-01-06", "expires": "2026-01-07"}, "SIMULATED")]
    store.append(sent, run(1))
    got = [e for _, e in store.events("live")]
    assert [(e.key, dict(e.payload), e.run_id) for e in got] == [(e.key, dict(e.payload), "run-1") for e in sent]


def test_no_update_or_delete_in_code():
    found = [f"{p.name}: {m.group(0)}" for p in PACKAGE.rglob("*.py")
             for m in re.finditer(r"UPDATE\s+events|DELETE\s+FROM\s+events|REPLACE\s+INTO\s+events", p.read_text(encoding="utf-8"), re.IGNORECASE)]
    assert found == []


def test_database_refuses_update_and_delete(store):
    seeded(store)
    con = raw(store)
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        con.execute("UPDATE events SET payload='{}' WHERE seq=2")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        con.execute("DELETE FROM events WHERE seq=2")
    con.close()


def test_hash_chain_verifies(store):
    seeded(store)
    result = store.verify()
    assert (result.ok, result.events) == (True, 4)
    first = raw(store).execute("SELECT prev_hash FROM events WHERE seq=1").fetchone()[0]
    assert first == sqlite.GENESIS


def tamper(store, sql: str) -> None:
    con = raw(store)
    con.execute("DROP TRIGGER events_no_update")
    con.execute("DROP TRIGGER events_no_delete")
    con.execute(sql)
    con.close()


def test_tampered_row_refuses_writes(store):
    seeded(store)
    tamper(store, "UPDATE events SET payload=replace(payload, '\"qty\":10', '\"qty\":11') WHERE seq=2")
    result = store.verify()
    assert (result.ok, result.bad_seq) == (False, 2)
    assert "seq 2" in str(result)
    with SqliteStore.open(store.path.parent) as next_run, pytest.raises(Refused, match="seq 2"):  # the next command's own connection
        next_run.append([buy("F9", "Z", 1, 1.0, "2026-01-08")], run(5))
    assert "F9" not in [e.key for _, e in store.events("live")]


def test_edit_of_the_last_walked_row_is_caught_on_the_same_connection(store):
    seeded(store)
    tamper(store, "UPDATE events SET payload=replace(payload, '\"qty\":4', '\"qty\":5') WHERE seq=4")
    with pytest.raises(Refused, match="seq 4"):
        store.append([buy("F9", "Z", 1, 1.0, "2026-01-08")], run(5))


def test_deleted_row_detected(store):
    seeded(store)
    tamper(store, "DELETE FROM events WHERE seq=2")
    result = store.verify()
    assert (result.ok, result.bad_seq) == (False, 3)
    assert "missing" in result.reason


def test_deleted_last_row_detected(store):
    seeded(store)
    tamper(store, "DELETE FROM events WHERE seq=4")
    result = store.verify()
    assert not result.ok and "last rows were deleted" in result.reason


def test_edited_snapshot_detected(store):
    seeded(store)
    store.append([], run(3), snap(store, "live", "2026-01-06"))
    con = raw(store)
    con.execute("UPDATE snapshots SET state=replace(state, '\"qty\":6', '\"qty\":60')")
    con.close()
    result = store.verify()
    assert not result.ok and "snapshot" in result.reason


def test_snapshot_that_disagrees_with_the_log_refused(store):
    seeded(store)
    state = replay.load(store, "live").snapshot()
    state["cash"] += 1.0
    with pytest.raises(ValueError, match=r"differs from a replay of its log \(cash"):
        store.append([buy("F4", "C", 1, 50.0, "2026-01-07")], run(3), {"day": "2026-01-06", "state": state})
    assert ([e.key for _, e in store.events("live")], store.latest_snapshot("live"), len(store.runs())) == (["OPEN", "F1", "F2", "F3"], None, 2)
    assert store.verify().ok
    store.append([buy("F4", "C", 1, 50.0, "2026-01-07")], run(3))  # the record still takes writes


def test_snapshot_edited_with_its_hash_rewritten_fails_the_replay(store):
    seeded(store)
    store.append([], run(3), snap(store, "live", "2026-01-06"))
    con = raw(store)
    seq, text = con.execute("SELECT seq, state FROM snapshots").fetchone()
    edited = text.replace('"qty":6', '"qty":60')
    event_hash = con.execute("SELECT hash FROM events WHERE seq=?", (seq,)).fetchone()[0]
    con.execute("UPDATE snapshots SET state=?, hash=?", (edited, sqlite._snapshot_hash(event_hash, edited)))
    con.close()
    result = store.verify()
    assert (result.ok, result.bad_seq) == (False, 4)
    assert "differs from a replay" in result.reason


def test_same_key_with_other_values_refused(store):
    seeded(store)
    with pytest.raises(ValueError, match="'F1' of 'live' is already recorded with other values"):
        store.append([buy("F1", "A", 10, 101.0)], run(3))
    with pytest.raises(ValueError, match="'F9' of 'live' is already recorded with other values"):
        store.append([buy("F9", "A", 1, 1.0), buy("F9", "A", 2, 1.0)], run(3))
    assert [e.key for _, e in store.events("live")] == ["OPEN", "F1", "F2", "F3"]


def test_reverse_of_an_event_before_the_snapshot(store):
    seeded(store)
    store.append([], run(3), snap(store, "live", "2026-01-06"))
    rev = Event("live", "strategy", "2026-01-07", "Reverse", "R1", {"keys": ["F2"]}, "MANUAL")
    store.append([rev], run(4))
    book = replay.load(store, "live")
    assert book.position("B") is None
    store.append([], run(5), snap(store, "live", "2026-01-07"))
    assert store.verify().ok


@pytest.mark.parametrize("where", ["repo", "onedrive"])
def test_home_refused(tmp_path, where):
    home = sqlite.REPO / "data" / "pf" if where == "repo" else tmp_path / "OneDrive - Tata Consultancy Services" / "pf"
    with pytest.raises(ValueError, match="repository" if where == "repo" else "OneDrive"):
        SqliteStore.open(home)
    assert not home.exists()


def test_home_under_onedrive_env_refused(tmp_path, monkeypatch):
    synced = tmp_path / "Sync"
    monkeypatch.setenv("OneDriveConsumer", str(synced))
    with pytest.raises(ValueError, match="OneDrive"):
        SqliteStore.open(synced / "pf")


def test_snapshot_then_tail_equals_full_replay(store):
    seeded(store)
    store.append([], run(3), snap(store, "live", "2026-01-06"))
    store.append([buy("F5", "A", 3, 105.0, "2026-01-07"), sell("F6", "B", 5, 190.0, "2026-01-07")], run(4))
    full = fold(Book("live", keep_log=True), (e for _, e in store.events("live")))
    assert store.latest_snapshot("live")[0] == 4
    assert replay.load(store, "live").snapshot() == full.snapshot()
    assert store.verify().ok


def test_readonly_store_refuses_writes(store):
    seeded(store)
    with SqliteStore.open(store.path.parent, readonly=True) as ro:
        assert [e.key for _, e in ro.events("live")] == ["OPEN", "F1", "F2", "F3"]
        assert ro.verify().ok
        with pytest.raises(Refused, match="read-only"):
            ro.append([], run(9))


def test_readonly_open_of_a_missing_record_says_so(tmp_path):
    with pytest.raises(ValueError, match="no portfolio record"):
        SqliteStore.open(tmp_path / "none", readonly=True)


def test_an_emptied_record_beside_backups_is_not_replaced_by_a_new_one(store, tmp_path):
    """S1-PF-077: a record a crash emptied was opened for writing as a new, empty one that verifies."""
    home = store.path.parent
    store.backup(home / "backups" / "portfolio_2026-01-05.sqlite")
    store.close()
    for name in ("portfolio.sqlite", "portfolio.sqlite-wal", "portfolio.sqlite-shm"):
        (home / name).unlink(missing_ok=True)
    (home / "portfolio.sqlite").write_bytes(b"")
    for readonly in (True, False):
        with pytest.raises(ValueError, match="put back the newest good file.*portfolio_2026-01-05"):
            SqliteStore.open(home, readonly=readonly)


def test_other_schema_version_refused(store):
    raw(store).execute("UPDATE meta SET value='99' WHERE name='schema'")
    with pytest.raises(ValueError, match="schema version 99"):
        SqliteStore.open(store.path.parent)


def test_backup_copy_opens(store, tmp_path):
    seeded(store)
    store.append([], run(3), snap(store, "live", "2026-01-06"))
    dest = tmp_path / "copy" / sqlite.FILE
    store.backup(dest)
    assert not dest.with_name(dest.name + ".tmp").exists()
    with SqliteStore.open(dest.parent, readonly=True) as copy:
        assert copy.verify().ok
        assert [e.key for _, e in copy.events("live")] == ["OPEN", "F1", "F2", "F3"]
        assert copy.runs("sync")[-1].id == "run-3"


def test_runs_listed_by_command(store):
    seeded(store)
    store.append([], run(3, "verify"))
    assert [r.id for r in store.runs("sync")] == ["run-1", "run-2"]
    assert store.runs("verify")[0].summary == {"n": 3}


def older(store, monkeypatch, n: int, day: str, **changes) -> None:
    """A snapshot as a version before the layout number wrote it (today's check of a new one is not that version's)."""
    state = {k: v for k, v in replay.load(store, "live").snapshot().items() if k not in SINCE_LAYOUT_2} | changes
    with monkeypatch.context() as m:
        m.setattr(replay, "check_snapshot", lambda *a, **kw: None)
        store.append([], run(n), {"day": day, "state": state})


def test_a_snapshot_of_an_older_version_still_verifies_and_loads_the_whole_log(store, monkeypatch):
    """S11-OLD: a record with a split that an older version snapshotted failed verify, and late events missed what it lacked."""
    seeded(store)
    store.append([Event("live", "strategy", "2026-01-07", "Split", "ACT-A", {"ticker": "A", "ratio": 2.0}, "STORE_ACTION")], run(3))
    older(store, monkeypatch, 4, "2026-01-07")
    assert store.verify().ok
    full = fold(Book("live", keep_log=True), (e for _, e in store.events("live"))).snapshot()
    assert full["splits"] and replay.load(store, "live").snapshot() == full


def test_a_snapshot_of_an_older_version_that_disagrees_with_the_log_is_still_found(store, monkeypatch):
    seeded(store)
    older(store, monkeypatch, 3, "2026-01-06", cash=1.0)
    assert not store.verify().ok


def test_a_backup_that_cannot_be_written_is_an_oserror_and_leaves_the_old_copy(store, tmp_path, monkeypatch):
    seeded(store)
    dest = tmp_path / "backups" / "portfolio_2026-01-06.sqlite"
    store.backup(dest)
    before = dest.read_bytes()
    full_disk(monkeypatch, sqlite)
    with pytest.raises(OSError, match="the backup was not written .*disk is full"):
        store.backup(dest)
    assert dest.read_bytes() == before and [p.name for p in dest.parent.iterdir()] == [dest.name]


def test_a_missing_record_beside_backups_names_the_newest(store):
    home = store.path.parent
    store.backup(home / "backups" / "portfolio_2026-01-05.sqlite")
    store.close()
    for f in home.glob("portfolio.sqlite*"):
        f.unlink()
    with pytest.raises(ValueError, match="no portfolio record at .*put back the newest good file.*portfolio_2026-01-05"):
        SqliteStore.open(home, readonly=True)
