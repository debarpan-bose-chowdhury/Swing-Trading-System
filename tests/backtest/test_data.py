"""backtest.data: the point-in-time data, dividends and TRI read from a market data store written in the test (never a real one)."""

import logging

import pandas as pd
import pytest

from backtest import data as bt_data
from backtest.engine.feed import Feed
from backtest.engine.risk_facts import median_value
from backtest.engine.sdk_strategy import PitMarket
from marketdata.core.links import NSE_SOURCE, new_links
from marketdata.core.models import Action
from marketdata.storage.duckdb_store import Store
from tests.backtest.helpers import TreeCase, bars, bt_config, weekdays

DAYS = weekdays("2024-01-01", 40)


@pytest.fixture
def tree():
    """An empty tree (app/config, an empty store at MARKETDATA_HOME) with the NIFTY 50 and two LargeCap names."""
    case = TreeCase("run")
    case.setUp()
    case.put("^NSEI", bars("^NSEI", DAYS, close=20000.0), index=True)
    case.put("AAA", bars("AAA", DAYS, close=100.0))
    case.put("BBB", bars("BBB", DAYS, close=50.0))
    case.bucket("LargeCap", ["AAA", "BBB"])
    yield case
    case.doCleanups()


def test_load_pit_today_reads_the_live_buckets_and_the_index(tree):
    data = tree.load("today")
    assert data.buckets["LargeCap"] == ["AAA", "BBB"]
    assert sorted(data.series) == ["AAA", "BBB"]
    assert data.index.Ticker.unique().tolist() == ["^NSEI"]
    assert data.index.Date.tolist() == DAYS
    assert data.missing() == []
    assert data.membership is None


def test_load_pit_cuts_every_row_before_the_day(tree):
    data = bt_data.load_pit(tree.market.open(), bt_config(), DAYS[20])
    assert all(df.Date.iloc[-1] == DAYS[19] for df in data.series.values())
    assert data.index.Date.iloc[-1] == DAYS[19]


def test_a_later_demerger_leaves_the_rupees_traded_as_they_were(tree):
    """N11: ADANIENT on 2017-01-20 traded Rs 12.3 crore a day; its demergers of 2018 made that 7.7, below the strategy's 10, so a
    backtest left out a stock the live run bought. Every reader of the traded value: the strategy, the slippage and the risk manager."""
    before = tree.load("today")
    assert not before.traded
    tree.market.write(actions=[Action("AAA", DAYS[30], "demerger", 1.6, None, "test"), Action("AAA", DAYS[35], "split", 2.0, None, "test")])
    data = tree.load("today")
    assert data.series["AAA"].Close.iloc[0] == pytest.approx(100 / 1.6 / 2)
    assert list(data.traded) == ["AAA"] and data.data_hash() != before.data_hash()
    value = PitMarket(Feed(data).at(DAYS[25]), data).panel("value", ["AAA", "BBB"], None, DAYS[25])
    assert (value.AAA == 100_000.0).all() and (value.BBB == 50_000.0).all()
    feed = Feed(data)
    assert feed.adv_value("AAA", DAYS[25]) == median_value(feed, "AAA", DAYS[25], 20) == 100_000.0
    assert len(bt_data.cut(data, DAYS[33]).traded["AAA"]) == 33
    assert not bt_data.load_pit(tree.market.open(), bt_config(), DAYS[30]).traded  # not in a locked run's prices yet either


def test_a_renamed_symbol_is_one_series_under_its_new_name(tree):
    tree.put("OLDCO", bars("OLDCO", DAYS[:20], close=10.0))
    tree.put("NEWCO", bars("NEWCO", DAYS[20:], close=11.0))
    tree.market.write(links=pd.DataFrame({"old": ["OLDCO"], "new": ["NEWCO"], "date": [DAYS[20]]}))
    series, unknown = bt_data._series(tree.market.open(), ["OLDCO", "NEWCO"])
    assert unknown == []
    assert list(series) == ["NEWCO"]
    assert series["NEWCO"].Date.tolist() == DAYS  # both names' rows, under the name held now


def test_a_rename_from_nses_symbol_change_file_is_one_series_as_the_old_backtest_linked_it(tree):
    """Final review I-3: before about 2011 the day files carry no ISIN, so only NSE's symbol-change file links a rename. The old
    backtest merged the two names into one series under the newest (backtest/links.py resolve); marketdata stores the file's row as
    an exact link (the symbolChanges step's rows, core.links.new_links) and the loader reads one series under the name held now."""
    tree.put("OLDCO", bars("OLDCO", DAYS[:20], close=10.0))
    tree.put("NEWCO", bars("NEWCO", DAYS[20:], close=11.0))
    rows = pd.DataFrame({"old": ["OLDCO"], "new": ["NEWCO"], "date": [DAYS[20]]})
    store = Store.open(tree.market.home, read_only=False)
    try:
        added = new_links(store.links(), rows.iloc[:0], rows, DAYS[0], DAYS[-1])
        assert added.source.tolist() == [NSE_SOURCE]
        with store.hold(), store.write(None, 99) as w:
            w.add_links(added)
    finally:
        store.close()
    series, unknown = bt_data._series(tree.market.open(), ["OLDCO", "NEWCO"])
    assert unknown == [] and list(series) == ["NEWCO"]
    assert series["NEWCO"].Date.tolist() == DAYS and series["NEWCO"].Close.tolist() == [10.0] * 20 + [11.0] * 20


def test_an_unknown_symbol_is_counted_and_listed_never_dropped_silently(tree, caplog):
    tree.bucket("LargeCap", ["AAA", "BBB", "GHOST"], day="2000-01-04")
    with caplog.at_level(logging.WARNING, logger="backtest.data"):
        data = tree.load("today")
    assert data.missing() == ["GHOST"]
    assert "1 symbol(s) of the universe are not in the market data store" in caplog.text and "GHOST" in caplog.text


def test_load_pit_pit_mode_ranks_the_store_with_the_app_band_sizes(tree):
    for s in ("CCC", "DDD"):
        tree.put(s, bars(s, DAYS, close=10.0, volume=10))
    cfg = bt_config(mode="pit")
    cfg["universe"].update(rankWindow=5, rankMinObs=3)
    data = bt_data.load_pit(tree.market.open(), cfg, None)
    assert data.membership is not None
    assert list(data.buckets) == list(bt_data.band_sizes("app/config"))
    first = data.members(DAYS[-1])
    assert {"AAA", "BBB"} <= set().union(*first.values())


def test_a_store_with_no_prices_is_missing_input():
    empty = TreeCase("run")
    empty.setUp()
    try:
        empty.market.write()  # the store exists and holds nothing
        with pytest.raises(bt_data.MissingInput):
            empty.load("today")
    finally:
        empty.doCleanups()


def test_open_market_with_no_store_is_missing_input(tmp_path):
    with pytest.raises(bt_data.MissingInput):
        bt_data.open_market(tmp_path / "nothing")


def test_dividends_are_on_the_split_basis_and_cut_before_the_day(tree):
    tree.market.write(actions=[Action("AAA", DAYS[10], "split", 2.0, None, "test"), Action("AAA", DAYS[5], "dividend", None, 4.0, "test"),
                               Action("AAA", DAYS[30], "dividend", None, 3.0, "test")])
    md = tree.market.open()
    divs = bt_data.load_dividends(md, ["AAA", "BBB"], None)
    assert divs.found
    assert dict(divs.by_date) == {DAYS[5]: [("AAA", 2.0)], DAYS[30]: [("AAA", 3.0)]}  # 4.0 before a 1:2 split is 2.0 a share now
    cut = bt_data.load_dividends(md, ["AAA"], DAYS[30])
    assert dict(cut.by_date) == {DAYS[5]: [("AAA", 2.0)]}


def test_no_dividends_is_not_found_and_an_unknown_name_is_warned(tree, caplog):
    with caplog.at_level(logging.WARNING, logger="backtest.data"):
        divs = bt_data.load_dividends(tree.market.open(), ["AAA", "GHOST"], None)
    assert not divs.found and not divs.by_date
    assert "1 symbol(s) are not stocks the market data store holds now" in caplog.text


def test_tri_is_none_without_one_and_cut_before_the_day(tree):
    md = tree.market.open()
    assert bt_data.load_tri(md, None) is None
    tree.market.write(tri=pd.DataFrame({"Date": DAYS, "Close": [30000.0 + i for i in range(len(DAYS))]}))
    md = tree.market.open()
    full, cut = bt_data.load_tri(md, None), bt_data.load_tri(md, DAYS[10])
    assert full.Date.tolist() == DAYS and full.Close.iloc[0] == 30000.0
    assert cut.Date.tolist() == DAYS[:10]


def test_live_rules_reads_the_app_config_strictly_naming_the_file(tmp_path):
    """CONVENTIONS §5 (merge-report, app/backtest side): live_rules read app/config/config.json with json.loads, so a key named
    twice kept its last value silently and a broken file named no file."""
    (tmp_path / "config.json").write_text('{"filter": {"capBuckets": [], "capBuckets": [{"name": "LargeCap", "topN": 4}]}}', encoding="utf-8")
    with pytest.raises(ValueError, match=r"config\.json: capBuckets: named twice in one object"):
        bt_data.live_rules(tmp_path)
    (tmp_path / "config.json").write_text('{"filter": {"capBuckets": [{"name": "LargeCap", "topN": 4}]}}', encoding="utf-8")
    assert bt_data.band_sizes(tmp_path) == {"LargeCap": 4}
