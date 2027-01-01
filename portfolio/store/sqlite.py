"""The live event store: one SQLite file, <home>/portfolio.sqlite, never inside the repository or a OneDrive folder.

Tables: `events` (the append-only log, one hash chain over the whole file), `runs` (one row per command), `snapshots` (the
book's state after a run) and `meta` (schema version, and the chain's head so a deleted last row is caught too).

- One transaction per append: the events, the run row and the snapshot are written together or not at all.
- Append-only: the code never updates or deletes an event (a test greps for it) and triggers refuse it in the database too.
- Idempotent: an event whose key its portfolio already holds is skipped, so a rerun adds nothing twice.
- Hash chain: hash = sha256(prev_hash + canonical(event)), genesis prev "0"*64; a snapshot's hash covers its state and the
  hash of the event at its seq. A row edited or deleted by hand fails verify, and every append is refused (portfolio.errors.Refused,
  exit 1) until verify passes again. A connection walks the whole chain on its first append and then only the rows after
  the last one it walked (that row is checked unchanged), and every append checks its new snapshot against a replay; `verify`
  walks everything and replays every portfolio against every snapshot. The chain is tamper evidence, not a lock: it does not cover written_at,
  the runs table or someone who rewrites every hash after an edit.
- WAL mode: one writer, many readers. The writer's run lock is the caller's (portfolio.files.exclusive_lock); busy_timeout covers
  a reader's brief hold.
"""

import hashlib
import json
import os
import sqlite3
from collections.abc import Iterator, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

from portfolio.core.events import Event, canonical, thawed, validate
from portfolio.core.ports import RunRecord, VerifyResult
from portfolio.errors import Refused
from portfolio.files import exclusive_lock
from portfolio.files import replace as replace_file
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


LOCK = "writer.lock"


def writer_lock(home: Path) -> AbstractContextManager[None]:
    """The one-writer lock of a home (portfolio.files.exclusive_lock on <home>/writer.lock): every command that appends takes it,
    so two writers never interleave; portfolio.errors.Busy (exit 2) while another holds it."""
    return exclusive_lock(check_home(home) / LOCK)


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
        self._checked = (0, GENESIS)  # (seq, hash) of the newest row this connection has walked the chain to

    @classmethod
    def open(cls, home: Path, readonly: bool = False) -> "SqliteStore":
        """The store at home (created, with its schema, unless readonly). ValueError for a home the check refuses, a file of
        another schema version, or a missing or empty one beside backups."""
        home = check_home(home)
        path = home / FILE
        if readonly:
            if not path.exists():
                copies = _backups(home)
                raise ValueError(f"no portfolio record at {path}: " + (f"the home has backups: put back the newest good file, {copies[-1]} "
                                 "(doc/portfolio/guide.md, `verify` fails)" if copies else "run python -m portfolio sync first"))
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
        if not self._has_meta():
            if copies := _backups(self.path.parent):  # a record a crash emptied, not a new one
                raise ValueError(f"{self.path} is empty, but the home has backups: put back the newest good file, {copies[-1]} "
                                 "(doc/portfolio/guide.md, `verify` fails)")
            if self.readonly:
                raise ValueError(f"{self.path} has no portfolio schema")
            with self._tx():
                if not self._has_meta():  # checked again under the write lock: two first opens at once make it once
                    for sql in _SCHEMA:
                        self._con.execute(sql)
                    self._con.execute("INSERT INTO meta (name, value) VALUES ('schema', ?), ('head', ?)", (str(SCHEMA_VERSION), _head(0, GENESIS)))
            return
        row = self._con.execute("SELECT value FROM meta WHERE name='schema'").fetchone()
        if row is None or row[0] != str(SCHEMA_VERSION):
            raise ValueError(f"{self.path}: schema version {row[0] if row else 'missing'}, this code reads {SCHEMA_VERSION}")

    def _has_meta(self) -> bool:
        return self._con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone() is not None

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
            result = self._chain(*self._checked)[0]
            if not result.ok:
                raise Refused(f"{result}; nothing written: run python -m portfolio verify")
            added = self._insert(stamped)
            if self._con.execute("SELECT 1 FROM runs WHERE id=?", (run.id,)).fetchone():
                raise ValueError(f"run {run.id!r} is already recorded")
            self._con.execute("INSERT INTO runs (id, command, started, finished, status, summary) VALUES (?, ?, ?, ?, ?, ?)",
                              (run.id, run.command, run.started, run.finished, run.status, json.dumps(dict(run.summary), sort_keys=True)))
            if snapshot is not None:
                replay.check_snapshot(self, snapshot["state"]["portfolio"], snapshot["state"])
                self._snapshot(snapshot)
        self._checked = self._head_row()
        return added

    def _insert(self, events: list[Event]) -> list[Event]:
        seq, prev = self._head_row()
        added, seen = [], {}
        written = _now()
        for e in events:
            if (e.portfolio, e.key) in seen:
                replay.same_or_refuse(seen[e.portfolio, e.key], e)
                continue
            row = self._con.execute("SELECT portfolio, part, day, kind, key, payload, source, run_id FROM events WHERE portfolio=? AND key=?",
                                    (e.portfolio, e.key)).fetchone()
            if row:
                replay.same_or_refuse(_event(row), e)
                continue
            seen[e.portfolio, e.key] = e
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

    # --- checking ----------------------------------------------------------------------------------------------------
    def verify(self) -> VerifyResult:
        """Walk the chain (each row's hash, its link to the row before, no gap in seq, the head in meta), check each snapshot's
        hash, then replay each portfolio and compare it with its snapshots. Stops at the first fault. Reads one consistent
        state (a read transaction), so a writer committing meanwhile is never taken for a deleted row."""
        own = not self._con.in_transaction
        if own:
            self._con.execute("BEGIN")
        try:
            result, snaps = self._chain()
            if result.ok:
                for portfolio, found in snaps.items():
                    mismatch = replay.first_mismatch(portfolio, self.events(portfolio), [(seq, json.loads(text)) for seq, text in found])
                    if mismatch:
                        return VerifyResult(False, result.events, result.snapshots, *mismatch)
            return result
        finally:
            if own:
                self._con.execute("COMMIT")

    def _chain(self, after: int = 0, after_hash: str = GENESIS) -> tuple[VerifyResult, dict[str, list[tuple[int, str]]]]:
        """The chain and snapshot-hash checks of verify, without the replay, and the snapshot texts by portfolio, oldest first.
        From a row already walked (after, after_hash), only the rows and snapshots after it are walked, once that row is seen
        unchanged: an append walks the whole chain once per connection, not once per append."""
        n_events = self._con.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        n_snaps = self._con.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0]
        snaps: dict[str, list[tuple[int, str]]] = {}

        def bad(seq: int, reason: str):
            return VerifyResult(False, n_events, n_snaps, seq, reason), snaps

        if after:
            row = self._con.execute("SELECT portfolio, part, day, kind, key, payload, source, run_id, prev_hash, hash FROM events WHERE seq=?",
                                    (after,)).fetchone()
            try:
                same = row is not None and row[-1] == after_hash and chain_hash(row[-2], _event(row[:-2])) == after_hash
            except (ValueError, TypeError, json.JSONDecodeError):
                same = False
            if not same:
                return self._chain()  # the row walked before has changed: walk from the start to name the first bad seq
        prev, last, hashes = after_hash, after, {after: after_hash, 0: GENESIS}
        for seq, *fields, prev_hash, h in self._con.execute(
                "SELECT seq, portfolio, part, day, kind, key, payload, source, run_id, prev_hash, hash FROM events WHERE seq>? ORDER BY seq", (after,)):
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
        for portfolio, seq, text, h in self._con.execute("SELECT portfolio, seq, state, hash FROM snapshots WHERE seq>=? ORDER BY portfolio, seq",
                                                         (after,)):
            event_hash = hashes.get(seq) or self._event_hash(seq)
            if event_hash is None or _snapshot_hash(event_hash, text) != h:
                return bad(seq, f"the snapshot of {portfolio!r} at seq {seq} was changed or its event is gone")
            snaps.setdefault(portfolio, []).append((seq, text))
        return VerifyResult(True, n_events, n_snaps), snaps

    def _event_hash(self, seq: int) -> str | None:
        row = self._con.execute("SELECT hash FROM events WHERE seq=?", (seq,)).fetchone()
        return row[0] if row else None

    # --- backup ------------------------------------------------------------------------------------------------------
    def backup(self, dest: Path) -> None:
        """A consistent copy of the file at dest (SQLite's online backup), written beside it then moved in place. OSError when it can't be
        written (a full disk); nothing half written stays."""
        dest = check_home(Path(dest).parent) / Path(dest).name
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".tmp")
        tmp.unlink(missing_ok=True)
        target = sqlite3.connect(tmp)
        try:
            self._con.backup(target)
        except sqlite3.Error as e:
            target.close()
            tmp.unlink(missing_ok=True)
            raise OSError(f"{dest}: the backup was not written ({e})") from e
        finally:
            target.close()
        replace_file(tmp, dest)


def _backups(home: Path) -> list[Path]:
    return sorted((home / "backups").glob("portfolio_*.sqlite"))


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
        if exc_type is None:
            try:
                self._con.execute("COMMIT")
                return
            except BaseException:
                if self._con.in_transaction:
                    self._con.execute("ROLLBACK")
                raise
        if self._con.in_transaction:  # SQLite may already have rolled back (disk full, I/O error): keep the real error
            self._con.execute("ROLLBACK")
