"""Numbered schema migrations. Migration 1 is schema.sql; once shipped, a change adds the next number and never edits an applied one."""

from contextlib import suppress
from pathlib import Path

import duckdb

SCHEMA = Path(__file__).with_name("schema.sql")
MIGRATIONS: dict[int, Path] = {1: SCHEMA}


def schema_version(con: duckdb.DuckDBPyConnection) -> int:
    """The newest migration applied to the database on con (0 for an empty database)."""
    if not con.sql("select 1 from information_schema.tables where table_name = 'meta'").fetchall():
        return 0
    rows = con.sql("select value from meta where key = 'schema_version'").fetchall()
    return int(rows[0][0]) if rows else 0


def migrate(con: duckdb.DuckDBPyConnection) -> int:
    """Apply the missing migrations in one transaction and set meta.schema_version; returns the version now in place."""
    version = schema_version(con)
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
