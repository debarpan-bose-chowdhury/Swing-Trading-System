"""NSE archive files, edge cases: corrupt downloads, missing markers, the cache floor, index renames, the calendar and the split windows."""

import logging
import os

import pandas as pd
import pytest

from marketdata.core.calendar import Calendar
from marketdata.errors import NoData, NotPublished, SourceError
from marketdata.providers import nse_bhav, nse_files
from marketdata.providers.nse_bhav import parse_index
from marketdata.providers.nse_files import NseFiles
from tests.marketdata import contract
from tests.marketdata.nse_fakes import FIXTURES, UrlSession, at_ist, fixture, http
from tests.marketdata.test_nse_files import FILES, INDEX_URL, UDIFF_URL, source, split_files


def test_truncated_zip_is_a_source_error_and_not_cached(tmp_path):
    payload = FILES[UDIFF_URL]
    src, _ = source(urls={UDIFF_URL: payload[: len(payload) // 2]}, cache_dir=tmp_path, min_cache_rows=1)
    with pytest.raises(SourceError, match="2024-07-08"):
        src.bars("2024-07-08", None)
    assert list(tmp_path.iterdir()) == []


def test_calendar_is_required_and_its_holidays_are_not_asked():
    with pytest.raises(TypeError):
        NseFiles(http(UrlSession({})))
    cal = Calendar({"2024-07-17": "holiday"})  # a Wednesday
    src, session = source(urls={}, calendar=cal)
    assert src.history("AAA", "2024-07-16", "2024-07-18").empty
    assert len(session.calls) == 2 and not any("20240717" in u for u in session.calls)
    src, _ = source(urls={}, now=at_ist("2024-07-17 21:00"), calendar=cal)
    with pytest.raises(SourceError) as err:
        src.bars("2024-07-17", None)
    assert not isinstance(err.value, NotPublished)


def test_missing_marker_is_a_404_without_a_call(tmp_path):
    (tmp_path / "2024-07-08.missing").write_text("404")
    src, session = source(local_dirs=[tmp_path])
    with pytest.raises(NoData) as err:
        src.bars("2024-07-08", None)
    assert isinstance(err.value, SourceError) and err.value.status == 404
    assert src.history("AAA", "2024-07-08", "2024-07-08").empty, "history skips a marked day"
    src, later = source(local_dirs=[tmp_path], now=at_ist("2024-07-08 21:00"))
    with pytest.raises(NotPublished):
        src.bars("2024-07-08", None)
    assert session.calls == [] and later.calls == []


def test_missing_marker_written_before_the_file_was_due_is_ignored(tmp_path):
    marker = tmp_path / "2024-07-08.missing"
    marker.write_text("404")
    early = at_ist("2024-07-08 19:00")().timestamp()
    os.utime(marker, (early, early))  # backtest hit a 404 before the day's file was out
    src, session = source(local_dirs=[tmp_path])
    assert len(src.bars("2024-07-08", None)) == 4, "the marker is ignored and the file fetched"
    assert len(session.calls) == 1


def test_small_bhavcopy_is_returned_but_not_cached(tmp_path):
    src, _ = source(cache_dir=tmp_path)
    assert len(src.bars("2024-07-08", None)) == 4
    assert nse_files.MIN_CACHE_ROWS == 100
    assert not (tmp_path / "2024-07-08.csv").exists(), "a whole-market file with under 100 kept rows is not cached"


def test_cache_write_failure_is_a_warning(tmp_path, monkeypatch, caplog):
    def full(path, data):
        raise OSError("disk full")

    monkeypatch.setattr(nse_files, "write_bytes_atomic", full)
    src, _ = source(cache_dir=tmp_path, min_cache_rows=1)
    with caplog.at_level(logging.WARNING, logger="marketdata.providers.nse_files"):
        assert len(src.bars("2024-07-08", None)) == 4
    assert "disk full" in caplog.text


def test_index_old_names():
    old = fixture("ind_close_all_08072024.csv").replace(b"Nifty 50,", b"S&P CNX  Nifty,")
    src, _ = source(urls={INDEX_URL: old})
    nifty = contract.check_index_bars(src, "NIFTY 50", "2024-07-08", "2024-07-08")
    assert nifty.symbol.tolist() == ["NIFTY 50"] and nifty.close.tolist() == [24320.55]
    both = old + b"Nifty 50,08-07-2024,1,1,1,1.5,0,0,-,-,-,-,-\n"
    src, _ = source(urls={INDEX_URL: both})
    assert contract.check_index_bars(src, "Nifty 50", "2024-07-08", "2024-07-08").close.tolist() == [1.5], "the asked name wins"
    src, _ = source(urls={INDEX_URL: old}, index_aliases={"MY BANK": ["nifty bank"]})
    assert src.index_bars("My Bank", "2024-07-08", "2024-07-08").symbol.tolist() == ["My Bank"]
    assert src.index_bars("NIFTY 50", "2024-07-08", "2024-07-08").empty, "aliases given replace the defaults"


def test_split_found_by_a_later_overlapping_window():
    early, _ = source(urls=split_files(), now=at_ist("2024-01-17 22:30"))
    assert "BBB" not in {a.symbol for a in early.actions("2024-01-15", "2024-01-17", None)}, "too few sessions after: pending"
    later, _ = source(urls=split_files(), now=at_ist("2024-02-10 12:00"))
    acts = later.actions("2024-01-10", "2024-01-31", None)  # starts a few sessions before the ex-date, ends past the tape window
    assert ("BBB", "2024-01-15", "split", 2.0) in [(a.symbol, a.ex_date, a.kind, a.ratio) for a in acts]


def test_tape_and_prev_close_disagree():
    days = sorted(pd.read_csv(FIXTURES / "split_days.csv", dtype={"date": str}).date.unique())
    eee = [
        {
            "date": d,
            "symbol": "EEE",
            "close": 100.0 if d < "2024-01-15" else 20.0,
            "prev_close": 5.0 if d == "2024-01-16" else None,
            "volume": 1000 if d < "2024-01-15" else 5000,
        }
        for d in days
    ]
    for row, before in zip(eee, [None, *eee[:-1]], strict=True):
        row["prev_close"] = row["prev_close"] or (before["close"] if before else row["close"])
    src, _ = source(urls=split_files(eee), now=at_ist("2024-02-10 12:00"))
    acts = {a.symbol: a for a in contract.check_actions(src, "2024-01-15", "2024-01-31")}
    e = acts["EEE"]
    assert (e.ex_date, e.kind, e.ratio, e.source) == ("2024-01-16", "split", 4.0, "nse_prev_close"), "prev_close's date and ratio win"
    assert acts["AAA"].source == "nse_prev_close", "where NSE's prev_close shows it too, it is no guess from prices alone"
    note = [n for n in src.notes if n.startswith("EEE ")]
    assert len(note) == 1 and "using 2024-01-16" in note[0] and "using 4" in note[0]


def test_contract_checks_dtypes_and_lists():
    class Fake:
        name, credentials, whole_market = "fake", (), True
        limits = NseFiles(http(UrlSession({})), calendar=Calendar({})).limits

        def __init__(self, frame):
            self.frame = frame

        def bars(self, day, symbols):
            return self.frame

        def history(self, symbol, start, end):
            return self.frame

        def lists(self, day):
            return self.frame

    src, _ = source()
    good = src.bars("2024-07-08", None)
    contract.check_daily_bars(Fake(good), "2024-07-08")
    with pytest.raises(AssertionError, match="close"):
        contract.check_daily_bars(Fake(good.assign(close=good.close.astype(str))), "2024-07-08")
    lists = pd.DataFrame({"date": ["2024-07-08"], "list": ["XYZ"], "symbol": ["AAA"], "stage": ["1"]})
    with pytest.raises(AssertionError, match="XYZ"):
        contract.check_surveillance(Fake(lists), "2024-07-08")
    contract.check_surveillance(Fake(lists.assign(list="GSM")), "2024-07-08")


@pytest.mark.parametrize(
    ("day", "written"),
    [("2026-07-08", "08-07-2026"), ("2014-06-09", "09/06/2014"), ("2023-04-06", "04-06-2023"), ("2015-03-24", "24/03/15")],
)
def test_index_file_dates_in_the_layouts_nse_wrote(day, written):
    """Most index files write dd-mm-yyyy; three days of the Beast fill wrote dd/mm/yyyy or month first, and were refused."""
    text = f"Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value\nNifty 50,{written},1,2,0.5,1.5\n"
    df = parse_index(text.encode(), day)
    assert list(df.date) == [day] and list(df.close) == [1.5]


def test_index_file_of_another_day_is_still_refused():
    text = b"Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value\nNifty 50,05-07-2026,1,2,0.5,1.5\n"
    with pytest.raises(ValueError, match=r"index file for 2026-07-08 holds dates \['2026-07-05'\]"):
        parse_index(text, "2026-07-08")


def test_a_file_of_another_session_is_not_read_month_first():
    """03-02-2026 is 3 Feb 2026 (a Tuesday, a session) day first: the file of another day, though month first it reads as 2 March."""
    text = b"Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value\nNifty 50,03-02-2026,1,2,0.5,1.5\n"
    with pytest.raises(ValueError, match="holds dates"):
        parse_index(text, "2026-03-02")


def test_a_file_cut_in_its_last_row_is_refused_and_a_name_with_a_space_is_one_stock():
    """Suite 4: pandas fills the missing cells of a short row, so the last stock got half a row."""
    head = "TradDt,TckrSymb,SctySrs,OpnPric,HghPric,LwPric,ClsPric,PrvsClsgPric,TtlTradgVol,TtlTrfVal,ISIN"
    row = "2026-12-29,{0},{1},10,10,10,10,10,100,1000,INE1"
    with pytest.raises(ValueError, match="cut short"):
        nse_bhav.parse_bhav("\n".join([head, row.format("AAA", "EQ"), "2026-12-29,BBB,EQ,20,2"]).encode(), "2026-12-29")
    with pytest.raises(ValueError, match="cut short"):
        columns = "Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value"
        nse_bhav.parse_index(f"{columns}\nNifty 50,29-12-2026,5,5,5,5\nNifty Ba".encode(), "2026-12-29")
    got = nse_bhav.parse_bhav("\n".join([head, row.format("AAA ", "BE"), row.format("AAA", "EQ")]).encode(), "2026-12-29")
    assert got[["symbol", "series"]].to_numpy().tolist() == [["AAA", "EQ"]]
