"""Maintenance writes (import-tri, clear-refusal) are recorded as runs of kind "maintenance", so check and status keep reporting the
last update or backfill; on a home with no store they create none and say a backfill comes first (exit 3)."""

import duckdb

from marketdata.storage import migrations
from marketdata.storage.duckdb_store import DB_NAME, Store
from tests.marketdata.fakes import FIRST, LAST
from tests.marketdata.test_cli import build, env_for, run

TRI_CSV = 'Date,Total Returns Index\n14 Dec 2026,"40,001.5"\n'


def tri_csv(home) -> str:
    """A file import-tri takes: the store's own value of the day, a dividend more (it refuses one that does not fit the values around it)."""
    with Store.open(home) as store:
        value = store.tri("NIFTY 50", "2026-12-14", "2026-12-14").value.iloc[0]
    return f'Date,Total Returns Index\n14 Dec 2026,"{value * 1.002:,.2f}"\n'


def refuse(home) -> None:
    store = Store.open(home, read_only=False)
    with store.write(None, 2) as w:
        w.log_issue("source_refused", "login refused (AB1050); skipped until cleared", date=LAST, source="smartapi")
    store.close()


def version_1_store(home) -> None:
    """A store at migration 1 holding run 1, as the code of that time wrote it (today's writes name later columns)."""
    Store.open(home, read_only=False).close()
    con = duckdb.connect(str(home / DB_NAME))
    try:
        con.execute("INSERT INTO runs VALUES (1, now(), now(), 'ok', NULL, 0, 0, NULL)")
    finally:
        con.close()


def test_maintenance_writes_do_not_become_the_last_run(tmp_path, capsys):
    home = tmp_path / "home"
    env = env_for(home, tmp_path)
    build(home, LAST)
    refuse(home)
    store = Store.open(home, read_only=False)
    store.finish_run(9, "failed", "dailyBars: every source failed")
    store.close()
    assert run(["check"], env, capsys)[0] == 1

    csv = tmp_path / "tri.csv"
    csv.write_text(tri_csv(home), encoding="utf-8")
    assert run(["import-tri", str(csv)], env, capsys)[0] == 0
    assert run(["clear-refusal", "smartapi"], env, capsys)[0] == 0
    code, out = run(["check"], env, capsys)
    assert code == 1 and "run 9" in out  # still the failed update, not the two maintenance writes after it

    store = Store.open(home)
    runs = store.runs(5)
    assert runs[["run_id", "kind"]].values.tolist()[:3] == [[11, "maintenance"], [10, "maintenance"], [9, "run"]]
    assert store.runs(1, kind="run").run_id.tolist() == [9]
    store.close()


def test_maintenance_commands_on_a_home_without_a_store_create_none(tmp_path, capsys):
    home = tmp_path / "home"
    env = env_for(home, tmp_path)
    code, out = run(["clear-refusal", "smartapi"], env, capsys)
    assert code == 3 and "Missing" in out and f"python -m marketdata backfill --from {FIRST}" in out
    csv = tmp_path / "tri.csv"
    csv.write_text(TRI_CSV, encoding="utf-8")
    code, out = run(["import-tri", str(csv)], env, capsys)
    assert code == 3 and "Missing" in out and "backfill" in out
    assert not (home / DB_NAME).exists() and not home.exists()
    code, out = run(["check"], env, capsys)
    assert code == 3 and "Missing" in out  # still says a backfill comes first


def test_a_version_1_store_gets_the_run_kind(tmp_path, monkeypatch):
    """Migration 2 adds runs.kind to a store made before it: its runs read as kind "run"; migration 3 marks none of them running."""
    monkeypatch.setattr(migrations, "MIGRATIONS", {1: migrations.SCHEMA})
    version_1_store(tmp_path)
    store = Store.open(tmp_path, read_only=False)
    assert store.schema_version() == 1
    store.close()
    monkeypatch.undo()
    store = Store.open(tmp_path, read_only=False)
    assert store.schema_version() == max(migrations.MIGRATIONS) >= 2
    assert store.runs()[["run_id", "kind"]].values.tolist() == [[1, "run"]]
    assert store.running() == {}  # migration 3: a run from before it has ended
    store.close()


def test_a_reader_on_a_store_behind_the_newest_migration_says_to_update(tmp_path, capsys, monkeypatch):
    """A read-only open never migrates: check and status on a store one migration behind (after a git pull, before the next update)
    exit 1 with what to do, not a traceback."""
    home = tmp_path / "home"
    monkeypatch.setattr(migrations, "MIGRATIONS", {1: migrations.SCHEMA})
    version_1_store(home)
    monkeypatch.undo()
    env = env_for(home, tmp_path)
    for argv in (["check"], ["status", "--json"], ["status"]):
        code, out = run(argv, env, capsys)
        assert code == 1 and f"schema 1, this code needs {max(migrations.MIGRATIONS)}" in out and "python -m marketdata update" in out
        assert "Traceback" not in out
    store = Store.open(home, read_only=False)  # a writer migrates it; readers open again
    store.close()
    Store.open(home).close()
