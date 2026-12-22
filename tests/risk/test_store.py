"""RISK_HOME, the accepted files and risk.sqlite: homes refused by name; accepted versions and reviews append-only under a hash
chain that verify walks; a changed account.json or values file is not used until accepted."""

import json
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from risk.core.account import Account, AccountError
from risk.errors import Refused, exit_code
from risk.home import NotAccepted, current_files, files_hash, require_accepted, resolve_home
from risk.store import sqlite as sqlite_store
from risk.store.sqlite import FILE, RiskStore
from tests.risk.homes import edit_account, make_home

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


def test_refusals_exit_1():
    with pytest.raises(Refused) as err:
        resolve_home({}, REPO)
    assert exit_code(err.value) == 1


# --- the current files ---------------------------------------------------------------------------------------------------------


def test_current_files_reads_the_account_and_every_values_file_it_names(tmp_path):
    home = make_home(tmp_path)
    text, values = current_files(home)
    assert json.loads(text)["live"]["strategy"] == "live_rules"
    assert sorted(values) == ["values/live_rules.json", "values/simple.json"]
    assert json.loads(values["values/simple.json"]) == {"lookbackDays": 252}


def test_a_byte_order_mark_from_notepad_is_read_as_utf8(tmp_path):
    home = make_home(tmp_path, bom=True)
    text, _ = current_files(home)
    assert text.startswith("{")
    (home / "values" / "simple.json").write_text("\ufeff" + json.dumps({"lookbackDays": 252}), encoding="utf-8")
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
        return store.accept(text, values, now)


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
        store.accept('{"version": 1}', {}, NOW)
    with RiskStore.open(home) as store:
        assert store.accepted() is None


def test_a_read_only_store_refuses_writes(tmp_path):
    home = make_home(tmp_path)
    accept_current(home)
    with RiskStore.open(home) as store:
        with pytest.raises(Refused, match="read-only"):
            store.accept(*current_files(home), NOW)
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
    con = untriggered(home)
    con.execute("UPDATE accepted SET account_text = replace(account_text, '0.12', '0.50')")
    con.close()
    with RiskStore.open(home) as store:
        problems = store.verify()
    assert problems and "accepted version 1" in problems[0]


def test_verify_catches_an_edited_review_row(tmp_path):
    home = make_home(tmp_path)
    with RiskStore.open(home, readonly=False) as store:
        store.record_review("live", "2026-12-22", "r1", '{"orders": []}')
        store.record_review("live", "2026-12-23", "r2", '{"orders": []}')
    con = untriggered(home)
    con.execute("UPDATE reviews SET review_json = '{\"orders\": [1]}' WHERE seq = 1")
    con.close()
    with RiskStore.open(home) as store:
        problems = store.verify()
    assert problems and "review 1" in problems[0]


def test_verify_catches_a_deleted_last_version(tmp_path):
    home = make_home(tmp_path)
    accept_current(home)
    edit_account(home, heatCapPct=0.10)
    accept_current(home)
    con = untriggered(home)
    con.execute("DELETE FROM accepted WHERE version_no = 2")  # the older limits would quietly be back in force
    con.close()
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
    con = untriggered(home)
    con.execute("UPDATE accepted SET sha256 = ?, row_hash = ?", (fake, row_hash))
    con.execute("INSERT INTO heads (tbl, row_no, row_hash) VALUES ('accepted', 1, ?)", (row_hash,))
    con.close()
    with RiskStore.open(home) as store:
        assert store.verify() == ["accepted version 1: the files hash does not match its texts"]


def test_a_store_that_does_not_verify_refuses_every_write(tmp_path):
    home = make_home(tmp_path)
    accept_current(home)
    con = untriggered(home)
    con.execute("UPDATE accepted SET accepted_at = 'x'")
    con.close()
    with RiskStore.open(home, readonly=False) as store, pytest.raises(Refused, match="python -m risk verify"):
        store.record_review("live", "2026-12-22", "r1", "{}")


def test_a_store_of_another_schema_version_is_refused(tmp_path):
    home = make_home(tmp_path)
    RiskStore.open(home, readonly=False).close()
    con = untriggered(home)
    con.execute("DELETE FROM schema_version")
    con.execute("INSERT INTO schema_version (version) VALUES (99)")
    con.close()
    with pytest.raises(Refused, match="schema version 99"):
        RiskStore.open(home)


def test_the_store_code_never_updates_or_deletes():
    """Append-only (rule 6): no UPDATE, DELETE, REPLACE or DROP statement anywhere in risk/store; triggers refuse them in the file too."""
    statement = re.compile(r"\b(UPDATE\s+\w+\s+SET|DELETE\s+FROM|INSERT\s+OR\s+REPLACE|REPLACE\s+INTO|DROP\s+\w+)\b", re.I)
    found = [f"{f.name}: {m.group(0)}" for f in sorted((REPO / "risk" / "store").rglob("*.py"))
             for m in statement.finditer(f.read_text(encoding="utf-8"))]
    assert found == []


# --- require_accepted ---------------------------------------------------------------------------------------------------------------


def test_require_accepted_gives_the_accepted_account(tmp_path):
    home = make_home(tmp_path)
    accept_current(home)
    account = require_accepted(home)
    assert isinstance(account, Account) and account.heat_cap_pct == 0.12


def test_nothing_accepted_yet_is_not_accepted(tmp_path):
    home = make_home(tmp_path)
    with pytest.raises(NotAccepted, match="python -m risk accept") as err:
        require_accepted(home)
    assert isinstance(err.value, Refused) and exit_code(err.value) == 1


def test_a_changed_account_after_accept_is_not_used(tmp_path):
    home = make_home(tmp_path)
    accept_current(home)
    edit_account(home, heatCapPct=0.20)
    with pytest.raises(NotAccepted, match=r"account\.json changed since accepted version 1"):
        require_accepted(home)


def test_a_changed_values_file_after_accept_is_not_used(tmp_path):
    home = make_home(tmp_path)
    accept_current(home)
    (home / "values" / "simple.json").write_text(json.dumps({"lookbackDays": 126}), encoding="utf-8")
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
    con = untriggered(home)
    con.execute("UPDATE accepted SET accepted_at = 'x'")
    con.close()
    with pytest.raises(NotAccepted, match="python -m risk verify"):
        require_accepted(home)
