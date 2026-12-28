"""The daily run's market-data port (app.adapters.market_port.LiveMarket): the numbers a backtest's point-in-time data gives for the same
day (backtest.data builds each stock from the store's frame_compat: split-adjusted prices, total-adjusted AdjClose, whole-share
volume, value = Close x Volume), every session in a panel's rows, the index's short gaps carried as a backtest's clock carries them,
and the one index and universe a backtest has."""

import numpy as np
import pandas as pd
import pytest

from app.adapters import market
from app.adapters.market_port import FIELDS, INDEX_MAX_GAP, INDEX_NAME, LiveMarket
from backtest.data import BENCHMARK_MAX_GAP
from marketdata.core.models import Action
from strategy_sdk.core.errors import LookaheadRefused
from tests.app.live_helpers import bars
from tests.app.store_helpers import make_store, weekdays

DAYS = weekdays("2026-06-01", "2026-09-25")
DAY = DAYS[-1]
COMPAT = {"open": "Open", "high": "High", "low": "Low", "close": "Close", "adj_close": "AdjClose", "volume": "Volume"}


@pytest.fixture
def md(tmp_path):
    rng = np.random.default_rng(3)
    aaa = bars("AAA", DAYS, 100 * np.cumprod(1 + 0.01 * rng.standard_normal(len(DAYS))), volume=12345.0)
    bbb = bars("BBB", [d for d in DAYS if d != "2026-07-15"], 50.0)  # no bar one day
    index_days = [d for d in DAYS if d not in ("2026-07-01", "2026-07-02", *DAYS[40:47])]  # a 2-day gap and a 7-day gap
    index = bars("^NSEI", index_days, 20000.0 + np.arange(len(index_days)), rng=0.0)
    actions = [Action("AAA", "2026-08-03", "split", 2.0, None, "test"), Action("AAA", "2026-09-01", "dividend", None, 3.0, "test")]
    store = make_store(tmp_path, [aaa, bbb, index], actions=actions)
    yield store
    store.close()


def port(md, buckets=None) -> LiveMarket:
    return LiveMarket(md, DAY, buckets or {"LargeCap": ["AAA"], "SmallCap": ["BBB"]}, market.calendar(md))


def test_bars_are_the_backtests_series_for_the_day(md):
    """The backtest's stock series is the store's frame_compat adjusted as of its day: the port gives the same numbers."""
    live = port(md).bars("AAA", None, DAY)
    compat = md.as_of(DAY).frame_compat("AAA")
    assert list(live.index) == list(compat.Date)
    for f, c in COMPAT.items():
        np.testing.assert_allclose(live[f].to_numpy(float), compat[c].to_numpy(float), rtol=1e-12, err_msg=f)
    assert list(live.columns) == list(FIELDS)


def test_panels_have_every_session_and_the_backtests_value(md):
    p = port(md)
    close = p.panel("close", ["AAA", "BBB"], "2026-07-13", "2026-07-17")
    assert list(close.index) == ["2026-07-13", "2026-07-14", "2026-07-15", "2026-07-16", "2026-07-17"]
    assert np.isnan(close.loc["2026-07-15", "BBB"]) and close["AAA"].notna().all()  # NaN where a stock has no bar, as a backtest
    compat = md.as_of(DAY).frame_compat("AAA").set_index("Date")
    value = p.panel("value", ["AAA"], None, DAY)["AAA"]
    np.testing.assert_allclose(value.to_numpy(float), (compat.Close * compat.Volume).to_numpy(float), rtol=1e-12)
    adj = p.panel("adj_close", ["AAA"], None, DAY)["AAA"]
    np.testing.assert_allclose(adj.to_numpy(float), compat.AdjClose.to_numpy(float), rtol=1e-12)
    assert list(p.panel("close", None, DAY, DAY).columns) == ["AAA", "BBB"]  # no tickers: the universe's members
    with pytest.raises(ValueError, match="no field 'vwap'"):
        p.panel("vwap", ["AAA"], None, DAY)


def test_value_is_what_was_traded_before_a_demerger(tmp_path):
    """N11: a demerger lowers the earlier closes and not the volumes, so for 20 sessions the liquidity test read too little."""
    store = make_store(tmp_path, [bars("AAA", DAYS, 100.0, volume=1000.0), bars("^NSEI", DAYS, 20000.0, rng=0.0)],
                       actions=[Action("AAA", DAYS[-5], "demerger", 1.6, None, "test"), Action("AAA", DAYS[-9], "split", 2.0, None, "test")])
    try:
        p = port(store, {"LargeCap": ["AAA"]})
        assert p.panel("close", ["AAA"], None, DAY)["AAA"].iloc[-6] == pytest.approx(100 / 1.6)
        np.testing.assert_allclose(p.panel("value", ["AAA"], None, DAY)["AAA"].to_numpy(float), 100_000.0)
        assert list(p.bars("AAA", None, DAY).columns) == list(FIELDS)
    finally:
        store.close()


def test_reads_end_at_the_day_and_load_each_stock_once_for_the_day(md):
    p = port(md)
    p.panel("close", ["AAA", "BBB"], "2026-09-01", DAY)
    p.bars("AAA", "2026-09-10", DAY)  # inside what was loaded
    assert p.loads == 1
    p.bars("AAA", None, DAY)  # from an earlier start: read again
    assert p.loads == 2
    assert p.panel("close", ["AAA"], None, "2026-08-31").index[-1] == "2026-08-31"


def test_short_index_gaps_are_carried_and_long_ones_left_as_a_backtest_does(md):
    p = port(md)
    s = p.index_closes(INDEX_NAME, None, DAY)
    assert s["2026-07-01"] == s["2026-07-02"] == s["2026-06-30"]  # a 2-session gap: the previous close carried
    assert not set(DAYS[40:47]) & set(s.index)  # 7 sessions, more than INDEX_MAX_GAP: left as stored
    assert p.carried == ["2026-07-01", "2026-07-02"]
    assert INDEX_MAX_GAP == BENCHMARK_MAX_GAP  # one gap rule for the live run and the backtest
    assert p.index_closes(INDEX_NAME, "2026-09-01", DAY).index[0] == "2026-09-01"
    with pytest.raises(ValueError, match="gives only 'NIFTY 50'"):
        p.index_closes("NIFTY BANK", None, DAY)


def test_one_universe_on_its_own_day(md):
    p = port(md)
    assert p.universe("cap_buckets", {}, DAY) == {"LargeCap": ["AAA"], "SmallCap": ["BBB"]}
    for kind, rules, day in (("top_value", {}, DAY), ("cap_buckets", {"n": 5}, DAY), ("cap_buckets", {}, DAYS[-2])):
        with pytest.raises(ValueError, match="builds only 'cap_buckets' with no rules"):
            p.universe(kind, rules, day)
    assert {"AAA", "BBB"} <= p.symbols()


def test_a_stock_the_store_does_not_hold_is_an_empty_frame(md):
    p = port(md)
    assert p.bars("NOPE", None, DAY).empty
    assert p.panel("close", ["NOPE"], DAYS[-3], DAY)["NOPE"].isna().all()
    assert isinstance(p.panel("close", ["NOPE"], DAYS[-3], DAY), pd.DataFrame)


def test_a_read_past_the_run_day_is_refused(md):
    """A replay of an earlier day must not see a later one, even when a strategy calls the port itself (ctx._market): every read
    past the run day is LookaheadRefused, as the backtest's port refuses it."""
    earlier = LiveMarket(md, DAYS[-3], {"LargeCap": ["AAA"]}, market.calendar(md))
    for read, what in ((lambda: earlier.bars("AAA", None, DAY), "bars AAA"), (lambda: earlier.panel("close", ["AAA"], None, DAY), "panel close"),
                       (lambda: earlier.index_closes(INDEX_NAME, None, DAY), f"index {INDEX_NAME}")):
        with pytest.raises(LookaheadRefused, match=f"{what}: asked up to {DAY}, after the run day {DAYS[-3]}"):
            read()
    assert str(earlier.bars("AAA", None, DAYS[-3]).index[-1])[:10] == DAYS[-3]


def test_the_first_day_is_the_stores_first_benchmark_close(md):
    assert port(md).first_day() == DAYS[0]


def test_meets_the_sdk_market_port_contract(md):
    """One contract, two ports (strategy_sdk.contract): the shapes a strategy reads are a backtest's (tests/backtest/engine/test_sdk_strategy.py)."""
    from app.adapters.market_port import UNIVERSE_KIND
    from strategy_sdk.contract import check_market_port

    check_market_port(port(md), DAY, ["AAA", "BBB", "ZZZ"], INDEX_NAME, UNIVERSE_KIND)
