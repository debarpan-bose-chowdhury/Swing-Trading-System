"""The live event store: one SQLite file, <home>/portfolio.sqlite, never inside the repository or a OneDrive folder.

Tables: `events` (the append-only log, one hash chain over the whole file), `runs` (one row per command), `snapshots` (the
book's state after a run) and `meta` (schema version, and the chain's head so a deleted last row is caught too).

- One transaction per append: the events, the run row and the snapshot are written together or not at all.
- Append-only: the code never updates or deletes an event (a test greps for it) and triggers refuse it in the database too.
- Idempotent: an event whose key its portfolio already holds is skipped, so a rerun adds nothing twice.
- Hash chain: hash = sha256(prev_hash + canonical(event)), genesis prev "0"*64. A row edited or deleted by hand fails verify,
  and every append is refused (app.cli.Refused, exit 1) until verify passes again.
- WAL mode: one writer, many readers. The writer's run lock is the caller's (app.fileio.exclusive_lock); busy_timeout covers
  a reader's brief hold.
"""

import hashlib
import json
import os
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from app.cli import Refused
from app.fileio import replace as replace_file
from portfolio.core.events import Event, canonical, thawed, validate
from portfolio.core.ports import RunRecord, VerifyResult
from portfolio.store import replay

FILE = "portfolio.sqlite"
SCHEMA_VERSION = 1
GENESIS = "0" * 64
REPO = Path(__file__).resolve().parents[2]
_BUSY_MS = 10_000

_SCHEMA = (
    "CREATE TABLE meta (name TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE events (seq INTEGER PRIMARY KEY, portfolio TEXT NOT NULL, part TEXT NOT NULL, day TEXT NOT NULL,"
    " kind TEXT NOT NULL, key TEXT NOT NULL, payload TEXT NOT NULL, source TEXT NOT NULL, run_id TEXT NOT NULL,"
    " written_at TEXT NOT NULL, prev_hash TEXT NOT NULL, hash TEXT NOT NULL, UNIQUE (portfolio, key))",
    "CREATE TABLE runs (id TEXT PRIMARY KEY, command TEXT NOT NULL, started TEXT NOT NULL, finished TEXT NOT NULL,"
    " status TEXT NOT NULL, summary TEXT NOT NULL)",
    "CREATE TABLE snapshots (portfolio TEXT NOT NULL, day TEXT NOT NULL, seq INTEGER NOT NULL, state TEXT NOT NULL,"
    " hash TEXT NOT NULL, PRIMARY KEY (portfolio, seq))",
    "CREATE TRIGGER events_no_update BEFORE UPDATE ON events BEGIN SELECT RAISE(ABORT, 'events are append-only'); END",
    "CREATE TRIGGER events_no_delete BEFORE DELETE ON events BEGIN SELECT RAISE(ABORT, 'events are append-only'); END",
)


def check_home(home: Path) -> Path:
    """home resolved, or ValueError naming it: inside this repository (the repo is public) or under a OneDrive folder (a sync
    client can hold or roll back the database file mid-write)."""
    path = Path(home).expanduser().resolve()
    if (REPO / ".git").exists() and path.is_relative_to(REPO.resolve()):
        raise ValueError(f"the portfolio home must be outside the repository {REPO}: {path}")
    synced = [Path(v).resolve() for k, v in os.environ.items() if k.lower().startswith("onedrive") and v]
    if any("onedrive" in part.lower() for part in path.parts) or any(path.is_relative_to(s) for s in synced):
        raise ValueError(f"the portfolio home must be outside OneDrive (a sync client can lock or roll back the database): {path}")
    return path


def chain_hash(prev: str, e: Event) -> str:
    return hashlib.sha256((prev + canonical(e)).encode("utf-8")).hexdigest()


def _snapshot_hash(event_hash: str, text: str) -> str:
    return hashlib.sha256((event_hash + text).encode("utf-8")).hexdigest()


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class SqliteStore:
    def __init__(self, con: sqlite3.Connection, path: Path, readonly: bool):
        self._con, self.path, self.readonly = con, path, readonly

    @classmethod
    def open(cls, home: Path, readonly: bool = False) -> "SqliteStore":
        """The store at home (created, with its schema, unless readonly). ValueError for a home the check refuses or a file of
        another schema version."""
        home = check_home(home)
        path = home / FILE
        if readonly:
            if not path.exists():
                raise ValueError(f"no portfolio record at {path}: run python -m portfolio sync first")
            con = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, isolation_level=None)
        else:
            home.mkdir(parents=True, exist_ok=True)
            con = sqlite3.connect(path, isolation_level=None)
            con.execute("PRAGMA journal_mode=WAL")
        con.execute(f"PRAGMA busy_timeout={_BUSY_MS}")
        con.execute("PRAGMA foreign_keys=ON")
        store = cls(con, path, readonly)
        try:
            store._schema()
        except BaseException:
            con.close()
            raise
        return store

    def _schema(self) -> None:
        has_meta = self._con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone()
        if not has_meta:
            if self.readonly:
                raise ValueError(f"{self.path} has no portfolio schema")
            with self._tx():
                for sql in _SCHEMA:
                    self._con.execute(sql)
                self._con.execute("INSERT INTO meta (name, value) VALUES ('schema', ?), ('head', ?)", (str(SCHEMA_VERSION), _head(0, GENESIS)))
            return
        row = self._con.execute("SELECT value FROM meta WHERE name='schema'").fetchone()
        if row is None or row[0] != str(SCHEMA_VERSION):
            raise ValueError(f"{self.path}: schema version {row[0] if row else 'missing'}, this code reads {SCHEMA_VERSION}")

    def close(self) -> None:
        self._con.close()

    def __enter__(self) -> "SqliteStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def _tx(self):
        return _Transaction(self._con)

    # --- writing ---------------------------------------------------------------------------------------------------
    def append(self, events: Sequence[Event], run: RunRecord, snapshot: Mapping | None = None) -> list[Event]:
        if self.readonly:
            raise Refused(f"{self.path} is open read-only")
        stamped = [e if e.run_id else replace(e, run_id=run.id) for e in events]
        for e in stamped:
            validate(e)
        with self._tx():  # BEGIN IMMEDIATE: the check and the writes see one state
            result = self.verify()
            if not result.ok:
                raise Refused(f"{result}; nothing written: run python -m portfolio verify")
            added = self._insert(stamped)
            if self._con.execute("SELECT 1 FROM runs WHERE id=?", (run.id,)).fetchone():
                raise ValueError(f"run {run.id!r} is already recorded")
            self._con.execute("INSERT INTO runs (id, command, started, finished, status, summary) VALUES (?, ?, ?, ?, ?, ?)",
                              (run.id, run.command, run.started, run.finished, run.status, json.dumps(dict(run.summary), sort_keys=True)))
            if snapshot is not None:
                self._snapshot(snapshot)
        return added

    def _insert(self, events: list[Event]) -> list[Event]:
        seq, prev = self._head_row()
        added, seen = [], set()
        written = _now()
        for e in events:
            if (e.portfolio, e.key) in seen or self._con.execute("SELECT 1 FROM events WHERE portfolio=? AND key=?", (e.portfolio, e.key)).fetchone():
                continue
            seen.add((e.portfolio, e.key))
            seq += 1
            h = chain_hash(prev, e)
            self._con.execute(
                "INSERT INTO events (seq, portfolio, part, day, kind, key, payload, source, run_id, written_at, prev_hash, hash)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (seq, e.portfolio, e.part, e.day, e.kind, e.key, json.dumps(thawed(e.payload), sort_keys=True, separators=(",", ":"), allow_nan=False),
                 e.source, e.run_id, written, prev, h))
            prev = h
            added.append(e)
        self._con.execute("INSERT OR REPLACE INTO meta (name, value) VALUES ('head', ?)", (_head(seq, prev),))
        return added

    def _snapshot(self, snapshot: Mapping) -> None:
        state, day = snapshot["state"], snapshot["day"]
        portfolio = state["portfolio"]
        row = self._con.execute("SELECT seq, hash FROM events WHERE portfolio=? ORDER BY seq DESC LIMIT 1", (portfolio,)).fetchone()
        seq, event_hash = row if row else (0, GENESIS)
        text = replay.state_text(state)
        self._con.execute("INSERT OR REPLACE INTO snapshots (portfolio, day, seq, state, hash) VALUES (?, ?, ?, ?, ?)",
                          (portfolio, day, seq, text, _snapshot_hash(event_hash, text)))

    def _head_row(self) -> tuple[int, str]:
        row = self._con.execute("SELECT seq, hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()
        return row if row else (0, GENESIS)

    # --- reading ---------------------------------------------------------------------------------------------------
    def events(self, portfolio: str, after_seq: int = 0) -> Iterator[tuple[int, Event]]:
        rows = self._con.execute("SELECT seq, portfolio, part, day, kind, key, payload, source, run_id FROM events"
                                 " WHERE portfolio=? AND seq>? ORDER BY seq", (portfolio, after_seq)).fetchall()
        for seq, *fields in rows:
            yield seq, _event(fields)

    def latest_snapshot(self, portfolio: str) -> tuple[int, dict] | None:
        row = self._con.execute("SELECT seq, state FROM snapshots WHERE portfolio=? ORDER BY seq DESC LIMIT 1", (portfolio,)).fetchone()
        return (row[0], json.loads(row[1])) if row else None

    def runs(self, command: str | None = None) -> list[RunRecord]:
        sql = "SELECT id, command, started, finished, status, summary FROM runs"
        rows = self._con.execute(sql + " WHERE command=? ORDER BY started, id", (command,)) if command else self._con.execute(sql + " ORDER BY started, id")
        return [RunRecord(i, c, s, f, st, json.loads(summary)) for i, c, s, f, st, summary in rows.fetchall()]

    def portfolios(self) -> list[str]:
        return [r[0] for r in self._con.execute("SELECT DISTINCT portfolio FROM events UNION SELECT portfolio FROM snapshots ORDER BY 1")]

    # --- checking ----------------------------------------------------------------------------------------------------
    def verify(self) -> VerifyResult:
        """Walk the chain (each row's hash, its link to the row before, no gap in seq, the head in meta), check each snapshot's
        hash, then replay each portfolio and compare it with its snapshots. Stops at the first fault."""
        n_events = self._con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        n_snaps = self._con.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]

        def bad(seq: int, reason: str) -> VerifyResult:
            return VerifyResult(False, n_events, n_snaps, seq, reason)

        prev, last, hashes = GENESIS, 0, {0: GENESIS}
        for seq, *fields, prev_hash, h in self._con.execute(
                "SELECT seq, portfolio, part, day, kind, key, payload, source, run_id, prev_hash, hash FROM events ORDER BY seq"):
            if seq != last + 1:
                return bad(seq, f"seq {last + 1} is missing (a row was deleted)")
            if prev_hash != prev:
                return bad(seq, "its link to the row before does not match (a row before it was changed or deleted)")
            try:
                e = _event(fields)
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                return bad(seq, f"the row does not read as an event: {exc}")
            if chain_hash(prev, e) != h:
                return bad(seq, "the row was changed after it was written (its hash does not match)")
            prev, last, hashes[seq] = h, seq, h
        head = self._con.execute("SELECT value FROM meta WHERE name='head'").fetchone()
        if head is None or head[0] != _head(last, prev):
            return bad(0, f"the log ends at seq {last} but the record says {head[0] if head else 'nothing'} (the last rows were deleted)")
        snaps: dict[str, list[tuple[int, dict]]] = {}
        for portfolio, seq, text, h in self._con.execute("SELECT portfolio, seq, state, hash FROM snapshots ORDER BY portfolio, seq"):
            if seq not in hashes or _snapshot_hash(hashes[seq], text) != h:
                return bad(seq, f"the snapshot of {portfolio!r} at seq {seq} was changed or its event is gone")
            snaps.setdefault(portfolio, []).append((seq, json.loads(text)))
        for portfolio, found in snaps.items():
            mismatch = replay.first_mismatch(portfolio, self.events(portfolio), found)
            if mismatch:
                return bad(*mismatch)
        return VerifyResult(True, n_events, n_snaps)

    # --- backup ------------------------------------------------------------------------------------------------------
    def backup(self, dest: Path) -> None:
        """A consistent copy of the file at dest (SQLite's online backup), written beside it then moved in place."""
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".tmp")
        tmp.unlink(missing_ok=True)
        target = sqlite3.connect(tmp)
        try:
            self._con.backup(target)
        finally:
            target.close()
        replace_file(tmp, dest)


def _head(seq: int, h: str) -> str:
    return f"{seq}:{h}"


def _event(fields) -> Event:
    portfolio, part, day, kind, key, payload, source, run_id = fields
    return Event(portfolio, part, day, kind, key, json.loads(payload), source, run_id)


class _Transaction:
    """BEGIN IMMEDIATE ... COMMIT, or ROLLBACK on any exception (the connection is in autocommit mode)."""

    def __init__(self, con: sqlite3.Connection):
        self._con = con

    def __enter__(self) -> None:
        self._con.execute("BEGIN IMMEDIATE")

    def __exit__(self, exc_type, exc, tb) -> None:
        self._con.execute("ROLLBACK" if exc_type else "COMMIT")
