"""The engine's contract with an SDK strategy (backtest.engine.sdk_strategy): the first ready session, the market a backtest gives
it and a session that is not ready. The sample's own runs through the engine are golden.json's cases (test_golden.py)."""

from types import SimpleNamespace

import pandas as pd
import pytest

from backtest import data as bt_data
from backtest import run
from backtest.engine.sdk_strategy import INDEX_NAME, UNIVERSE_KIND, PitMarket, SdkStrategy
from marketdata.core.calendar import Calendar
from strategy_sdk import Decision, RunPlan, api
from strategy_sdk.core.errors import LookaheadRefused, StrategyCheckFailed
from tests.backtest.helpers import Engine


# --- the engine's contract with an SDK strategy -------------------------------------------------------------------------
def _index(n: int) -> pd.DataFrame:
    days = [d.date().isoformat() for d in pd.bdate_range("2020-01-01", periods=n)]
    return pd.DataFrame({"Date": days, "Close": [100.0] * n})


class _Runner:
    """A runner whose plan is ready from row `first` of the index (None: never); counts the plans asked."""

    def __init__(self, first):
        self.first, self.asked = first, 0

    def context(self, day, *a):
        return day

    def plan(self, day):

        self.asked += 1
        return RunPlan(True, False, day, ready=self.first is not None and day >= self.days[self.first])


def _first_ready(first, n=300):

    index, runner = _index(n), _Runner(first)
    runner.days = list(index.Date)
    return run.first_ready(index, SimpleNamespace(runner=runner), Calendar({}), 1e5), runner, index


def test_first_ready_finds_the_first_ready_row_by_bisection():
    for first in (0, 1, 150, 298, 299):
        day, runner, index = _first_ready(first)
        assert day == index.Date.iloc[first], first
        assert runner.asked <= 10  # about log2(300) plans, not one per row


def test_first_ready_refuses_a_strategy_never_ready_and_an_empty_index():

    with pytest.raises(run.Refused, match="never ready on the index \\(300 rows"):
        _first_ready(None)
    with pytest.raises(run.Refused, match="never ready on the index \\(0 rows to none\\)"):
        _first_ready(None, n=0)


def test_a_backtest_market_gives_only_the_index_and_universe_it_loaded():

    assert INDEX_NAME == bt_data.INDEX_NAME
    view = SimpleNamespace(members=lambda: {"LargeCap": {"B", "A"}}, panels=lambda: (pd.DataFrame(), pd.DataFrame()))
    market = PitMarket(view, SimpleNamespace(series={}))
    with pytest.raises(ValueError, match="a backtest has only 'NIFTY 50'"):
        market.index_closes("NIFTY BANK", None, "2024-01-01")
    with pytest.raises(ValueError, match="builds only 'cap_buckets'"):
        market.universe("custom_list", {}, "2024-01-01")
    with pytest.raises(ValueError, match="builds only 'cap_buckets'"):
        market.universe(UNIVERSE_KIND, {"top": 5}, "2024-01-01")
    assert market.universe(UNIVERSE_KIND, {}, "2024-01-01") == {"LargeCap": ["A", "B"]}
    closes = pd.Series([1.0, 2.0], index=pd.DatetimeIndex(["2007-09-17", "2007-09-18"]))
    assert PitMarket(SimpleNamespace(index_closes=lambda: closes, panels=view.panels), SimpleNamespace(series={})).first_day() == "2007-09-17"
    assert PitMarket(SimpleNamespace(index_closes=lambda: closes[:0], panels=view.panels), SimpleNamespace(series={})).first_day() is None


def test_a_backtest_market_refuses_any_read_past_the_session():
    """The View's data is the whole run: the port, not only the SDK's context, stops every read at the session."""
    days = ["2024-01-01", "2024-01-02", "2024-01-03"]
    series = pd.DataFrame({"Date": days, "Open": [1.0, 2, 3], "High": [1.0, 2, 3], "Low": [1.0, 2, 3], "Close": [1.0, 2, 3],
                           "AdjClose": [1.0, 2, 3], "Volume": [10.0, 10, 10]})
    adj = pd.DataFrame({"A": [1.0, 2.0]}, index=pd.DatetimeIndex(days[:2]))
    closes = pd.Series([100.0, 101.0], index=pd.DatetimeIndex(days[:2]))
    view = SimpleNamespace(asof="2024-01-02", members=dict, panels=lambda: (adj, adj), index_closes=lambda: closes)
    market = PitMarket(view, SimpleNamespace(series={"A": series}))
    assert list(market.bars("A", None, "2024-01-02").index) == days[:2]
    assert market.bars("NOPE", None, "2024-01-02").empty and market.symbols() == {"A"}
    assert market.panel("close", ["A", "NOPE"], None, "2024-01-02")["NOPE"].isna().all()  # a stock with no rows reads as no price
    with pytest.raises(ValueError, match="no field 'vwap'"):
        market.panel("vwap", ["A"], None, "2024-01-02")
    twice = pd.concat([series.iloc[[1]].assign(Close=9.0), series])  # a day stored twice: the last row stands, in date order
    assert list(PitMarket(view, SimpleNamespace(series={"A": twice})).bars("A", None, "2024-01-02")["close"]) == [1.0, 2.0]
    for read in (lambda: market.bars("A", None, "2024-01-03"), lambda: market.panel("adj_close", ["A"], None, "2024-01-03"),
                 lambda: market.index_closes(INDEX_NAME, None, "2024-01-03")):
        with pytest.raises(LookaheadRefused, match="after the session 2024-01-02"):
            read()


def test_a_session_after_the_start_that_is_not_ready_is_warned():
    """RunPlan.ready must stay true once reached: an engine session whose plan says otherwise carries NOT_READY."""

    class Once:
        strategy = SimpleNamespace(name="s", version="1.0.0")

        def session(self, ctx):
            return Decision(RunPlan(True, False, "2024-01-02", ready=False))

    sdk = SdkStrategy(Once(), {})
    sdk.context = lambda view: (SimpleNamespace(holdings=()), {"nav": 1.0, "date": view.asof})
    view = SimpleNamespace(asof="2024-01-01", cal=None)
    got = sdk.on_session(view)
    assert got.warnings == ["NOT_READY:2024-01-01"]
    assert got.signal["warnings"] == ["NOT_READY:2024-01-01"]


class TheTemplateRunsInTheEngine(Engine):
    """A strategy made by `python -m strategy_sdk new` runs through the real backtest port, not only a fake one: its universe is
    one the callers build (a template that asked the port for another kind failed every session)."""

    def test_the_template_trades_through_the_engine(self):
        from strategy_sdk import cli

        self.assertEqual(cli.main(["new", "starter"], env={"STRATEGY_HOME": str(self.strategies)}), 0)
        loaded = api.load("starter", self.strategies, {"lookback_days": 63, "top_n": 2})
        strategy = SdkStrategy(api.backtest_runner(loaded.strategy), self.risk["costs"])
        r, _ = self.new(strategy=strategy, end=self.days[470])
        self.assertEqual(strategy.checks_failed, 0)
        self.assertGreater(len(r.fills), 0)
        self.assertFalse([w for w in r.warnings if w.startswith("CHECK_FAILED")])


def test_a_failed_check_sends_no_orders_and_keeps_stops_only_for_holdings():
    """A failed check stops that strategy's session (design S13): no orders, the check named in the warnings and the signal,
    counted for the run's report, and the stops of stocks no longer held dropped."""

    class Fails:
        strategy = SimpleNamespace(name="s", version="1.0.0")

        def session(self, ctx):
            raise StrategyCheckFailed("EMPTY_UNIVERSE", "no stock to rank", warnings=("NO_PRICE:XYZ",), facts={"regime": {"active": "BULL"}})

    class Cal:
        def execution_date(self, day):
            return day

    sdk = SdkStrategy(Fails(), {})
    sdk.stops = {"AAA": 90.0, "GONE": 50.0}
    sdk.context = lambda view: (SimpleNamespace(holdings=(SimpleNamespace(ticker="AAA"),)), {"nav": 1000.0, "date": view.asof})
    got = sdk.on_session(SimpleNamespace(asof="2024-01-02", cal=Cal()))
    assert (got.orders, sdk.checks_failed, got.stops) == ([], 1, {"AAA": 90.0})
    assert got.warnings == ["NO_PRICE:XYZ", "CHECK_FAILED:EMPTY_UNIVERSE"]
    assert (got.signal["status"], got.signal["failed"]) == ("failed", "EMPTY_UNIVERSE: no stock to rank")
    assert got.nav_row["active_regime"] == "BULL"


def test_the_backtest_port_meets_the_sdk_market_port_contract():
    """One contract, two ports (strategy_sdk.contract): the shapes a strategy reads are the daily run's (tests/app/test_live_market_port.py)."""
    from strategy_sdk.contract import check_market_port

    days = ["2024-01-01", "2024-01-02", "2024-01-03", "2024-01-04"]
    series = pd.DataFrame({"Date": days, "Open": [1.0, 2, 3, 4], "High": [1.0, 2, 3, 4], "Low": [1.0, 2, 3, 4], "Close": [1.0, 2, 3, 4],
                           "AdjClose": [1.0, 2, 3, 4], "Volume": [10.0, 10, 10, 10]})
    adj = pd.DataFrame({"A": [1.0, 2.0, 3.0], "B": [5.0, None, 6.0]}, index=pd.DatetimeIndex(days[:3]))
    closes = pd.Series([100.0, 101.0, 102.0], index=pd.DatetimeIndex(days[:3]))
    view = SimpleNamespace(asof="2024-01-03", members=lambda: {"LargeCap": {"A"}}, panels=lambda: (adj, adj), index_closes=lambda: closes)
    check_market_port(PitMarket(view, SimpleNamespace(series={"A": series})), "2024-01-03", ["A", "B"], INDEX_NAME, UNIVERSE_KIND)
