"""The DuckDB store, the only code that knows DuckDB: one file, <home>/marketdata.duckdb, never inside the repository.

Symbols in, ids inside: writers take frames keyed by symbol (BAR_COLS, CAP_COLS, SURV_COLS) of one kind (equity by default; an index
and a stock may share a symbol) and map each row's symbol to its instrument_id; reads take ids and return both instrument_id and the
current symbol. Dates are ISO text in and out; prices come back float64 and volume int64.

Symbols to ids. An instrument with an ISIN is found by its ISIN first (a new symbol under a known ISIN is a rename), and a stored
instrument of another issuer (the first seven characters of the ISIN) is never reused for it, so a retired symbol that NSE hands to a
new company gets a new id; where the day files carry no ISIN (before about 2011) the same is told by date: an instrument listed, else
written, on or after the day a link moved its symbol away is a new company. A face-value split keeps the security (issuer and
security type, the first nine characters: INE009A01013 -> INE009A01021) and the id; another security of the same issuer under the
same symbol (rights entitlements, type 20) is refused. A fund's units (INF) are one security per fund house under a symbol: a
scheme's ISIN changes on a merger while its symbol stays (_same_security); units of another fund house under the symbol get a new
id and an issue "fund_house_changed".
Rows resolve by date: a link old -> new on day L sends rows of the old symbol dated before L to new's instrument, and rows dated on
or after L to the instrument that now holds the old symbol, if one does. Two instruments holding one symbol split its rows: the
earlier (by listing; a delisted one whose listing is unknown comes first; else by the day the store first saw it,
instruments.first_seen) takes it from the start, the later from its listing, else its first_seen. A link is judged when add_links
stores it, and again when upsert_instruments stores a new instrument on a side of it that no instrument held before; a link judged
to join two securities is refused: kept but never used to resolve a symbol.

Connections. DuckDB allows one read-write connection per file, and while it is open no other process may open the file (on Windows a
read-write connection blocks every other open). So a writing Store opens its read-write connection only inside write() (and briefly
in migrate(), start_run() and finish_run()), after taking the WriterLock, and closes it when the write ends. hold() keeps the lock across the
writes of a whole run. A read-only Store keeps its connection until close(): a long-lived reader blocks writers (on Windows
completely), so close it, or use the Store as a context manager, as soon as the reads are done. A reader that lives long (the read
API) closes it at once and reads inside session(): one read-only connection, one snapshot, held for the session only (seconds, not
hours), so a writer opens the file between sessions. Opening (either way) retries with bounded backoff while the file is locked (a
reader that meets a write waits for it), then raises Busy. Every committed write moves the store's generation in its own transaction
(generation()), so a reader caching what it read knows when to drop it. A Store and its connection are for one thread.
"""

import logging
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

import duckdb
import numpy as np
import pandas as pd

from marketdata.core.calendar import IST, STATUSES
from marketdata.core.links import ISIN_SOURCE, combine, resolve, taken_back
from marketdata.core.models import BAR_COLS, CAP_COLS, KINDS, SURV_COLS, TRI_COLS, Action, Instrument, check_iso, check_kind, day_before, need_columns
from marketdata.core.names import kept_links
from marketdata.core.universe import FUND_ISIN
from marketdata.errors import Busy
from marketdata.storage import migrations
from marketdata.storage.lock import WriterLock

DB_NAME = "marketdata.duckdb"
REPO = Path(__file__).resolve().parents[2]
TEXT_MAX = 500  # longest error or detail text kept in runs, calls and issues
FIRST_WAIT, LONGEST_WAIT = 0.05, 2.0  # seconds between open attempts: doubling from the first, capped at the longest
RUN_STATUSES = ("ok", "failed", "partial", "behind")
RUN_KINDS = ("run", "maintenance")  # an update or backfill; a write by hand (import-tri, clear-refusal), never "the last run"
ENDED_UNFINISHED = "ended without finishing (crash or power cut)"  # a run whose mark the next run closes (start_run)
MARK = "mark."  # meta keys of the run marks (Store.mark, Writer.set_mark)
UNDERLYING_KINDS = ("index", "equity", "future")

LAST_SESSION = {  # dataset -> (table, the date column, a fixed condition or None)
    "bars": ("bars b JOIN instruments i USING (instrument_id)", "b.date", "i.kind = 'equity'"),  # the whole stock market
    "caps": ("market_caps", "date", None),
    "surveillance": ("surveillance", "date", None),
    "tri": ("tri", "date", None),
    "calendar": ("calendar", "date", None),
}
# The tables a merge of two ids moves: (key columns besides instrument_id, value columns).
KEYED_TABLES = {
    "bars": (("date",), ("open", "high", "low", "close", "prev_close", "volume", "value", "open_interest", "source", "first_seen")),
    "actions": (("ex_date", "kind"), ("ratio", "amount", "source", "first_seen")),
    "market_caps": (("date",), ("market_cap", "source")),
    "surveillance": (("date", "list"), ("stage", "source")),
}
INSTRUMENT_ATTRS = (
    "kind",
    "segment",
    "symbol",
    "underlying_id",
    "expiry",
    "strike",
    "option_type",
    "lot_size",
    "tick_size",
    "isin",
    "series",
    "name",
    "delisted",
)
ROW_FIELDS = ("instrument_id", *INSTRUMENT_ATTRS, "listed", "first_seen")

log = logging.getLogger("marketdata.storage")

# The connections this process has open, by database path: [read-write, read-only]. DuckDB refuses, in one process, a connection
# whose read_only differs from one already open ("different configuration"); only then is that error a lock worth waiting out.
_OPEN: dict[str, list[int]] = {}
_OPEN_GUARD = threading.Lock()


def inside_repo(home: Path) -> bool:
    """Whether home is inside this git repository, where no market data home may be (the store refuses it; the run log skips it)."""
    return (REPO / ".git").exists() and Path(home).expanduser().resolve().is_relative_to(REPO.resolve())


def _count(path: str, read_only: bool, delta: int) -> None:
    with _OPEN_GUARD:
        counts = _OPEN.setdefault(path, [0, 0])
        counts[int(read_only)] = max(0, counts[int(read_only)] + delta)


def _open_here(path: str, read_only: bool) -> bool:
    with _OPEN_GUARD:
        return _OPEN.get(path, [0, 0])[int(read_only)] > 0


def _retryable(exc: Exception, path: str, read_only: bool) -> bool:
    """True when opening failed only because another connection holds the file: another process's lock, or (in this process) an
    open connection of the other read_only mode."""
    text = str(exc).lower()
    if any(s in text for s in ("could not set lock", "conflicting lock", "being used by another process")):
        return True
    return "different configuration" in text and _open_here(path, not read_only)


def _where(*conds: tuple[str, object]) -> tuple[str, list]:
    """A WHERE clause of the conditions whose value isn't None, and their parameters."""
    used = [(c, v) for c, v in conds if v is not None]
    return (" WHERE " + " AND ".join(c for c, _ in used) if used else ""), [v for _, v in used]


def _cut(end: str | None, as_of: str | None) -> str | None:
    """The earlier of end and as_of (None = open)."""
    given = [d for d in (end, as_of) if d is not None]
    return min(given) if given else None


def _id_list(ids: Iterable[int] | None) -> list[int] | None:
    return None if ids is None else [int(i) for i in ids]


def _text(value: str | None) -> str | None:
    return None if value is None else str(value)[:TEXT_MAX]


def _same_isin_prefix(a: str | None, b: str | None, n: int) -> bool:
    """False only when both ISINs are known and differ in their first n characters. An Indian ISIN is INE + a four-character issuer
    code + a two-character security type (01 equity, 20 rights entitlements, ...) + a two-character serial + a check digit: the first
    seven characters name the issuer, the first nine the security (a face-value split changes the serial only, INE009A01013 ->
    INE009A01021)."""
    if a is None or b is None or a == b:
        return True
    return len(a) == len(b) == 12 and a[:n] == b[:n]


def _same_issuer(a: str | None, b: str | None) -> bool:
    return _same_isin_prefix(a, b, 7)


def _same_security(a: str | None, b: str | None) -> bool:
    """The first nine characters (_same_isin_prefix), but for a fund's units (INF) the fund house alone (the first seven): a fund's
    nine-character prefix is shared by its other schemes, and a scheme's ISIN changes on a merger or a plan change while its exchange
    symbol stays (ICICIGOLD, BSLNIFTY and 26 other ETFs on the 2007 fill), so under one symbol a new ISIN of the same fund house is
    the same ETF, not another security that needs its own symbol."""
    if a is not None and b is not None and a.startswith(FUND_ISIN) and b.startswith(FUND_ISIN):
        return _same_isin_prefix(a, b, 7)
    return _same_isin_prefix(a, b, 9)


def _conflict(link: "_Link", day: str, why: str) -> str:
    return (
        f"link {link.old} -> {link.new} ({link.date}, {link.source}) refused: {day}, before the link, {why}, so {link.new} was another"
        f" company's then; {link.old}'s rows stay its own"
    )


class _Link(NamedTuple):
    """A stored symbol link and whether an instrument held each side when it was judged."""

    old: str
    new: str
    date: str
    source: str
    old_held: bool = False
    new_held: bool = False


class _Ids:
    """The stored instruments and the symbol links not refused, to map (kind, symbol, date) to an instrument_id and to judge links.
    rows: id -> instrument fields (listed and delisted as ISO text or None, first_seen as ISO text); links: old, new, date (ISO text),
    inferred, refused. An old symbol follows the link the readers follow (core.names.kept_links): a seen link before an inferred one,
    then the latest."""

    def __init__(self, rows: dict[int, dict], links: pd.DataFrame):
        chains = combine(taken_back(kept_links(links)))
        self.newest = resolve(chains)
        self.next = dict(zip(chains.old, chains.new, strict=True))
        self.since = dict(zip(chains.old, chains.date, strict=True))  # old symbol -> the day it moved
        self.olds: dict[str, list[str]] = {}  # newest symbol -> the older symbols that resolve to it
        for old, head in self.newest.items():
            self.olds.setdefault(head, []).append(old)
        self.rows: dict[int, dict] = {}
        self.held: dict[tuple[str, str], list[int]] = {}  # (kind, symbol) -> the ids holding it now, earliest first (_order)
        self.by_isin: dict[str, int] = {}
        for iid in sorted(rows):
            self.put(iid, rows[iid])

    def put(self, iid: int, row: dict) -> None:
        """Add or replace one instrument's row."""
        old = self.rows.get(iid)
        if old is not None:
            self.held[(old["kind"], old["symbol"])].remove(iid)
            if old["isin"] is not None and self.by_isin.get(old["isin"]) == iid:
                del self.by_isin[old["isin"]]
        self.rows[iid] = row
        ids = self.held.setdefault((row["kind"], row["symbol"]), [])
        ids.append(iid)
        ids.sort(key=self._order)
        if row["isin"] is not None:
            self.by_isin.setdefault(row["isin"], iid)

    def _order(self, iid: int) -> tuple[str, int]:
        """Holders of one symbol, earliest first: by listing; a delisted one whose listing is unknown before all (an older company,
        gone); else by first_seen. No source sets delisted yet (architecture.md, known shortcuts): only a hand-made row has it."""
        row = self.rows[iid]
        return (row["listed"] or ("" if row["delisted"] else row["first_seen"]), iid)

    def _start(self, iid: int) -> str:
        """The day a later holder takes its symbol from: its listing, else the day the store first saw it."""
        return self.rows[iid]["listed"] or self.rows[iid]["first_seen"]

    def reaches(self, old: str, new: str) -> bool:
        """True when the links lead from old to new (old is an older symbol of new)."""
        cur, seen = old, {old}
        while cur in self.next and self.next[cur] not in seen:
            cur = self.next[cur]
            if cur == new:
                return True
            seen.add(cur)
        return False

    def head(self, kind: str, symbol: str) -> int | None:
        """The id of the chain whose newest symbol is symbol: the instrument holding it (the latest, _order), else the oldest one
        still under an older symbol of the chain that listed before that symbol moved (a later listing is a new company)."""
        holders = self.held.get((kind, symbol))
        if holders:
            return holders[-1]
        members = [
            iid
            for old in self.olds.get(symbol, ())
            for iid in self.held.get((kind, old), ())
            if self.rows[iid]["listed"] is None or self.rows[iid]["listed"] < self.since[old]
        ]
        return min(members) if members else None

    def spans(self, kind: str, symbol: str) -> list[tuple[str, int]]:
        """(first day, id) spans, sorted by day, that rows of symbol go to; "" is the first day of all. Empty when unknown. Of the
        instruments holding symbol, the earliest (_order) takes it from the start and each later one from its _start. A symbol that
        moved goes to its chain before the move; its holders now take it from their start or the move."""
        holders = self.held.get((kind, symbol), [])
        start = self._start
        if symbol in self.newest:
            chain, moved = self.head(kind, self.newest[symbol]), self.since[symbol]
            if chain is not None and chain not in holders:
                return sorted([("", chain)] + [(max(start(i), moved), i) for i in holders], key=lambda s: s[0])
        if holders:
            return sorted([("", holders[0])] + [(start(i), i) for i in holders[1:]], key=lambda s: s[0])
        chain = self.head(kind, symbol)
        return [("", chain)] if chain is not None else []

    def pick(self, kind: str, symbol: str, day: str | None) -> int | None:
        """The id a row of symbol dated day goes to (day None: the newest span), None when unknown."""
        spans = self.spans(kind, symbol)
        if not spans:
            return None
        if day is None:
            return spans[-1][1]
        return [i for start, i in spans if start <= day][-1]

    def guessed(self, kind: str, symbol: str) -> list[tuple[str, int]]:
        """The (first day, id) spans of symbol that start on a first_seen because the holder's listing is unknown."""
        return [(s, i) for s, i in self.spans(kind, symbol) if s and self.rows[i]["listed"] is None]

    def judge(self, link: _Link, root: Callable[[int], int], fresh: set[int] | None = None) -> tuple[list[tuple[int, int, bool]], bool, bool]:
        """Judge a link on this index, which must not hold it: in each kind, old's instrument the day before the link and new's on its
        day. Returns (a, b, ok) for each pair not joined yet (root), ok False when their ISINs name different securities and the source
        isn't ISIN, and whether an instrument holds each side now or did before. fresh (ids just stored): only the pairs in which one of
        them takes a side no instrument held when the link was judged before (a later holder of a side already held is a reuser)."""
        pairs, old_held, new_held = [], link.old_held, link.new_held
        for kind in KINDS:
            a, b = self.pick(kind, link.old, day_before(link.date)), self.pick(kind, link.new, link.date)
            if a is not None and (self.rows[a]["listed"] or "") >= link.date:
                a = None  # listed on or after the link: a later reuser of old, which can't have held it the day before
            old_held, new_held = old_held or a is not None, new_held or b is not None
            if a is None or b is None or root(a) == root(b):
                continue
            if fresh is not None and not ((a in fresh and not link.old_held) or (b in fresh and not link.new_held)):
                continue
            pairs.append((a, b, link.source == ISIN_SOURCE or _same_security(self.rows[a]["isin"], self.rows[b]["isin"])))
        return pairs, old_held, new_held


class Store:
    """The market data store. Open with Store.open(); write inside write() (a run's writes inside hold()); read with the read
    methods."""

    def __init__(self, home: Path, read_only: bool, wait_seconds: float, stale_after_hours: float,
                 connect: Callable[..., duckdb.DuckDBPyConnection], sleep: Callable[[float], None], clock: Callable[[], float],
                 now: Callable[[], datetime], alive: Callable[[int], bool] | None):
        self.home = home
        self.path = home / DB_NAME
        self._key = str(self.path.resolve())  # this file in the registry of open connections
        self.read_only = read_only
        self.wait_seconds = wait_seconds
        self.stale_after_hours = stale_after_hours
        self._connect_fn, self._sleep, self._clock, self._now, self._alive = connect, sleep, clock, now, alive
        self._con: duckdb.DuckDBPyConnection | None = None  # the reader's connection, or the writer's inside write()
        self._lock: WriterLock | None = None  # the lock of an open hold()
        self._hold_depth = 0

    @classmethod
    def open(
        cls,
        home: Path,
        read_only: bool = True,
        wait_seconds: float = 120,
        *,
        stale_after_hours: float = 6.0,
        connect: Callable | None = None,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], float] | None = None,
        now: Callable[[], datetime] | None = None,
        alive: Callable[[int], bool] | None = None,
    ) -> "Store":
        """Open the store in home. Read-only (the default) connects now, waiting up to wait_seconds while a writer holds the file, then
        raises Busy; a missing database raises FileNotFoundError, one behind the newest migration ValueError (a reader never
        migrates). Read-write creates home and applies missing migrations (under the writer lock, so another writer raises Busy).
        connect, sleep, clock (monotonic), now (aware datetime) and alive (PID check) are for tests; left None they resolve to
        duckdb.connect, time.sleep, time.monotonic and the real clock and check when called."""
        home = Path(home).expanduser()
        if inside_repo(home):
            raise ValueError(f"the market data home must be outside the repository {REPO}: {home}")
        store = cls(home, read_only, wait_seconds, stale_after_hours, connect, sleep, clock, now, alive)
        if read_only:
            if not store.path.exists():
                raise FileNotFoundError(f"no market data store at {store.path}: run python -m marketdata backfill first")
            store._con = store._connect(read_only=True)
            try:
                store._current()
            except BaseException:  # a damaged or locked file: never leave the reader's connection open (it keeps a writer out on Windows)
                store.close()
                raise
        else:
            home.mkdir(parents=True, exist_ok=True)
            store.migrate()
        return store

    def _current(self) -> None:
        """A reader never migrates: a store behind the newest migration (code pulled, no update since) raises ValueError saying how
        to migrate it, rather than a reader failing later on a column it lacks."""
        version, need = self.schema_version(), max(migrations.MIGRATIONS)
        if version < need:
            self.close()
            raise ValueError(f"the store at {self.path} is at schema {version}, this code needs {need}: run python -m marketdata update once to migrate it")
        if version > need:
            self.close()
            raise ValueError(f"the store at {self.path} is at schema {version}, newer than this code's {need}: update the code")

    def close(self) -> None:
        """Close the reader's connection, so a writer may open the file."""
        if self._con is not None and self.read_only:
            self._release(self._con, read_only=True)
            self._con = None

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @contextmanager
    def session(self) -> Iterator[None]:
        """Read through one read-only connection (one snapshot) until the block ends, then close it; opening waits, bounded, while a
        writer holds the file. Nested sessions, and a Store that holds a connection already, use that one."""
        if self._con is not None:
            yield
            return
        self._con = self._connect(read_only=True)
        try:
            yield
        finally:
            con, self._con = self._con, None
            if con is not None:  # close() inside the block released it already
                self._release(con, read_only=True)

    def generation(self) -> int:
        """How many writes have committed to the store (each moves it in its own transaction); 0 before the first."""
        with self._reading() as con:
            return migrations.generation(con)

    # ---------------------------------------------------------------- connections, locks, time

    def _connect(self, read_only: bool) -> duckdb.DuckDBPyConnection:
        connect = self._connect_fn or duckdb.connect
        sleep = self._sleep or time.sleep
        clock = self._clock or time.monotonic
        start, wait = clock(), FIRST_WAIT
        while True:
            try:
                con = connect(str(self.path), read_only=read_only)
            except duckdb.Error as exc:
                if not _retryable(exc, self._key, read_only):
                    raise
                left = self.wait_seconds - (clock() - start)
                if left <= 0:
                    raise Busy(f"{self.path} stayed locked by another connection for {self.wait_seconds:g} s") from exc
                sleep(min(wait, left))
                wait = min(wait * 2, LONGEST_WAIT)
            else:
                _count(self._key, read_only, +1)
                return con

    def _release(self, con: duckdb.DuckDBPyConnection, read_only: bool) -> None:
        try:
            con.close()
        finally:
            _count(self._key, read_only, -1)

    @contextmanager
    def _reading(self) -> Iterator[duckdb.DuckDBPyConnection]:
        if self._con is not None:
            yield self._con
            return
        con = self._connect(read_only=True)  # a read-write Store outside write(): a short read-only connection
        try:
            yield con
        finally:
            self._release(con, read_only=True)

    @contextmanager
    def _writing(self) -> Iterator[duckdb.DuckDBPyConnection]:
        """A read-write connection under the writer lock: the hold's (checked and refreshed), else one taken for this write."""
        self._writable()
        if self._con is not None:
            raise RuntimeError("a write is already open on this store")
        with ExitStack() as stack:
            if self._lock is not None:
                self._lock.refresh()
            else:
                stack.enter_context(WriterLock(self.home, self.stale_after_hours, alive=self._alive))
            con = self._connect(read_only=False)
            try:
                yield con
            finally:
                self._release(con, read_only=False)

    def _frame(self, sql: str, params: list | None = None) -> pd.DataFrame:
        with self._reading() as con:
            return con.sql(sql, params=params or None).to_arrow_table().to_pandas()

    def _scalar(self, sql: str, params: list | None = None):
        with self._reading() as con:
            return con.sql(sql, params=params or None).fetchall()[0][0]

    def _utcnow(self) -> datetime:
        now = self._now() if self._now else datetime.now(UTC)
        return now.astimezone(UTC).replace(tzinfo=None)

    def _today(self) -> str:
        return self._utcnow().replace(tzinfo=UTC).astimezone(IST).date().isoformat()

    def _writable(self) -> None:
        if self.read_only:
            raise ValueError(f"the store at {self.path} was opened read-only")

    @contextmanager
    def hold(self) -> Iterator[None]:
        """Hold the writer lock across several writes (a whole run), so no other writer slips in between them. Taken once and
        re-entrant on this Store; another Store's hold() or write() meanwhile raises Busy. Each write() inside checks the lock file
        still holds this lock (Busy if it was removed and another writer took it) and refreshes its age, so the age a Busy names is the
        time since the last write."""
        self._writable()
        if self._lock is not None:
            self._hold_depth += 1
            try:
                yield
            finally:
                self._hold_depth -= 1
            return
        with WriterLock(self.home, self.stale_after_hours, alive=self._alive) as lock:
            self._lock, self._hold_depth = lock, 1
            try:
                yield
            finally:
                self._lock, self._hold_depth = None, 0

    def holds_lock(self) -> bool:
        """Whether this Store's hold() is open and still holds the writer lock (nobody removed it and another writer took it)."""
        return self._lock is not None and self._lock.held()

    # ---------------------------------------------------------------- schema and writes

    def migrate(self) -> int:
        """Apply the missing numbered migrations in one transaction (under the writer lock); returns the schema version."""
        with self._writing() as con:
            return migrations.migrate(con)

    def schema_version(self) -> int:
        with self._reading() as con:
            return migrations.schema_version(con)

    @contextmanager
    def write(self, day: str | None, run_id: int, *, kind: str = "run") -> Iterator["Writer"]:
        """One transaction under the writer lock: every row written inside lands at the end, or none does (rollback on any exception,
        Ctrl-C included). day is the session written (None for writes not tied to one, e.g. a backfill: then a bar's first_seen is its
        own date). The run's runs row (of kind, one of RUN_KINDS) counts the write as ok or failed; calls and issues logged inside are
        kept even when it fails (the merge issues of add_links only when it commits)."""
        check_iso("day", day)
        if kind not in RUN_KINDS:
            raise ValueError(f"run kind must be one of {RUN_KINDS}, got {kind!r}")
        with self._writing() as con:
            self._con = con
            writer = Writer(self, con, day, run_id)
            started = self._utcnow()
            try:
                con.execute("BEGIN TRANSACTION")
                try:
                    yield writer
                    writer._flush(committing=True)
                    self._record_run(con, run_id, started, day, None, kind)
                    migrations.bump_generation(con)
                    con.execute("COMMIT")
                except BaseException as exc:
                    self._rollback(con)
                    self._record_failure(con, writer, run_id, started, day, exc, kind)
                    raise
            finally:
                writer._closed = True
                self._con = None

    def start_run(self, run_id: int) -> None:
        """Mark an update or backfill run as running (its runs row, before its first write) until finish_run, so a reader can tell
        the store is still being written: each step commits on its own. A mark another run left (it died before finish_run; this run
        holds the writer lock now) is closed and that run set failed, its error kept or else ENDED_UNFINISHED. While the run runs,
        finished is the time of its newest write."""
        with self._writing() as con:
            now = self._utcnow()
            con.execute("BEGIN TRANSACTION")
            try:
                con.execute("UPDATE runs SET running = false, status = 'failed', error = coalesce(error, ?) WHERE running", [ENDED_UNFINISHED])
                con.execute(
                    """INSERT INTO runs (run_id, started, finished, status, day, writes, failed, error, kind, running)
                       VALUES (?, ?, ?, 'ok', NULL, 0, 0, NULL, 'run', true)""",
                    [int(run_id), now, now],
                )
                migrations.bump_generation(con)
                con.execute("COMMIT")
            except BaseException:
                self._rollback(con)
                raise

    def finish_run(self, run_id: int, status: str, error: str | None = None) -> None:
        """Set a run's status: ok, failed, partial or behind (upstream input missing or the store behind), and end its running mark.
        A run that wrote nothing gets its row now. A later write in the run recounts ok, failed or partial but leaves behind alone."""
        if status not in RUN_STATUSES:
            raise ValueError(f"run status must be one of {RUN_STATUSES}, got {status!r}")
        with self._writing() as con:
            now = self._utcnow()
            con.execute("BEGIN TRANSACTION")
            try:
                con.execute(
                    """INSERT INTO runs (run_id, started, finished, status, day, writes, failed, error) VALUES (?, ?, ?, ?, NULL, 0, 0, ?)
                       ON CONFLICT (run_id) DO UPDATE SET finished = excluded.finished, status = excluded.status,
                         error = coalesce(excluded.error, runs.error), running = false""",
                    [int(run_id), now, now, status, _text(error)],
                )
                migrations.bump_generation(con)
                con.execute("COMMIT")
            except BaseException:
                self._rollback(con)
                raise

    @staticmethod
    def _rollback(con: duckdb.DuckDBPyConnection) -> None:
        with suppress(duckdb.Error):  # the failed statement or COMMIT may have ended the transaction already
            con.execute("ROLLBACK")

    def _record_run(self, con: duckdb.DuckDBPyConnection, run_id: int, started: datetime, day: str | None, error: str | None, kind: str) -> None:
        failed = int(error is not None)
        con.execute(
            """INSERT INTO runs (run_id, started, finished, status, day, writes, failed, error, kind) VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?)
               ON CONFLICT (run_id) DO UPDATE SET finished = excluded.finished, day = coalesce(excluded.day, runs.day),
                 writes = runs.writes + 1, failed = runs.failed + excluded.failed, error = coalesce(excluded.error, runs.error),
                 status = CASE WHEN runs.status = 'behind' THEN 'behind'
                               WHEN runs.failed + excluded.failed = 0 THEN 'ok'
                               WHEN runs.failed + excluded.failed = runs.writes + 1 THEN 'failed' ELSE 'partial' END""",
            [int(run_id), started, self._utcnow(), "failed" if failed else "ok", day, failed, error, kind],
        )

    def _record_failure(self, con: duckdb.DuckDBPyConnection, writer: "Writer", run_id: int, started: datetime, day: str | None,
                        exc: BaseException, kind: str) -> None:
        try:
            con.execute("BEGIN TRANSACTION")
            writer._flush(committing=False)
            self._record_run(con, run_id, started, day, _text(f"{type(exc).__name__}: {exc}"), kind)
            migrations.bump_generation(con)
            con.execute("COMMIT")
        except Exception:
            self._rollback(con)
            log.exception("Could not record the failed write of run %s", run_id)

    # ---------------------------------------------------------------- reads

    def bars(self, ids: Iterable[int] | None, start: str | None, end: str | None, as_of: str | None = None) -> pd.DataFrame:
        """instrument_id, BAR_COLS (symbol = the current symbol), source; ids None = every instrument; start, end inclusive (None =
        open); as_of keeps bars dated on or before it. open_interest is float64 (NaN for stocks)."""
        for f, v in (("start", start), ("end", end), ("as_of", as_of)):
            check_iso(f, v)
        where, params = _where(
            ("b.instrument_id IN (SELECT unnest(?::BIGINT[]))", _id_list(ids)), ("b.date >= ?::DATE", start), ("b.date <= ?::DATE", _cut(end, as_of))
        )
        return self._frame(
            "SELECT b.instrument_id, i.symbol, CAST(b.date AS VARCHAR) AS date, b.open, b.high, b.low, b.close, b.prev_close, b.volume, b.value,"
            " CAST(b.open_interest AS DOUBLE) AS open_interest, b.source"
            f" FROM bars b JOIN instruments i USING (instrument_id){where} ORDER BY b.instrument_id, b.date",
            params,
        )

    def actions(self, ids: Iterable[int] | None, start: str | None, end: str | None, as_of: str | None = None) -> list[Action]:
        """Actions with ex-dates from start to end (inclusive, None = open), under the current symbol; as_of keeps those with ex-date
        and first_seen on or before it, so an action announced late is invisible before the store knew it."""
        for f, v in (("start", start), ("end", end), ("as_of", as_of)):
            check_iso(f, v)
        where, params = _where(
            ("a.instrument_id IN (SELECT unnest(?::BIGINT[]))", _id_list(ids)),
            ("a.ex_date >= ?::DATE", start),
            ("a.ex_date <= ?::DATE", _cut(end, as_of)),
            ("a.first_seen <= ?::DATE", as_of),
        )
        rows = self._frame(
            "SELECT i.symbol, CAST(a.ex_date AS VARCHAR) AS ex_date, a.kind, a.ratio, a.amount, a.source"
            f" FROM actions a JOIN instruments i USING (instrument_id){where} ORDER BY a.instrument_id, a.ex_date, a.kind",
            params,
        )
        num = lambda v: None if pd.isna(v) else float(v)
        return [Action(r.symbol, r.ex_date, r.kind, num(r.ratio), num(r.amount), r.source) for r in rows.itertuples(index=False)]

    def instruments(self, kind: str | None = None, as_of: str | None = None) -> pd.DataFrame:
        """instrument_id, the Instrument fields (underlying as its current symbol) and underlying_id, by symbol. as_of keeps the
        instruments listed on that day: listed on or before it (or unknown) and not delisted (delisted is the first day off the list).
        No source sets delisted yet, so as_of drops no instrument for having left (architecture.md, known shortcuts)."""
        check_iso("as_of", as_of)
        where, params = _where(
            ("i.kind = ?", kind), ("(i.listed IS NULL OR i.listed <= ?::DATE)", as_of), ("(i.delisted IS NULL OR i.delisted > ?::DATE)", as_of)
        )
        return self._frame(
            "SELECT i.instrument_id, i.symbol, i.kind, i.segment, i.isin, i.series, i.name, CAST(i.listed AS VARCHAR) AS listed,"
            " CAST(i.delisted AS VARCHAR) AS delisted, u.symbol AS underlying, i.underlying_id, CAST(i.expiry AS VARCHAR) AS expiry, i.strike,"
            " i.option_type, i.lot_size, i.tick_size"
            f" FROM instruments i LEFT JOIN instruments u ON u.instrument_id = i.underlying_id{where} ORDER BY i.symbol",
            params,
        )

    def caps(self, as_of: str | None = None) -> pd.DataFrame:
        """instrument_id, CAP_COLS, source: the snapshot on the newest date on or before as_of (None = the newest stored)."""
        check_iso("as_of", as_of)
        where, params = _where(("date <= ?::DATE", as_of))
        return self._frame(
            f"WITH d AS (SELECT max(date) AS date FROM market_caps{where})"
            " SELECT c.instrument_id, i.symbol, CAST(c.date AS VARCHAR) AS date, c.market_cap, c.source"
            " FROM market_caps c JOIN d USING (date) JOIN instruments i USING (instrument_id) ORDER BY i.symbol",
            params,
        )

    def calendar(self) -> dict[str, str]:
        """ISO date -> "trading" | "holiday" | "special", as Calendar takes it."""
        days = self._frame("SELECT CAST(date AS VARCHAR) AS date, status FROM calendar ORDER BY date")
        return dict(zip(days.date, days.status, strict=True))

    def surveillance(self, as_of: str | None = None) -> pd.DataFrame:
        """instrument_id, SURV_COLS, source: the snapshot on the newest date on or before as_of (None = the newest stored). The lists
        arrive together, one snapshot a session, so a list with no rows on that date was empty then, not unknown."""
        check_iso("as_of", as_of)
        where, params = _where(("date <= ?::DATE", as_of))
        return self._frame(
            f"WITH d AS (SELECT max(date) AS date FROM surveillance{where})"
            " SELECT s.instrument_id, CAST(s.date AS VARCHAR) AS date, s.list, i.symbol, s.stage, s.source"
            " FROM surveillance s JOIN d USING (date) JOIN instruments i USING (instrument_id) ORDER BY s.list, i.symbol",
            params,
        )

    def tri(self, name: str, start: str | None, end: str | None) -> pd.DataFrame:
        """TRI_COLS and source for one total return index, start to end inclusive (None = open)."""
        check_iso("start", start)
        check_iso("end", end)
        where, params = _where(('"index" = ?', name), ("date >= ?::DATE", start), ("date <= ?::DATE", end))
        return self._frame(f'SELECT "index", CAST(date AS VARCHAR) AS date, value, source FROM tri{where} ORDER BY date', params)

    def last_session(self, dataset: str, as_of: str | None = None) -> str | None:
        """The newest date stored for dataset ("bars": the stock market; "caps", "surveillance", "tri", "calendar") on or before as_of
        (None = the newest), None when there is none."""
        if dataset not in LAST_SESSION:
            raise ValueError(f"dataset must be one of {sorted(LAST_SESSION)}, got {dataset!r}")
        check_iso("as_of", as_of)
        table, col, fixed = LAST_SESSION[dataset]
        conds = [c for c in (fixed, f"{col} <= ?::DATE" if as_of else None) if c]
        where = " WHERE " + " AND ".join(conds) if conds else ""
        newest = self._scalar(f"SELECT max({col}) FROM {table}{where}", [as_of] if as_of else None)
        return None if newest is None else newest.isoformat()

    def bar_dates(self, start: str, end: str, ids: Iterable[int] | None = None) -> set[str]:
        """The dates from start to end (inclusive) with a stored bar: of the instruments ids, else of any stock."""
        check_iso("start", start)
        check_iso("end", end)
        who = ("b.instrument_id IN (SELECT unnest(?::BIGINT[]))", _id_list(ids)) if ids is not None else ("i.kind = ?", "equity")
        where, params = _where(who, ("b.date >= ?::DATE", start), ("b.date <= ?::DATE", end))
        rows = self._frame(f"SELECT DISTINCT CAST(b.date AS VARCHAR) AS date FROM bars b JOIN instruments i USING (instrument_id){where}", params)
        return set(rows.date)

    def bar_spans(self, as_of: str | None = None) -> pd.DataFrame:
        """instrument_id, kind, first, last, newest for each instrument with a bar: its first bar, its newest bar on or before as_of (None
        when it has none by then; as_of None: the newest) and its newest bar of all (ISO text)."""
        check_iso("as_of", as_of)
        cut = "b.date <= ?::DATE" if as_of else "true"
        return self._frame(
            f"SELECT b.instrument_id, i.kind, CAST(min(b.date) AS VARCHAR) AS first, CAST(max(b.date) FILTER (WHERE {cut}) AS VARCHAR) AS last,"
            " CAST(max(b.date) AS VARCHAR) AS newest FROM bars b JOIN instruments i USING (instrument_id) GROUP BY b.instrument_id, i.kind"
            " ORDER BY b.instrument_id",
            [as_of] if as_of else None,
        )

    def bar_arrays(self, ids: Iterable[int] | None, start: str | None, end: str | None, fields: Iterable[str]) -> dict[str, np.ndarray]:
        """Bars as numpy arrays, in no particular order, for a fast wide read: instrument_id (int64), day (int32, days since 1970-01-01)
        and each of fields (open, high, low, close, prev_close, volume, value, open_interest) as float64; start, end inclusive (None = open)."""
        fields = list(fields)
        bad = [f for f in fields if f not in ("open", "high", "low", "close", "prev_close", "volume", "value", "open_interest")]
        if bad:
            raise ValueError(f"bar_arrays fields must be bar columns, got {bad}")
        check_iso("start", start)
        check_iso("end", end)
        where, params = _where(("instrument_id IN (SELECT unnest(?::BIGINT[]))", _id_list(ids)), ("date >= ?::DATE", start), ("date <= ?::DATE", end))
        cols = "".join(f", CAST({f} AS DOUBLE) AS {f}" for f in fields)
        with self._reading() as con:
            got = con.sql(f"SELECT instrument_id, CAST(date - DATE '1970-01-01' AS INTEGER) AS day{cols} FROM bars{where}", params=params or None).fetchnumpy()
        return {k: np.asarray(v) for k, v in got.items()}

    def action_frame(
        self, ids: Iterable[int] | None, start: str | None, end: str | None, as_of: str | None = None, *, with_seen: bool = False
    ) -> pd.DataFrame:
        """As actions(), as a frame keyed by instrument_id: instrument_id, ex_date, kind, ratio, amount, source (two instruments may
        share a current symbol, so ids, not symbols, say whose an action is), and with_seen first_seen."""
        for f, v in (("start", start), ("end", end), ("as_of", as_of)):
            check_iso(f, v)
        where, params = _where(
            ("instrument_id IN (SELECT unnest(?::BIGINT[]))", _id_list(ids)),
            ("ex_date >= ?::DATE", start),
            ("ex_date <= ?::DATE", _cut(end, as_of)),
            ("first_seen <= ?::DATE", as_of),
        )
        return self._frame(
            "SELECT instrument_id, CAST(ex_date AS VARCHAR) AS ex_date, kind, ratio, amount, source"
            f"{', CAST(first_seen AS VARCHAR) AS first_seen' if with_seen else ''} FROM actions{where}"
            " ORDER BY instrument_id, ex_date, kind",
            params,
        )

    def factor_rows(self, ids: Iterable[int] | None, as_of: str | None = None) -> pd.DataFrame:
        """instrument_id, date, close (raw): the only bars an adjustment factor depends on, for the instruments of ids with an action
        visible as of as_of (action_frame's cut): their first and newest bar on or before as_of, and for each such action the bar before
        its ex-date and the first bar on or after it. Factors computed on these rows equal those of the whole series on them."""
        check_iso("as_of", as_of)
        acts, params = _where(("instrument_id IN (SELECT unnest(?::BIGINT[]))", _id_list(ids)), ("ex_date <= ?::DATE", as_of), ("first_seen <= ?::DATE", as_of))
        cut = " WHERE date <= ?::DATE" if as_of else ""
        return self._frame(
            f"""WITH a AS (SELECT DISTINCT instrument_id, ex_date FROM actions{acts}),
                b AS (SELECT instrument_id, date, close FROM bars{cut}{" AND" if cut else " WHERE"} instrument_id IN (SELECT instrument_id FROM a)),
                d AS (SELECT instrument_id, min(date) AS date FROM b GROUP BY 1 UNION SELECT instrument_id, max(date) FROM b GROUP BY 1
                      UNION SELECT a.instrument_id, b.date FROM a ASOF JOIN b ON a.instrument_id = b.instrument_id AND a.ex_date > b.date
                      UNION SELECT a.instrument_id, b.date FROM a ASOF JOIN b ON a.instrument_id = b.instrument_id AND a.ex_date <= b.date)
            SELECT b.instrument_id, CAST(b.date AS VARCHAR) AS date, b.close FROM b JOIN d USING (instrument_id, date) ORDER BY 1, 2""",
            params + ([as_of] if as_of else []),
        )

    def newest_bar(self, instrument_id: int) -> str | None:
        """The date of an instrument's newest stored bar, None when it has none."""
        newest = self._scalar("SELECT max(date) FROM bars WHERE instrument_id = ?", [int(instrument_id)])
        return None if newest is None else newest.isoformat()

    def known_after(self, ids: Iterable[int], day: str) -> set[int]:
        """The instruments of ids the store knew after day: with a bar dated after it, or, with no bar at all, first seen after it."""
        check_iso("day", day)
        rows = self._frame(
            "SELECT instrument_id FROM instruments i WHERE instrument_id IN (SELECT unnest(?::BIGINT[])) AND CASE"
            " WHEN EXISTS (SELECT 1 FROM bars b WHERE b.instrument_id = i.instrument_id)"
            " THEN EXISTS (SELECT 1 FROM bars b WHERE b.instrument_id = i.instrument_id AND b.date > ?::DATE) ELSE first_seen > ?::DATE END",
            [_id_list(ids), day, day],
        )
        return {int(i) for i in rows.instrument_id}

    def links(self) -> pd.DataFrame:
        """The stored symbol links: old, new, date, source, refused (a refused link never resolves a symbol) and inferred (Writer.add_links),
        oldest first."""
        return self._frame("SELECT old, new, CAST(date AS VARCHAR) AS date, source, refused, inferred FROM symbol_links ORDER BY date, old, new")

    def mark(self, name: str) -> str | None:
        """A run mark (Writer.set_mark): how far a step that has no dated rows of its own has got, None when never set."""
        rows = self._frame("SELECT value FROM meta WHERE key = ?", [MARK + name])
        return None if rows.empty else str(rows.value.iloc[0])

    def runs(self, limit: int = 20, kind: str | None = None) -> pd.DataFrame:
        """The newest runs (of kind, None = every kind) first: run_id, started, finished (UTC), status (ok, failed, partial, behind),
        day, writes, failed, error, kind (RUN_KINDS)."""
        where, params = _where(("kind = ?", kind))
        return self._frame(
            "SELECT run_id, CAST(started AS VARCHAR) AS started, CAST(finished AS VARCHAR) AS finished, status, CAST(day AS VARCHAR) AS day,"
            f" writes, failed, error, kind FROM runs{where} ORDER BY run_id DESC LIMIT ?",
            [*params, int(limit)],
        )

    def running(self) -> dict:
        """The run marked running (start_run, until finish_run): run_id, started and last_write (UTC, the time of its newest write);
        {} when none. A run that died keeps its mark until the next run starts: judge it by the age of last_write."""
        rows = self._frame(
            "SELECT run_id, CAST(started AS VARCHAR) AS started, CAST(finished AS VARCHAR) AS last_write FROM runs WHERE running"
            " ORDER BY run_id DESC LIMIT 1"
        )
        return {} if rows.empty else {"run_id": int(rows.run_id.iloc[0]), "started": rows.started.iloc[0], "last_write": rows.last_write.iloc[0]}

    def issues(self, since: str | None = None, kinds: Iterable[str] | None = None) -> pd.DataFrame:
        """Issues about days on or after since (None = all), of kinds (None = all), in the order logged."""
        check_iso("since", since)
        where, params = _where(("date >= ?::DATE", since), ("kind IN (SELECT unnest(?::VARCHAR[]))", None if kinds is None else list(kinds)))
        return self._frame(
            "SELECT issue_id, run_id, CAST(date AS VARCHAR) AS date, kind, symbol, source, detail, CAST(logged AS VARCHAR) AS logged"
            f" FROM issues{where} ORDER BY issue_id",
            params,
        )


class Writer:
    """The writes of one Store.write() transaction. Every frame names its symbols, all of one kind (kind=, default "equity"); each must
    be known (an instrument, or an older symbol linked to one), else ValueError names it. A row's source comes from a source column or
    the source argument."""

    def __init__(self, store: Store, con: duckdb.DuckDBPyConnection, day: str | None, run_id: int):
        self._store, self._con, self.day, self.run_id = store, con, day, int(run_id)
        self._calls: list[dict] = []
        self._issues: list[tuple[bool, dict]] = []  # (kept when the write fails, issue): merge issues are kept only on commit
        self._closed = False

    def _open(self) -> None:
        if self._closed:
            raise RuntimeError("this writer's write() has ended")

    def _insert(self, frame: pd.DataFrame, sql: str, params: list | None = None) -> None:
        self._con.register("_md_in", frame)
        try:
            self._con.execute(sql, params or [])
        finally:
            self._con.unregister("_md_in")

    def _index(self, kinds: Iterable[str] = KINDS, skip: Iterable[_Link] = ()) -> _Ids:
        """The instruments of these kinds (a symbol resolves within its kind, so a write of stocks needn't load 500k options) and every
        link not refused, but those in skip (links to judge)."""
        rows = {
            iid: {"kind": kind, "symbol": symbol, "isin": isin, "listed": listed, "delisted": delisted, "first_seen": first_seen}
            for iid, kind, symbol, isin, listed, delisted, first_seen in self._con.execute(
                "SELECT instrument_id, kind, symbol, isin, CAST(listed AS VARCHAR), CAST(delisted AS VARCHAR), CAST(first_seen AS VARCHAR)"
                " FROM instruments WHERE kind IN (SELECT unnest(?::VARCHAR[]))",
                [sorted(set(kinds))],
            ).fetchall()
        }
        links = self._con.sql("SELECT old, new, CAST(date AS VARCHAR) AS date, inferred, refused FROM symbol_links WHERE NOT refused")
        links = links.to_arrow_table().to_pandas()
        gone = {(link.old, link.new, link.date) for link in skip}
        if gone:
            links = links[[key not in gone for key in zip(links.old, links.new, links.date, strict=True)]]
        return _Ids(rows, links)

    def _links(self, symbols: list[str]) -> list[_Link]:
        """The links not refused whose old or new symbol is one of symbols."""
        return [
            _Link(*row)
            for row in self._con.execute(
                "SELECT old, new, CAST(date AS VARCHAR), source, old_held, new_held FROM symbol_links WHERE NOT refused"
                " AND (old IN (SELECT unnest(?::VARCHAR[])) OR new IN (SELECT unnest(?::VARCHAR[])))",
                [symbols, symbols],
            ).fetchall()
        ]

    def _settle(self, links: list[_Link], idx: _Ids, fresh: set[int] | None = None) -> dict[int, int]:
        """Judge stored links on idx (an index without them, _Ids.judge) and act on the verdicts, as add_links describes: a link joining
        two securities is refused (issue "merge_refused"), and a non-ISIN one whose two instruments traded on one day before it
        (issue "link_conflict"); the others merge what they join. Records which sides were held. Returns
        each merged id -> the id it was merged into."""
        parent: dict[int, int] = {}

        def root(i: int) -> int:
            while parent.setdefault(i, i) != i:
                i = parent[i]
            return i

        verdicts = []
        for link in sorted(links, key=lambda r: (r.date, r.old, r.new)):
            pairs, old_held, new_held = idx.judge(link, root, fresh)
            for i, (a, b, ok) in enumerate(pairs):
                if not ok:
                    ia, ib = idx.rows[a]["isin"], idx.rows[b]["isin"]
                    self._note(
                        "merge_refused",
                        f"link {link.old} -> {link.new} ({link.date}, {link.source}) joins two securities, {ia} (id {a}) and {ib} (id {b}): not merged",
                        link.new,
                    )
                elif link.source != ISIN_SOURCE and (both := self._both_traded(a, b, link.date)) is not None:
                    pairs[i] = (a, b, False)
                    self._note("link_conflict", _conflict(link, both, f"ids {a} and {b} both have bars on it"), link.new)
            refused = not all(ok for *_, ok in pairs)
            if not refused:
                for a, b, _ in pairs:
                    parent[root(b)] = root(a)
            verdicts.append((link.old, link.new, link.date, refused, old_held, new_held))
        self._insert(
            pd.DataFrame(verdicts, columns=["old", "new", "date", "refused", "old_held", "new_held"]),
            "UPDATE symbol_links AS s SET refused = s.refused OR r.refused, old_held = s.old_held OR r.old_held, new_held = s.new_held OR r.new_held"
            " FROM _md_in AS r WHERE s.old = r.old AND s.new = r.new AND s.date = CAST(r.date AS DATE)",
        )
        groups: dict[int, list[int]] = {}
        for i in list(parent):
            groups.setdefault(root(i), []).append(i)
        merged: dict[int, int] = {}
        if any(len(g) > 1 for g in groups.values()):
            after = self._index()
            for members in groups.values():
                if len(members) > 1:
                    members.sort()
                    self._merge(members, after)
                    merged |= dict.fromkeys(members[1:], members[0])
        return merged

    def _both_traded(self, a: int, b: int, before: str) -> str | None:
        """The first day before `before` on which instruments a and b both have a bar, None when there is none."""
        return self._con.execute(
            "SELECT CAST(min(x.date) AS VARCHAR) FROM bars x JOIN bars y ON x.date = y.date WHERE x.instrument_id = ? AND y.instrument_id = ?"
            " AND x.date < CAST(? AS DATE)",
            [a, b, before],
        ).fetchall()[0][0]

    def refuse_crossed_links(self, symbols: Iterable[str], day: str, told: Iterable[str] = ()) -> list[tuple[str, str, str]]:
        """Refuse every link not refused and not from the ISIN chain whose old and new symbols are both among symbols (the symbols a
        day file carries) on day, a day before the link's date: before the rename the new symbol was another company's, which no ISIN
        tells apart where the day files carry none, so the link would put the renamed company's rows on that company's instrument
        (issue "link_conflict" names the pair and the day). told: the symbols whose ISIN the day file gives; a link both of whose
        symbols are told is left to the ISIN judge (upsert_instruments, add_links). Returns the links refused (old, new, date). Call
        it before the day's instruments are stored, so that day resolves without them."""
        self._open()
        check_iso("day", day)
        names, isin = sorted({str(s) for s in symbols}), {str(s) for s in told}
        crossed = self._con.execute(
            "SELECT old, new, CAST(date AS VARCHAR), source FROM symbol_links WHERE NOT refused AND source <> ? AND date > CAST(? AS DATE)"
            " AND old IN (SELECT unnest(?::VARCHAR[])) AND new IN (SELECT unnest(?::VARCHAR[])) ORDER BY date, old, new",
            [ISIN_SOURCE, day, names, names],
        ).fetchall()
        crossed = [c for c in crossed if not (c[0] in isin and c[1] in isin)]
        for old, new, when, source in crossed:
            self._con.execute("UPDATE symbol_links SET refused = true WHERE old = ? AND new = ? AND date = CAST(? AS DATE)", [old, new, when])
            self._note("link_conflict", _conflict(_Link(old, new, when, source), day, "both symbols trade on it"), new)
        return [(old, new, when) for old, new, when, _ in crossed]

    def _ids(self, symbols: pd.Series, days: pd.Series, kind: str) -> np.ndarray:
        """The instrument_id of each row: its symbol of this kind, on its day (see the module docstring)."""
        codes, uniques = pd.factorize(symbols)
        if (codes < 0).any():
            raise ValueError("rows without a symbol")
        idx = self._index((kind,))
        fixed = np.full(len(uniques), -1, dtype="int64")
        split: dict[int, list[tuple[str, int]]] = {}
        unknown = []
        for code, symbol in enumerate(uniques):
            spans = idx.spans(kind, symbol)
            if not spans:
                unknown.append(str(symbol))
            elif len(spans) == 1:
                fixed[code] = spans[0][1]
            else:
                split[code] = spans
        if unknown:
            unknown.sort()
            raise ValueError(
                f"unknown {kind} symbol(s) {unknown[:10]}{' and more' if len(unknown) > 10 else ''} ({len(unknown)} in all): upsert their instruments first"
            )
        out = fixed[codes]
        if split:
            day = days.astype(str).to_numpy()
            for code, spans in split.items():  # a symbol two instruments share: each row by its day
                rows = codes == code
                starts = np.array([s for s, _ in spans])
                ids = np.array([i for _, i in spans], dtype="int64")
                out[rows] = ids[np.searchsorted(starts, day[rows], side="right") - 1]
        return out

    def _keyed(self, df: pd.DataFrame, cols: Iterable[str], key: list[str], source: str | None, what: str, kind: str) -> pd.DataFrame:
        """df's cols with instrument_id for symbol and a source column; ValueError on a missing column, source or a repeated key."""
        check_kind(kind)
        need_columns(df, cols, what)
        out = df[list(cols)].copy()
        if "source" in df.columns:
            out["source"] = df["source"].to_numpy()
        elif source is not None:
            out["source"] = source
        else:
            raise ValueError(f"{what} need a source: a source column or source=")
        if out["source"].isna().any():
            raise ValueError(f"{what} have rows without a source")
        out["instrument_id"] = self._ids(out["symbol"], out["date"], kind)
        dup = out.duplicated(key, keep=False)
        if dup.any():
            raise ValueError(f"{what} repeat a key {key} (a renamed symbol counts as its newest): {out.loc[dup, ['symbol', *key[1:]]].head(5).values.tolist()}")
        return out

    def unknown(self, symbols: Iterable[str], kind: str = "equity") -> list[str]:
        """The symbols of kind no instrument answers to (its symbol, or an older one linked to it), sorted: rows of them would make
        upsert_bars refuse the frame. Sees this write's own changes."""
        self._open()
        idx = self._index((check_kind(kind),))
        return sorted({str(s) for s in symbols if not idx.spans(kind, s)})

    def ids(self, symbols: Iterable[str], days: Iterable[str], kind: str = "equity") -> list[int]:
        """The instrument_id each (symbol, day) row of kind would be stored under, as the upserts map it (an older symbol finds its
        instrument); ValueError names an unknown symbol (see unknown). Sees this write's own changes."""
        self._open()
        return self._ids(pd.Series(list(symbols), dtype=object), pd.Series(list(days), dtype=object), check_kind(kind)).tolist()

    def upsert_bars(self, df: pd.DataFrame, source: str | None = None, *, kind: str = "equity") -> None:
        """BAR_COLS (+ source) of instruments of one kind. A stored (instrument, date) is replaced, values and source; its first_seen
        keeps the earliest."""
        self._open()
        if df.empty:
            return
        frame = self._keyed(df, BAR_COLS, ["instrument_id", "date"], source, "bars", kind)
        self._insert(
            frame,
            """INSERT INTO bars SELECT instrument_id, CAST(date AS DATE), CAST(open AS DOUBLE), CAST(high AS DOUBLE), CAST(low AS DOUBLE),
                 CAST(close AS DOUBLE), CAST(prev_close AS DOUBLE), CAST(volume AS BIGINT), CAST(value AS DOUBLE), CAST(open_interest AS BIGINT),
                 source, CAST(coalesce(?::VARCHAR, CAST(date AS VARCHAR)) AS DATE) FROM _md_in
               ON CONFLICT (instrument_id, date) DO UPDATE SET open = excluded.open, high = excluded.high, low = excluded.low,
                 close = excluded.close, prev_close = excluded.prev_close, volume = excluded.volume, value = excluded.value,
                 open_interest = excluded.open_interest, source = excluded.source, first_seen = least(bars.first_seen, excluded.first_seen)""",
            [self.day],
        )

    def upsert_actions(self, actions: list[Action], first_seen: str, *, kind: str = "equity") -> None:
        """Store actions keyed (instrument, ex_date, kind): the same action from two sources is stored once (the first given wins in
        one call; a later call replaces values and source). first_seen, the day the store learned of them, keeps the earliest, also
        when a later call corrects the ratio or amount: actions are not versioned, so an as-of read before the correction sees the
        corrected values. The source router must therefore not store a backup source's action over the primary's."""
        self._open()
        check_kind(kind)
        check_iso("first_seen", first_seen)
        if not actions:
            return
        ids = self._ids(pd.Series([a.symbol for a in actions], dtype=object), pd.Series([a.ex_date for a in actions], dtype=object), kind)
        rows: dict[tuple, tuple] = {}
        for a, iid in zip(actions, ids.tolist(), strict=True):
            rows.setdefault((iid, a.ex_date, a.kind), (iid, a.ex_date, a.kind, a.ratio, a.amount, a.source))
        frame = pd.DataFrame(list(rows.values()), columns=["instrument_id", "ex_date", "kind", "ratio", "amount", "source"])
        self._insert(
            frame,
            """INSERT INTO actions SELECT instrument_id, CAST(ex_date AS DATE), kind, CAST(ratio AS DOUBLE), CAST(amount AS DOUBLE), source,
                 CAST(? AS DATE) FROM _md_in
               ON CONFLICT (instrument_id, ex_date, kind) DO UPDATE SET ratio = excluded.ratio, amount = excluded.amount,
                 source = excluded.source, first_seen = least(actions.first_seen, excluded.first_seen)""",
            [first_seen],
        )

    def drop_actions(self, keys: Iterable[tuple[int, str, str]]) -> int:
        """Delete the stored actions of these (instrument_id, ex_date, kind) keys; returns how many rows went. store_actions drops a
        day's stored split or bonus that a source replacing the day's splits and bonuses as one group does not give."""
        self._open()
        frame = pd.DataFrame(list(keys), columns=["instrument_id", "ex_date", "kind"]).drop_duplicates()
        if frame.empty:
            return 0
        self._con.register("_md_in", frame)
        try:
            return int(self._con.execute(
                "DELETE FROM actions a USING _md_in d WHERE a.instrument_id = d.instrument_id AND a.ex_date = CAST(d.ex_date AS DATE)"
                " AND a.kind = d.kind"
            ).fetchone()[0])  # fmt: skip
        finally:
            self._con.unregister("_md_in")

    def upsert_instruments(self, instruments: list[Instrument]) -> dict[str, int]:
        """Store instruments; returns symbol -> instrument_id. An instrument with an ISIN takes the id of the stored one with that
        ISIN (a new symbol renames it); otherwise its symbol finds the id (through symbol_links, on its listing day), unless that
        instrument's ISIN names another issuer, or, when one of the two ISINs is unknown, the symbol was renamed away (a link) before
        the instrument's listing, else before the write's day (a company that took a retired symbol, told apart by date where the
        day files carry no ISIN): a reused
        symbol gets the next id, and when the split between its holders rests on a first_seen (a listing unknown) an issue
        "link_ambiguous" names the ids. Another security of the same issuer under the symbol (same first seven ISIN characters, not
        the first nine) raises ValueError: it needs its own symbol. An older symbol of a stored
        instrument changes nothing; any other match replaces the row's fields, but listed keeps the earliest date, a missing ISIN keeps
        the stored one, and first_seen (the write's day, else today) is set once. An ISIN can't move an id to another kind
        (ValueError). Underlyings (an index, a stock or a future) must be stored or given. A stored link that a new instrument takes a
        side of, where no instrument held that side when it was judged (a link stored before its instruments), is judged now as
        add_links judges it: refused across two securities, else merged (the returned id is then the one kept)."""
        self._open()
        if not instruments:
            return {}
        kinds = {i.kind for i in instruments} | (set(UNDERLYING_KINDS) if any(i.underlying is not None for i in instruments) else set())
        idx = self._index(kinds)
        next_id = first_id = self._con.sql("SELECT coalesce(max(instrument_id), 0) FROM instruments").fetchall()[0][0] + 1
        isins = sorted({i.isin for i in instruments if i.isin is not None})
        elsewhere: dict[str, tuple] = {}  # an ISIN held by an instrument of a kind not loaded
        for isin, *held in self._con.execute(
            "SELECT isin, instrument_id, kind, symbol FROM instruments WHERE isin IN (SELECT unnest(?::VARCHAR[]))"
            " AND kind NOT IN (SELECT unnest(?::VARCHAR[])) ORDER BY instrument_id",
            [isins, sorted(kinds)],
        ).fetchall():
            elsewhere.setdefault(isin, tuple(held))
        out: dict[str, int] = {}
        rows: dict[int, dict] = {}
        reuses: dict[tuple[str, str], None] = {}  # (kind, symbol) a new id now shares with another
        for inst in sorted(instruments, key=lambda i: i.kind in ("future", "option")):  # stable: underlyings before contracts
            iid = idx.by_isin.get(inst.isin) if inst.isin is not None else None
            held = (iid, idx.rows[iid]["kind"], idx.rows[iid]["symbol"]) if iid is not None else elsewhere.get(inst.isin)
            if held is not None and held[1] != inst.kind:
                raise ValueError(
                    f"{inst.symbol} ({inst.kind}) has the ISIN {inst.isin} of {held[2]} (id {held[0]}, {held[1]}): an instrument can't change kind"
                )
            reused, by_symbol = None, False
            if iid is None:
                iid = idx.pick(inst.kind, inst.symbol, inst.listed)
                by_symbol = iid is not None
                other = idx.rows[iid]["isin"] if iid is not None else None
                if iid is not None and not _same_security(other, inst.isin):
                    if _same_issuer(other, inst.isin):
                        raise ValueError(
                            f"{inst.symbol} ({inst.kind}) has the ISIN {inst.isin}, another security of the issuer of {idx.rows[iid]['symbol']}"
                            f" (id {iid}, ISIN {other}): give it its own symbol"
                        )
                    if other is not None and inst.isin is not None and other.startswith(FUND_ISIN) and inst.isin.startswith(FUND_ISIN):
                        self._note(
                            "fund_house_changed",
                            f"{inst.symbol}: ISIN {other} (id {iid}) and now {inst.isin}, of another fund house: stored as a new instrument;"
                            " a scheme moved to another fund house keeps its symbol, so its series is split here",
                            inst.symbol,
                        )
                    reused, iid = iid, None  # a retired symbol another company now uses
            stored = idx.rows.get(iid) if iid is not None else None
            if stored is not None and inst.symbol != stored["symbol"] and idx.reaches(inst.symbol, stored["symbol"]):
                seen = inst.listed or self.day
                by_date = by_symbol and (inst.isin is None or stored["isin"] is None)  # no pair of ISINs says it is one company
                if not by_date or seen is None or seen < idx.since[inst.symbol]:
                    out[inst.symbol] = iid  # an older symbol of a stored instrument
                    continue
                reused, iid, stored = iid, None, None  # listed or seen on or after the day its symbol moved away: another company
            first_seen = stored["first_seen"] if stored is not None else self.day or self._store._today()
            if iid is None:
                iid, next_id = next_id, next_id + 1
                if reused is not None:
                    reuses[(inst.kind, inst.symbol)] = None
            under = None
            if inst.underlying is not None:
                found = {i for i in (idx.pick(k, inst.underlying, None) for k in UNDERLYING_KINDS) if i is not None}
                if not found:
                    raise ValueError(f"unknown underlying {inst.underlying!r} of {inst.symbol}")
                if len(found) > 1:
                    raise ValueError(f"the underlying {inst.underlying!r} of {inst.symbol} names instruments of more than one kind: {sorted(found)}")
                under = found.pop()
            listed = min((d for d in (inst.listed, stored and stored["listed"]) if d), default=None)
            isin = inst.isin if inst.isin is not None else stored and stored["isin"]
            idx.put(iid, {"kind": inst.kind, "symbol": inst.symbol, "isin": isin, "listed": listed, "delisted": inst.delisted, "first_seen": first_seen})
            rows[iid] = {
                "instrument_id": iid, "kind": inst.kind, "segment": inst.segment, "symbol": inst.symbol, "underlying_id": under,
                "expiry": inst.expiry, "strike": inst.strike, "option_type": inst.option_type, "lot_size": inst.lot_size,
                "tick_size": inst.tick_size, "isin": isin, "series": inst.series, "name": inst.name, "listed": listed,
                "delisted": inst.delisted, "first_seen": first_seen,
            }  # fmt: skip
            out[inst.symbol] = iid
        if rows:
            sets = ", ".join(f"{c} = excluded.{c}" for c in INSTRUMENT_ATTRS)
            self._insert(
                pd.DataFrame(list(rows.values()), columns=list(ROW_FIELDS), dtype=object),
                f"""INSERT INTO instruments SELECT CAST(instrument_id AS BIGINT), kind, segment, symbol, CAST(underlying_id AS BIGINT),
                      CAST(expiry AS DATE), CAST(strike AS DOUBLE), CAST(option_type AS VARCHAR), CAST(lot_size AS INTEGER),
                      CAST(tick_size AS DOUBLE), CAST(isin AS VARCHAR), CAST(series AS VARCHAR), CAST(name AS VARCHAR), CAST(listed AS DATE),
                      CAST(delisted AS DATE), CAST(first_seen AS DATE) FROM _md_in
                    ON CONFLICT (instrument_id) DO UPDATE SET {sets}, listed = least(instruments.listed, excluded.listed)""",
            )
        new = {iid: row["symbol"] for iid, row in rows.items() if iid >= first_id}
        touching = self._links(sorted({*new.values(), *(o for s in new.values() for o in idx.olds.get(s, ()))})) if new else []
        if touching:  # links stored before these instruments: judge them now on the sides they take
            merged = self._settle(touching, self._index(skip=touching), set(new))
            out = {symbol: merged.get(iid, iid) for symbol, iid in out.items()}
        after = self._index(kinds) if touching and reuses else idx
        for kind, symbol in reuses:
            guessed = after.guessed(kind, symbol)
            if guessed:
                held = ", ".join(f"id {i} ({after.rows[i]['isin']})" for _, i in after.spans(kind, symbol))
                late = ", ".join(f"id {i} takes it from {day}" for day, i in guessed)
                self._note("link_ambiguous", f"{symbol} ({kind}) is held by {held}; a listing is unknown: {late}, the day the store first saw it", symbol)
        return out

    def add_links(self, df: pd.DataFrame, source: str | None = None, *, inferred: bool = False) -> None:
        """Store symbol links (old, new, date + source). Instruments that this call's new links join (old's instrument the day before
        the link, new's on its day, of the same kind) are merged into the oldest id: their rows move to it (where two have the same
        key the newest symbol's row wins, and one "merge_conflict" issue counts the rows dropped), the row takes the newest symbol's
        fields and the earliest listing and first_seen, and an issue of kind "merge" records it. A new link that would join two
        instruments whose ISINs name different securities, in any kind, is refused unless its source is "ISIN" (issue "merge_refused"):
        it merges nothing, and it is stored as refused, so it never resolves a symbol (each symbol's rows stay on its own ids). So is a
        non-ISIN link whose two instruments both have bars on one day before its date (issue "link_conflict"): one company can't trade
        under both symbols, so before the rename the new symbol was another company's. A side
        that no instrument holds yet is judged when upsert_instruments stores one there. Merge issues are kept only if the write
        commits. inferred: the links' dates are inferred, not seen (see keep_one_link); a link stored again as seen is seen."""
        self._open()
        need_columns(df, ("old", "new", "date"), "links")
        frame = df[["old", "new", "date"]].copy()
        frame["source"] = df["source"].to_numpy() if "source" in df.columns else source
        frame["inferred"] = inferred
        if frame["source"].isna().any():
            raise ValueError("links need a source: a source column or source=")
        frame = frame[frame.old != frame.new].drop_duplicates(["old", "new", "date"])
        if frame.empty:
            return
        for d in pd.unique(frame["date"]):
            check_iso("link date", d)
        stored = set(self._con.sql("SELECT old, new, CAST(date AS VARCHAR) FROM symbol_links").fetchall())
        fresh = [_Link(r.old, r.new, r.date, r.source) for r in frame.itertuples(index=False) if (r.old, r.new, r.date) not in stored]
        before = self._index()
        self._insert(
            frame,
            "INSERT INTO symbol_links (old, new, date, source, inferred) SELECT old, new, CAST(date AS DATE), source, inferred FROM _md_in"
            " ON CONFLICT (old, new, date) DO UPDATE SET source = excluded.source, inferred = symbol_links.inferred AND excluded.inferred",
        )
        if fresh:
            self._settle(fresh, before)

    def drop_links(self, pairs: Iterable[tuple[str, str]], source: str) -> None:
        """Delete the links of these (old, new) pairs from source, but refused ones (kept as the record of a refusal). The day pass drops
        a symbol-change file's link of a pair it has just seen renamed across two sessions: the day it saw is the one kept."""
        self._open()
        frame = pd.DataFrame(list(pairs), columns=["old", "new"]).drop_duplicates()
        if not frame.empty:
            self._insert(frame, "DELETE FROM symbol_links s USING _md_in p WHERE s.old = p.old AND s.new = p.new AND s.source = ? AND NOT s.refused", [source])

    def keep_one_link(self, pairs: Iterable[tuple[str, str]], source: str) -> None:
        """Keep one link of each (old, new) pair from source: its latest link seen (not inferred) if it has one, else its latest
        inferred link; the pair's other links from source are deleted. Refused links (never used) are neither kept nor counted. An old
        symbol follows its latest link, so a seen link that replaces a later inferred one dates the rename on its own day."""
        self._open()
        frame = pd.DataFrame(list(pairs), columns=["old", "new"]).drop_duplicates()
        if not frame.empty:
            self._insert(
                frame,
                "DELETE FROM symbol_links s USING _md_in p WHERE s.old = p.old AND s.new = p.new AND s.source = ? AND NOT s.refused"
                " AND EXISTS (SELECT 1 FROM symbol_links t WHERE t.old = s.old AND t.new = s.new AND t.source = ? AND NOT t.refused"
                " AND (t.inferred < s.inferred OR (t.inferred = s.inferred AND t.date > s.date)))",
                [source, source],
            )

    def _merge(self, members: list[int], idx: _Ids) -> None:
        keep, drop = members[0], members[1:]
        symbol = {i: idx.rows[i]["symbol"] for i in members}
        newest = [i for i in members if not any(idx.reaches(symbol[i], symbol[j]) for j in members if j != i)]
        head = max(newest or members)  # the instrument under the chain's newest symbol: its rows win a clash
        order = [head, *(i for i in members if i != head)]
        lost: dict[str, list[str]] = {}
        for table, (keys, values) in KEYED_TABLES.items():
            k = ", ".join(keys)
            on = " AND ".join(f"t.{c} = s.{c}" for c in keys)
            lost[table] = [
                d
                for (d,) in self._con.execute(
                    f"SELECT CAST({keys[0]} AS VARCHAR) FROM (SELECT {k}, row_number() OVER (PARTITION BY {k}"
                    f" ORDER BY list_position(?::BIGINT[], instrument_id)) AS r FROM {table} WHERE instrument_id IN (SELECT unnest(?::BIGINT[])))"
                    " WHERE r > 1 ORDER BY 1",
                    [order, members],
                ).fetchall()
            ]
            if head != keep:
                sets = ", ".join(f"{c} = s.{c}" for c in values if c != "first_seen")
                self._con.execute(f"UPDATE {table} AS t SET {sets} FROM {table} AS s WHERE t.instrument_id = ? AND s.instrument_id = ? AND {on}", [keep, head])
            for i in order:
                if i != keep:
                    self._con.execute(
                        f"INSERT INTO {table} BY NAME SELECT ?::BIGINT AS instrument_id, {k}, {', '.join(values)} FROM {table}"
                        " WHERE instrument_id = ? ON CONFLICT DO NOTHING",
                        [keep, i],
                    )
            if "first_seen" in values:  # the earliest any of them knew the row
                self._con.execute(
                    f"UPDATE {table} AS t SET first_seen = s.first_seen FROM (SELECT {k}, min(first_seen) AS first_seen FROM {table}"
                    f" WHERE instrument_id IN (SELECT unnest(?::BIGINT[])) GROUP BY {k}) AS s"
                    f" WHERE t.instrument_id = ? AND {on} AND s.first_seen < t.first_seen",
                    [members, keep],
                )
            self._con.execute(f"DELETE FROM {table} WHERE instrument_id IN (SELECT unnest(?::BIGINT[]))", [drop])
        if head != keep:
            sets = ", ".join(f"{c} = coalesce(s.{c}, t.{c})" if c == "isin" else f"{c} = s.{c}" for c in INSTRUMENT_ATTRS)
            self._con.execute(f"UPDATE instruments AS t SET {sets} FROM instruments AS s WHERE t.instrument_id = ? AND s.instrument_id = ?", [keep, head])
        self._con.execute(
            "UPDATE instruments AS t SET listed = s.listed, first_seen = s.first_seen FROM (SELECT min(listed) AS listed, min(first_seen) AS first_seen"
            " FROM instruments WHERE instrument_id IN (SELECT unnest(?::BIGINT[]))) AS s WHERE t.instrument_id = ?",
            [members, keep],
        )
        self._con.execute("UPDATE instruments SET underlying_id = ? WHERE underlying_id IN (SELECT unnest(?::BIGINT[]))", [keep, drop])
        self._con.execute("DELETE FROM instruments WHERE instrument_id IN (SELECT unnest(?::BIGINT[]))", [drop])
        merged = ", ".join(f"{symbol[i]} ({i})" for i in members)
        self._note("merge", f"one chain ending in {symbol[head]}: {merged} merged into id {keep}", symbol[head])
        dropped = sum(len(d) for d in lost.values())
        if dropped:
            where = "; ".join(f"{t} {', '.join(d[:8])}{' ...' if len(d) > 8 else ''}" for t, d in lost.items() if d)
            self._note("merge_conflict", f"{dropped} rows of the older ids dropped where {symbol[head]} (id {head}) had the same key: {where}", symbol[head])

    def upsert_caps(self, df: pd.DataFrame, source: str | None = None, *, kind: str = "equity") -> None:
        """CAP_COLS (+ source), keyed (instrument, date); a stored row is replaced."""
        self._open()
        if df.empty:
            return
        frame = self._keyed(df, CAP_COLS, ["instrument_id", "date"], source, "caps", kind)
        self._insert(
            frame,
            """INSERT INTO market_caps SELECT instrument_id, CAST(date AS DATE), CAST(market_cap AS DOUBLE), source FROM _md_in
               ON CONFLICT (instrument_id, date) DO UPDATE SET market_cap = excluded.market_cap, source = excluded.source""",
        )

    def set_calendar(self, days: dict[str, str]) -> None:
        """ISO date -> "trading" | "holiday" | "special"; a stored date takes the new status."""
        self._open()
        bad = {d: s for d, s in days.items() if s not in STATUSES}
        if bad:
            raise ValueError(f"calendar status must be one of {STATUSES}: {dict(list(bad.items())[:3])}")
        for d in days:
            check_iso("calendar date", d)
        if days:
            frame = pd.DataFrame({"date": list(days), "status": list(days.values())})
            self._insert(frame, "INSERT INTO calendar SELECT CAST(date AS DATE), status FROM _md_in ON CONFLICT (date) DO UPDATE SET status = excluded.status")

    def upsert_surveillance(self, df: pd.DataFrame, source: str | None = None, *, kind: str = "equity") -> None:
        """SURV_COLS (+ source). Each (date, list) in df is a snapshot: it replaces every stored row of that list on that date, so a
        stock that left the list doesn't linger."""
        self._open()
        if df.empty:
            return
        frame = self._keyed(df, SURV_COLS, ["instrument_id", "date", "list"], source, "surveillance rows", kind)
        self._insert(
            frame,
            """DELETE FROM surveillance s USING (SELECT DISTINCT CAST(date AS DATE) AS date, list FROM _md_in) d
               WHERE s.date = d.date AND s.list = d.list""",
        )
        self._insert(frame, "INSERT INTO surveillance SELECT CAST(date AS DATE), list, instrument_id, CAST(stage AS VARCHAR), source FROM _md_in")

    def upsert_tri(self, df: pd.DataFrame, source: str | None = None) -> None:
        """TRI_COLS (+ source), keyed (index, date); a stored row is replaced."""
        self._open()
        need_columns(df, TRI_COLS, "tri")
        if df.empty:
            return
        frame = df[list(TRI_COLS)].copy()
        frame["source"] = df["source"].to_numpy() if "source" in df.columns else source
        if frame["source"].isna().any():
            raise ValueError("tri need a source: a source column or source=")
        if frame.duplicated(["index", "date"]).any():
            raise ValueError("tri repeat an (index, date)")
        self._insert(
            frame,
            """INSERT INTO tri SELECT "index", CAST(date AS DATE), CAST(value AS DOUBLE), source FROM _md_in
               ON CONFLICT ("index", date) DO UPDATE SET value = excluded.value, source = excluded.source""",
        )

    def set_mark(self, name: str, value: str) -> None:
        """Set a run mark (Store.mark), e.g. the session a step has checked through; it lands with the write's rows, or not at all."""
        self._open()
        self._con.execute("INSERT INTO meta VALUES (?, ?) ON CONFLICT (key) DO UPDATE SET value = excluded.value", [MARK + name, str(value)])

    def log_call(self, source: str, what: str, ok: bool, rows: int | None = None, seconds: float | None = None, error: str | None = None) -> None:
        """Record one source call (kept even when the write fails). Never pass secrets: what and error are stored as given."""
        self._open()
        self._calls.append(
            {
                "run_id": self.run_id,
                "ts": self._store._utcnow(),
                "source": source,
                "what": _text(what),
                "ok": bool(ok),
                "rows": rows,
                "seconds": seconds,
                "error": _text(error),
            }
        )

    def log_issue(self, kind: str, detail: str, *, symbol: str | None = None, date: str | None = None, source: str | None = None) -> None:
        """Record an issue (a rejected row, a gap, drift) about date (default: the write's day, else today in IST); kept even when the
        write fails."""
        self._open()
        check_iso("date", date)
        self._issues.append((True, self._issue(kind, detail, symbol, date, source)))

    def _note(self, kind: str, detail: str, symbol: str | None) -> None:
        """An issue about this write's own changes (a merge): kept only if the write commits."""
        self._issues.append((False, self._issue(kind, detail, symbol, None, None)))

    def _issue(self, kind: str, detail: str, symbol: str | None, date: str | None, source: str | None) -> dict:
        return {
            "run_id": self.run_id, "logged": self._store._utcnow(), "date": date or self.day or self._store._today(), "kind": kind,
            "symbol": symbol, "source": source, "detail": _text(detail),
        }  # fmt: skip

    def _flush(self, committing: bool) -> None:
        if self._calls:
            self._insert(
                pd.DataFrame(self._calls, dtype=object),
                """INSERT INTO calls (run_id, ts, source, what, ok, rows, seconds, error) SELECT CAST(run_id AS BIGINT), CAST(ts AS TIMESTAMP),
                     source, what, CAST(ok AS BOOLEAN), CAST(rows AS BIGINT), CAST(seconds AS DOUBLE), CAST(error AS VARCHAR) FROM _md_in""",
            )
        issues = [issue for always, issue in self._issues if always or committing]
        if issues:
            self._insert(
                pd.DataFrame(issues, dtype=object),
                """INSERT INTO issues (run_id, logged, date, kind, symbol, source, detail) SELECT CAST(run_id AS BIGINT), CAST(logged AS TIMESTAMP),
                     CAST(date AS DATE), kind, CAST(symbol AS VARCHAR), CAST(source AS VARCHAR), detail FROM _md_in""",
            )
