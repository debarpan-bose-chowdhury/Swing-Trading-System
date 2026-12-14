"""The DuckDB store: one transaction a write, upserts by key, ids that survive renames, point-in-time reads, bounded reader waits."""

import threading
import time
from datetime import date, timedelta
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import pytest

from marketdata.core.models import BAR_COLS, Action, Instrument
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
        w.upsert_bars(bars("NIFTY26DEC24000CE", ["2026-12-14"], close=210.5, oi=12345))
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
    assert store.surveillance("2020-01-03")[["date", "list", "symbol", "stage"]].values.tolist() == [
        ["2020-01-02", "ASM", "AAA", "1"],
        ["2020-01-02", "ASM", "BBB", "2"],
        ["2020-01-03", "GSM", "AAA", "I"],
    ]  # each list as last known on or before as_of
    assert store.tri("NIFTY 50 TRI", "2020-01-03", None).value.tolist() == [17100.0]
    with store.write("2020-01-02", 3) as w:  # a day's list is a snapshot: writing it again replaces that list on that day
        w.upsert_surveillance(pd.DataFrame({"date": ["2020-01-02"], "list": ["ASM"], "symbol": ["BBB"], "stage": ["3"]}), source="nse_site")
    assert store.surveillance("2020-01-02")[["symbol", "stage"]].values.tolist() == [["BBB", "3"]]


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
        w.upsert_bars(bars("NIFTY 50", ["2020-01-06"]))  # an index day ahead of the stocks doesn't make the market current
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


def test_two_thousand_symbols_a_year_under_two_seconds(store):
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
    assert len(got) == n
    assert took < 2.0, f"{took:.2f} s"
