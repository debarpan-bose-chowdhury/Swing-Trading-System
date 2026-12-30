"""The DuckDB store: one transaction a write, upserts by key, ids that survive renames, point-in-time reads, bounded reader waits."""

import logging
import threading
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import pytest

from marketdata.core.models import BAR_COLS, Action, Instrument
from marketdata.core.names import kept_links, older_names
from marketdata.errors import Busy
from marketdata.storage.duckdb_store import DB_NAME, Store
from marketdata.storage.migrations import MIGRATIONS

REPO = Path(__file__).resolve().parents[2]


def weekdays(start: str, n: int) -> list[str]:
    d, out = date.fromisoformat(start), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def bars(symbol: str, dates: list[str], close: float = 100.0, source: str = "nse_files", oi=None) -> pd.DataFrame:
    n = len(dates)
    return pd.DataFrame(
        {
            "symbol": symbol,
            "date": dates,
            "open": close,
            "high": close + 1,
            "low": close - 1,
            "close": close,
            "prev_close": close,
            "volume": np.arange(1, n + 1, dtype="int64") * 100,
            "value": close * 100.0,
            "open_interest": oi,
            "source": source,
        }
    )


def equity(symbol: str, **kw) -> Instrument:
    return Instrument(symbol=symbol, kind="equity", series="EQ", listed=kw.pop("listed", "2010-01-04"), **kw)


@pytest.fixture
def store(tmp_path):
    s = Store.open(tmp_path, read_only=False)
    yield s
    s.close()


def seed(store, symbols=("AAA",), run_id=1) -> dict[str, int]:
    with store.write(None, run_id) as w:
        return w.upsert_instruments([equity(s) for s in symbols])


def test_write_is_all_or_nothing(store):
    with pytest.raises(RuntimeError, match="boom"):
        with store.write("2020-01-02", 7) as w:
            w.upsert_instruments([equity("AAA")])
            w.upsert_bars(bars("AAA", ["2020-01-02"]))
            w.log_issue("reject", "close below low", symbol="AAA")
            raise RuntimeError("boom")
    assert store.bars(None, None, None).empty
    assert store.instruments().empty
    run = store.runs(5).iloc[0]
    assert (run.run_id, run.status, run.failed) == (7, "failed", 1) and "boom" in run.error
    assert store.issues("2020-01-01").kind.tolist() == ["reject"]  # the audit trail of a failed write is kept


def test_upsert_replaces_same_key(store):
    ids = seed(store)
    with store.write("2020-01-02", 2) as w:
        w.upsert_bars(bars("AAA", ["2020-01-02"], close=100.0, source="yahoo"))
    with store.write("2020-01-03", 3) as w:
        w.upsert_bars(bars("AAA", ["2020-01-02"], close=105.0, source="nse_files"))
    got = store.bars([ids["AAA"]], None, None)
    assert len(got) == 1
    assert (got.close.iloc[0], got.source.iloc[0]) == (105.0, "nse_files")
    con = duckdb.connect(str(store.path), read_only=True)
    try:
        assert con.sql("select cast(first_seen as varchar) from bars").fetchall() == [("2020-01-02",)]  # earliest kept
    finally:
        con.close()


def test_rename_keeps_one_id(store):
    with store.write(None, 1) as w:
        old = w.upsert_instruments([equity("OLDNAME")])["OLDNAME"]
        w.upsert_bars(bars("OLDNAME", weekdays("2020-01-01", 3), close=10.0))
    with store.write(None, 2) as w:
        w.add_links(pd.DataFrame({"old": ["OLDNAME"], "new": ["NEWNAME"], "date": ["2020-02-03"], "source": ["manual"]}))
        new = w.upsert_instruments([equity("NEWNAME", listed="2020-02-03")])["NEWNAME"]
        w.upsert_bars(bars("NEWNAME", weekdays("2020-02-03", 2), close=11.0))
        again = w.upsert_instruments([equity("OLDNAME")])["OLDNAME"]
    assert old == new == again
    got = store.bars([old], None, None)
    assert len(got) == 5 and set(got.symbol) == {"NEWNAME"} and set(got.instrument_id) == {old}
    inst = store.instruments("equity")
    assert inst.symbol.tolist() == ["NEWNAME"] and inst.listed.tolist() == ["2010-01-04"]  # the earliest listing stays


def test_an_etf_whose_isin_changed_keeps_its_series(store):
    """A fund's ISIN changes on a scheme merger while its symbol stays (ICICIGOLD on the 2007 fill): the same fund house's new ISIN
    is the same ETF, so its bars go on one series. A company's other security under its symbol is still refused, and another fund
    house's ISIN still takes a new id."""
    with store.write("2020-01-01", 1) as w:
        etf = w.upsert_instruments([equity("ICICIGOLD", isin="INF109KC1NT3")])["ICICIGOLD"]
        w.upsert_bars(bars("ICICIGOLD", weekdays("2020-01-01", 2)))
    with store.write("2020-01-03", 2) as w:
        again = w.upsert_instruments([equity("ICICIGOLD", isin="INF109KB1WY5")])["ICICIGOLD"]
        w.upsert_bars(bars("ICICIGOLD", ["2020-01-03"]))
    assert again == etf and store.instruments("equity")["isin"].tolist() == ["INF109KB1WY5"]
    assert len(store.bars([etf], None, None)) == 3
    with store.write("2020-01-06", 3) as w:
        other = w.upsert_instruments([equity("ICICIGOLD", isin="INF200KA1FS1")])["ICICIGOLD"]  # another fund house
        assert other != etf
        w.upsert_instruments([equity("ACME", isin="INE111A01011")])
        with pytest.raises(ValueError, match="give it its own symbol"):
            w.upsert_instruments([equity("ACME", isin="INE111A02019")])
    moved = store.issues(kinds=["fund_house_changed"])
    assert list(moved.symbol) == ["ICICIGOLD"] and "INF200KA1FS1" in moved.detail.iloc[0]


def test_link_after_both_exist_merges_into_one_series(store):
    with store.write(None, 1) as w:
        ids = w.upsert_instruments([equity("OLDNAME"), equity("NEWNAME", listed="2020-02-03")])
        w.upsert_bars(bars("OLDNAME", weekdays("2020-01-01", 3)))
        w.upsert_bars(bars("NEWNAME", weekdays("2020-02-03", 2)))
        w.upsert_actions([Action("NEWNAME", "2020-02-04", "dividend", None, 2.0, "nse_site")], first_seen="2020-02-01")
    assert ids["OLDNAME"] != ids["NEWNAME"]
    with store.write(None, 2) as w:
        w.add_links(pd.DataFrame({"old": ["OLDNAME"], "new": ["NEWNAME"], "date": ["2020-02-03"]}), source="ISIN")
    keep = min(ids.values())
    assert store.instruments().instrument_id.tolist() == [keep]
    got = store.bars(None, None, None)
    assert len(got) == 5 and set(got.instrument_id) == {keep} and set(got.symbol) == {"NEWNAME"}
    assert [a.symbol for a in store.actions([keep], None, None)] == ["NEWNAME"]


def test_unknown_symbol_raises_naming_it(store):
    seed(store)
    with pytest.raises(ValueError, match="ZZZ"):
        with store.write("2020-01-02", 2) as w:
            w.upsert_bars(pd.concat([bars("AAA", ["2020-01-02"]), bars("ZZZ", ["2020-01-02"])]))
    with pytest.raises(ValueError, match="QQQ"):
        with store.write("2020-01-02", 3) as w:
            w.upsert_actions([Action("QQQ", "2020-01-02", "split", 5.0, None, "nse_site")], first_seen="2020-01-02")
    assert store.bars(None, None, None).empty


def test_as_of_hides_late_action(store):
    ids = seed(store)
    with store.write("2020-02-01", 2) as w:
        w.upsert_actions([Action("AAA", "2020-01-10", "split", 5.0, None, "nse_site")], first_seen="2020-02-01")
    assert store.actions([ids["AAA"]], "2020-01-01", "2020-12-31", as_of="2020-01-20") == []
    seen = store.actions([ids["AAA"]], "2020-01-01", "2020-12-31", as_of="2020-02-01")
    assert seen == [Action("AAA", "2020-01-10", "split", 5.0, None, "nse_site")]


def test_same_action_from_two_sources_stored_once_first_seen_earliest(store):
    ids = seed(store)
    with store.write(None, 2) as w:
        w.upsert_actions(
            [Action("AAA", "2020-01-10", "split", 5.0, None, "nse_site"), Action("AAA", "2020-01-10", "split", 5.0, None, "yahoo")],
            first_seen="2020-01-08",
        )
    with store.write(None, 3) as w:
        w.upsert_actions([Action("AAA", "2020-01-10", "split", 5.0, None, "yahoo")], first_seen="2020-03-01")
    got = store.actions([ids["AAA"]], None, None, as_of="2020-02-01")  # before the second call's first_seen
    assert got == [Action("AAA", "2020-01-10", "split", 5.0, None, "yahoo")]  # one row; source replaced, first_seen kept


def test_drop_actions_counts_the_rows_it_deleted(store):
    """drop_actions deleted silently, so a run couldn't say how many stored actions a replacing group took away."""
    ids = seed(store)
    with store.write(None, 2) as w:
        two = [Action("AAA", "2020-01-10", "split", 5.0, None, "nse_site"), Action("AAA", "2020-01-10", "bonus", 2.0, None, "nse_site")]
        w.upsert_actions(two, "2020-01-08")
    with store.write(None, 3) as w:
        gone = w.drop_actions([(ids["AAA"], "2020-01-10", "split"), (ids["AAA"], "2020-01-10", "split"), (ids["AAA"], "2020-01-11", "bonus")])
        assert gone == 1 and w.drop_actions([]) == 0
    assert [a.kind for a in store.actions([ids["AAA"]], None, None)] == ["bonus"]


def test_action_frame_gives_first_seen_when_asked(store):
    ids = seed(store)
    with store.write(None, 2) as w:
        w.upsert_actions([Action("AAA", "2020-01-10", "split", 5.0, None, "nse_site")], "2020-01-08")
    assert list(store.action_frame(None, None, None).columns) == ["instrument_id", "ex_date", "kind", "ratio", "amount", "source"]
    got = store.action_frame([ids["AAA"]], None, None, with_seen=True)
    assert got[["kind", "first_seen"]].values.tolist() == [["split", "2020-01-08"]]


def test_bars_as_of_and_window(store):
    ids = seed(store)
    days = weekdays("2020-01-01", 10)
    with store.write(None, 2) as w:
        w.upsert_bars(bars("AAA", days))
    assert store.bars([ids["AAA"]], days[2], days[6]).date.tolist() == days[2:7]
    assert store.bars([ids["AAA"]], None, None, as_of=days[3]).date.tolist() == days[:4]


def test_read_types(store):
    ids = seed(store, ("AAA", "BBB"))
    with store.write(None, 2) as w:
        w.upsert_bars(pd.concat([bars("AAA", weekdays("2020-01-01", 2)), bars("BBB", weekdays("2020-01-01", 2))]))
    got = store.bars(list(ids.values()), None, None)
    assert list(got.columns) == ["instrument_id", *BAR_COLS, "source"]
    assert got.date.iloc[0] == "2020-01-01" and isinstance(got.date.iloc[0], str)
    assert got.instrument_id.dtype == "int64" and got.volume.dtype == "int64"
    for col in ("open", "high", "low", "close", "prev_close", "value", "open_interest"):
        assert got[col].dtype == "float64", col


def test_option_rows_fit(store):
    nifty = Instrument(symbol="NIFTY 50", kind="index", segment="CM")
    opt = Instrument(
        symbol="NIFTY26DEC24000CE",
        kind="option",
        segment="FO",
        underlying="NIFTY 50",
        expiry="2026-12-29",
        strike=24000.0,
        option_type="CE",
        lot_size=75,
        tick_size=0.05,
    )
    with store.write(None, 1) as w:
        ids = w.upsert_instruments([opt, nifty])
        w.upsert_bars(bars("NIFTY26DEC24000CE", ["2026-12-14"], close=210.5, oi=12345), kind="option")
    got = store.instruments("option")
    row = got.iloc[0]
    assert (row.symbol, row.underlying, row.underlying_id, row.expiry, row.strike, row.option_type, row.lot_size) == (
        "NIFTY26DEC24000CE",
        "NIFTY 50",
        ids["NIFTY 50"],
        "2026-12-29",
        24000.0,
        "CE",
        75,
    )
    assert store.bars([ids["NIFTY26DEC24000CE"]], None, None).open_interest.tolist() == [12345.0]


def test_instruments_as_of(store):
    with store.write(None, 1) as w:
        w.upsert_instruments(
            [equity("AAA", listed="2015-01-01"), equity("BBB", listed="2010-01-01", delisted="2018-06-01"), equity("CCC", listed="2020-01-01")]
        )
    assert store.instruments("equity", as_of="2017-01-02").symbol.tolist() == ["AAA", "BBB"]
    assert store.instruments("equity", as_of="2019-01-02").symbol.tolist() == ["AAA"]
    assert store.instruments("index").empty


def test_reference_sets_round_trip(store):
    seed(store, ("AAA", "BBB"))
    with store.write("2020-01-03", 2) as w:
        w.upsert_caps(
            pd.DataFrame({"symbol": ["AAA", "BBB", "AAA"], "date": ["2020-01-02", "2020-01-02", "2020-01-03"], "market_cap": [1e9, 2e9, 1.1e9]}),
            source="nse_site",
        )
        w.set_calendar({"2020-01-02": "trading", "2020-01-04": "special", "2020-01-06": "holiday"})
        w.upsert_surveillance(
            pd.DataFrame(
                {"date": ["2020-01-02", "2020-01-02", "2020-01-03"], "list": ["ASM", "ASM", "GSM"], "symbol": ["AAA", "BBB", "AAA"], "stage": ["1", "2", "I"]}
            ),
            source="nse_site",
        )
        w.upsert_tri(pd.DataFrame({"index": ["NIFTY 50 TRI"] * 2, "date": ["2020-01-02", "2020-01-03"], "value": [17000.0, 17100.0]}), source="niftyindices")
    assert store.caps("2020-01-02")[["symbol", "date", "market_cap"]].values.tolist() == [["AAA", "2020-01-02", 1e9], ["BBB", "2020-01-02", 2e9]]
    assert store.caps(None).symbol.tolist() == ["AAA"]
    assert store.calendar() == {"2020-01-02": "trading", "2020-01-04": "special", "2020-01-06": "holiday"}
    assert store.surveillance("2020-01-02")[["date", "list", "symbol", "stage"]].values.tolist() == [
        ["2020-01-02", "ASM", "AAA", "1"],
        ["2020-01-02", "ASM", "BBB", "2"],
    ]
    assert store.surveillance("2020-01-03")[["date", "list", "symbol", "stage"]].values.tolist() == [["2020-01-03", "GSM", "AAA", "I"]]
    assert store.tri("NIFTY 50 TRI", "2020-01-03", None).value.tolist() == [17100.0]
    with store.write("2020-01-02", 3) as w:  # a day's list is a snapshot: writing it again replaces that list on that day
        w.upsert_surveillance(pd.DataFrame({"date": ["2020-01-02"], "list": ["ASM"], "symbol": ["BBB"], "stage": ["3"]}), source="nse_site")
    assert store.surveillance("2020-01-02")[["symbol", "stage"]].values.tolist() == [["BBB", "3"]]


def test_surveillance_list_empty_in_the_newest_snapshot_has_no_members(store):
    """surveillance() took each list's newest date on its own, so a list empty in today's snapshot (no rows) kept yesterday's members
    for ever; the lists arrive as one snapshot a session, so only the newest snapshot's rows count."""
    seed(store, ("AAA", "BBB"))
    with store.write("2020-01-03", 2) as w:
        w.upsert_surveillance(
            pd.DataFrame(
                {"date": ["2020-01-02", "2020-01-02", "2020-01-03"], "list": ["ASM", "GSM", "GSM"], "symbol": ["AAA", "BBB", "BBB"], "stage": ["1", "I", "I"]}
            ),
            source="nse_site",
        )
    assert store.surveillance(None)[["date", "list", "symbol"]].values.tolist() == [["2020-01-03", "GSM", "BBB"]]
    assert store.surveillance("2020-01-02")[["list", "symbol"]].values.tolist() == [["ASM", "AAA"], ["GSM", "BBB"]]


def test_source_is_required(store):
    seed(store)
    with pytest.raises(ValueError, match="source"):
        with store.write(None, 2) as w:
            w.upsert_bars(bars("AAA", ["2020-01-02"]).drop(columns="source"))


def test_last_session(store):
    assert store.last_session("bars") is None
    ids = seed(store, ("AAA",))
    with store.write(None, 2) as w:
        w.upsert_instruments([Instrument(symbol="NIFTY 50", kind="index")])
        w.upsert_bars(bars("AAA", ["2020-01-02", "2020-01-03"]))
        w.upsert_bars(bars("NIFTY 50", ["2020-01-06"]), kind="index")  # an index day ahead of the stocks doesn't make the market current
        w.upsert_caps(pd.DataFrame({"symbol": ["AAA"], "date": ["2020-01-03"], "market_cap": [1e9]}), source="nse_site")
        w.set_calendar({"2020-12-25": "holiday"})
        w.upsert_tri(pd.DataFrame({"index": ["NIFTY 50 TRI"], "date": ["2020-01-02"], "value": [1.0]}), source="niftyindices")
    assert ids
    assert store.last_session("bars") == "2020-01-03"
    assert store.last_session("caps") == "2020-01-03"
    assert store.last_session("calendar") == "2020-12-25"
    assert store.last_session("tri") == "2020-01-02"
    assert store.last_session("surveillance") is None
    with pytest.raises(ValueError, match="dataset"):
        store.last_session("prices")


def test_runs_calls_and_issues(store):
    seed(store, run_id=5)
    with pytest.raises(RuntimeError):
        with store.write("2020-01-03", 5) as w:
            raise RuntimeError("step two failed")
    with store.write("2020-01-03", 6) as w:
        w.log_call("nse_files", "bhavcopy 2020-01-03", ok=True, rows=2100, seconds=0.4)
        w.log_issue("gap", "ASM list not published", date="2020-01-02", source="nse_site")
    runs = store.runs(10)
    assert runs.run_id.tolist() == [6, 5] and runs.status.tolist() == ["ok", "partial"]
    assert store.issues("2020-01-03").empty
    got = store.issues("2020-01-02")
    assert got[["run_id", "date", "kind", "source"]].values.tolist() == [[6, "2020-01-02", "gap", "nse_site"]]
    con = duckdb.connect(str(store.path), read_only=True)
    try:
        assert con.sql("select run_id, source, ok, rows from calls").fetchall() == [(6, "nse_files", True, 2100)]
    finally:
        con.close()


def test_a_store_newer_than_the_code_is_refused(tmp_path):
    """S1-MD-075: a layout this code does not know was read as if it were current."""
    Store.open(tmp_path, read_only=False).close()
    with duckdb.connect(str(tmp_path / DB_NAME)) as con:
        con.execute("UPDATE meta SET value = '99' WHERE key = 'schema_version'")
    for read_only in (True, False):
        with pytest.raises(ValueError, match="schema 99, newer than this code's .*: update the code"):
            Store.open(tmp_path, read_only=read_only)


def test_migrate_from_empty_and_idempotent(tmp_path):
    s = Store.open(tmp_path, read_only=False)
    newest = max(MIGRATIONS)
    assert s.schema_version() == newest
    assert s.migrate() == newest
    assert s.migrate() == newest
    con = duckdb.connect(str(tmp_path / DB_NAME), read_only=True)
    try:
        assert con.sql("select key, value from meta").fetchall() == [("schema_version", str(newest))]
    finally:
        con.close()


def test_read_only_store_refuses_writes(store):
    seed(store)
    with Store.open(store.home, read_only=True) as reader:
        with pytest.raises(ValueError, match="read-only"):
            with reader.write(None, 2):
                pass
        assert len(reader.instruments()) == 1


def test_missing_store_read_only(tmp_path):
    with pytest.raises(FileNotFoundError):
        Store.open(tmp_path, read_only=True)


def test_home_inside_repo_refused(tmp_path):
    with pytest.raises(ValueError, match="repository"):
        Store.open(REPO / "marketdata-home-test", read_only=False)
    assert not (REPO / "marketdata-home-test").exists()


def test_reader_waits_then_reads_committed(store):
    ids = seed(store)
    writing, release, done = threading.Event(), threading.Event(), threading.Event()

    def writer():
        try:
            with store.write("2020-01-02", 2) as w:
                w.upsert_bars(bars("AAA", ["2020-01-02"]))
                writing.set()
                release.wait(5)
        finally:
            done.set()

    waits = []

    def sleep(seconds):  # the reader's back-off: let the writer commit, then try again
        waits.append(seconds)
        release.set()
        done.wait(5)

    t = threading.Thread(target=writer)
    t.start()
    assert writing.wait(5)
    with Store.open(store.home, read_only=True, wait_seconds=2, sleep=sleep) as reader:
        got = reader.bars([ids["AAA"]], None, None)
    t.join(5)
    assert waits and sum(waits) <= 2
    assert got.date.tolist() == ["2020-01-02"]


def test_reader_retries_a_locked_file(store):
    seed(store)
    calls, waits = [], []

    def connect(path, read_only):
        calls.append(read_only)
        if len(calls) <= 2:
            raise duckdb.IOException(f'IO Error: Could not set lock on file "{path}": Conflicting lock is held in python (PID 1)')
        return duckdb.connect(path, read_only=read_only)

    with Store.open(store.home, read_only=True, wait_seconds=10, connect=connect, sleep=waits.append) as reader:
        assert len(reader.instruments()) == 1
    assert calls == [True, True, True] and len(waits) == 2 and waits[1] > waits[0]


def test_reader_gives_up_with_busy(store):
    seed(store)
    now = [0.0]

    def connect(path, read_only):
        raise duckdb.IOException(f'IO Error: Could not set lock on file "{path}": Conflicting lock is held')

    def sleep(seconds):
        now[0] += seconds

    with pytest.raises(Busy):
        Store.open(store.home, read_only=True, wait_seconds=3, connect=connect, sleep=sleep, clock=lambda: now[0])
    assert now[0] == pytest.approx(3.0)


def test_other_open_errors_are_not_retried(store):
    seed(store)

    def connect(path, read_only):
        raise duckdb.IOException("IO Error: Cannot open file: permission denied")

    with pytest.raises(duckdb.IOException):
        Store.open(store.home, read_only=True, connect=connect, sleep=lambda s: pytest.fail("retried"))


def test_second_writer_is_busy(store):
    seed(store)
    with store.write(None, 2):
        with pytest.raises(Busy):
            with Store.open(store.home, read_only=False, wait_seconds=0).write(None, 3):
                pass


def test_holds_lock_while_the_hold_is_open_and_not_taken_over(store):
    """holds_lock: only inside hold(), and not once the lock file was removed and taken by another run (a run's Busy then isn't
    its own)."""
    assert not store.holds_lock()
    with store.hold():
        assert store.holds_lock()
        (store.home / "writer.lock").write_text("424242", encoding="utf-8")
        assert not store.holds_lock()
    assert not store.holds_lock()


def test_two_thousand_symbols_a_year_are_written_and_read_fast(store):
    symbols = [f"S{i:04d}" for i in range(2000)]
    days = weekdays("2020-01-01", 250)
    n = len(symbols) * len(days)
    rng = np.random.default_rng(0)
    close = rng.uniform(10, 1000, n)
    frame = pd.DataFrame(
        {
            "symbol": np.repeat(symbols, len(days)),
            "date": np.tile(days, len(symbols)),
            "open": close,
            "high": close * 1.01,
            "low": close * 0.99,
            "close": close,
            "prev_close": close,
            "volume": rng.integers(1, 10**6, n),
            "value": close * 1000,
            "open_interest": None,
            "source": "nse_files",
        }
    )
    start = time.perf_counter()
    with store.write(None, 1) as w:
        ids = w.upsert_instruments([equity(s) for s in symbols])
        w.upsert_bars(frame)
    got = store.bars(list(ids.values()), None, None)
    took = time.perf_counter() - start
    logging.getLogger(__name__).warning("2,000 x 250 write + read: %.2f s", took)  # shown with the test's result
    assert len(got) == n
    assert took < 10.0, f"{took:.2f} s"  # about 1.3 s alone; 6.2 s seen on Windows with other suites running (QA, 23 Dec 2026)


# ---------------------------------------------------------------- review fixes: ids, kinds, links and merges


def links(*rows, source="manual") -> pd.DataFrame:
    return pd.DataFrame([{"old": o, "new": n, "date": d, "source": source} for o, n, d in rows])


def raw(store, sql: str, params=None):
    con = duckdb.connect(str(store.path), read_only=True)
    try:
        return con.execute(sql, params or []).fetchall()
    finally:
        con.close()


def test_reused_symbol_with_a_new_isin_gets_a_new_id(store):
    with store.write(None, 1) as w:
        old = w.upsert_instruments([equity("AAA", isin="INE111A01011")])["AAA"]
        w.upsert_bars(bars("AAA", weekdays("2020-01-01", 3), close=10.0))
    with store.write(None, 2) as w:  # AAA renamed to BBB on 2020-02-03; the same ISIN renames the row
        w.add_links(links(("AAA", "BBB", "2020-02-03")))
        assert w.upsert_instruments([equity("BBB", isin="INE111A01011")])["BBB"] == old
        w.upsert_bars(bars("BBB", weekdays("2020-02-03", 2), close=11.0))
    with store.write(None, 3) as w:  # a new company lists as AAA a year later
        new = w.upsert_instruments([equity("AAA", isin="INE999Z01010", listed="2021-03-01")])["AAA"]
        assert new != old
        w.upsert_bars(bars("AAA", weekdays("2021-03-01", 2), close=50.0))
        w.upsert_bars(bars("AAA", ["2020-01-06"], close=12.0))  # a late correction of the old company's day still lands on the old id
    got = store.bars(None, None, None)
    assert got[got.instrument_id == old].date.tolist() == ["2020-01-01", "2020-01-02", "2020-01-03", "2020-01-06", "2020-02-03", "2020-02-04"]
    assert set(got[got.instrument_id == old].symbol) == {"BBB"}
    assert got[got.instrument_id == new].date.tolist() == ["2021-03-01", "2021-03-02"] and set(got[got.instrument_id == new].symbol) == {"AAA"}
    with store.write(None, 4) as w:  # the old company upserted under its old symbol and ISIN changes nothing
        assert w.upsert_instruments([equity("AAA", isin="INE111A01011")])["AAA"] == old
    assert store.instruments("equity").set_index("instrument_id").symbol.to_dict() == {old: "BBB", new: "AAA"}


def test_reused_symbol_held_by_both_companies_routes_by_listing(store):
    with store.write(None, 1) as w:  # no link: the old company still holds the symbol when the new one lists
        old = w.upsert_instruments([equity("AAA", isin="INE111A01011", listed="2010-01-04", delisted="2019-06-01")])["AAA"]
        new = w.upsert_instruments([equity("AAA", isin="INE999Z01010", listed="2021-03-01")])["AAA"]
        w.upsert_bars(bars("AAA", ["2019-05-31", "2021-03-01"]))
    assert old != new
    got = store.bars(None, None, None)
    assert got[["instrument_id", "date"]].values.tolist() == [[old, "2019-05-31"], [new, "2021-03-01"]]


def test_isin_match_renames_and_a_face_value_split_keeps_the_id(store):
    with store.write(None, 1) as w:
        iid = w.upsert_instruments([equity("INFY", isin="INE009A01013")])["INFY"]
    with store.write(None, 2) as w:
        assert w.upsert_instruments([equity("INFOSYS", isin="INE009A01013")])["INFOSYS"] == iid  # a rename known only by ISIN
        assert w.upsert_instruments([equity("INFOSYS", isin="INE009A01021")])["INFOSYS"] == iid  # a face-value split: same issuer, new serial
    inst = store.instruments("equity")
    assert inst[["instrument_id", "symbol", "isin"]].values.tolist() == [[iid, "INFOSYS", "INE009A01021"]]


def test_two_kinds_share_a_symbol(store):
    with store.write(None, 1) as w:
        ids = w.upsert_instruments([equity("NIFTY", isin="INE000N01011")])
        ids |= {"index": w.upsert_instruments([Instrument(symbol="NIFTY", kind="index")])["NIFTY"]}
        w.upsert_bars(bars("NIFTY", ["2020-01-02"], close=100.0))
        w.upsert_bars(bars("NIFTY", ["2020-01-02"], close=12000.0), kind="index")
        w.upsert_caps(pd.DataFrame({"symbol": ["NIFTY"], "date": ["2020-01-02"], "market_cap": [1e9]}), source="nse_site")
        w.upsert_actions([Action("NIFTY", "2020-01-02", "dividend", None, 1.0, "nse_site")], first_seen="2020-01-01")
    assert ids["NIFTY"] != ids["index"]
    inst = store.instruments()
    assert sorted(inst.kind) == ["equity", "index"]
    got = store.bars(None, None, None).set_index("instrument_id").close.to_dict()
    assert got == {ids["NIFTY"]: 100.0, ids["index"]: 12000.0}
    assert store.caps().instrument_id.tolist() == [ids["NIFTY"]]
    assert len(store.actions([ids["NIFTY"]], None, None)) == 1 and store.actions([ids["index"]], None, None) == []
    with pytest.raises(ValueError, match="kind"):
        with store.write(None, 2) as w:  # an ISIN can't move an id to another kind
            w.upsert_instruments([Instrument(symbol="NIFTYX", kind="index", isin="INE000N01011")])
    with pytest.raises(ValueError, match="kind"):
        with store.write(None, 3) as w:
            w.upsert_bars(bars("NIFTY", ["2020-01-03"]), kind="stock")


def test_add_links_merges_only_what_its_own_links_join(store):
    with store.write(None, 1) as w:
        old_a = w.upsert_instruments([equity("AAA", isin="INE111A01011")])["AAA"]
    with store.write(None, 2) as w:
        w.add_links(links(("AAA", "BBB", "2020-02-03")))
        assert w.upsert_instruments([equity("BBB", isin="INE111A01011")])["BBB"] == old_a
        new_a = w.upsert_instruments([equity("AAA", isin="INE999Z01010", listed="2021-03-01")])["AAA"]
        ccc, ddd = w.upsert_instruments([equity("CCC"), equity("DDD", listed="2022-01-03")]).values()
    with store.write(None, 3) as w:
        w.add_links(links(("CCC", "DDD", "2022-01-03")))
        w.add_links(links(("AAA", "BBB", "2020-02-03")))  # the same link again joins nothing new
    inst = store.instruments("equity").set_index("instrument_id").symbol.to_dict()
    assert inst == {old_a: "BBB", new_a: "AAA", ccc: "DDD"} and ddd not in inst
    assert store.issues().kind.tolist() == ["merge"]


def test_keep_one_link_prefers_an_exact_link_then_the_latest_and_ignores_refused_and_other_sources(store):
    with store.write(None, 1) as w:
        w.add_links(links(("AAA", "BBB", "2020-02-03"), ("CCC", "DDD", "2020-02-03"), source="ISIN"))  # exact (seen across two sessions)
        guessed = links(("AAA", "BBB", "2020-06-01"), ("CCC", "DDD", "2020-01-06"), ("EEE", "FFF", "2020-02-03"), ("EEE", "FFF", "2020-03-02"), source="ISIN")
        w.add_links(guessed, inferred=True)
        w.add_links(links(("AAA", "BBB", "2020-01-06"), ("CCC", "DDD", "2020-01-07")))
        w.keep_one_link([("AAA", "BBB"), ("CCC", "DDD"), ("EEE", "FFF")], "ISIN")
    kept = store.links()[["old", "new", "date", "source"]].values.tolist()
    assert kept == [["AAA", "BBB", "2020-01-06", "manual"], ["CCC", "DDD", "2020-01-07", "manual"], ["AAA", "BBB", "2020-02-03", "ISIN"],
                    ["CCC", "DDD", "2020-02-03", "ISIN"], ["EEE", "FFF", "2020-03-02", "ISIN"]]  # fmt: skip
    with store.write(None, 2) as w:
        w.add_links(links(("EEE", "FFF", "2020-03-02"), source="ISIN"))  # the same link seen exactly: no longer inferred
        w.add_links(links(("EEE", "FFF", "2020-04-01"), source="ISIN"), inferred=True)  # a later inferred one never replaces it
        w.keep_one_link([("EEE", "FFF")], "ISIN")
    assert store.links().query("old == 'EEE'")[["date", "inferred"]].values.tolist() == [["2020-03-02", False]]


def test_an_old_symbol_follows_the_link_the_readers_keep(store):
    """A reused old symbol: seen OLD -> AAA (2015), inferred OLD -> BBB later (2020, a company listed in 2018), the older rename learnt
    last, so the two never merge. The store followed the latest link and filed a 2014 bar of OLD under BBB, listed four years later,
    while the readers (core.names.kept_links) follow the seen link and name AAA."""
    with store.write(None, 1) as w:
        ids = w.upsert_instruments([equity("AAA"), equity("BBB", listed="2018-01-01")])
    with store.write(None, 2) as w:
        w.add_links(links(("OLD", "BBB", "2020-03-02")), inferred=True)
        w.add_links(links(("OLD", "AAA", "2015-01-05")))
    assert store.links()[["new", "refused"]].values.tolist() == [["AAA", False], ["BBB", False]]
    with store.write(None, 3) as w:
        w.upsert_bars(bars("OLD", ["2014-06-02"]))
    assert store.bars(None, None, None).instrument_id.tolist() == [ids["AAA"]]
    assert older_names(kept_links(store.links()), None)["OLD"] == "AAA"
    assert sorted(store.instruments("equity").instrument_id) == sorted(ids.values())  # nothing merged


def test_keep_one_link_ignores_refused_links(store):
    with store.write(None, 1) as w:
        w.add_links(links(("AAA", "BBB", "2020-02-03"), ("AAA", "BBB", "2020-06-01"), source="ISIN"), inferred=True)
    with store.write(None, 2) as w:
        w._con.execute("UPDATE symbol_links SET refused = true WHERE date = DATE '2020-06-01'")  # as if judged to join two securities
        w.keep_one_link([("AAA", "BBB")], "ISIN")
    assert store.links()[["date", "refused"]].values.tolist() == [["2020-02-03", False], ["2020-06-01", True]]


def test_links_never_merge_different_companies_unless_isin_linked(store):
    with store.write(None, 1) as w:
        ids = w.upsert_instruments([equity("OLD1", isin="INE111A01011"), equity("NEW1", isin="INE222B01011", listed="2020-02-03")])
        more = w.upsert_instruments([equity("OLD2", isin="INE333C01011"), equity("NEW2", isin="INE444D01011", listed="2020-02-03")])
        idx = w.upsert_instruments([Instrument(symbol="OLD1", kind="index")])
    with store.write(None, 2) as w:
        w.add_links(links(("OLD1", "NEW1", "2020-02-03")))  # a manual link between two issuers: kept, but no merge
        w.add_links(links(("OLD2", "NEW2", "2020-02-03"), source="ISIN"))  # an ISIN link merges
    with store.write(None, 3) as w:
        w.upsert_bars(bars("OLD1", ["2020-01-02"]))  # the refused link doesn't carry the other company's rows away either
    left = set(store.instruments().instrument_id)
    assert {ids["OLD1"], ids["NEW1"], idx["OLD1"]} <= left
    assert len({more["OLD2"], more["NEW2"]} & left) == 1
    assert store.bars(None, None, None).instrument_id.tolist() == [ids["OLD1"]]
    assert store.issues().kind.tolist() == ["merge_refused", "merge"]


def test_merge_conflict_newest_symbol_wins_and_is_logged(store):
    with store.write(None, 1) as w:
        ids = w.upsert_instruments([equity("OLDNAME"), equity("NEWNAME", listed="2020-02-03")])
        w.upsert_bars(bars("OLDNAME", ["2020-02-03", "2020-02-04", "2020-01-31"], close=10.0))
        w.upsert_bars(bars("NEWNAME", ["2020-02-03", "2020-02-04"], close=20.0, source="yahoo"))
        w.upsert_actions([Action("OLDNAME", "2020-02-04", "split", 2.0, None, "nse_site")], first_seen="2020-01-20")
        w.upsert_actions([Action("NEWNAME", "2020-02-04", "split", 5.0, None, "yahoo")], first_seen="2020-02-01")
    with store.write("2020-02-05", 2) as w:
        w.add_links(links(("OLDNAME", "NEWNAME", "2020-02-03")))
    keep = min(ids.values())
    got = store.bars(None, None, None)
    assert got[["instrument_id", "date", "close", "source"]].values.tolist() == [
        [keep, "2020-01-31", 10.0, "nse_files"],
        [keep, "2020-02-03", 20.0, "yahoo"],
        [keep, "2020-02-04", 20.0, "yahoo"],
    ]
    assert store.actions(None, None, None) == [Action("NEWNAME", "2020-02-04", "split", 5.0, None, "yahoo")]
    assert raw(store, "select cast(first_seen as varchar) from actions") == [("2020-01-20",)]  # the earliest knowledge is kept
    issues = store.issues()
    assert issues.kind.tolist() == ["merge", "merge_conflict"]
    detail = issues.detail.iloc[1]
    assert "3 rows" in detail and "2020-02-03" in detail and "2020-02-04" in detail and "NEWNAME" in detail


def test_rolled_back_merge_logs_nothing(store):
    with store.write(None, 1) as w:
        w.upsert_instruments([equity("OLDNAME"), equity("NEWNAME", listed="2020-02-03")])
    with pytest.raises(RuntimeError, match="later step"):
        with store.write(None, 2) as w:
            w.add_links(links(("OLDNAME", "NEWNAME", "2020-02-03")))
            w.log_issue("gap", "kept: an audit row of the failed write", date="2020-02-03")
            raise RuntimeError("later step")
    assert len(store.instruments()) == 2
    assert store.issues().kind.tolist() == ["gap"]


# ---------------------------------------------------------------- review fixes: run-level hold and run status


def test_hold_takes_the_lock_once_for_several_writes(store, monkeypatch):
    from marketdata.storage import duckdb_store

    entered = []

    class Counting(duckdb_store.WriterLock):
        def __enter__(self):
            entered.append(1)
            return super().__enter__()

    monkeypatch.setattr(duckdb_store, "WriterLock", Counting)
    seed(store)
    entered.clear()
    other = Store.open(store.home, read_only=True)
    other.close()
    with store.hold():
        with store.write("2020-01-02", 2) as w:
            w.upsert_bars(bars("AAA", ["2020-01-02"]))
        with store.hold():  # re-entrant on the same store
            with store.write("2020-01-03", 2) as w:
                w.upsert_bars(bars("AAA", ["2020-01-03"]))
        assert (store.home / "writer.lock").exists()
        with pytest.raises(Busy):
            with Store.open(store.home, read_only=False, wait_seconds=0).hold():
                pass
    assert len(entered) == 2  # one for the hold, one for the refused second hold
    assert not (store.home / "writer.lock").exists()
    assert store.bars(None, None, None).date.tolist() == ["2020-01-02", "2020-01-03"]


def test_write_inside_a_hold_refreshes_the_lock_age(store):
    import os

    lock = store.home / "writer.lock"
    with store.hold():
        os.utime(lock, (time.time() - 3600, time.time() - 3600))
        with store.write(None, 1):
            pass
        assert time.time() - lock.stat().st_mtime < 60


def test_write_inside_a_hold_taken_over_is_busy(store):
    seed(store)
    with store.hold():
        (store.home / "writer.lock").write_text("424242", encoding="utf-8")  # removed by hand and taken by another run
        with pytest.raises(Busy, match="no longer this run's"):
            with store.write("2020-01-02", 2) as w:
                w.upsert_bars(bars("AAA", ["2020-01-02"]))
    assert store.bars(None, None, None).empty
    assert (store.home / "writer.lock").read_text(encoding="utf-8") == "424242"  # not ours to remove


def test_finish_run_records_behind_and_a_later_write_keeps_it(store):
    seed(store, run_id=8)
    store.finish_run(8, "behind", error="NSE file for 2020-01-03 missing")
    with store.write("2020-01-02", 8):
        pass
    run = store.runs(1).iloc[0]
    assert (run.status, run.writes, run.error) == ("behind", 2, "NSE file for 2020-01-03 missing")
    store.finish_run(9, "behind")  # a run that wrote nothing still gets its row
    assert store.runs(1)[["run_id", "status", "writes"]].values.tolist() == [[9, "behind", 0]]
    with pytest.raises(ValueError, match="status"):
        store.finish_run(9, "busy")
    con = duckdb.connect(str(store.path))
    try:
        with pytest.raises(duckdb.ConstraintException):
            con.execute("update runs set status = 'busy' where run_id = 9")
    finally:
        con.close()


def test_keyboard_interrupt_rolls_back(store):
    seed(store)
    with pytest.raises(KeyboardInterrupt):
        with store.write("2020-01-02", 4) as w:
            w.upsert_bars(bars("AAA", ["2020-01-02"]))
            raise KeyboardInterrupt
    assert store.bars(None, None, None).empty
    assert not (store.home / "writer.lock").exists()
    run = store.runs(1).iloc[0]
    assert (run.run_id, run.status) == (4, "failed") and "KeyboardInterrupt" in run.error


# ---------------------------------------------------------------- review fixes: opening, migrations


def test_different_configuration_retried_only_while_this_process_holds_the_other_mode(store):
    seed(store)

    def connect(path, read_only):
        raise duckdb.ConnectionException("Connection Error: Can't open a connection to same database file with a different configuration")

    with pytest.raises(duckdb.ConnectionException):  # no read-write connection of ours is open: a real mismatch, not a lock
        Store.open(store.home, read_only=True, connect=connect, sleep=lambda s: pytest.fail("retried"))

    reader = Store.open(store.home, read_only=True)
    waits = []

    def sleep(seconds):  # our own reader blocks the writer: close it, and the retry opens
        waits.append(seconds)
        reader.close()

    store._sleep = sleep
    with store.write("2020-01-02", 2) as w:
        w.upsert_bars(bars("AAA", ["2020-01-02"]))
    assert waits and len(store.bars(None, None, None)) == 1


def test_reader_retries_a_lock_held_by_another_process(store):
    import subprocess
    import sys

    seed(store)
    code = "import duckdb, sys\ncon = duckdb.connect(sys.argv[1])\nprint('ready', flush=True)\nsys.stdin.readline()\ncon.close()"
    child = subprocess.Popen(
        [sys.executable, "-c", code, str(store.path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert child.stdout.readline().strip() == "ready"
        errors = []

        def connect(path, read_only):
            try:
                return duckdb.connect(path, read_only=read_only)
            except duckdb.Error as exc:
                errors.append(str(exc))
                raise

        def sleep(seconds):  # release the other process's connection, then let the retry open
            if child.poll() is None:
                child.stdin.write("go\n")
                child.stdin.flush()
                child.wait(10)

        with Store.open(store.home, read_only=True, wait_seconds=30, connect=connect, sleep=sleep) as reader:
            assert len(reader.instruments()) == 1
        assert errors and "lock" in errors[0].lower()
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(10)


def test_migrate_keeps_the_original_error_when_rollback_fails(monkeypatch, tmp_path):
    from marketdata.storage import migrations

    bad = tmp_path / "bad.sql"
    bad.write_text("CREATE TABLE broken (", encoding="utf-8")
    monkeypatch.setattr(migrations, "MIGRATIONS", {1: bad})

    class Con:
        def sql(self, q):
            return duckdb.connect().sql("select 1 where false")

        def execute(self, q, params=None):
            if q == "ROLLBACK":
                raise duckdb.TransactionException("cannot rollback - no transaction is active")
            if q.startswith("CREATE"):
                raise duckdb.ParserException("syntax error at end of input")

    with pytest.raises(duckdb.ParserException, match="syntax error"):
        migrations.migrate(Con())


def test_a_refused_link_is_never_used_for_routing(store):
    with store.write(None, 1) as w:  # the reviewer's probe: HDFC merged into HDFCBANK, another issuer; HDFC's listing unknown
        ids = w.upsert_instruments(
            [equity("HDFC", isin="INE001A01036", listed=None, delisted="2023-07-13"), equity("HDFCBANK", isin="INE040A01034", listed="1995-11-08")]
        )
        w.upsert_bars(bars("HDFCBANK", ["2023-07-03"], close=1600.0))
    with store.write(None, 2) as w:
        w.add_links(links(("HDFC", "HDFCBANK", "2023-07-13")))  # manual, two issuers: refused, so it never routes a row
        w.upsert_bars(bars("HDFC", ["2023-07-03"], close=2700.0))
    got = store.bars(None, None, None)
    assert got[["instrument_id", "date", "close"]].values.tolist() == [[ids["HDFC"], "2023-07-03", 2700.0], [ids["HDFCBANK"], "2023-07-03", 1600.0]]
    assert raw(store, "select old, new, refused from symbol_links") == [("HDFC", "HDFCBANK", True)]
    assert store.issues().kind.tolist() == ["merge_refused"]
    with store.write(None, 3) as w:  # nor does it make HDFC an older symbol of HDFCBANK
        assert w.upsert_instruments([equity("HDFC", listed="2000-01-03")])["HDFC"] == ids["HDFC"]

    with store.write(None, 4) as w:  # a link refused in one kind is refused in all: the indexes under the same symbols aren't merged
        eq = w.upsert_instruments([equity("OLD3", isin="INE555E01011"), equity("NEW3", isin="INE666F01011")])
        ix = w.upsert_instruments([Instrument(symbol="OLD3", kind="index"), Instrument(symbol="NEW3", kind="index")])
        w.add_links(links(("OLD3", "NEW3", "2021-01-04")))
        w.upsert_bars(bars("OLD3", ["2021-02-01"]), kind="index")
    assert {*eq.values(), *ix.values()} <= set(store.instruments().instrument_id)
    assert store.bars(ix.values(), None, None).instrument_id.tolist() == [ix["OLD3"]]


def test_a_reused_symbol_splits_at_the_later_holders_start(store):
    with store.write("2010-01-04", 1) as w:  # AAA renamed to BBB on 2020-02-03
        old = w.upsert_instruments([equity("AAA", isin="INE111A01011")])["AAA"]
        w.add_links(links(("AAA", "BBB", "2020-02-03")))
        assert w.upsert_instruments([equity("BBB", isin="INE111A01011")])["BBB"] == old
    with store.write("2021-03-01", 2) as w:  # a new company reuses AAA, its listing unknown: it starts the day the store first saw it
        new = w.upsert_instruments([equity("AAA", isin="INE999Z01010", listed=None)])["AAA"]
        w.upsert_bars(bars("AAA", ["2019-06-03", "2020-06-01", "2021-03-01", "2021-03-02"]))
    assert new != old
    assert store.bars(None, None, None)[["instrument_id", "date"]].values.tolist() == [
        [old, "2019-06-03"],
        [old, "2020-06-01"],
        [new, "2021-03-01"],
        [new, "2021-03-02"],
    ]
    issues = store.issues()
    assert issues.kind.tolist() == ["link_ambiguous"]
    assert f"id {old}" in issues.detail.iloc[0] and f"id {new}" in issues.detail.iloc[0]
    with store.write("2021-06-01", 3) as w:  # first_seen is set once, on insert
        w.upsert_instruments([equity("AAA", isin="INE999Z01010", listed=None)])
    assert raw(store, "select instrument_id, cast(first_seen as varchar) from instruments order by 1") == [(old, "2010-01-04"), (new, "2021-03-01")]

    with store.write("2024-01-02", 4) as w:  # the link first, the old company later with no listing date: the link is judged when the
        new2 = w.upsert_instruments([equity("NEW2", isin="INE444D01011", listed="2020-02-03")])["NEW2"]  # old company arrives, and two
        w.add_links(links(("OLD2", "NEW2", "2020-02-03")))  # issuers refuse it, so OLD2's rows stay on OLD2
        old2 = w.upsert_instruments([equity("OLD2", isin="INE333C01011", listed=None)])["OLD2"]
        w.upsert_bars(bars("OLD2", ["2020-01-02", "2024-01-02"]))
    got = store.bars(None, None, None)
    assert got[got.instrument_id.isin([old2, new2])][["instrument_id", "date"]].values.tolist() == [[old2, "2020-01-02"], [old2, "2024-01-02"]]
    assert raw(store, "select refused from symbol_links where old = 'OLD2'") == [(True,)]
    assert store.issues().kind.tolist() == ["link_ambiguous", "merge_refused"]


def test_writes_load_only_the_instruments_of_the_kinds_involved(store, monkeypatch):
    from marketdata.storage import duckdb_store

    def option(strike: int) -> Instrument:
        return Instrument(
            symbol=f"NIFTY26DEC{strike}CE", kind="option", segment="FO", underlying="NIFTY 50", expiry="2026-12-29", strike=float(strike), option_type="CE"
        )

    with store.write(None, 1) as w:
        w.upsert_instruments([equity("AAA")])
        w.upsert_instruments([Instrument(symbol="NIFTY 50", kind="index"), option(24000), option(24100)])
    loaded = []

    class Spy(duckdb_store._Ids):
        def __init__(self, rows, *rest):
            loaded.append(sorted({r["kind"] for r in rows.values()}))
            super().__init__(rows, *rest)

    monkeypatch.setattr(duckdb_store, "_Ids", Spy)
    with store.write(None, 2) as w:
        w.upsert_bars(bars("AAA", ["2020-01-02"]))
        bbb = w.upsert_instruments([equity("BBB")])["BBB"]
        opt = w.upsert_instruments([option(24200)])["NIFTY26DEC24200CE"]
    assert loaded == [["equity"], ["equity"], ["equity", "index", "option"]]
    assert (bbb, opt) == (5, 6)  # the next id is counted over every kind
    with pytest.raises(ValueError, match="change kind"):
        with store.write(None, 3) as w:  # an ISIN held by an instrument of a kind not loaded still can't move kinds
            w.upsert_instruments([equity("ZZZ", isin="INE777G01011")])
            w.upsert_instruments([Instrument(symbol="ZZZ IDX", kind="index", isin="INE777G01011")])


def test_another_security_of_the_same_issuer_under_one_symbol_is_refused(store):
    with store.write(None, 1) as w:
        eq = w.upsert_instruments([equity("XYZ", isin="INE333C01011", name="XYZ Ltd")])["XYZ"]
    with pytest.raises(ValueError, match="INE333C01011") as err:
        with store.write(None, 2) as w:  # rights entitlements of the same issuer, security type 20, under the same symbol
            w.upsert_instruments([Instrument(symbol="XYZ", kind="equity", series="RE", isin="INE333C20011", listed="2020-03-02")])
    assert "INE333C20011" in str(err.value)
    inst = store.instruments("equity")
    assert inst[["instrument_id", "isin", "series", "name"]].values.tolist() == [[eq, "INE333C01011", "EQ", "XYZ Ltd"]]
    with store.write(None, 3) as w:
        w.upsert_bars(bars("XYZ", ["2020-03-03", "2020-03-04"]))
    assert store.bars(None, None, None).instrument_id.tolist() == [eq, eq]


def test_holders_of_a_reused_symbol_are_ordered_by_listing_not_by_storing(store):
    with store.write(None, 1) as w:  # the reuser stored first, then the old company: gone (delisted), its listing unknown
        new = w.upsert_instruments([equity("AAA", isin="INE999Z01010", listed="2020-03-02")])["AAA"]
        old = w.upsert_instruments([equity("AAA", isin="INE111A01011", listed=None, delisted="2019-05-01")])["AAA"]
        w.upsert_bars(bars("AAA", ["2018-06-01", "2021-06-01"]))
    assert old != new
    assert store.bars(None, None, None)[["instrument_id", "date"]].values.tolist() == [[new, "2021-06-01"], [old, "2018-06-01"]]
    assert store.issues().kind.tolist() == []  # the split is the reuser's known listing: nothing ambiguous

    with store.write(None, 2) as w:  # the same with both listings known
        new2 = w.upsert_instruments([equity("CCC", isin="INE888Y01010", listed="2020-03-02")])["CCC"]
        old2 = w.upsert_instruments([equity("CCC", isin="INE222B01011", listed="2001-01-01")])["CCC"]
        w.upsert_bars(bars("CCC", ["2018-06-01", "2021-06-01"]))
    got = store.bars(None, None, None)
    assert got[got.symbol == "CCC"][["instrument_id", "date"]].values.tolist() == [[new2, "2021-06-01"], [old2, "2018-06-01"]]
    assert store.issues().kind.tolist() == []


def test_a_link_stored_before_its_instruments_is_judged_when_they_arrive(store):
    with store.write("2023-07-14", 1) as w:  # the HDFC probe in the other order: the link first, then the old company of another issuer
        bank = w.upsert_instruments([equity("HDFCBANK", isin="INE040A01034", listed="1995-11-08")])["HDFCBANK"]
        w.upsert_bars(bars("HDFCBANK", ["2023-07-03"], close=1600.0))
        w.add_links(links(("HDFC", "HDFCBANK", "2023-07-13")))
        hdfc = w.upsert_instruments([equity("HDFC", isin="INE001A01036", listed=None, delisted="2023-07-13")])["HDFC"]
        w.upsert_bars(bars("HDFC", ["2023-07-03"], close=2700.0))
    assert hdfc != bank
    got = store.bars(None, None, None)
    assert got[["instrument_id", "date", "close"]].values.tolist() == [[bank, "2023-07-03", 1600.0], [hdfc, "2023-07-03", 2700.0]]
    assert raw(store, "select refused from symbol_links where old = 'HDFC'") == [(True,)]
    assert store.issues().kind.tolist() == ["merge_refused"]

    with store.write("2021-01-05", 2) as w:  # the mirror: the old company, then the link, then the new side (another issuer)
        old3 = w.upsert_instruments([equity("OLD3", isin="INE555E01011")])["OLD3"]
        w.add_links(links(("OLD3", "NEW3", "2021-01-04")))
        new3 = w.upsert_instruments([equity("NEW3", isin="INE666F01011", listed="2021-01-04")])["NEW3"]
        w.upsert_bars(bars("OLD3", ["2020-06-01", "2021-02-01"]))
        w.upsert_bars(bars("NEW3", ["2021-02-01"]))
    got = store.bars([old3, new3], None, None)
    assert got[["instrument_id", "date"]].values.tolist() == [[old3, "2020-06-01"], [old3, "2021-02-01"], [new3, "2021-02-01"]]
    assert raw(store, "select refused from symbol_links where old = 'OLD3'") == [(True,)]
    assert store.issues().kind.tolist() == ["merge_refused", "merge_refused"]

    with store.write("2022-01-03", 3) as w:  # a link add_links would merge (ISIN-sourced) merges when its old side arrives
        new4 = w.upsert_instruments([equity("NEW4", isin="INE777G01011", listed="2022-01-03")])["NEW4"]
        w.add_links(links(("OLD4", "NEW4", "2022-01-03"), source="ISIN"))
        assert w.upsert_instruments([equity("OLD4", isin="INE888H01011", listed=None)])["OLD4"] == new4
        w.upsert_bars(bars("OLD4", ["2021-06-01"]))
    assert store.bars([new4], None, None)[["instrument_id", "date", "symbol"]].values.tolist() == [[new4, "2021-06-01", "NEW4"]]
    assert "OLD4" not in set(store.instruments().symbol)
    assert store.issues().kind.tolist() == ["merge_refused", "merge_refused", "merge"]


@pytest.mark.parametrize("link_first", [False, True])
def test_a_renamed_symbol_later_reused_keeps_its_history_with_the_renamed_company(tmp_path, link_first):
    """NEWCO was OLDCO until 2020-02-03; an unrelated company reuses OLDCO from 2021-03-01. A pre-rename OLDCO bar is NEWCO's."""
    store = Store.open(tmp_path, read_only=False)
    try:
        with store.write("2021-03-01", 1) as w:
            if link_first:
                w.add_links(links(("OLDCO", "NEWCO", "2020-02-03")))
            ids = w.upsert_instruments(
                [equity("NEWCO", isin="INE111A01011", listed="2005-01-03"), equity("OLDCO", isin="INE999Z01010", listed="2021-03-01")]
            )
            if not link_first:
                w.add_links(links(("OLDCO", "NEWCO", "2020-02-03")))
            w.upsert_bars(bars("OLDCO", ["2019-06-03", "2021-03-01"]))
        got = store.bars(None, None, None)[["instrument_id", "date"]].values.tolist()
        assert got == [[ids["NEWCO"], "2019-06-03"], [ids["OLDCO"], "2021-03-01"]]
        assert "merge_refused" not in store.issues().kind.tolist()
    finally:
        store.close()


def test_a_run_is_marked_running_from_its_start_until_finish_run(tmp_path):
    """A reader must tell a run still writing (its steps commit one by one) from a finished one."""
    clock = [datetime(2026, 12, 14, 15, 0, tzinfo=UTC)]
    store = Store.open(tmp_path, read_only=False, now=lambda: clock[0])
    assert store.running() == {}
    store.start_run(4)
    assert store.running() == {"run_id": 4, "started": "2026-12-14 15:00:00", "last_write": "2026-12-14 15:00:00"}
    clock[0] = datetime(2026, 12, 14, 15, 20, tzinfo=UTC)
    seed(store, run_id=4)  # a step stored: still running, its last write moved
    assert store.running() == {"run_id": 4, "started": "2026-12-14 15:00:00", "last_write": "2026-12-14 15:20:00"}
    store.finish_run(4, "partial")
    assert store.running() == {}
    run = store.runs(1).iloc[0]
    assert (run.run_id, run.status, run.writes) == (4, "partial", 1)
    store.close()


def test_a_new_run_closes_the_mark_a_dead_run_left(store):
    """A run killed before finish_run leaves its mark; the next run (it holds the writer lock now) closes it."""
    store.start_run(4)
    store.start_run(5)
    assert store.running()["run_id"] == 5
    store.finish_run(5, "ok")
    assert store.running() == {}


def test_the_run_whose_mark_is_closed_is_set_failed(store):
    """A run that never reached finish_run did not end ok, whatever its writes counted; an error it already had is kept."""
    store.start_run(4)
    seed(store, run_id=4)  # its one write counted it ok
    store.start_run(5)
    store.start_run(6)  # run 5 wrote nothing
    store.finish_run(6, "ok")
    runs = store.runs(3).set_index("run_id")
    assert (runs.loc[4, "status"], runs.loc[4, "error"]) == ("failed", "ended without finishing (crash or power cut)")
    assert runs.loc[5, "status"] == "failed" and runs.loc[6, "status"] == "ok"
    store.start_run(7)
    with pytest.raises(RuntimeError), store.write(None, 7):  # a failed write gives run 7 its error, then the run is cut short
        raise RuntimeError("disk full")
    store.start_run(8)
    run7 = store.runs(2).set_index("run_id").loc[7]
    assert run7.status == "failed" and "disk full" in run7.error


def test_a_reader_whose_schema_read_fails_closes_its_connection(store, monkeypatch):
    """Final review M-2: a damaged or locked file can make the schema read raise after the reader connected; the connection must
    not stay open (on Windows an open handle keeps the writer out)."""
    from marketdata.storage import migrations

    seed(store)
    closed = []

    class Spy:
        def __init__(self, con):
            self.con = con

        def close(self):
            closed.append(True)
            self.con.close()

        def __getattr__(self, name):
            return getattr(self.con, name)

    def damaged(con):
        raise duckdb.IOException("IO Error: the file is damaged")

    monkeypatch.setattr(migrations, "schema_version", damaged)
    with pytest.raises(duckdb.IOException, match="damaged"):
        Store.open(store.home, read_only=True, connect=lambda path, read_only: Spy(duckdb.connect(path, read_only=read_only)))
    assert closed == [True]
    monkeypatch.undo()
    with store.write(None, 3):  # nothing of the failed reader holds the file
        pass
