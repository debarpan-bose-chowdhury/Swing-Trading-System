"""Numbered schema migrations. Migration 1 is schema.sql; once shipped, a change adds the next number and never edits an applied one
(a new spelling of the same types, as VARCHAR to TEXT, changes nothing a store holds and is not a change)."""

from contextlib import suppress
from pathlib import Path

import duckdb

SCHEMA = Path(__file__).with_name("schema.sql")
MIGRATIONS: dict[int, Path] = {1: SCHEMA, 2: SCHEMA.with_name("schema_002_run_kind.sql"), 3: SCHEMA.with_name("schema_003_run_running.sql"),
                               4: SCHEMA.with_name("schema_004_demerger.sql")}
GENERATION = "generation"  # meta key: how many writes have committed (Store.generation)


def bump_generation(con: duckdb.DuckDBPyConnection) -> None:
    """Count one more committed write: call inside the write's own transaction, so its rows and the new generation land together."""
    con.execute("INSERT INTO meta VALUES (?, '1') ON CONFLICT (key) DO UPDATE SET value = CAST(CAST(meta.value AS BIGINT) + 1 AS VARCHAR)", [GENERATION])


def generation(con: duckdb.DuckDBPyConnection) -> int:
    """The committed writes counted so far (0 before the first)."""
    rows = con.sql("select value from meta where key = ?", params=[GENERATION]).fetchall()
    return int(rows[0][0]) if rows else 0


def schema_version(con: duckdb.DuckDBPyConnection) -> int:
    """The newest migration applied to the database on con (0 for an empty database)."""
    if not con.sql("select 1 from information_schema.tables where table_name = 'meta'").fetchall():
        return 0
    rows = con.sql("select value from meta where key = 'schema_version'").fetchall()
    return int(rows[0][0]) if rows else 0


def migrate(con: duckdb.DuckDBPyConnection) -> int:
    """Apply the missing migrations in one transaction and set meta.schema_version; returns the version now in place."""
    version = schema_version(con)
    if version > max(MIGRATIONS):
        raise ValueError(f"the store is at schema {version}, newer than this code's {max(MIGRATIONS)}: update the code")
    pending = [n for n in sorted(MIGRATIONS) if n > version]
    if not pending:
        return version
    con.execute("BEGIN TRANSACTION")
    try:
        for n in pending:
            con.execute(MIGRATIONS[n].read_text(encoding="utf-8"))
        con.execute("INSERT INTO meta VALUES ('schema_version', ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value", [str(pending[-1])])
        con.execute("COMMIT")
    except BaseException:
        with suppress(duckdb.Error):  # a failed statement may have ended the transaction: keep the original error
            con.execute("ROLLBACK")
        raise
    return pending[-1]
