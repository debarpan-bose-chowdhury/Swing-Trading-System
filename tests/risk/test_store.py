"""RISK_HOME, the accepted files and risk.sqlite: homes refused by name; accepted versions and reviews append-only under a hash
chain that verify walks; a changed account.json or values file is not used until accepted."""

import json
import os
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from risk import home as home_module
from risk.core.account import Account, AccountError
from risk.errors import Refused
from risk.home import Accepted, NotAccepted, current_files, files_hash, require_accepted, resolve_home
from risk.store import sqlite as sqlite_store
from risk.store.sqlite import FILE, RiskStore
from tests.full_disk import full_disk
from tests.risk.homes import VALUES, edit_account, make_home, simple_values

NOW = datetime(2026, 12, 22, 9, 30, tzinfo=UTC)
REPO = Path(__file__).resolve().parents[2]


# --- RISK_HOME ---------------------------------------------------------------------------------------------------------------


def test_a_home_outside_the_repo_and_onedrive_resolves(tmp_path):
    assert resolve_home({"RISK_HOME": str(tmp_path / "risk")}, REPO) == (tmp_path / "risk").resolve()


@pytest.mark.parametrize("value", [None, "", "   "])
def test_an_unset_or_empty_home_is_refused_by_name(value):
    env = {} if value is None else {"RISK_HOME": value}
    with pytest.raises(Refused, match="RISK_HOME is not set"):
        resolve_home(env, REPO)


def test_a_relative_home_is_refused(tmp_path):
    with pytest.raises(Refused, match=r"RISK_HOME must be an absolute path: risk-home"):
        resolve_home({"RISK_HOME": "risk-home"}, REPO)


def test_a_home_inside_the_repo_is_refused(tmp_path):
    with pytest.raises(Refused, match="RISK_HOME must be outside the repository") as err:
        resolve_home({"RISK_HOME": str(REPO / "risk-home")}, REPO)
    assert str(REPO / "risk-home") in str(err.value)
    with pytest.raises(Refused, match="outside the repository"):
        resolve_home({"RISK_HOME": str(tmp_path)}, tmp_path)  # the repository root itself


@pytest.mark.parametrize("path", [r"C:\Users\x\OneDrive\risk", "C:/Users/x/onedrive/risk", r"C:\Users\x\OneDrive - TCS\risk",
                                  "/home/x/ONEDRIVE/risk"])
def test_a_home_in_onedrive_is_refused(path):
    with pytest.raises(Refused, match="RISK_HOME must be outside OneDrive") as err:
        resolve_home({"RISK_HOME": path}, REPO)
    assert path in str(err.value)


def test_a_folder_only_named_like_onedrive_is_not_refused(tmp_path):
    assert resolve_home({"RISK_HOME": str(tmp_path / "OneDriveBackup" / "risk")}, REPO).name == "risk"


def test_a_home_under_the_folder_onedrive_syncs_is_refused(tmp_path):
    synced = tmp_path / "Sync"
    with pytest.raises(Refused, match="outside OneDrive"):
        resolve_home({"RISK_HOME": str(synced / "risk"), "OneDriveConsumer": str(synced)}, REPO)


# --- the current files ---------------------------------------------------------------------------------------------------------


def test_current_files_reads_the_account_and_every_values_file_it_names(tmp_path):
    home = make_home(tmp_path)
    text, values = current_files(home)
    assert json.loads(text)["live"]["strategy"] == "live_rules"
    assert sorted(values) == ["values/live_rules.json", "values/simple.json"]
    assert json.loads(values["values/simple.json"]) == simple_values(252)


def test_a_byte_order_mark_from_notepad_is_read_as_utf8(tmp_path):
    home = make_home(tmp_path, bom=True)
    text, _ = current_files(home)
    assert text.startswith("{")
    (home / "values" / "simple.json").write_text("\ufeff" + json.dumps(simple_values(252)), encoding="utf-8")
    assert current_files(home)[1]["values/simple.json"].startswith("{")


def test_a_missing_account_is_refused_by_name(tmp_path):
    with pytest.raises(Refused, match=r"account\.json"):
        current_files(tmp_path)


def test_a_bad_account_is_refused_with_its_key_paths(tmp_path):
    home = make_home(tmp_path)
    edit_account(home, heatCapPct=1.5, colour="red")
    with pytest.raises(AccountError) as err:
        current_files(home)
    assert any(p.startswith("heatCapPct:") for p in err.value.problems) and any("colour" in p for p in err.value.problems)


def test_a_half_saved_account_is_refused(tmp_path):
    home = make_home(tmp_path)
    (home / "account.json").write_text('{"version": 1, "live": {', encoding="utf-8")
    with pytest.raises(AccountError, match="not valid JSON"):
        current_files(home)


def test_a_missing_values_file_is_refused_by_name(tmp_path):
    home = make_home(tmp_path)
    (home / "values" / "simple.json").unlink()
    with pytest.raises(Refused, match=r"values/simple\.json"):
        current_files(home)


@pytest.mark.parametrize("text", ["[1, 2]", '{"a": 1', '{"a": 1, "a": 2}', '{"a": NaN}'])
def test_a_values_file_that_is_not_one_json_object_is_refused(tmp_path, text):
    home = make_home(tmp_path)
    (home / "values" / "live_rules.json").write_text(text, encoding="utf-8")
    with pytest.raises(Refused, match=r"values/live_rules\.json"):
        current_files(home)


def test_the_hash_covers_the_account_and_each_values_path_and_text():
    base = files_hash("{}", {"values/a.json": "{}", "values/b.json": "{}"})
    assert base == files_hash("{}", {"values/b.json": "{}", "values/a.json": "{}"})  # sorted by path: order does not matter
    assert len({base, files_hash("{ }", {"values/a.json": "{}", "values/b.json": "{}"}),
                files_hash("{}", {"values/a.json": "{ }", "values/b.json": "{}"}),
                files_hash("{}", {"values/c.json": "{}", "values/b.json": "{}"}),
                files_hash("{}", {"values/a.json": "{}"})}) == 5


# --- the store --------------------------------------------------------------------------------------------------------------------


def accept_current(home: Path, now: datetime = NOW):
    text, values = current_files(home)
    with RiskStore.open(home, readonly=False) as store:
        last = store.accepted()
        return store.accept(text, values, now, expected_version=last.version_no if last else None)


def test_a_new_home_has_nothing_accepted(tmp_path):
    home = make_home(tmp_path)
    assert not RiskStore.exists(home)
    with RiskStore.open(home, readonly=False) as store:
        assert store.accepted() is None and store.verify() == []
    assert RiskStore.exists(home)


def test_a_read_only_open_of_a_missing_store_is_refused_and_creates_nothing(tmp_path):
    with pytest.raises(Refused, match="python -m risk accept"):
        RiskStore.open(tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_the_store_refuses_a_home_inside_the_repo():
    with pytest.raises(Refused, match="outside the repository"):
        RiskStore.open(REPO / "risk-home", readonly=False)


def test_accept_records_numbered_versions_with_their_files(tmp_path):
    home = make_home(tmp_path)
    first = accept_current(home)
    assert (first.version_no, first.accepted_at) == (1, NOW.isoformat())
    assert first.sha256 == files_hash(*current_files(home))
    assert sorted(first.values) == ["values/live_rules.json", "values/simple.json"]
    edit_account(home, heatCapPct=0.10)
    second = accept_current(home)
    assert second.version_no == 2 and second.sha256 != first.sha256
    with RiskStore.open(home) as store:
        assert store.accepted() == second
        assert store.verify() == []


def test_accepting_the_same_files_again_adds_no_version(tmp_path):
    home = make_home(tmp_path)
    first = accept_current(home)
    assert accept_current(home) == first


def test_accept_refuses_an_account_that_does_not_parse(tmp_path):
    home = make_home(tmp_path)
    with RiskStore.open(home, readonly=False) as store, pytest.raises(AccountError):
        store.accept('{"version": 1}', {}, NOW, expected_version=None)
    with RiskStore.open(home) as store:
        assert store.accepted() is None


def test_accept_refuses_values_that_are_not_exactly_the_files_the_account_names(tmp_path):
    home = make_home(tmp_path)
    text, values = current_files(home)
    with RiskStore.open(home, readonly=False) as store:
        with pytest.raises(Refused, match=r"missing values/simple\.json"):
            store.accept(text, {"values/live_rules.json": values["values/live_rules.json"]}, NOW, expected_version=None)
        with pytest.raises(Refused, match=r"not named by account\.json: values/other\.json"):
            store.accept(text, {**values, "values/other.json": "{}"}, NOW, expected_version=None)
        assert store.accepted() is None


@pytest.mark.parametrize("bad", ["[1]", "{", '{"a": 1, "a": 2}', '{"a": NaN}'])
def test_accept_refuses_a_values_text_that_is_not_one_json_object(tmp_path, bad):
    home = make_home(tmp_path)
    text, values = current_files(home)
    with RiskStore.open(home, readonly=False) as store:
        with pytest.raises(Refused, match=r"values/simple\.json"):
            store.accept(text, {**values, "values/simple.json": bad}, NOW, expected_version=None)
        assert store.accepted() is None


def test_accept_refuses_when_another_version_was_accepted_since_the_caller_looked(tmp_path):
    """The owner saw a diff against version N; if someone accepted N+1 meanwhile, their yes was to another change."""
    home = make_home(tmp_path)
    text, values = current_files(home)
    with RiskStore.open(home, readonly=False) as store:
        assert store.accept(text, values, NOW, expected_version=None).version_no == 1
        with pytest.raises(Refused, match="accepted version 1 was recorded since"):
            store.accept(text, values, NOW, expected_version=None)  # the caller showed a diff against nothing accepted
        edit_account(home, heatCapPct=0.10)
        changed, changed_values = current_files(home)
        with pytest.raises(Refused, match="accepted version 1 was recorded since .* version 0"):
            store.accept(changed, changed_values, NOW, expected_version=0)
        assert store.accept(changed, changed_values, NOW, expected_version=1).version_no == 2
        assert store.accepted().version_no == 2

def test_a_read_only_store_refuses_writes(tmp_path):
    home = make_home(tmp_path)
    accept_current(home)
    with RiskStore.open(home) as store:
        with pytest.raises(Refused, match="read-only"):
            store.accept(*current_files(home), NOW, expected_version=1)
        with pytest.raises(Refused, match="read-only"):
            store.record_review("live", "2026-12-22", "r1", "{}")


def test_reviews_are_recorded_once_per_portfolio_day_and_run(tmp_path):
    home = make_home(tmp_path)
    with RiskStore.open(home, readonly=False) as store:
        store.record_review("live", "2026-12-22", "r1", '{"orders": []}')
        store.record_review("live", "2026-12-22", "r1", '{"orders": []}')  # the same again: nothing added
        store.record_review("simple", "2026-12-22", "r1", '{"orders": [1]}')
        with pytest.raises(Refused, match="already recorded"):
            store.record_review("live", "2026-12-22", "r1", '{"orders": [2]}')
        with pytest.raises(ValueError, match="JSON object"):
            store.record_review("live", "2026-12-23", "r2", "[]")
        assert store.verify() == []
    con = sqlite3.connect(home / FILE)
    assert con.execute("SELECT portfolio FROM reviews ORDER BY seq").fetchall() == [("live",), ("simple",)]
    con.close()


def untriggered(home: Path) -> sqlite3.Connection:
    """A raw connection with the append-only triggers dropped, as someone editing the file by hand would."""
    con = sqlite3.connect(home / FILE, isolation_level=None)
    for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
        con.execute(f"DROP TRIGGER {name}")
    return con


def tamper(home: Path, *statements: str | tuple[str, tuple]) -> None:
    """Runs statements on the file with the triggers dropped and then put back as they were, as a careful hand edit would."""
    con = sqlite3.connect(home / FILE, isolation_level=None)
    triggers = [sql for (sql,) in con.execute("SELECT sql FROM sqlite_master WHERE type='trigger'").fetchall()]
    for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall():
        con.execute(f"DROP TRIGGER {name}")
    for st in statements:
        con.execute(*((st,) if isinstance(st, str) else st))
    for sql in triggers:
        con.execute(sql)
    con.close()


def test_the_database_itself_refuses_an_edit(tmp_path):
    home = make_home(tmp_path)
    accept_current(home)
    con = sqlite3.connect(home / FILE, isolation_level=None)
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        con.execute("UPDATE accepted SET account_text = 'x'")
    with pytest.raises(sqlite3.DatabaseError, match="append-only"):
        con.execute("DELETE FROM accepted")
    con.close()


def test_verify_catches_an_edited_accepted_row(tmp_path):
    home = make_home(tmp_path)
    accept_current(home)
    tamper(home, "UPDATE accepted SET account_text = replace(account_text, '0.12', '0.50')")
    with RiskStore.open(home) as store:
        problems = store.verify()
    assert problems and "accepted version 1" in problems[0]


def test_verify_catches_an_edited_review_row(tmp_path):
    home = make_home(tmp_path)
    with RiskStore.open(home, readonly=False) as store:
        store.record_review("live", "2026-12-22", "r1", '{"orders": []}')
        store.record_review("live", "2026-12-23", "r2", '{"orders": []}')
    tamper(home, "UPDATE reviews SET review_json = '{\"orders\": [1]}' WHERE seq = 1")
    with RiskStore.open(home) as store:
        problems = store.verify()
    assert problems and "review 1" in problems[0]


def test_verify_catches_a_deleted_last_version(tmp_path):
    home = make_home(tmp_path)
    accept_current(home)
    edit_account(home, heatCapPct=0.10)
    accept_current(home)
    tamper(home, "DELETE FROM accepted WHERE version_no = 2")  # the older limits would quietly be back in force
    with RiskStore.open(home) as store:
        assert any("accepted" in p and "last row" in p for p in store.verify())


def test_verify_catches_a_files_hash_rewritten_with_its_row_hash(tmp_path):
    """Someone who changes a version's sha256 and recomputes its row hash and head still fails the files-hash check."""
    home = make_home(tmp_path)
    v = accept_current(home)
    fake = "f" * 64
    row = {"version_no": 1, "sha256": fake, "account_text": v.account_text, "values_json": json.dumps(dict(v.values), sort_keys=True),
           "accepted_at": v.accepted_at}
    row_hash = sqlite_store._row_hash(sqlite_store.GENESIS, row)
    tamper(home, ("UPDATE accepted SET sha256 = ?, row_hash = ?", (fake, row_hash)),
           ("UPDATE heads SET row_hash = ? WHERE tbl = 'accepted'", (row_hash,)))
    with RiskStore.open(home) as store:
        assert store.verify() == ["accepted version 1: the files hash does not match its texts"]


def test_a_store_that_does_not_verify_refuses_every_write(tmp_path):
    home = make_home(tmp_path)
    accept_current(home)
    tamper(home, "UPDATE accepted SET accepted_at = 'x'")
    with RiskStore.open(home, readonly=False) as store, pytest.raises(Refused, match="python -m risk verify"):
        store.record_review("live", "2026-12-22", "r1", "{}")


@pytest.mark.parametrize("table", ["accepted", "reviews", "heads", "schema_version"])
def test_verify_reports_a_missing_trigger(tmp_path, table):
    home = make_home(tmp_path)
    accept_current(home)
    con = sqlite3.connect(home / FILE, isolation_level=None)
    con.execute(f"DROP TRIGGER {table}_no_delete")
    con.close()
    with RiskStore.open(home) as store:
        assert store.verify() == [f"trigger {table}_no_delete is missing: the file was edited by hand"]
    with RiskStore.open(home, readonly=False) as store, pytest.raises(Refused, match="is missing"):
        store.record_review("live", "2026-12-22", "r1", "{}")


def test_verify_reports_a_trigger_replaced_by_one_that_lets_edits_through(tmp_path):
    home = make_home(tmp_path)
    accept_current(home)
    con = sqlite3.connect(home / FILE, isolation_level=None)
    con.execute("DROP TRIGGER accepted_no_update")
    con.execute("CREATE TRIGGER accepted_no_update BEFORE UPDATE ON accepted BEGIN SELECT 1; END")
    con.close()
    with RiskStore.open(home) as store:
        assert store.verify() == ["trigger accepted_no_update is not the one the schema creates: the file was edited by hand"]


def test_verify_reports_a_gap_in_the_heads(tmp_path):
    home = make_home(tmp_path)
    with RiskStore.open(home, readonly=False) as store:
        for day in ("2026-12-22", "2026-12-23", "2026-12-24"):
            store.record_review("live", day, "r1", "{}")
    tamper(home, "DELETE FROM heads WHERE seq = 2")
    with RiskStore.open(home) as store:
        problems = store.verify()
    assert "heads: expected head 2, found 3: a head was deleted" in problems
    assert "heads: reviews row 3 follows row 1: a head was deleted" in problems


def test_verify_reports_a_head_that_does_not_match_its_row(tmp_path):
    home = make_home(tmp_path)
    with RiskStore.open(home, readonly=False) as store:
        store.record_review("live", "2026-12-22", "r1", "{}")
        store.record_review("live", "2026-12-23", "r1", "{}")
    tamper(home, "UPDATE heads SET row_hash = 'x' WHERE seq = 1")
    with RiskStore.open(home) as store:
        assert store.verify() == ["heads: head 1 (reviews row 1) does not match the row's hash"]


def test_a_store_of_another_schema_version_is_refused(tmp_path):
    home = make_home(tmp_path)
    RiskStore.open(home, readonly=False).close()
    con = untriggered(home)
    con.execute("DELETE FROM schema_version")
    con.execute("INSERT INTO schema_version (version) VALUES (99)")
    con.close()
    with pytest.raises(Refused, match="schema version 99"):
        RiskStore.open(home)


def test_the_risk_code_never_updates_or_deletes():
    """Append-only (rule 6): no UPDATE, DELETE, REPLACE or DROP statement in any .py file under risk/; triggers refuse them in
    the file too."""
    statement = re.compile(r"\b(UPDATE\s+\w+\s+SET|DELETE\s+FROM|INSERT\s+OR\s+REPLACE|REPLACE\s+INTO|DROP\s+\w+)\b", re.I)
    files = [f for f in sorted((REPO / "risk").rglob("*.py")) if ".venv" not in f.parts]
    assert REPO / "risk" / "cli.py" in files and REPO / "risk" / "store" / "sqlite.py" in files
    found = [f"{f.relative_to(REPO).as_posix()}: {m.group(0)}" for f in files for m in statement.finditer(f.read_text(encoding="utf-8"))]
    assert found == []


def test_a_store_file_sqlite_cannot_read_is_refused_naming_it(tmp_path):
    home = make_home(tmp_path)
    (home / FILE).write_bytes(b"not a database, just bytes" * 100)
    for readonly in (True, False):
        with pytest.raises(Refused, match=r"risk\.sqlite: sqlite cannot open it \(file is not a database\)") as err:
            RiskStore.open(home, readonly=readonly)
        assert str(home / FILE) in str(err.value)
    with pytest.raises(NotAccepted, match="file is not a database"):
        require_accepted(home)


def test_a_locked_store_is_refused_naming_it(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    accept_current(home)
    monkeypatch.setattr(sqlite_store, "_BUSY_MS", 0)
    holder = sqlite3.connect(home / FILE, isolation_level=None)
    holder.execute("BEGIN EXCLUSIVE")
    try:
        with pytest.raises(Refused, match=r"risk\.sqlite: sqlite cannot open it \(database is locked\)"):
            RiskStore.open(home)
    finally:
        holder.execute("ROLLBACK")
        holder.close()


def test_a_store_locked_after_it_opened_is_not_accepted(tmp_path, monkeypatch):
    """verify and the accepted read run in one read transaction; sqlite's error there (locked past the busy timeout) is
    NotAccepted, so the live run mails ACCOUNT_NOT_ACCEPTED instead of failing with a traceback."""
    home = make_home(tmp_path)
    accept_current(home)
    monkeypatch.setattr(sqlite_store, "_BUSY_MS", 0)
    holder = sqlite3.connect(home / FILE, isolation_level=None)
    opened = RiskStore.open

    def open_then_lock(h, readonly=True):
        store = opened(h, readonly)
        holder.execute("BEGIN EXCLUSIVE")
        return store

    monkeypatch.setattr(RiskStore, "open", open_then_lock)
    try:
        with pytest.raises(NotAccepted, match=r"risk\.sqlite: sqlite cannot read it \(database is locked\)"):
            require_accepted(home)
    finally:
        holder.execute("ROLLBACK")
        holder.close()


# --- require_accepted ---------------------------------------------------------------------------------------------------------------


def test_require_accepted_hands_back_the_accepted_version(tmp_path):
    home = make_home(tmp_path)
    version = accept_current(home)
    accepted = require_accepted(home)
    assert isinstance(accepted, Accepted) and isinstance(accepted.account, Account) and accepted.account.heat_cap_pct == 0.12
    assert (accepted.version_no, accepted.sha256, accepted.accepted_at) == (1, version.sha256, NOW.isoformat())
    assert accepted.values == VALUES
    with pytest.raises(TypeError):
        accepted.values["values/simple.json"] = {}  # type: ignore[index]


def test_a_values_file_edited_after_the_check_does_not_change_what_was_handed_back(tmp_path):
    home = make_home(tmp_path)
    accept_current(home)
    accepted = require_accepted(home)
    (home / "values" / "simple.json").write_text(json.dumps(simple_values(5)), encoding="utf-8")
    assert accepted.values["values/simple.json"] == simple_values(252)
    with pytest.raises(NotAccepted, match=r"values/simple\.json changed"):
        require_accepted(home)


def test_a_values_file_edited_during_the_check_is_not_handed_back(tmp_path, monkeypatch):
    """The values come from the accepted texts, not from a read of the files after the hashes were compared."""
    home = make_home(tmp_path)
    accept_current(home)
    read = home_module.current_files

    def read_then_edit(h):
        files = read(h)
        (home / "values" / "simple.json").write_text(json.dumps(simple_values(5)), encoding="utf-8")
        return files

    monkeypatch.setattr(home_module, "current_files", read_then_edit)
    assert require_accepted(home).values["values/simple.json"] == simple_values(252)


def test_nothing_accepted_yet_is_not_accepted(tmp_path):
    home = make_home(tmp_path)
    with pytest.raises(NotAccepted, match="python -m risk accept") as err:
        require_accepted(home)
    assert isinstance(err.value, Refused)


def test_a_changed_account_after_accept_is_not_used(tmp_path):
    home = make_home(tmp_path)
    accept_current(home)
    edit_account(home, heatCapPct=0.20)
    with pytest.raises(NotAccepted, match=r"account\.json changed since accepted version 1"):
        require_accepted(home)


def test_a_changed_values_file_after_accept_is_not_used(tmp_path):
    home = make_home(tmp_path)
    accept_current(home)
    (home / "values" / "simple.json").write_text(json.dumps(simple_values(126)), encoding="utf-8")
    with pytest.raises(NotAccepted, match=r"values/simple\.json changed since accepted version 1"):
        require_accepted(home)


def test_a_broken_or_missing_file_after_accept_is_not_accepted(tmp_path):
    home = make_home(tmp_path)
    accept_current(home)
    (home / "values" / "simple.json").unlink()
    with pytest.raises(NotAccepted, match=r"values/simple\.json"):
        require_accepted(home)
    (home / "account.json").write_text("{", encoding="utf-8")
    with pytest.raises(NotAccepted, match="not valid JSON"):
        require_accepted(home)


def test_a_tampered_store_is_not_accepted(tmp_path):
    home = make_home(tmp_path)
    accept_current(home)
    tamper(home, "UPDATE accepted SET accepted_at = 'x'")
    with pytest.raises(NotAccepted, match="python -m risk verify"):
        require_accepted(home)


@pytest.mark.skipif(os.name != "posix", reason="file modes are POSIX only")
def test_a_new_store_is_readable_by_its_owner_only(tmp_path):
    home = make_home(tmp_path)
    with RiskStore.open(home, readonly=False):
        pass
    assert (home / sqlite_store.FILE).stat().st_mode & 0o777 == 0o600


def test_a_hot_journal_from_a_killed_writer_is_rolled_back_by_a_read_only_open(tmp_path):
    import shutil
    home = make_home(tmp_path)
    accept_current(home)
    before = RiskStore.open(home).accepted()
    db = home / sqlite_store.FILE
    con = sqlite3.connect(db, isolation_level=None)
    con.execute("PRAGMA cache_size=1")  # spill pages into the file mid-transaction, so the journal is hot
    con.execute("BEGIN IMMEDIATE")
    con.execute("CREATE TABLE crash_probe (a)")
    con.executemany("INSERT INTO crash_probe VALUES (?)", [(b"x" * 500,)] * 200)
    crashed = make_home(tmp_path / "crashed")
    shutil.copy(db, crashed / sqlite_store.FILE)
    journal = Path(f"{db}-journal")
    assert journal.exists()
    shutil.copy(journal, crashed / f"{sqlite_store.FILE}-journal")  # the files as a writer killed now leaves them
    con.execute("ROLLBACK")
    con.close()
    with pytest.raises(Refused):  # what a read-only open alone meets
        RiskStore._open(crashed, readonly=True)
    with RiskStore.open(crashed) as store:
        assert store.accepted().sha256 == before.sha256 and store.verify() == []
    assert not (crashed / f"{sqlite_store.FILE}-journal").exists()


def test_backups_keep_thirty_days_and_always_the_newest(tmp_path):
    home = make_home(tmp_path)
    accept_current(home)
    with RiskStore.open(home, readonly=False) as store:
        for day in ("2026-10-01", "2026-11-25", "2026-12-22"):
            store.backup(day)
    assert [p.name for p in sorted((home / "backups").glob("risk_*.sqlite"))] == ["risk_2026-11-25.sqlite", "risk_2026-12-22.sqlite"]
    with RiskStore.open(home, readonly=False) as store:
        store.backup("2027-06-01")  # months later: only the new copy is within 30 days, and it is the newest
    assert [p.name for p in (home / "backups").glob("risk_*.sqlite")] == ["risk_2027-06-01.sqlite"]
    with RiskStore.open(home) as restored_from:  # a copy is a whole record that verifies
        assert restored_from.verify() == []


def test_a_review_with_nan_is_refused_as_no_json(tmp_path):
    with RiskStore.open(tmp_path, readonly=False) as store, pytest.raises(ValueError, match="not valid JSON"):
        store.record_review("live", "2026-12-29", "r1", '{"nav": NaN}')


def test_a_backup_that_cannot_be_written_leaves_the_old_copies_and_no_empty_file(tmp_path, monkeypatch):
    """S11-FUL: on a full disk an empty copy was left, and was then the newest backup verify named."""
    home = make_home(tmp_path)
    accept_current(home)
    with RiskStore.open(home, readonly=False) as store:
        good = store.backup("2026-12-21")
        full_disk(monkeypatch, sqlite_store)
        with pytest.raises(sqlite3.Error, match="full"):
            store.backup("2026-12-22")
    assert [p.name for p in (home / "backups").iterdir()] == [good.name]


def test_an_empty_copy_is_never_the_newest_backup(tmp_path):
    (tmp_path / "backups").mkdir()
    (tmp_path / "backups" / "risk_2026-12-22.sqlite").write_bytes(b"")
    assert RiskStore.newest_backup(tmp_path) is None
    (tmp_path / "backups" / "risk_2026-12-21.sqlite").write_bytes(b"x")
    assert RiskStore.newest_backup(tmp_path).name == "risk_2026-12-21.sqlite"


def test_a_missing_record_beside_backups_names_the_newest(tmp_path):
    home = make_home(tmp_path)
    accept_current(home)
    with RiskStore.open(home, readonly=False) as store:
        copy = store.backup("2026-12-22")
    (home / FILE).unlink()
    with pytest.raises(Refused, match="no risk record at .*put back the newest") as err:
        RiskStore.open(home)
    assert copy.name in str(err.value)


def test_a_write_that_finds_the_disk_full_keeps_sqlites_own_error(tmp_path):
    """S11-FUL-057: sqlite had already rolled back, and the second ROLLBACK's error hid "disk is full"."""
    home = make_home(tmp_path)
    accept_current(home)
    with RiskStore.open(home, readonly=False) as store:
        pages = store._con.execute("PRAGMA page_count").fetchone()[0]
        store._con.execute(f"PRAGMA max_page_count={pages}")
        with pytest.raises(sqlite3.OperationalError, match="full"):
            store.record_review("live", "2026-12-22", "r1", json.dumps({"pad": "x" * 200_000}))
        assert store.verify() == []


def test_verify_says_when_sqlite_finds_the_file_damaged(tmp_path):
    """S11-RST: a journal left beside a file copied over the record damaged an index while every row still hashed."""
    home = make_home(tmp_path)
    accept_current(home)
    con = sqlite3.connect(home / FILE)
    name, sql = con.execute("SELECT name, sql FROM sqlite_master WHERE type='table' AND name='reviews'").fetchone()
    con.execute("PRAGMA writable_schema=ON")
    con.execute("UPDATE sqlite_master SET rootpage = (SELECT rootpage FROM sqlite_master WHERE name='accepted') WHERE type='index' AND tbl_name=?", (name,))
    con.commit()
    con.close()
    with RiskStore.open(home) as store:
        assert any("damaged" in p for p in store.verify()), sql
