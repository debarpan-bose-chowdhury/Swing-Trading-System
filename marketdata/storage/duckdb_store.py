"""The DuckDB store, the only code that knows DuckDB: one file, <home>/marketdata.duckdb, never inside the repository.

Symbols in, ids inside: writers take frames keyed by symbol (BAR_COLS, CAP_COLS, SURV_COLS) and map each symbol to its instrument_id
through instruments and symbol_links (an old symbol resolves to its newest); reads take ids and return both instrument_id and the
current symbol. Dates are ISO text in and out; prices come back float64 and volume int64.

Connections. DuckDB allows one read-write connection per file, and while it is open no other process may open the file (on Windows a
read-write connection blocks every other open). So a writing Store opens its read-write connection only inside write(), after taking
the WriterLock, and closes it when the write ends. A read-only Store keeps its connection until close(): a long-lived reader blocks
writers (on Windows completely), so close it, or use the Store as a context manager, as soon as the reads are done. Opening (either
way) retries with bounded backoff while the file is locked, then raises Busy. A Store and its connection are for one thread.
"""

import logging
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager, suppress
from datetime import UTC, date, datetime
from pathlib import Path

import duckdb
import pandas as pd

from marketdata.core.calendar import IST, STATUSES
from marketdata.core.links import combine, resolve
from marketdata.core.models import BAR_COLS, CAP_COLS, SURV_COLS, TRI_COLS, Action, Instrument
from marketdata.errors import Busy
from marketdata.storage import migrations
from marketdata.storage.lock import WriterLock

DB_NAME = "marketdata.duckdb"
REPO = Path(__file__).resolve().parents[2]
TEXT_MAX = 500  # longest error or detail text kept in runs, calls and issues
FIRST_WAIT, LONGEST_WAIT = 0.05, 2.0  # seconds between open attempts: doubling from the first, capped at the longest

LAST_SESSION = {
    "bars": "SELECT max(b.date) FROM bars b JOIN instruments i USING (instrument_id) WHERE i.kind = 'equity'",  # the whole stock market
    "caps": "SELECT max(date) FROM market_caps",
    "surveillance": "SELECT max(date) FROM surveillance",
    "tri": "SELECT max(date) FROM tri",
    "calendar": "SELECT max(date) FROM calendar",
}
# Columns besides instrument_id of the tables a merge of two ids moves.
KEYED_TABLES = {
    "bars": "date, open, high, low, close, prev_close, volume, value, open_interest, source, first_seen",
    "actions": "ex_date, kind, ratio, amount, source, first_seen",
    "market_caps": "date, market_cap, source",
    "surveillance": "date, list, stage, source",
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

log = logging.getLogger("marketdata.storage")


def _iso(field: str, value: str | None) -> None:
    if value is None:
        return
    try:
        ok = isinstance(value, str) and date.fromisoformat(value).isoformat() == value
    except ValueError:
        ok = False
    if not ok:
        raise ValueError(f"{field} must be an ISO date YYYY-MM-DD, got {value!r}")


def _need(frame: pd.DataFrame, cols: Iterable[str], what: str) -> None:
    missing = [c for c in cols if c not in frame.columns]
    if missing:
        raise ValueError(f"{what} lacks columns {missing}")


def _locked(exc: Exception) -> bool:
    """True when opening failed only because another connection holds the file."""
    text = str(exc).lower()
    return any(s in text for s in ("could not set lock", "conflicting lock", "being used by another process", "different configuration"))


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


class Store:
    """The market data store. Open with Store.open(); write inside write(); read with the read methods."""

    def __init__(self, home: Path, read_only: bool, wait_seconds: float, stale_after_hours: float, connect, sleep, clock, now, alive):
        self.home = home
        self.path = home / DB_NAME
        self.read_only = read_only
        self.wait_seconds = wait_seconds
        self.stale_after_hours = stale_after_hours
        self._connect_fn, self._sleep, self._clock, self._now, self._alive = connect, sleep, clock, now, alive
        self._con: duckdb.DuckDBPyConnection | None = None  # the reader's connection, or the writer's inside write()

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
        raises Busy; a missing database raises FileNotFoundError. Read-write creates home and applies missing migrations (under the
        writer lock, so another writer raises Busy). connect, sleep, clock (monotonic), now (aware datetime) and alive (PID check) are
        for tests; left None they resolve to duckdb.connect, time.sleep, time.monotonic and the real clock and check when called."""
        home = Path(home).expanduser()
        if (REPO / ".git").exists() and home.resolve().is_relative_to(REPO.resolve()):
            raise ValueError(f"the market data home must be outside the repository {REPO}: {home}")
        store = cls(home, read_only, wait_seconds, stale_after_hours, connect, sleep, clock, now, alive)
        if read_only:
            if not store.path.exists():
                raise FileNotFoundError(f"no market data store at {store.path}: run python -m marketdata backfill first")
            store._con = store._connect(read_only=True)
        else:
            home.mkdir(parents=True, exist_ok=True)
            store.migrate()
        return store

    def close(self) -> None:
        """Close the reader's connection, so a writer may open the file."""
        if self._con is not None and self.read_only:
            self._con.close()
            self._con = None

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ---------------------------------------------------------------- connections, time

    def _connect(self, read_only: bool) -> duckdb.DuckDBPyConnection:
        connect = self._connect_fn or duckdb.connect
        sleep = self._sleep or time.sleep
        clock = self._clock or time.monotonic
        start, wait = clock(), FIRST_WAIT
        while True:
            try:
                return connect(str(self.path), read_only=read_only)
            except duckdb.Error as exc:
                if not _locked(exc):
                    raise
                left = self.wait_seconds - (clock() - start)
                if left <= 0:
                    raise Busy(f"{self.path} stayed locked by another connection for {self.wait_seconds:g} s") from exc
                sleep(min(wait, left))
                wait = min(wait * 2, LONGEST_WAIT)

    @contextmanager
    def _reading(self) -> Iterator[duckdb.DuckDBPyConnection]:
        if self._con is not None:
            yield self._con
            return
        con = self._connect(read_only=True)  # a read-write Store outside write(): a short read-only connection
        try:
            yield con
        finally:
            con.close()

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

    # ---------------------------------------------------------------- schema and writes

    def migrate(self) -> int:
        """Apply the missing numbered migrations in one transaction (under the writer lock); returns the schema version."""
        self._writable()
        with WriterLock(self.home, self.stale_after_hours, alive=self._alive):
            con = self._connect(read_only=False)
            try:
                return migrations.migrate(con)
            finally:
                con.close()

    def schema_version(self) -> int:
        with self._reading() as con:
            return migrations.schema_version(con)

    @contextmanager
    def write(self, day: str | None, run_id: int) -> Iterator["Writer"]:
        """One transaction under the writer lock: every row written inside lands at the end, or none does (rollback on any exception,
        Ctrl-C included). day is the session written (None for writes not tied to one, e.g. a backfill: then a bar's first_seen is its
        own date). The run's runs row counts the write as ok or failed; calls and issues logged inside are kept even when it fails."""
        self._writable()
        _iso("day", day)
        if self._con is not None:
            raise RuntimeError("a write is already open on this store")
        with WriterLock(self.home, self.stale_after_hours, alive=self._alive):
            con = self._connect(read_only=False)
            self._con = con
            writer = Writer(self, con, day, run_id)
            started = self._utcnow()
            try:
                con.execute("BEGIN TRANSACTION")
                try:
                    yield writer
                    writer._flush()
                    self._record_run(con, run_id, started, day, None)
                    con.execute("COMMIT")
                except BaseException as exc:
                    self._rollback(con)
                    self._record_failure(con, writer, run_id, started, day, exc)
                    raise
            finally:
                writer._closed = True
                self._con = None
                con.close()

    @staticmethod
    def _rollback(con) -> None:
        with suppress(duckdb.Error):  # the failed statement or COMMIT may have ended the transaction already
            con.execute("ROLLBACK")

    def _record_run(self, con, run_id: int, started: datetime, day: str | None, error: str | None) -> None:
        failed = int(error is not None)
        con.execute(
            """INSERT INTO runs VALUES (?, ?, ?, ?, ?, 1, ?, ?)
               ON CONFLICT (run_id) DO UPDATE SET finished = excluded.finished, day = coalesce(excluded.day, runs.day),
                 writes = runs.writes + 1, failed = runs.failed + excluded.failed, error = coalesce(excluded.error, runs.error),
                 status = CASE WHEN runs.failed + excluded.failed = 0 THEN 'ok'
                               WHEN runs.failed + excluded.failed = runs.writes + 1 THEN 'failed' ELSE 'partial' END""",
            [int(run_id), started, self._utcnow(), "failed" if failed else "ok", day, failed, error],
        )

    def _record_failure(self, con, writer: "Writer", run_id: int, started: datetime, day: str | None, exc: BaseException) -> None:
        try:
            con.execute("BEGIN TRANSACTION")
            writer._flush()
            self._record_run(con, run_id, started, day, _text(f"{type(exc).__name__}: {exc}"))
            con.execute("COMMIT")
        except Exception:
            self._rollback(con)
            log.exception("Could not record the failed write of run %s", run_id)

    # ---------------------------------------------------------------- reads

    def bars(self, ids: Iterable[int] | None, start: str | None, end: str | None, as_of: str | None = None) -> pd.DataFrame:
        """instrument_id, BAR_COLS (symbol = the current symbol), source; ids None = every instrument; start, end inclusive (None =
        open); as_of keeps bars dated on or before it. open_interest is float64 (NaN for stocks)."""
        for f, v in (("start", start), ("end", end), ("as_of", as_of)):
            _iso(f, v)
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
            _iso(f, v)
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
        instruments listed on that day: listed on or before it (or unknown) and not delisted (delisted is the first day off the list)."""
        _iso("as_of", as_of)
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
        _iso("as_of", as_of)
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
        """instrument_id, SURV_COLS, source: each list as last known on or before as_of (None = the newest of each)."""
        _iso("as_of", as_of)
        where, params = _where(("date <= ?::DATE", as_of))
        return self._frame(
            f"WITH d AS (SELECT list, max(date) AS date FROM surveillance{where} GROUP BY list)"
            " SELECT s.instrument_id, CAST(s.date AS VARCHAR) AS date, s.list, i.symbol, s.stage, s.source"
            " FROM surveillance s JOIN d USING (list, date) JOIN instruments i USING (instrument_id) ORDER BY s.list, i.symbol",
            params,
        )

    def tri(self, name: str, start: str | None, end: str | None) -> pd.DataFrame:
        """TRI_COLS and source for one total return index, start to end inclusive (None = open)."""
        _iso("start", start)
        _iso("end", end)
        where, params = _where(('"index" = ?', name), ("date >= ?::DATE", start), ("date <= ?::DATE", end))
        return self._frame(f'SELECT "index", CAST(date AS VARCHAR) AS date, value, source FROM tri{where} ORDER BY date', params)

    def last_session(self, dataset: str) -> str | None:
        """The newest date stored for dataset ("bars": the stock market; "caps", "surveillance", "tri", "calendar"), None when empty."""
        if dataset not in LAST_SESSION:
            raise ValueError(f"dataset must be one of {sorted(LAST_SESSION)}, got {dataset!r}")
        newest = self._scalar(LAST_SESSION[dataset])
        return None if newest is None else newest.isoformat()

    def runs(self, limit: int = 20) -> pd.DataFrame:
        """The newest runs first: run_id, started, finished (UTC), status (ok, failed, partial), day, writes, failed, error."""
        return self._frame(
            "SELECT run_id, CAST(started AS VARCHAR) AS started, CAST(finished AS VARCHAR) AS finished, status, CAST(day AS VARCHAR) AS day,"
            " writes, failed, error FROM runs ORDER BY run_id DESC LIMIT ?",
            [int(limit)],
        )

    def issues(self, since: str | None = None) -> pd.DataFrame:
        """Issues about days on or after since (None = all), in the order logged."""
        _iso("since", since)
        where, params = _where(("date >= ?::DATE", since))
        return self._frame(
            "SELECT issue_id, run_id, CAST(date AS VARCHAR) AS date, kind, symbol, source, detail, CAST(logged AS VARCHAR) AS logged"
            f" FROM issues{where} ORDER BY issue_id",
            params,
        )


class Writer:
    """The writes of one Store.write() transaction. Every frame names its symbols; each must be known (an instrument, or an older
    symbol linked to one), else ValueError names it. A row's source comes from a source column or the source argument."""

    def __init__(self, store: Store, con: duckdb.DuckDBPyConnection, day: str | None, run_id: int):
        self._store, self._con, self.day, self.run_id = store, con, day, int(run_id)
        self._calls: list[dict] = []
        self._issues: list[dict] = []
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

    def _chains(self) -> tuple[dict[str, int], dict[str, str]]:
        """(newest symbol of a chain -> its instrument_id, old symbol -> newest symbol). A symbol linked to two new ones follows the
        latest link."""
        links = self._con.sql("SELECT old, new FROM symbol_links ORDER BY date DESC, old, new").to_arrow_table().to_pandas()
        newest = resolve(combine(links))
        chain: dict[str, int] = {}
        for symbol, iid in self._con.sql("SELECT symbol, instrument_id FROM instruments ORDER BY instrument_id").fetchall():
            chain.setdefault(newest.get(symbol, symbol), iid)
        return chain, newest

    def _ids(self, symbols: pd.Series) -> pd.Series:
        chain, newest = self._chains()
        found = {s: chain.get(newest.get(s, s)) for s in pd.unique(symbols)}
        unknown = sorted(str(s) for s, iid in found.items() if iid is None)
        if unknown:
            raise ValueError(
                f"unknown symbol(s) {unknown[:10]}{' and more' if len(unknown) > 10 else ''} ({len(unknown)} in all): upsert their instruments first"
            )
        return symbols.map(found).astype("int64")

    def _keyed(self, df: pd.DataFrame, cols, key: list[str], source: str | None, what: str) -> pd.DataFrame:
        """df's cols with instrument_id for symbol and a source column; ValueError on a missing column, source or a repeated key."""
        _need(df, cols, what)
        out = df[list(cols)].copy()
        if "source" in df.columns:
            out["source"] = df["source"].to_numpy()
        elif source is not None:
            out["source"] = source
        else:
            raise ValueError(f"{what} need a source: a source column or source=")
        if out["source"].isna().any():
            raise ValueError(f"{what} have rows without a source")
        out["instrument_id"] = self._ids(out["symbol"]).to_numpy()
        dup = out.duplicated(key, keep=False)
        if dup.any():
            raise ValueError(f"{what} repeat a key {key} (a renamed symbol counts as its newest): {out.loc[dup, ['symbol', *key[1:]]].head(5).values.tolist()}")
        return out

    def upsert_bars(self, df: pd.DataFrame, source: str | None = None) -> None:
        """BAR_COLS (+ source). A stored (instrument, date) is replaced, values and source; its first_seen keeps the earliest."""
        self._open()
        if df.empty:
            return
        frame = self._keyed(df, BAR_COLS, ["instrument_id", "date"], source, "bars")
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

    def upsert_actions(self, actions: list[Action], first_seen: str) -> None:
        """Store actions keyed (instrument, ex_date, kind): the same action from two sources is stored once (the first given wins in
        one call; a later call replaces values and source). first_seen, the day the store learned of them, keeps the earliest."""
        self._open()
        _iso("first_seen", first_seen)
        if not actions:
            return
        ids = self._ids(pd.Series([a.symbol for a in actions], dtype=object))
        rows: dict[tuple, tuple] = {}
        for a, iid in zip(actions, ids, strict=True):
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

    def upsert_instruments(self, instruments: list[Instrument]) -> dict[str, int]:
        """Store instruments; returns symbol -> instrument_id. A symbol on a known chain (an older or newer symbol of a stored
        instrument, through symbol_links) reuses that id: its newest symbol renames the row, an older one changes nothing. A new
        chain gets the next id. listed keeps the earliest date; the other fields are replaced. Underlyings must be stored or given."""
        self._open()
        chain, newest = self._chains()
        next_id = self._con.sql("SELECT coalesce(max(instrument_id), 0) + 1 FROM instruments").fetchall()[0][0]
        out: dict[str, int] = {}
        rows: dict[int, dict] = {}
        for inst in sorted(instruments, key=lambda i: i.kind in ("future", "option")):  # stable: underlyings before contracts
            head = newest.get(inst.symbol, inst.symbol)
            iid = chain.get(head)
            if iid is None:
                iid, next_id = next_id, next_id + 1
                chain[head] = iid
            elif head != inst.symbol:
                out[inst.symbol] = iid
                continue
            under = None
            if inst.underlying is not None:
                under = chain.get(newest.get(inst.underlying, inst.underlying))
                if under is None:
                    raise ValueError(f"unknown underlying {inst.underlying!r} of {inst.symbol}")
            rows[iid] = {
                "instrument_id": iid, "kind": inst.kind, "segment": inst.segment, "symbol": inst.symbol, "underlying_id": under,
                "expiry": inst.expiry, "strike": inst.strike, "option_type": inst.option_type, "lot_size": inst.lot_size,
                "tick_size": inst.tick_size, "isin": inst.isin, "series": inst.series, "name": inst.name, "listed": inst.listed,
                "delisted": inst.delisted,
            }  # fmt: skip
            out[inst.symbol] = iid
        if rows:
            sets = ", ".join(f"{c} = excluded.{c}" for c in INSTRUMENT_ATTRS)
            self._insert(
                pd.DataFrame(list(rows.values()), dtype=object),
                f"""INSERT INTO instruments SELECT CAST(instrument_id AS BIGINT), kind, segment, symbol, CAST(underlying_id AS BIGINT),
                      CAST(expiry AS DATE), CAST(strike AS DOUBLE), CAST(option_type AS VARCHAR), CAST(lot_size AS INTEGER),
                      CAST(tick_size AS DOUBLE), CAST(isin AS VARCHAR), CAST(series AS VARCHAR), CAST(name AS VARCHAR), CAST(listed AS DATE),
                      CAST(delisted AS DATE) FROM _md_in
                    ON CONFLICT (instrument_id) DO UPDATE SET {sets}, listed = least(instruments.listed, excluded.listed)""",
            )
        return out

    def add_links(self, df: pd.DataFrame, source: str | None = None) -> None:
        """Store symbol links (old, new, date + source). Instruments that a link now puts on one chain are merged into the oldest id:
        their rows move to it (a row already there for the same key wins), the row takes the newest symbol's fields and the earliest
        listing, and an issue of kind "merge" records it."""
        self._open()
        _need(df, ("old", "new", "date"), "links")
        frame = df[["old", "new", "date"]].copy()
        frame["source"] = df["source"].to_numpy() if "source" in df.columns else source
        if frame["source"].isna().any():
            raise ValueError("links need a source: a source column or source=")
        frame = frame[frame.old != frame.new].drop_duplicates(["old", "new", "date"])
        if frame.empty:
            return
        self._insert(
            frame,
            "INSERT INTO symbol_links SELECT old, new, CAST(date AS DATE), source FROM _md_in"
            " ON CONFLICT (old, new, date) DO UPDATE SET source = excluded.source",
        )
        chain, newest = {}, self._chains()[1]
        for iid, symbol in self._con.sql("SELECT instrument_id, symbol FROM instruments ORDER BY instrument_id").fetchall():
            chain.setdefault(newest.get(symbol, symbol), []).append((iid, symbol))
        for head, members in chain.items():
            if len(members) > 1:
                self._merge(head, members)

    def _merge(self, head: str, members: list[tuple[int, str]]) -> None:
        ids = [iid for iid, _ in members]
        keep, drop = ids[0], ids[1:]
        for table, cols in KEYED_TABLES.items():
            self._con.execute(
                f"INSERT INTO {table} BY NAME SELECT ?::BIGINT AS instrument_id, {cols} FROM {table}"
                " WHERE instrument_id IN (SELECT unnest(?::BIGINT[])) ON CONFLICT DO NOTHING",
                [keep, drop],
            )
            self._con.execute(f"DELETE FROM {table} WHERE instrument_id IN (SELECT unnest(?::BIGINT[]))", [drop])
        src = next((iid for iid, symbol in members if symbol == head), keep)
        if src != keep:
            sets = ", ".join(f"{c} = s.{c}" for c in INSTRUMENT_ATTRS)
            self._con.execute(f"UPDATE instruments AS t SET {sets} FROM instruments AS s WHERE t.instrument_id = ? AND s.instrument_id = ?", [keep, src])
        self._con.execute(
            "UPDATE instruments SET listed = (SELECT min(listed) FROM instruments WHERE instrument_id IN (SELECT unnest(?::BIGINT[]))) WHERE instrument_id = ?",
            [ids, keep],
        )
        self._con.execute("UPDATE instruments SET underlying_id = ? WHERE underlying_id IN (SELECT unnest(?::BIGINT[]))", [keep, drop])
        self._con.execute("DELETE FROM instruments WHERE instrument_id IN (SELECT unnest(?::BIGINT[]))", [drop])
        merged = ", ".join(f"{symbol} ({iid})" for iid, symbol in members)
        self.log_issue("merge", f"one chain ending in {head}: {merged} merged into id {keep}")

    def upsert_caps(self, df: pd.DataFrame, source: str | None = None) -> None:
        """CAP_COLS (+ source), keyed (instrument, date); a stored row is replaced."""
        self._open()
        if df.empty:
            return
        frame = self._keyed(df, CAP_COLS, ["instrument_id", "date"], source, "caps")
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
            _iso("calendar date", d)
        if days:
            frame = pd.DataFrame({"date": list(days), "status": list(days.values())})
            self._insert(frame, "INSERT INTO calendar SELECT CAST(date AS DATE), status FROM _md_in ON CONFLICT (date) DO UPDATE SET status = excluded.status")

    def upsert_surveillance(self, df: pd.DataFrame, source: str | None = None) -> None:
        """SURV_COLS (+ source). Each (date, list) in df is a snapshot: it replaces every stored row of that list on that date, so a
        stock that left the list doesn't linger."""
        self._open()
        if df.empty:
            return
        frame = self._keyed(df, SURV_COLS, ["instrument_id", "date", "list"], source, "surveillance rows")
        self._insert(
            frame,
            """DELETE FROM surveillance s USING (SELECT DISTINCT CAST(date AS DATE) AS date, list FROM _md_in) d
               WHERE s.date = d.date AND s.list = d.list""",
        )
        self._insert(frame, "INSERT INTO surveillance SELECT CAST(date AS DATE), list, instrument_id, CAST(stage AS VARCHAR), source FROM _md_in")

    def upsert_tri(self, df: pd.DataFrame, source: str | None = None) -> None:
        """TRI_COLS (+ source), keyed (index, date); a stored row is replaced."""
        self._open()
        _need(df, TRI_COLS, "tri")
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
        """Record an issue (a rejected row, a gap, drift, a merge) about date (default: the write's day, else today in IST); kept even
        when the write fails."""
        self._open()
        _iso("date", date)
        self._issues.append(
            {
                "run_id": self.run_id, "logged": self._store._utcnow(), "date": date or self.day or self._store._today(), "kind": kind,
                "symbol": symbol, "source": source, "detail": _text(detail),
            }
        )  # fmt: skip

    def _flush(self) -> None:
        if self._calls:
            self._insert(
                pd.DataFrame(self._calls, dtype=object),
                """INSERT INTO calls (run_id, ts, source, what, ok, rows, seconds, error) SELECT CAST(run_id AS BIGINT), CAST(ts AS TIMESTAMP),
                     source, what, CAST(ok AS BOOLEAN), CAST(rows AS BIGINT), CAST(seconds AS DOUBLE), CAST(error AS VARCHAR) FROM _md_in""",
            )
        if self._issues:
            self._insert(
                pd.DataFrame(self._issues, dtype=object),
                """INSERT INTO issues (run_id, logged, date, kind, symbol, source, detail) SELECT CAST(run_id AS BIGINT), CAST(logged AS TIMESTAMP),
                     CAST(date AS DATE), kind, CAST(symbol AS VARCHAR), CAST(source AS VARCHAR), detail FROM _md_in""",
            )
