"""NSE archive files: both bhavcopy formats, the index file, local and cache reads, NotPublished, actions from prev_close and the tape."""

import numpy as np
import pandas as pd
import pytest

from marketdata.core.calendar import Calendar
from marketdata.core.models import BAR_COLS
from marketdata.errors import NoData, NotPublished, SourceError
from marketdata.providers.nse_files import NseFiles
from tests.marketdata import contract
from tests.marketdata.nse_fakes import FIXTURES, UrlSession, at_ist, fixture, http, zipped

LEGACY_URL = "https://nsearchives.nseindia.com/content/historical/EQUITIES/2024/JUL/cm05JUL2024bhav.csv.zip"
UDIFF_URL = "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv.zip"
EARLY_URL = "https://nsearchives.nseindia.com/content/historical/EQUITIES/2007/SEP/cm17SEP2007bhav.csv.zip"
INDEX_URL = "https://nsearchives.nseindia.com/content/indices/ind_close_all_08072024.csv"
LATE = at_ist("2026-12-14 21:00")  # long after every fixture day was published
FILES = {
    LEGACY_URL: zipped("cm05JUL2024bhav.csv", fixture("cm05JUL2024bhav.csv")),
    UDIFF_URL: zipped("BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv", fixture("BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv")),
    EARLY_URL: zipped("cm17SEP2007bhav.csv", fixture("cm17SEP2007bhav.csv")),
    INDEX_URL: fixture("ind_close_all_08072024.csv"),
}


def source(urls=None, now=LATE, calendar=None, **kw):
    session = UrlSession(FILES if urls is None else urls)
    return NseFiles(http(session), now=now, calendar=calendar or Calendar({}), **kw), session


def test_contract_for_every_port():
    src, _ = source()
    for day in ("2024-07-05", "2024-07-08", "2007-09-17"):
        contract.check_daily_bars(src, day)
    contract.check_daily_bars(src, "2024-07-08", ["AAA", "ZZZ"])
    hist = contract.check_history(src, "AAA", "2024-07-05", "2024-07-08")  # crosses the legacy / UDiFF switch
    assert hist.date.tolist() == ["2024-07-05", "2024-07-08"]
    contract.check_index_bars(src, "NIFTY 50", "2024-07-08", "2024-07-08")
    contract.check_instruments(src, "2024-07-08")
    contract.check_actions(src, "2024-07-08", "2024-07-08")
    assert (src.name, src.credentials, src.whole_market, src.limits.calls_per_second) == ("nse_files", (), True, 2.0)


def test_both_bhav_formats_same_columns():
    src, _ = source()
    legacy, udiff = src.bars("2024-07-05", None), src.bars("2024-07-08", None)
    assert list(legacy.columns) == list(udiff.columns) == list(BAR_COLS)
    assert legacy.dtypes.to_dict() == udiff.dtypes.to_dict()
    pd.testing.assert_frame_equal(legacy.drop(columns="date"), udiff.drop(columns="date"))
    aaa = udiff.set_index("symbol").loc["AAA"]
    assert (aaa.open, aaa.high, aaa.low, aaa.close, aaa.prev_close, aaa.volume, aaa.value) == (100.5, 104.0, 99.0, 103.2, 100.0, 12000.0, 1238400.5)
    assert np.isnan(aaa.open_interest)


def test_series_filter():
    src, _ = source()
    for day in ("2024-07-05", "2024-07-08"):
        df = src.bars(day, None)
        assert sorted(df.symbol) == ["AAA", "BBB", "CCC", "DDD"], "only EQ, BE and BZ are kept"
        assert df.set_index("symbol").close["DDD"] == 2005.0, "a symbol in two kept series keeps its EQ row"
    inst = {i.symbol: i for i in src.instruments("2024-07-08")}
    assert (inst["DDD"].series, inst["BBB"].series, inst["AAA"].isin, inst["AAA"].kind) == ("EQ", "BE", "INE000A01011", "equity")


def test_symbols_asked_and_early_file_without_isin():
    src, _ = source()
    assert src.bars("2024-07-08", ["CCC", "AAA", "NOPE"]).symbol.tolist() == ["AAA", "CCC"]
    early = src.bars("2007-09-17", None)
    assert early.symbol.tolist() == ["AAA", "BBB"] and early.close.tolist() == [10.2, 19.5]
    assert {i.isin for i in src.instruments("2007-09-17")} == {None}


def test_instruments_on_a_closed_day_use_the_session_before():
    src, session = source()
    got = src.instruments("2024-07-07")  # a Sunday
    assert {i.symbol for i in got} == {"AAA", "BBB", "CCC", "DDD"}
    assert session.calls == [LEGACY_URL]


def test_local_cache_read_first(tmp_path):
    local = tmp_path / "bhav" / "raw"
    local.mkdir(parents=True)
    (local / "2024-07-08.csv").write_bytes(fixture("BhavCopy_NSE_CM_0_0_0_20240708_F_0000.csv"))
    src, session = source(urls={}, local_dirs=[tmp_path / "nothing-here", local])
    assert sorted(src.bars("2024-07-08", None).symbol) == ["AAA", "BBB", "CCC", "DDD"]
    assert session.calls == [], "no HTTP call when the day's file is in local_dirs"


def test_cache_dir_written_then_read(tmp_path):
    records = []
    session = UrlSession(FILES)
    first = NseFiles(http(session, records=records), cache_dir=tmp_path, now=LATE, calendar=Calendar({}), min_cache_rows=1)
    want = first.bars("2024-07-08", None)
    first.index_bars("NIFTY 50", "2024-07-08", "2024-07-08")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["2024-07-08.csv", "ind_close_all_08072024.csv"], "no temp file left behind"
    assert [r.outcome for r in records] == ["ok", "ok"], "every download goes through the HttpClient recorder"
    again = UrlSession({})
    second = NseFiles(http(again), cache_dir=tmp_path, now=LATE, calendar=Calendar({}))
    pd.testing.assert_frame_equal(second.bars("2024-07-08", None), want)
    assert not second.index_bars("NIFTY 50", "2024-07-08", "2024-07-08").empty
    assert again.calls == []


def test_unreadable_or_wrong_day_file_is_a_source_error_and_not_cached(tmp_path):
    bad = {UDIFF_URL: zipped("x.csv", b"Not,A,Bhavcopy\n1,2,3\n"), LEGACY_URL: FILES[UDIFF_URL]}
    src, _ = source(urls=bad, cache_dir=tmp_path)
    with pytest.raises(SourceError, match="columns not found"):
        src.bars("2024-07-08", None)
    with pytest.raises(SourceError, match="holds dates"):
        src.bars("2024-07-05", None)  # the 8 July file served for 5 July
    assert list(tmp_path.iterdir()) == []


def test_not_published_before_cutoff():
    cal = Calendar({"2024-07-17": "holiday"})
    src, _ = source(urls={}, now=at_ist("2024-07-08 21:59"), calendar=cal)
    with pytest.raises(NotPublished):
        src.bars("2024-07-08", None)
    src, _ = source(urls={}, now=at_ist("2024-07-08 22:00"), calendar=cal)
    with pytest.raises(NoData) as err:  # a past day with no file: no data, not a failure (a SourceError all the same)
        src.bars("2024-07-08", None)
    assert isinstance(err.value, SourceError) and err.value.status == 404
    src, _ = source(urls={}, now=at_ist("2024-07-17 10:00"), calendar=cal)
    with pytest.raises(SourceError) as err:
        src.bars("2024-07-17", None)  # a holiday has no file to wait for
    assert not isinstance(err.value, NotPublished)
    src, _ = source(urls={}, now=lambda: pd.Timestamp("2024-07-08 16:29", tz="UTC").to_pydatetime(), calendar=cal)  # 21:59 IST
    with pytest.raises(NotPublished):
        src.bars("2024-07-08", None)
    src, _ = source(urls={UDIFF_URL: 500}, now=at_ist("2024-07-08 21:00"), calendar=cal)
    with pytest.raises(SourceError) as err:
        src.bars("2024-07-08", None)
    assert not isinstance(err.value, NotPublished) and err.value.status == 500


def test_index_bars():
    src, _ = source()
    nifty = src.index_bars("NIFTY 50", "2024-07-01", "2024-07-08")  # the days before have no file (404): skipped
    assert nifty.symbol.tolist() == ["NIFTY 50"] and nifty.date.tolist() == ["2024-07-08"]
    row = nifty.iloc[0]
    assert (row.open, row.high, row.low, row.close, row.volume) == (24329.45, 24344.60, 24240.55, 24320.55, 229385738.0)
    assert row.prev_close == pytest.approx(24323.85) and row.value == pytest.approx(22379.73e7)
    vix = src.index_bars("India VIX", "2024-07-08", "2024-07-08").iloc[0]
    assert vix.close == 13.73 and np.isnan(vix.volume) and np.isnan(vix.value)
    assert src.index_bars("NO SUCH INDEX", "2024-07-08", "2024-07-08").empty


def split_files(extra: list[dict] | None = None) -> dict:
    """The split_days.csv table (plus extra rows) served as one legacy bhavcopy a day (January 2024 is before UDiFF)."""
    table = pd.read_csv(FIXTURES / "split_days.csv", dtype={"date": str, "symbol": str})
    table = pd.concat([table, pd.DataFrame(extra or [], columns=table.columns)], ignore_index=True)
    head = "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,"
    urls = {}
    for day, rows in table.groupby("date"):
        stamp = pd.Timestamp(day).strftime("%d-%b-%Y").upper()
        lines = [
            f"{r.symbol},EQ,{r.close},{r.close},{r.close},{r.close},{r.close},{r.prev_close},{r.volume},{r.close * r.volume},{stamp},10,INE0000{r.symbol}01,"
            for r in rows.itertuples()
        ]
        name = f"cm{stamp[:2]}{stamp[3:6]}{stamp[7:]}bhav.csv"
        url = f"https://nsearchives.nseindia.com/content/historical/EQUITIES/{day[:4]}/{stamp[3:6]}/{name}.zip"
        urls[url] = zipped(name, "\n".join([head, *lines]).encode())
    return urls


def test_implied_split_from_fixture():
    src, _ = source(urls=split_files(), now=at_ist("2024-02-10 12:00"))
    acts = contract.check_actions(src, "2024-01-15", "2024-01-31")
    got = sorted((a.symbol, a.ex_date, a.kind, a.ratio) for a in acts)
    assert got == [
        ("AAA", "2024-01-15", "split", 5.0),  # prev_close and the tape agree: one action
        ("BBB", "2024-01-15", "split", 2.0),  # prev_close unadjusted (as on real data): the tape finds it
        ("DDD", "2024-01-29", "split", 2.0),  # too near the end for the tape: prev_close finds it
    ]
    assert {a.symbol: a.source for a in acts}["DDD"] == "nse_prev_close"
    assert {a.symbol: a.source for a in acts}["BBB"] == "tape"
    assert [a.symbol for a in src.actions("2024-01-15", "2024-01-31", ["BBB"])] == ["BBB"]
    assert src.actions("2024-01-16", "2024-01-26", None) == []
