"""The risk manager's record: one SQLite file, <RISK_HOME>/risk.sqlite, never inside the repository or a OneDrive folder.

Tables: `schema_version` (one row), `accepted` (every accepted account.json with the values files it named, numbered from 1),
`reviews` (one row per portfolio, session and run: the review as JSON) and `heads` (after every write, the table's newest row
number and hash, numbered from 1, so a deleted last row is caught too).

- Append-only: no code under risk/ updates or deletes (tests/risk/test_store.py greps every .py file for it) and triggers refuse
  an update or a delete in the database too.
- Hash chain per table: row_hash = sha256(prev_hash + canonical(row)), the first row's prev_hash "0"*64; canonical(row) is the
  row's other columns as compact JSON. An accepted row's sha256 is files_hash() of its own texts. verify() reports a row that
  does not match its hash or link, a gap in a table's numbers or in the heads, a head that does not match its row, and a missing
  or changed trigger; every write is refused (Refused, exit 1) until the file verifies again.
- What this proves: tamper evidence inside this one file, against a hand edit or a deleted row. It is not proof against someone
  who rewrites the file whole (every hash, head and trigger recomputed): that file verifies. The outside anchor is the live
  signal file, which carries the accepted version number and its sha256 (Task 9), so a rewritten record no longer matches the
  signal files already written.
- One writer at a time: each write is one BEGIN IMMEDIATE transaction (the check and the insert see one state); readers open
  the file read-only (mode=ro), which creates nothing. A file sqlite cannot open (not a database, locked past the busy timeout,
  a hot journal a read-only open cannot roll back) is Refused naming the file and sqlite's message. verify() also runs sqlite's own
  integrity check: a journal left beside a file copied over the record can damage its index while every row still hashes.
"""

import hashlib
import json
import os
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from types import MappingProxyType

from risk.core.account import parse_account, parse_values
from risk.errors import Refused

FILE = "risk.sqlite"
BACKUPS = "backups"  # <RISK_HOME>/backups/risk_<day>.sqlite after each accept and review, kept BACKUP_DAYS (the newest always)
BACKUP_DAYS = 30
SCHEMA_VERSION = 1
GENESIS = "0" * 64
REPO = Path(__file__).resolve().parents[2]
VARIABLE = "RISK_HOME"
_BUSY_MS = 10_000
_TABLES = ("accepted", "reviews", "heads", "schema_version")

_SCHEMA = (
    "CREATE TABLE schema_version (version INTEGER NOT NULL)",
    "CREATE TABLE accepted (version_no INTEGER PRIMARY KEY, sha256 TEXT NOT NULL, account_text TEXT NOT NULL,"
    " values_json TEXT NOT NULL, accepted_at TEXT NOT NULL, prev_hash TEXT NOT NULL, row_hash TEXT NOT NULL)",
    "CREATE TABLE reviews (seq INTEGER PRIMARY KEY, portfolio TEXT NOT NULL, asof TEXT NOT NULL, run_id TEXT NOT NULL,"
    " review_json TEXT NOT NULL, prev_hash TEXT NOT NULL, row_hash TEXT NOT NULL, UNIQUE (portfolio, asof, run_id))",
    "CREATE TABLE heads (seq INTEGER PRIMARY KEY, tbl TEXT NOT NULL, row_no INTEGER NOT NULL, row_hash TEXT NOT NULL)",
    *(f"CREATE TRIGGER {t}_no_{op} BEFORE {op.upper()} ON {t} BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END"
      for op in ("update", "delete") for t in _TABLES),
)
_TRIGGERS = {sql.split()[2]: sql for sql in _SCHEMA if sql.startswith("CREATE TRIGGER")}  # name -> the SQL the file must hold
_ONEDRIVE = re.compile(r"onedrive( - .*)?", re.I)


@dataclass(frozen=True)
class AcceptedVersion:
    """One accepted version: its number (from 1), the sha256 of its files (files_hash), account.json's text, each values file's
    text by its path in account.json, and when it was accepted (ISO 8601)."""

    version_no: int
    sha256: str
    account_text: str
    values: Mapping[str, str]
    accepted_at: str


CODE = "code:"  # a strategy's fingerprint among an accepted version's entries (risk.home keeps the rule)
_SHA256 = re.compile(r"^[0-9a-f]{64}$")


def check_home(home: Path | str, repo: Path = REPO, env: Mapping[str, str] | None = None) -> Path:
    """home resolved, or Refused naming RISK_HOME and the path: relative; under a OneDrive folder (a path part named OneDrive or
    "OneDrive - <org>", or under a folder an OneDrive* variable names: a sync client can lock or roll back the file mid-write);
    inside the repository (the repo is public)."""
    text = str(home)
    env = os.environ if env is None else env
    if any(_ONEDRIVE.fullmatch(part.strip()) for part in re.split(r"[\\/]", text)):
        raise Refused(f"{VARIABLE} must be outside OneDrive (a sync client can lock or roll back the file mid-write): {text}")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise Refused(f"{VARIABLE} must be an absolute path: {text}")
    path = path.resolve()
    synced = [Path(v).expanduser().resolve() for k, v in env.items() if k.lower().startswith("onedrive") and v.strip()]
    if any(_ONEDRIVE.fullmatch(part) for part in path.parts) or any(path.is_relative_to(s) for s in synced):
        raise Refused(f"{VARIABLE} must be outside OneDrive (a sync client can lock or roll back the file mid-write): {text}")
    if path.is_relative_to(Path(repo).resolve()):
        raise Refused(f"{VARIABLE} must be outside the repository {repo} (it is public): {text}")
    return path


def files_hash(account_text: str, values: Mapping[str, str]) -> str:
    """sha256 over account.json's text and each values file's path and text, sorted by path, as one JSON array (unambiguous)."""
    doc = [account_text, [[path, values[path]] for path in sorted(values)]]
    return hashlib.sha256(json.dumps(doc, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _canonical(row: Mapping[str, object]) -> str:
    return json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _row_hash(prev: str, row: Mapping[str, object]) -> str:
    return hashlib.sha256((prev + _canonical(row)).encode("utf-8")).hexdigest()


def _no_constant(name: str) -> None:
    raise ValueError(f"{name} is no JSON number")


class RiskStore:
    """risk.sqlite at a home: accepted versions and reviews, append-only under a hash chain per table."""

    def __init__(self, con: sqlite3.Connection, path: Path, readonly: bool) -> None:
        self._con, self.path, self.readonly = con, path, readonly

    @staticmethod
    def newest_backup(home: Path) -> Path | None:
        """The newest backup that holds anything (a full disk could leave an empty file there before backups were moved in place)."""
        return max((p for p in (Path(home) / BACKUPS).glob("risk_*.sqlite") if p.stat().st_size), default=None)

    @staticmethod
    def exists(home: Path) -> bool:
        """Whether home holds a risk.sqlite."""
        return (Path(home) / FILE).is_file()

    @classmethod
    def open(cls, home: Path, readonly: bool = True) -> "RiskStore":
        """The store at home: read-only by default (Refused when there is none yet), or for writing (created with its schema).
        Refused for a home check_home refuses or a file of another schema version. A read-only open that meets a hot journal
        (a writer killed mid-commit) opens once for writing, which rolls the unfinished commit back, and tries again."""
        try:
            return cls._open(home, readonly)
        except Refused:  # any refusal: when it is not the journal, the write open below is refused the same way and that is raised
            journal = check_home(home) / f"{FILE}-journal"
            if not (readonly and journal.exists()):
                raise
        # a writer killed mid-commit left a hot journal, which only a read-write open rolls back (sqlite does it on first read)
        with cls._open(home, readonly=False):
            pass
        return cls._open(home, readonly)

    @classmethod
    def _open(cls, home: Path, readonly: bool) -> "RiskStore":
        home = check_home(home)
        path = home / FILE
        if readonly and not path.is_file():
            copy = cls.newest_backup(home)
            raise Refused(f"no risk record at {path}: " + (f"the home has backups: put back the newest, {copy} (python -m risk verify says how)"
                          if copy else "nothing accepted yet, run python -m risk accept"))
        if not readonly:
            home.mkdir(mode=0o700, parents=True, exist_ok=True)
        new = not path.exists()
        con = None
        try:
            if readonly:
                con = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, isolation_level=None)
            else:
                con = sqlite3.connect(path, isolation_level=None)
                if new:
                    os.chmod(path, 0o600)  # it holds every accepted account and review: owner only (no effect on Windows)
            con.execute(f"PRAGMA busy_timeout={_BUSY_MS}")
            store = cls(con, path, readonly)
            store._schema()
        except sqlite3.Error as exc:
            if con is not None:
                con.close()
            raise Refused(f"{path}: sqlite cannot open it ({exc}); nothing read or written: run python -m risk verify once it opens") from None
        except BaseException:
            if con is not None:
                con.close()
            raise
        return store

    def _schema(self) -> None:
        if not self._has_schema():
            if self.readonly:
                raise Refused(f"{self.path} has no risk schema")
            with _Transaction(self._con):
                if not self._has_schema():  # checked again under the write lock: two first opens at once make it once
                    for sql in _SCHEMA:
                        self._con.execute(sql)
                    self._con.execute("INSERT INTO schema_version (version) VALUES (?)", (SCHEMA_VERSION,))
            return
        rows = self._con.execute("SELECT version FROM schema_version").fetchall()
        if rows != [(SCHEMA_VERSION,)]:
            found = ", ".join(str(r[0]) for r in rows) or "missing"
            raise Refused(f"{self.path}: schema version {found}, this code reads {SCHEMA_VERSION}")

    def _has_schema(self) -> bool:
        return self._con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='schema_version'").fetchone() is not None

    def close(self) -> None:
        self._con.close()

    def __enter__(self) -> "RiskStore":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # --- reading ---------------------------------------------------------------------------------------------------------
    def accepted(self) -> AcceptedVersion | None:
        """The last accepted version, or None before the first accept."""
        row = self._con.execute("SELECT version_no, sha256, account_text, values_json, accepted_at FROM accepted"
                                " ORDER BY version_no DESC LIMIT 1").fetchone()
        return None if row is None else _version(row)

    def verified_accepted(self) -> tuple[list[str], AcceptedVersion | None]:
        """verify() and accepted() in one read transaction: the version handed back is one the check saw (an accept between the
        two reads is never handed back unverified)."""
        self._con.execute("BEGIN")
        try:
            return self.verify(), self.accepted()
        finally:
            if self._con.in_transaction:
                self._con.execute("ROLLBACK")  # nothing was written: ending the read

    def verify(self) -> list[str]:
        """The record's problems, one line each (none when it verifies): a row whose hash or link does not match, version numbers
        that do not run 1, 2, 3, an accepted row whose files hash is not its texts', a table whose last row is not the last head
        written (a row deleted from the end), a gap in the heads or in one table's heads, a head that does not match its row, and
        a trigger missing or not the one the schema creates; and a file sqlite itself finds damaged."""
        problems: list[str] = []
        whole = self._con.execute("PRAGMA integrity_check(1)").fetchone()[0]
        if whole != "ok":
            problems.append(f"the file is damaged ({whole})")
        rows = {"accepted": self._walk_accepted(problems), "reviews": self._walk_reviews(problems)}
        self._check_heads(rows, problems)
        self._check_triggers(problems)
        return problems

    def _check_heads(self, rows: Mapping[str, dict[int, str]], problems: list[str]) -> None:
        last_head: dict[str, tuple[int, str]] = {}
        expected = 1
        for seq, table, row_no, row_hash in self._con.execute("SELECT seq, tbl, row_no, row_hash FROM heads ORDER BY seq"):
            if seq != expected:
                problems.append(f"heads: expected head {expected}, found {seq}: a head was deleted")
            before = last_head.get(table, (0, GENESIS))[0]
            if table in rows and row_no != before + 1:
                problems.append(f"heads: {table} row {row_no} follows row {before}: a head was deleted")
            if table not in rows:
                problems.append(f"heads: head {seq} names no table of the record ({table})")
            elif row_no in rows[table] and rows[table][row_no] != row_hash:
                problems.append(f"heads: head {seq} ({table} row {row_no}) does not match the row's hash")
            last_head[table] = (row_no, row_hash)
            expected = seq + 1
        for table, chain in rows.items():
            last_row = max(chain, default=0)
            row_no, row_hash = last_head.get(table, (0, GENESIS))
            if (row_no, row_hash) != (last_row, chain.get(last_row, GENESIS)):
                problems.append(f"{table}: the last row is {last_row}, the last write recorded {row_no}: rows were deleted or added by hand")

    def _check_triggers(self, problems: list[str]) -> None:
        found = dict(self._con.execute("SELECT name, sql FROM sqlite_master WHERE type='trigger'").fetchall())
        for name, sql in _TRIGGERS.items():
            if name not in found:
                problems.append(f"trigger {name} is missing: the file was edited by hand")
            elif found[name] != sql:
                problems.append(f"trigger {name} is not the one the schema creates: the file was edited by hand")

    def _walk_accepted(self, problems: list[str]) -> dict[int, str]:
        prev, expected, chain = GENESIS, 1, {}
        for row in self._con.execute("SELECT version_no, sha256, account_text, values_json, accepted_at, prev_hash, row_hash"
                                     " FROM accepted ORDER BY version_no"):
            no, sha, text, values_json, at, prev_hash, row_hash = row
            where = f"accepted version {no}"
            if no != expected:
                problems.append(f"{where}: expected version {expected}: a version was deleted")
            if prev_hash != prev or row_hash != _row_hash(prev_hash, _accepted_row(no, sha, text, values_json, at)):
                problems.append(f"{where}: the row does not match its hash: edited by hand")
            else:
                try:
                    if files_hash(text, json.loads(values_json)) != sha:
                        problems.append(f"{where}: the files hash does not match its texts")
                except (ValueError, TypeError, AttributeError):
                    problems.append(f"{where}: its values do not read")
            prev, expected, chain[no] = row_hash, no + 1, row_hash
        return chain

    def _walk_reviews(self, problems: list[str]) -> dict[int, str]:
        prev, last, chain = GENESIS, 0, {}
        for seq, portfolio, asof, run_id, review_json, prev_hash, row_hash in self._con.execute(
                "SELECT seq, portfolio, asof, run_id, review_json, prev_hash, row_hash FROM reviews ORDER BY seq"):
            if seq != last + 1:
                problems.append(f"review {seq}: expected review {last + 1}: a review was deleted")
            if prev_hash != prev or row_hash != _row_hash(prev_hash, _review_row(seq, portfolio, asof, run_id, review_json)):
                problems.append(f"review {seq} ({portfolio} {asof}): the row does not match its hash: edited by hand")
            prev, last, chain[seq] = row_hash, seq, row_hash
        return chain

    # --- writing ---------------------------------------------------------------------------------------------------------
    def accept(self, account_text: str, values_texts: Mapping[str, str], now: datetime, *, expected_version: int | None) -> AcceptedVersion:
        """Records account_text and its values files as the next accepted version, or returns the last one when its files are the
        same. expected_version is the last version the caller showed the owner the change against (None: nothing accepted).
        Raises AccountError when account_text does not parse; Refused when values_texts are not exactly the values files the
        account names or one is not one JSON object, when another version was accepted since expected_version, or when the store
        is read-only or does not verify. Nothing is recorded when it raises."""
        account = parse_account(account_text)
        values = dict(values_texts)
        codes = {k: v for k, v in values.items() if k.startswith(CODE)}  # each strategy's fingerprint (risk.home: the code lock)
        strategies = {f"{CODE}{name}" for name in account.strategies}
        stray = sorted(set(codes) - strategies)
        bad = sorted(k for k, v in codes.items() if not (isinstance(v, str) and _SHA256.fullmatch(v)))
        if stray or bad:
            parts = ([f"for strategies account.json does not name: {', '.join(stray)}"] if stray else []) + (
                [f"not a sha256: {', '.join(bad)}"] if bad else [])
            raise Refused(f"accept: code fingerprints {'; '.join(parts)}; nothing recorded")
        named = set(account.values_files)
        files = set(values) - set(codes)
        missing, extra = sorted(named - files), sorted(files - named)
        if missing or extra:
            parts = ([f"missing {', '.join(missing)}"] if missing else []) + ([f"not named by account.json: {', '.join(extra)}"] if extra else [])
            raise Refused(f"accept: the values files are not the ones account.json names ({'; '.join(parts)}); nothing recorded")
        for path in sorted(files):
            try:
                parse_values(values[path], path)
            except ValueError as exc:
                raise Refused(f"accept: {exc}; nothing recorded") from None
        sha = files_hash(account_text, values)
        with self._writing():
            last = self.accepted()
            last_no = last.version_no if last else None
            if last_no != expected_version:
                now_in = f"accepted version {last_no} was recorded since" if last_no else "nothing is accepted, yet"
                raise Refused(f"accept: {now_in} the change was shown against version {expected_version or 0}; nothing recorded:"
                              " run python -m risk accept again to see the change")
            if last is not None and last.sha256 == sha:
                return last
            no, prev = (last.version_no, self._last_hash("accepted")) if last else (0, GENESIS)
            no += 1
            values_json = json.dumps(values, ensure_ascii=False, sort_keys=True)
            at = now.isoformat(timespec="seconds")
            row_hash = _row_hash(prev, _accepted_row(no, sha, account_text, values_json, at))
            self._con.execute("INSERT INTO accepted (version_no, sha256, account_text, values_json, accepted_at, prev_hash, row_hash)"
                              " VALUES (?, ?, ?, ?, ?, ?, ?)", (no, sha, account_text, values_json, at, prev, row_hash))
            self._con.execute("INSERT INTO heads (tbl, row_no, row_hash) VALUES ('accepted', ?, ?)", (no, row_hash))
        return AcceptedVersion(no, sha, account_text, MappingProxyType(values), at)

    def backup(self, today: str) -> Path:
        """A consistent copy of the record at <home>/backups/risk_<today>.sqlite (SQLite's online backup, owner-only), written beside it
        then moved in place, so one that fails (a full disk) leaves the old copies as they were; then copies older than BACKUP_DAYS
        removed, the newest always kept. Returns the copy's path."""
        folder = self.path.parent / BACKUPS
        folder.mkdir(mode=0o700, exist_ok=True)
        dest = folder / f"risk_{today}.sqlite"
        tmp = dest.with_name(dest.name + ".tmp")
        tmp.unlink(missing_ok=True)
        target = sqlite3.connect(tmp)
        try:
            os.chmod(tmp, 0o600)
            self._con.backup(target)
        except BaseException:
            target.close()
            tmp.unlink(missing_ok=True)
            raise
        target.close()
        os.replace(tmp, dest)
        keep = (datetime.fromisoformat(today) - timedelta(days=BACKUP_DAYS)).date().isoformat()
        for old in sorted(folder.glob("risk_*.sqlite"))[:-1]:
            if old.stem.removeprefix("risk_") < keep:
                old.unlink()
        return dest

    def record_review(self, portfolio: str, asof: str, run_id: str, review_json: str) -> None:
        """Appends one portfolio's review of one session in one run. The same review again adds nothing; a different one for the
        same portfolio, session and run is Refused. ValueError when review_json is not a JSON object."""
        try:
            doc = json.loads(review_json, parse_constant=_no_constant)
        except ValueError as exc:
            raise ValueError(f"review of {portfolio} {asof}: not valid JSON ({exc})") from None
        if not isinstance(doc, dict):
            raise ValueError(f"review of {portfolio} {asof}: must be a JSON object")
        with self._writing():
            row = self._con.execute("SELECT review_json FROM reviews WHERE portfolio=? AND asof=? AND run_id=?",
                                    (portfolio, asof, run_id)).fetchone()
            if row is not None:
                if row[0] == review_json:
                    return
                raise Refused(f"review of {portfolio} {asof} in run {run_id} is already recorded with other content")
            seq = (self._con.execute("SELECT max(seq) FROM reviews").fetchone()[0] or 0) + 1
            prev = self._last_hash("reviews")
            row_hash = _row_hash(prev, _review_row(seq, portfolio, asof, run_id, review_json))
            self._con.execute("INSERT INTO reviews (seq, portfolio, asof, run_id, review_json, prev_hash, row_hash) VALUES (?, ?, ?, ?, ?, ?, ?)",
                              (seq, portfolio, asof, run_id, review_json, prev, row_hash))
            self._con.execute("INSERT INTO heads (tbl, row_no, row_hash) VALUES ('reviews', ?, ?)", (seq, row_hash))

    def _writing(self) -> "_Transaction":
        """A write transaction, Refused when the store is read-only or does not verify (checked inside it)."""
        if self.readonly:
            raise Refused(f"{self.path} is open read-only")
        return _Transaction(self._con, check=self)

    def _last_hash(self, table: str) -> str:
        key = "version_no" if table == "accepted" else "seq"
        row = self._con.execute(f"SELECT row_hash FROM {table} ORDER BY {key} DESC LIMIT 1").fetchone()  # noqa: S608 - table is ours
        return row[0] if row else GENESIS


def _accepted_row(no: int, sha: str, text: str, values_json: str, at: str) -> dict[str, object]:
    return {"version_no": no, "sha256": sha, "account_text": text, "values_json": values_json, "accepted_at": at}


def _review_row(seq: int, portfolio: str, asof: str, run_id: str, review_json: str) -> dict[str, object]:
    return {"seq": seq, "portfolio": portfolio, "asof": asof, "run_id": run_id, "review_json": review_json}


def _version(row: tuple) -> AcceptedVersion:
    no, sha, text, values_json, at = row
    return AcceptedVersion(no, sha, text, MappingProxyType(json.loads(values_json)), at)


class _Transaction:
    """BEGIN IMMEDIATE ... COMMIT, or ROLLBACK on an error; with check, the store must verify first (inside the transaction)."""

    def __init__(self, con: sqlite3.Connection, check: RiskStore | None = None) -> None:
        self._con, self._check = con, check

    def __enter__(self) -> None:
        self._con.execute("BEGIN IMMEDIATE")
        if self._check is not None:
            problems = self._check.verify()
            if problems:
                self._con.execute("ROLLBACK")
                raise Refused(f"{self._check.path} does not verify ({problems[0]}); nothing written: run python -m risk verify")

    def __exit__(self, kind: object, *exc: object) -> None:
        if not kind:
            try:
                self._con.execute("COMMIT")
                return
            except BaseException:
                self._undo()
                raise
        self._undo()

    def _undo(self) -> None:
        if self._con.in_transaction:  # sqlite may already have rolled back (disk full, I/O error): keep the real error
            self._con.execute("ROLLBACK")
