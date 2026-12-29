"""The read API: one MarketData over a read-only store, its as-of views (nothing after the cut leaks from any method), adjusted series
(today's COLS through frame_compat), panels, universes and status. Stores are built from the fake market."""

import hashlib
import logging
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from marketdata.api import MarketData
from marketdata.config import load_config
from marketdata.core.adjust import adjust_frame
from marketdata.core.calendar import rebalance_dates
from marketdata.core.models import BAR_COLS, Action, Instrument
from marketdata.core.universe import live_buckets, pit_membership
from marketdata.storage.duckdb_store import DB_NAME, Store
from tests.marketdata.fakes import DIVIDEND, FIRST, INDICES, LAST, Market, ist, seed

T = "2026-08-31"  # after the split (08-03) and the dividend (07-01), before the rename S03 -> NEWCO (09-01)
LATE = ("S05", "2026-06-15", 2.0, "2026-10-01")  # a dividend the store learnt of after T
NEXT_YEAR = "2027-01-26"
REFUSED_ON = "2026-11-02"  # a SmartAPI login refusal logged after T: a view of T must not show it
WEEK = ["2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14"]
COLS = ["Ticker", "Date", "Open", "High", "Low", "Close", "AdjClose", "Volume"]
LIVE = {"minInceptionDays": 30, "capBuckets": [{"name": "Large", "minMarketCap": 2.5e9, "topN": 5}, {"name": "Mid", "minMarketCap": 1.5e9, "topN": 5}]}
PIT = {"sizes": {"Large": 5, "Mid": 5}, "rankWindow": 20, "rankMinObs": 10, "excludePattern": None}


def config(**kw):
    c = load_config(env={})
    c["quality"]["minStocksPerDay"] = 10
    c["sampleCheck"]["stocks"] = 5
    c["indices"] = list(INDICES)
    c["historyStart"] = FIRST
    return c


def build(home, through, *, extra=False, backfilled=True, market=None) -> Market:
    market = market or Market(ist(LAST))
    store = Store.open(home, read_only=False, now=lambda: ist(LAST))
    seed(store, market, through, backfilled=backfilled)
    if extra:
        day = market.bars[market.bars.date == T]
        with store.write(None, 2) as w:
            w.upsert_caps(pd.DataFrame({"symbol": day.symbol, "date": T, "market_cap": day.close * 1e7}), "nse_site")
            later = market.bars[market.bars.date == "2026-09-15"]  # after T, the ranking reversed: a view must not see it
            w.upsert_caps(pd.DataFrame({"symbol": later.symbol, "date": "2026-09-15", "market_cap": 1e19 / later.close}), "nse_site")
            w.upsert_surveillance(pd.DataFrame({"date": [T], "list": ["ASM"], "symbol": ["S10"], "stage": ["I"]}), "nse_site")
            sym, ex, amount, seen = LATE
            w.upsert_actions([Action(sym, ex, "dividend", None, amount, "nse_site")], seen)
            w.set_calendar({NEXT_YEAR: "holiday"})
            w.log_issue("gap", "surveillance: the list for 2026-12-08 can't be recovered", date="2026-12-08", source="nse_site")
            w.log_issue("source_refused", "login refused (AB1050); skipped until cleared", date=REFUSED_ON, source="smartapi")
        store.finish_run(2, "ok")
    store.close()
    return market


@pytest.fixture(scope="module")
def full(tmp_path_factory):
    home = tmp_path_factory.mktemp("full")
    build(home, LAST, extra=True)
    md = MarketData.open(home, config())
    yield md
    md.close()


@pytest.fixture(scope="module")
def cut(tmp_path_factory):
    """A store that never saw anything after T."""
    home = tmp_path_factory.mktemp("cut")
    build(home, T)
    md = MarketData.open(home, config())
    yield md
    md.close()


def by_name(df: pd.DataFrame, *keys) -> pd.DataFrame:
    return df.sort_values(list(keys), kind="stable").reset_index(drop=True)


def test_as_of_never_sees_future(full, cut):
    """Every method of as_of(T) answers what a store that never saw anything after T answers, and nothing in it is dated after T."""
    v = full.as_of(T)
    for mode in ("raw", "splits", "total"):
        got, want = v.bars(None, None, None, adjust=mode), cut.bars(None, None, None, adjust=mode)
        pd.testing.assert_frame_equal(by_name(got, "symbol", "date"), by_name(want, "symbol", "date"))
        assert got.date.max() == T
    assert "NEWCO" not in set(v.bars(None).symbol) and "S03" in set(v.bars(None).symbol)  # named as on T
    for name in INDICES:
        pd.testing.assert_frame_equal(v.index(name), cut.index(name))
    pd.testing.assert_frame_equal(v.tri("NIFTY 50"), cut.tri("NIFTY 50"))
    for sym in ("S01", "S02", "S03", "S05"):
        pd.testing.assert_frame_equal(v.frame_compat(sym), cut.frame_compat(sym))
    pd.testing.assert_frame_equal(v.panel("close", None), cut.panel("close", None))
    pd.testing.assert_frame_equal(v.panel("volume", None, adjust="total"), cut.panel("volume", None, adjust="total"))
    for basis in ("raw", "splits"):
        got = v.actions(None, basis=basis)
        pd.testing.assert_frame_equal(by_name(got, "symbol", "ex_date"), by_name(cut.actions(None, basis=basis), "symbol", "ex_date"))
        assert got.ex_date.max() <= T and LATE[0] not in set(got.symbol)  # the late dividend's first_seen is after T
    keep = ["symbol", "kind", "listed", "first_bar", "last_bar", "active"]
    for kind in ("equity", "index"):
        pd.testing.assert_frame_equal(v.instruments(kind)[keep], cut.instruments(kind)[keep])
    later = v.instruments()
    assert later["isin"].isna().all() and later["name"].isna().all()  # attributes the store may have learnt after T are not shown
    assert v.universe("live", LIVE) == cut.universe("live", LIVE)
    assert v.universe("pit", PIT) == cut.universe("pit", PIT)
    pd.testing.assert_frame_equal(v.membership(PIT).table, cut.membership(PIT).table)
    assert v.membership(PIT).holes == cut.membership(PIT).holes and v.membership(PIT).days[-1] <= T
    pd.testing.assert_frame_equal(v.surveillance(), cut.surveillance())
    assert (v.calendar().holidays, v.calendar().open) == (cut.calendar().holidays, cut.calendar().open)
    assert NEXT_YEAR not in v.calendar().holidays and NEXT_YEAR in full.calendar().holidays
    s, c = v.status(ist(LAST)), cut.status(ist(T))
    for field in ("newest_stored", "newest_final", "behind", "gaps", "stale", "history", "sources", "chosen"):
        assert getattr(s, field) == getattr(c, field), field
    assert "smartapi" in full.status(ist(LAST)).sources["dailyBars"]["skipped"] and "skipped" not in s.sources["dailyBars"]
    assert max(s.newest_stored.values()) <= "2026-12-31" and s.newest_stored["bars"] == T
    assert s.last_run == {} and full.status(ist(LAST)).last_run["run_id"] == 2  # every run started after T
    assert full.status(ist(LAST)).gaps == ["surveillance 2026-12-08"] and s.gaps == []


def test_as_of_is_a_cut_of_the_view_and_shares_one_cache(full):
    v = full.as_of(T)
    assert v.date == T and full.date == LAST
    with pytest.raises(ValueError, match="after"):
        v.as_of("2026-09-01")
    with pytest.raises(ValueError, match="ISO"):
        full.as_of("2026-8-31")
    assert v.as_of("2026-08-03").date == "2026-08-03"
    assert v._shared is full._shared and full._shared.factors.info().maxsize == 4096


def test_renames_name_each_view_and_older_symbols_lead_to_the_newer(full):
    now = full.bars(["S03"])
    assert set(now.symbol) == {"NEWCO"} and now.date.min() == FIRST  # one series under the name it holds now
    assert full.as_of("2026-08-28").bars(["NEWCO"]).empty  # NEWCO wasn't a name yet
    assert set(full.instruments().symbol) >= {"NEWCO"} and "S03" not in set(full.instruments().symbol)


def hand_store(home):
    """One stock: closes 100, 102, then a 2:1 split on 01-03 (51, 52), a dividend of 1 on 01-02 and of 2 on 01-05 (learnt that day)."""
    days = ["2024-01-01", "2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-08"]
    close = np.array([100.0, 102, 51, 52, 50, 53])
    vol = np.array([1000, 1000, 2000, 2000, 2000, 2000])
    bars = pd.DataFrame({"symbol": "HAND", "date": days, "open": close - 1, "high": close + 1, "low": close - 2, "close": close,
                         "prev_close": np.r_[np.nan, close[:-1]], "volume": vol, "value": close * vol, "open_interest": None})  # fmt: skip
    store = Store.open(home, read_only=False)
    with store.write(None, 1) as w:
        w.upsert_instruments([Instrument("HAND", "equity", listed="2023-01-02")])
        w.upsert_bars(bars, "nse_files")
        first = [Action("HAND", "2024-01-02", "dividend", None, 1.0, "nse_site"), Action("HAND", "2024-01-03", "split", 2.0, None, "nse_files")]
        w.upsert_actions(first, "2024-01-03")
        w.upsert_actions([Action("HAND", "2024-01-05", "dividend", None, 2.0, "nse_site")], "2024-01-05")
        w.set_mark("backfillFrom", "2024-01-01")
    store.close()
    return days, bars


def test_frame_compat_columns_and_values(tmp_path):
    days, bars = hand_store(tmp_path)
    with MarketData.open(tmp_path, config()) as md:
        f = md.frame_compat("HAND")
        assert list(f.columns) == COLS and f.Ticker.unique().tolist() == ["HAND"] and f.Date.tolist() == days
        assert f.Volume.dtype == np.int64 and f.Volume.tolist() == [2000] * 6
        np.testing.assert_allclose(f.Close, [50, 51, 51, 52, 50, 53])
        np.testing.assert_allclose(f.Open, [49.5, 50.5, 50, 51, 49, 52])
        d = 50 / 52
        np.testing.assert_allclose(f.AdjClose, [100 * 0.99 * 0.5 * d, 102 * 0.5 * d, 51 * d, 52 * d, 50, 53])
        early = md.as_of("2024-01-04").frame_compat("HAND")  # the 01-05 dividend isn't known yet: basis of 01-04
        np.testing.assert_allclose(early.AdjClose, [100 * 0.99 * 0.5, 102 * 0.5, 51, 52])
        assert md.frame_compat("HAND", "2024-01-03", "2024-01-04").Date.tolist() == days[2:4]
        acts = md.actions(["HAND"], basis="splits")
        assert acts[acts.kind == "dividend"].amount.tolist() == [0.5, 2.0]  # 1 a pre-split share is 0.5 a share of today
        assert md.actions(["HAND"]).amount.dropna().tolist() == [1.0, 2.0]
        want = adjust_frame(md.bars(["HAND"], adjust="raw").assign(prev_close=np.nan)[["symbol", "date", "open", "high", "low", "close", "volume"]],
                            [Action("HAND", "2024-01-02", "dividend", None, 1.0, "x"), Action("HAND", "2024-01-03", "split", 2.0, None, "x"),
                             Action("HAND", "2024-01-05", "dividend", None, 2.0, "x")], "total")  # fmt: skip
        got = md.bars(["HAND"], adjust="total")
        np.testing.assert_allclose(got[["open", "high", "low", "close", "volume"]], want[["open", "high", "low", "close", "volume"]])
        assert md.frame_compat("NOPE").empty and list(md.frame_compat("NOPE").columns) == COLS


def test_adjusted_as_of_adjusts_with_the_actions_known_on_that_day_only(tmp_path):
    """adjusted_as_of cuts only the factors (actions with ex-date and first seen on or before it); rows and names stay the MarketData's."""
    days, _ = hand_store(tmp_path)
    with MarketData.open(tmp_path, config()) as md:
        early = md.as_of("2024-01-04")
        got = md.frame_compat("HAND", adjusted_as_of="2024-01-04")
        assert got.Date.tolist() == days  # every row, though the factors stop at 01-04
        pd.testing.assert_frame_equal(got.iloc[:4], early.frame_compat("HAND"))
        np.testing.assert_allclose(got.AdjClose.iloc[4:], [50, 53])  # after the day: that day's basis (no later action applies)
        raw = md.frame_compat("HAND", adjusted_as_of="2024-01-02")  # both 01-02/01-03 actions were first seen on 01-03
        np.testing.assert_allclose(raw.Close, [100, 102, 51, 52, 50, 53])
        np.testing.assert_allclose(raw.AdjClose, raw.Close)
        assert raw.Volume.tolist() == [1000, 1000, 2000, 2000, 2000, 2000]
        pd.testing.assert_frame_equal(early.frame_compat("HAND", adjusted_as_of="2024-01-08"), early.frame_compat("HAND"))  # the view's day wins
        for mode in ("splits", "total"):
            want = early.bars(["HAND"], adjust=mode)
            pd.testing.assert_frame_equal(md.bars(["HAND"], end="2024-01-04", adjust=mode, adjusted_as_of="2024-01-04"), want)
            pd.testing.assert_frame_equal(md.panel("close", ["HAND"], end="2024-01-04", adjust=mode, adjusted_as_of="2024-01-04"),
                                          early.panel("close", ["HAND"], adjust=mode))
        pd.testing.assert_frame_equal(md.panel("volume", ["HAND"], adjusted_as_of="2024-01-02"), md.panel("volume", ["HAND"], adjust="raw"))
        acts = md.actions(["HAND"], basis="splits", adjusted_as_of="2024-01-02")
        assert acts[acts.kind == "dividend"].amount.tolist() == [1.0, 2.0]  # no split known on 01-02: the raw share basis
        with pytest.raises(ValueError, match="ISO"):
            md.frame_compat("HAND", adjusted_as_of="2024-1-4")


def test_adjusted_as_of_ignores_later_actions_and_finds_a_renamed_stock_by_its_name_now(tmp_path):
    """A split and a dividend written after T move the plain read of every earlier row, not the read adjusted as of T; NEWCO (S03
    until 09-01) still resolves under its name now, which an as_of(T) view would not."""
    build(tmp_path, LAST)
    with MarketData.open(tmp_path, config()) as md:
        before = {s: md.frame_compat(s, end=T, adjusted_as_of=T) for s in ("NEWCO", "S02")}
        plain = md.frame_compat("NEWCO", end=T)
        divs = md.actions(["S02"], basis="splits", adjusted_as_of=T)
        assert md.as_of(T).frame_compat("NEWCO").empty and before["NEWCO"].Ticker.unique().tolist() == ["NEWCO"]
        store = Store.open(tmp_path, read_only=False, now=lambda: ist(LAST))
        with store.write(None, 2) as w:
            w.upsert_actions([Action("NEWCO", "2026-10-01", "split", 2.0, None, "nse_files"), Action("S02", "2026-10-01", "split", 5.0, None, "nse_files"),
                              Action("NEWCO", "2026-11-02", "dividend", None, 3.0, "nse_site")], "2026-11-02")  # fmt: skip
        store.finish_run(2, "ok")
        store.close()
        for s, want in before.items():
            pd.testing.assert_frame_equal(md.frame_compat(s, end=T, adjusted_as_of=T), want)
        dividend = lambda df: df[df.kind == "dividend"].reset_index(drop=True)  # the later split is listed: rows stay the view's
        pd.testing.assert_frame_equal(dividend(md.actions(["S02"], basis="splits", adjusted_as_of=T)), dividend(divs))
        moved = md.frame_compat("NEWCO", end=T)
        assert not np.allclose(moved.Close, plain.Close) and not np.allclose(moved.AdjClose, plain.AdjClose)  # not vacuous
        assert dividend(md.actions(["S02"], basis="splits")).amount.tolist() == [DIVIDEND[2] / 5]  # the later 1:5 split moves it


def test_a_same_day_split_and_bonus_adjust_by_their_product(tmp_path):
    """The store keys an action (instrument, ex-date, kind), so a split and a bonus on one ex-date (the NSE site's AHCL 24 Apr 2026:
    split 5, bonus 2) are both kept, and the read adjusts earlier prices by their product, not by one of them."""
    build(tmp_path, LAST)
    with MarketData.open(tmp_path, config()) as md:
        raw = md.bars(["S02"], adjust="raw")
    ex = raw.date.iloc[len(raw) // 2]
    store = Store.open(tmp_path, read_only=False, now=lambda: ist(LAST))
    with store.write(None, 2) as w:
        w.upsert_actions([Action("S02", ex, "split", 5.0, None, "nse_site"), Action("S02", ex, "bonus", 2.0, None, "nse_site")], LAST)
    store.finish_run(2, "ok")
    store.close()
    with MarketData.open(tmp_path, config()) as md:
        got = md.bars(["S02"], adjust="splits")
        assert {"split", "bonus"} <= set(md.actions(["S02"]).kind)
    before = (raw.date < ex).to_numpy()
    np.testing.assert_allclose(got.close.to_numpy()[before], raw.close.to_numpy()[before] / 10)
    np.testing.assert_allclose(got.close.to_numpy()[~before], raw.close.to_numpy()[~before])


def test_panel_shape(tmp_path):
    market = build(tmp_path, LAST, market=Market(ist(LAST), stocks=12, halted={"S05": "2026-10-01"}))
    with MarketData.open(tmp_path, config()) as md:
        p = md.panel("close", ["S01", "S00"], "2026-07-01", "2026-08-31")
        sessions = sorted(set(market.bars.date[(market.bars.date >= "2026-07-01") & (market.bars.date <= "2026-08-31")]))
        assert p.shape == (len(sessions), 2) and p.index.tolist() == sessions and p.columns.tolist() == ["S01", "S00"]
        np.testing.assert_allclose(p["S01"], md.frame_compat("S01", "2026-07-01", "2026-08-31").Close)
        every = md.panel("close", None)
        assert every.columns.tolist() == sorted({f"S{n:02d}" for n in range(12)} - {"S03"} | {"NEWCO"})
        assert every["S05"].loc["2026-10-01":].isna().all() and every["S05"].loc[:"2026-09-30"].notna().all()
        vol = md.panel("volume", ["S01"])
        np.testing.assert_allclose(vol["S01"], md.bars(["S01"]).volume)  # split-adjusted shares
        assert md.panel("value", ["S01"])["S01"].tolist() == md.bars(["S01"], adjust="raw").value.tolist()  # money is never adjusted
        with pytest.raises(ValueError, match="field"):
            md.panel("prev_close", None)


def test_universe_live_and_pit(full):
    caps = full._shared.store.caps(LAST)
    inst = full.instruments()
    want = live_buckets(caps.assign(symbol=caps.symbol), inst[["symbol", "listed"]], LAST, LIVE)
    assert full.universe("live", LIVE) == want and sum(len(v) for v in want.values()) == 10
    raw = full.bars(None, adjust="raw")
    cal = full.calendar()
    week_end = date.fromisoformat("2026-12-18")  # LAST is a Monday: its week's rebalance date is later, so the newest is the 12-11
    dates = [str(d.date()) for d in rebalance_dates(pd.DatetimeIndex(cal.days(date.fromisoformat(FIRST), week_end))) if str(d.date()) <= LAST]
    assert dates[-1] == "2026-12-11"
    m = pit_membership(raw[["symbol", "date", "value"]], PIT["sizes"], 20, 10, None, dates=dates)
    assert full.universe("pit", PIT) == {b: sorted(s) for b, s in m.at(LAST).items()}
    wednesday, friday = "2026-08-26", "2026-08-21"  # m3: a mid-week view keeps last week's ranking, not one made on the Wednesday
    assert full.as_of(wednesday).universe("pit", PIT) == full.as_of(friday).universe("pit", PIT)
    assert full.as_of(wednesday).membership(PIT).days[-1] == friday
    with pytest.raises(ValueError, match="kind"):
        full.universe("both", PIT)
    with pytest.raises(ValueError, match="sizes"):
        full.universe("pit", {"rankWindow": 20})


def test_status_names_the_missing_sessions(tmp_path):
    build(tmp_path, "2026-12-07")
    with MarketData.open(tmp_path, config()) as md:
        assert md.status(ist(LAST)).stale == WEEK and md.status(ist(LAST)).history == []


def test_status_tells_history_from_stale_data(tmp_path):
    build(tmp_path, LAST, backfilled=False)
    store = Store.open(tmp_path, read_only=False)
    with store.write(None, 3) as w:
        w.log_issue("source_refused", "login refused (AB1050); skipped until cleared", date=LAST, source="smartapi")
    store.close()
    with MarketData.open(tmp_path, config()) as md:
        s = md.status(ist(LAST))
        assert s.stale == [] and s.newest_final == LAST and s.newest_stored["bars"] == LAST and s.newest_stored["index NIFTY 50"] == LAST
        assert s.history and s.history[0].startswith("history: no backfill has finished yet") and s.behind == s.history
        assert s.chosen is False and s.sources["dailyBars"]["order"] == ["nse_files", "yahoo", "smartapi"]
        assert "login refused" in s.sources["dailyBars"]["skipped"]["smartapi"] and "smartapi" not in s.sources["marketCaps"].get("skipped", {})
        assert s.last_run["run_id"] == 3
        later = md.status(ist("2026-12-15"))
        assert later.stale == ["2026-12-15"] and any(b.startswith("stale:") for b in later.behind)


def test_status_reads_run_times_with_and_without_fractional_seconds(tmp_path):
    """DuckDB leaves out the fraction of a whole-second time: a view's status reads both shapes (I1)."""
    hand_store(tmp_path)  # run 1, at the real clock (after every cut below)
    for run, now in ((2, ist("2024-01-08", "15:30")), (3, ist("2024-01-09").replace(microsecond=250_000))):
        store = Store.open(tmp_path, read_only=False, now=lambda now=now: now)
        with store.write(None, run):
            pass
        store.close()
    with MarketData.open(tmp_path, config()) as md:
        assert md.as_of("2024-01-08").status(ist("2024-01-09")).last_run["run_id"] == 2
        assert md.as_of("2024-01-09").status(ist("2024-01-09")).last_run["run_id"] == 3
        assert md.as_of("2024-01-05").status(ist("2024-01-09")).last_run == {}


def test_the_read_api_loads_no_provider():
    """import marketdata.api brings in no provider, HTTP client, mailer or the update (m3): readers stay light."""
    code = "import sys, marketdata.api; print(' '.join(sorted(m for m in sys.modules if m.split('.')[0] in ('requests', 'yfinance')"
    code += " or m.startswith(('marketdata.providers', 'marketdata.services.update', 'marketdata.services.mailer')))))"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, cwd=Path(__file__).resolve().parents[2])
    assert out.stdout.strip() == ""


def test_open_is_read_only_and_never_writes(tmp_path):
    build(tmp_path, LAST, extra=True)
    path = tmp_path / DB_NAME
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    with MarketData.open(tmp_path, config()) as md:
        assert md._shared.store.read_only
        md.bars(None, adjust="total"), md.panel("close", None), md.actions(None, basis="splits"), md.instruments()
        md.universe("live", LIVE), md.universe("pit", PIT), md.status(ist(LAST)), md.as_of(T).surveillance(), md.tri("NIFTY 50")
        with pytest.raises(ValueError, match="read-only"):
            with md._shared.store.write(None, 9):
                pass
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


# Seen: 1.01 s on Linux with four suites running at once; 3.7 s and later 5.2 s alone on a Windows 11 laptop (QA, 23 Dec 2026).
FULL_LOAD_LIMIT = 10.0 if sys.platform == "win32" else 1.5


def _mb(kib: int | None) -> str:
    """ru_maxrss (KiB on Linux) as MB for the log, or n/a where resource doesn't exist."""
    return "n/a" if kib is None else f"{kib / 1024:.0f} MB"


SLOW = pytest.mark.skipif("not __import__('os').environ.get('MARKETDATA_SLOW')", reason="slow: set MARKETDATA_SLOW=1")


@pytest.mark.slow
@SLOW
def test_full_load_is_fast(tmp_path):
    """8.6 million rows (2,000 stocks x 4,300 sessions from 2008, 300 of them with a split or a dividend), written once; then
    panel("close", every stock, 2008 .. 2026) from a cold cache within FULL_LOAD_LIMIT (the best of three). Peak memory is logged
    where the resource module exists (not on Windows)."""
    import time

    try:
        import resource
    except ImportError:  # Windows
        resource = None

    stocks, n = 2000, 4300
    days = pd.bdate_range("2008-01-01", periods=n).strftime("%Y-%m-%d").tolist()
    rng = np.random.default_rng(3)
    store = Store.open(tmp_path, read_only=False)
    symbols = [f"S{i:04d}" for i in range(stocks)]
    with store.write(None, 1) as w:
        w.upsert_instruments([Instrument(s, "equity") for s in symbols])
    base = rng.uniform(20, 2000, stocks)
    for k in range(0, n, 250):
        chunk = days[k : k + 250]
        close = (base[None, :] * (1 + 0.0002 * np.arange(k, k + len(chunk)))[:, None]).round(2)
        frame = pd.DataFrame({"symbol": np.tile(symbols, len(chunk)), "date": np.repeat(chunk, stocks), "close": close.ravel()})
        frame = frame.assign(open=frame.close, high=frame.close * 1.01, low=frame.close * 0.99, prev_close=np.nan, volume=1000, value=frame.close * 1000)
        frame["open_interest"] = None
        with store.write(chunk[-1], 1 + k) as w:
            w.upsert_bars(frame[list(BAR_COLS)], "nse_files")
    acts = [Action(symbols[i], days[int(rng.integers(10, n))], "split", 2.0, None, "x") for i in range(0, 300, 2)]
    acts += [Action(symbols[i], days[int(rng.integers(10, n))], "dividend", None, 1.0, "x") for i in range(1, 300, 2)]
    with store.write(None, 9999) as w:
        w.upsert_actions(acts, "2008-01-01")
    store.close()
    times = []
    with MarketData.open(tmp_path, config()) as md:
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss if resource else None
        for _ in range(3):  # best of three, each from a cold cache: one busy moment doesn't fail it
            md._shared.clear()
            start = time.perf_counter()
            p = md.panel("close", None, "2008-01-01", "2026-12-31")
            times.append(time.perf_counter() - start)
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss if resource else None
    took = min(times)
    logging.getLogger(__name__).warning(  # shown with the test's result (CONVENTIONS §4: no print outside a CLI's result)
        "panel %s in %.3f s (best of %s); peak RSS %s (before the read %s); margin %.3f s",
        p.shape, took, ", ".join(f"{t:.3f}" for t in times), _mb(peak), _mb(rss), FULL_LOAD_LIMIT - took,
    )
    assert p.shape == (n, stocks) and p.notna().all().all()
    assert took < FULL_LOAD_LIMIT, f"{took:.3f} s"


def test_status_shows_a_run_still_writing_until_its_last_write_is_older_than_stale_after_hours(tmp_path):
    """An update or backfill in progress (steps commit one by one) is told to readers without a PID check, so a container sees it too;
    a mark left by a run that died stops counting after lock.staleAfterHours."""
    build(tmp_path, LAST)
    store = Store.open(tmp_path, read_only=False, now=lambda: ist(LAST, "20:35"))
    store.start_run(7)
    store.close()
    cfg = config()
    with MarketData.open(tmp_path, cfg) as md:
        s = md.status(ist(LAST, "20:40"))
        assert s.running == {"run_id": 7, "started": "2026-12-14 15:05:00", "last_write": "2026-12-14 15:05:00"}
        assert s.ok  # a run in progress is not data behind
        assert md.as_of(T).status(ist(LAST, "20:40")).running["run_id"] == 7  # read as it stands now, not cut at the view's day
        hours = cfg["lock"]["staleAfterHours"]
        assert md.status(ist(LAST, "20:35") + timedelta(hours=hours, minutes=1)).running == {}
        assert md.status(ist(LAST, "20:35") + timedelta(hours=hours, minutes=-1)).running["run_id"] == 7
    store = Store.open(tmp_path, read_only=False)
    store.finish_run(7, "ok")
    store.close()
    with MarketData.open(tmp_path, cfg) as md:
        assert md.status(ist(LAST, "20:40")).running == {}


def test_a_dividend_on_a_split_or_bonus_ex_date_is_per_share_before_it(tmp_path):
    """BPCL 2012-07-13: a dividend of 11 a share and a 1:1 bonus on one ex-date. In the shares after the bonus it is 5.5, and the
    total-adjusted close steps by the same amount (S1-BT-106); a plain dividend and the raw basis are untouched."""
    days, _ = hand_store(tmp_path)
    store = Store.open(tmp_path, read_only=False)
    with store.write(None, 2) as w:
        w.upsert_actions([Action("HAND", "2024-01-03", "dividend", None, 11.0, "nse_site")], "2024-01-03")
    store.close()
    with MarketData.open(tmp_path, config()) as md:
        acts = md.actions(["HAND"], basis="splits").query("kind == 'dividend'").set_index("ex_date").amount
        assert acts.to_dict() == {"2024-01-02": 0.5, "2024-01-03": 5.5, "2024-01-05": 2.0}
        f = md.frame_compat("HAND").set_index("Date")
        k = f.AdjClose / f.Close
        assert f.Close["2024-01-02"] * (1 - k["2024-01-02"] / k["2024-01-03"]) == pytest.approx(5.5)
        assert md.actions(["HAND"]).query("kind == 'dividend'").amount.tolist() == [1.0, 11.0, 2.0]
        early = md.actions(["HAND"], basis="splits", adjusted_as_of="2024-01-02").query("kind == 'dividend'")
        assert early.amount.tolist() == [1.0, 11.0, 2.0]  # the split is not known on 01-02
