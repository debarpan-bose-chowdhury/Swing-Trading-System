"""The store reads the read API is built on: newest dates as of a day, bar spans, numeric bar arrays, actions with their ids, and the
few bars a corporate-action factor depends on."""

import numpy as np
import pandas as pd
import pytest

from marketdata.core.models import Action, Instrument
from marketdata.storage.duckdb_store import Store
from tests.marketdata.test_store import bars, weekdays

DAYS = weekdays("2024-01-01", 10)  # 2024-01-01 .. 2024-01-12


@pytest.fixture
def store(tmp_path):
    s = Store.open(tmp_path, read_only=False)
    with s.write(None, 1) as w:
        w.upsert_instruments([Instrument("AAA", "equity"), Instrument("BBB", "equity"), Instrument("CCC", "equity"), Instrument("NIFTY 50", "index")])
        w.upsert_bars(pd.concat([bars("AAA", DAYS), bars("BBB", DAYS[3:7], close=50.0)]))
        w.upsert_bars(bars("NIFTY 50", DAYS[:8], close=20000.0), kind="index")
        w.upsert_actions([Action("AAA", DAYS[4], "split", 2.0, None, "nse_files")], DAYS[4])
        w.upsert_actions([Action("AAA", DAYS[8], "dividend", None, 1.0, "nse_site")], DAYS[9])  # learnt a day late
        w.upsert_actions([Action("BBB", "2023-12-01", "dividend", None, 1.0, "nse_site")], "2023-12-01")  # before its first bar
        w.upsert_caps(pd.DataFrame({"symbol": ["AAA"], "date": [DAYS[2]], "market_cap": [1e9]}), "nse_site")
        w.upsert_caps(pd.DataFrame({"symbol": ["AAA"], "date": [DAYS[6]], "market_cap": [2e9]}), "nse_site")
    yield s
    s.close()


def ids(store) -> dict[str, int]:
    i = store.instruments()
    return dict(zip(i.symbol, i.instrument_id, strict=True))


def test_last_session_as_of(store):
    assert store.last_session("bars") == DAYS[-1]
    assert store.last_session("bars", as_of=DAYS[5]) == DAYS[5]
    assert store.last_session("caps", as_of=DAYS[5]) == DAYS[2]
    assert store.last_session("caps", as_of="2023-12-31") is None
    with pytest.raises(ValueError, match="ISO"):
        store.last_session("bars", as_of="2024-1-5")


def test_bar_spans_cut_and_overall(store):
    i = ids(store)
    spans = store.bar_spans(DAYS[4]).set_index("instrument_id")
    assert set(spans.index) == {i["AAA"], i["BBB"], i["NIFTY 50"]}  # CCC has no bars
    assert tuple(spans.loc[i["AAA"], ["kind", "first", "last", "newest"]]) == ("equity", DAYS[0], DAYS[4], DAYS[-1])
    assert tuple(spans.loc[i["BBB"], ["first", "last", "newest"]]) == (DAYS[3], DAYS[4], DAYS[6])
    early = store.bar_spans(DAYS[2]).set_index("instrument_id")
    assert pd.isna(early.loc[i["BBB"], "last"]) and early.loc[i["BBB"], "first"] == DAYS[3]  # not trading yet on the cut
    assert len(store.bar_spans()) == 3 and (store.bar_spans().last == store.bar_spans().newest).all()


def test_bar_arrays_are_numeric_and_windowed(store):
    i = ids(store)
    got = store.bar_arrays([i["AAA"], i["BBB"]], DAYS[2], DAYS[5], ["close", "volume"])
    assert set(got) == {"instrument_id", "day", "close", "volume"}
    assert got["day"].dtype == np.int32 and got["close"].dtype == got["volume"].dtype == np.float64
    order = np.lexsort((got["day"], got["instrument_id"]))
    days = np.array(got["day"][order], dtype="datetime64[D]").astype(str).tolist()
    assert days == DAYS[2:6] + DAYS[3:6]
    assert got["close"][order].tolist() == [100.0] * 4 + [50.0] * 3
    every = store.bar_arrays(None, None, None, ["value"])
    assert len(every["day"]) == 10 + 4 + 8


def test_action_frame_keeps_ids_and_the_as_of_cut(store):
    i = ids(store)
    every = store.action_frame(None, None, None)
    assert list(every.columns) == ["instrument_id", "ex_date", "kind", "ratio", "amount", "source"]
    assert len(every) == 3
    cut = store.action_frame([i["AAA"]], None, None, as_of=DAYS[8])
    assert cut[["ex_date", "kind"]].values.tolist() == [[DAYS[4], "split"]]  # the dividend was first seen on DAYS[9]
    assert store.action_frame([i["AAA"]], DAYS[5], None).kind.tolist() == ["dividend"]


def test_factor_rows_are_the_bars_around_each_ex_date_and_the_ends(store):
    i = ids(store)
    rows = store.factor_rows(None, as_of=None)
    aaa = rows[rows.instrument_id == i["AAA"]]
    assert aaa.date.tolist() == [DAYS[0], DAYS[3], DAYS[4], DAYS[7], DAYS[8], DAYS[9]]
    assert rows[rows.instrument_id == i["BBB"]].date.tolist() == [DAYS[3], DAYS[6]]  # an ex-date before its first bar: the ends only
    assert i["NIFTY 50"] not in set(rows.instrument_id) and i["CCC"] not in set(rows.instrument_id)  # no actions
    cut = store.factor_rows([i["AAA"]], as_of=DAYS[8])
    assert cut.date.tolist() == [DAYS[0], DAYS[3], DAYS[4], DAYS[8]]  # nothing after the cut; the late dividend unseen


def test_generation_counts_every_committed_write(store):
    """The generation (meta) moves in the transaction of each committed write, so a reader never sees new rows under an old one."""
    g = store.generation()
    assert g >= 1  # the fixture's write
    with store.write(None, 2) as w:
        w.set_mark("x", "1")
    assert store.generation() == g + 1
    with pytest.raises(RuntimeError, match="boom"):
        with store.write(None, 3) as w:
            w.set_mark("x", "2")
            raise RuntimeError("boom")
    assert store.mark("x") == "1" and store.generation() == g + 2  # the rows rolled back; the failure's run row and issues committed
    store.finish_run(3, "failed")
    assert store.generation() == g + 3
    with Store.open(store.home) as reader:
        assert reader.generation() == g + 3


def test_session_holds_one_read_only_connection_and_closes_it(store):
    opened = []

    def connect(path, read_only):
        opened.append(read_only)
        return __import__("duckdb").connect(path, read_only=read_only)

    reader = Store.open(store.home, connect=connect)
    reader.close()
    with reader.session():
        reader.instruments()
        with reader.session():  # nested: the same connection
            reader.links(), reader.bars(None, None, None)
        assert opened == [True, True]
        with pytest.raises(Exception, match="(?i)lock|configuration|Busy|locked"):
            Store.open(store.home, read_only=False, wait_seconds=0)  # held: no writer meanwhile
    Store.open(store.home, read_only=False, wait_seconds=0)  # closed on exit: a writer opens
