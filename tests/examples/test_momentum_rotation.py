"""examples/momentum_rotation's own rules, on small hand-made cases: the paths the engine's runs (tests/backtest) do not reach."""

import json
import math
import sys
from datetime import date
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from marketdata.core.calendar import Calendar
from strategy_sdk import SettingsInvalid, StrategyCheckFailed, signals
from strategy_sdk.loader import load, load_class
from tests.strategy_home import SAMPLE, home_with_sample

DAY = "2024-06-14"  # a Friday


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    home = home_with_sample(tmp_path_factory.mktemp("home"))
    cls = load_class("momentum_rotation", home)
    pkg = cls.__module__.rsplit(".", 1)[0]
    return SimpleNamespace(home=home, cls=cls, book=sys.modules[f"{pkg}.book"], select=sys.modules[f"{pkg}.select"],
                           regime=sys.modules[f"{pkg}.regime"])


def bars(days, close=100.0, step=0.5):
    c = close + step * np.arange(len(days))
    return pd.DataFrame({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "adj_close": c, "volume": 1e6}, index=pd.Index(days))


class Ctx(SimpleNamespace):
    """The parts of a session context the rules read, with one stock's bars."""

    def __init__(self, frames=None, **kw):
        base = {"day": DAY, "scratch": {}, "warnings": [], "limits": None, "nav": 1e6, "cash": 1e6, "holdings": (), "calendar": Calendar({})}
        super().__init__(**{**base, **kw})
        self.frames = frames or {}

    def warn(self, text):
        self.warnings.append(text)

    def bars(self, ticker, since=None, days=None):
        f = self.frames.get(ticker, bars([]))
        f = f[f.index >= since] if since else f
        return f.iloc[-days:] if days else f

    def charge(self, side, value):
        return 0.0


def test_both_settings_files_load(sample):
    for name in ("regime_weekly", "vol_adjusted_monthly"):
        got = load("momentum_rotation", sample.home, sample.home / "momentum_rotation" / "settings" / f"{name}.json").strategy
        assert got.rules.clamp["LargeCap"] == ((0.1, 0.18) if name == "regime_weekly" else (0.9, 0.95))
    doc = json.loads((SAMPLE / "settings" / "vol_adjusted_monthly.json").read_text(encoding="utf-8"))
    assert doc["params"]["schedule"] == "monthly" and doc["params"]["keep_rank"] == 20


def test_settings_that_cannot_work_are_refused(sample):
    with pytest.raises(SettingsInvalid, match="add up to 1.1000"):
        sample.cls({"share_largecap": 0.6})
    with pytest.raises(SettingsInvalid, match="stop_midcap_low 0.3 is above"):
        sample.cls({"stop_midcap_low": 0.3})


def test_history_sessions_follow_the_settings(sample):
    """The most history the settings read: the warm-up at the defaults, the longest window when a setting reaches further."""
    from strategy_sdk import api

    s = sample.cls()
    assert api.history_sessions(s) == max(s.rows_needed(), s.min_rows(), s.warmup_days, s.p.tax_trend_days + 1)
    long = sample.cls({"bull_largecap_lookback": 273, "momentum_skip_days": 63})
    assert api.history_sessions(long) == 273 + 63 + 2 + 5
    slow = sample.cls({"regime_sma_slow": 400})
    assert api.history_sessions(slow) == max(400 + slow.p.regime_unknown_extra + 1, slow.rows_needed())


def test_a_rebalance_needs_the_index_history(sample):
    s = sample.cls()
    closes = pd.Series(100.0, index=[d.isoformat() for d in pd.bdate_range(end=DAY, periods=120).date])
    ctx = Ctx(index=lambda name: closes, report=lambda k, v: None)
    with pytest.raises(StrategyCheckFailed, match="has 120 closes, a rebalance needs 210"):
        s.schedule(ctx)


def test_no_index_no_regime(sample):
    assert sample.regime.rows_as_of(pd.Series(dtype=float), DAY, True, 4, (50, 200, 63), 0.0, 9) == []


def test_sessions_after_a_day(sample):
    cal = Calendar({})
    assert sample.book.add_sessions(cal, DAY, 0) == DAY
    assert sample.book.add_sessions(cal, DAY, 2) == "2024-06-18"
    assert sample.book.add_sessions(cal, DAY, 200) > "2025-03-01"  # past the first guess of the window


def test_dates_and_anniversaries(sample):
    assert not sample.book.is_date("unknown") and sample.book.is_date(DAY)
    assert sample.book.anniversary(date(2024, 2, 29)) == date(2025, 2, 28)


def test_a_stock_no_group_holds_keeps_its_stored_group_else_the_fallback(sample):
    p, ctx = sample.cls().rules, Ctx()
    assert sample.book.bucket_of(ctx, p, "X", "MidCap", {}) == "MidCap"
    assert sample.book.bucket_of(ctx, p, "X", None, {}) == "SmallCap" and ctx.warnings == ["BUCKET_FALLBACK:X"]


def held(ticker="AAA", **kw):
    base = {"ticker": ticker, "bucket": "LargeCap", "qty": 10, "avg": 100.0, "entry_date": "2023-06-20", "close": 130.0, "adj": 130.0,
            "has_row": True, "value": 1300.0, "track_start": "2023-06-20", "stop": 110.0, "hwm": 130.0, "breach": None}
    return {**base, **kw}


def test_tax_holds_release_and_sells(sample):
    b, p = sample.book, sample.cls().rules
    ctx = Ctx({"AAA": bars([d.isoformat() for d in pd.bdate_range(end=DAY, periods=200).date])})
    cands = b.new_cands()
    holds, keep = b.deferrals(ctx, p, [held(adj=250.0)], {"deferred": {}}, cands, {"AAA": "NOT_SELECTED"})  # in profit, above trend
    assert holds and holds[0]["release"] == "2024-06-20" and keep["AAA"]["anniversary"] == "2024-06-20" and not cands
    row = {"drop_date": "2024-06-10", "anniversary": "2024-06-14", "entry_date": "2023-06-14"}
    holds, keep = b.deferrals(ctx, p, [held()], {"deferred": {"AAA": row}}, cands, None)
    assert not holds and cands["AAA"][0]["reason"] == "DROP_DEFERRED_RELEASED"
    cands = b.new_cands()
    b.deferrals(ctx, p, [held(entry_date="FIRST_RUN")], {"deferred": {}}, cands, {"AAA": "NOT_SELECTED"})
    assert cands["AAA"][0]["reason"] == "DROP_NOT_SELECTED"  # no known entry date: nothing to wait for
    cands = b.new_cands()
    b.deferrals(ctx, p, [held()], {"deferred": {}}, cands, {"AAA": "NO_ALLOCATION"})
    assert cands["AAA"][0]["reason"] == "DROP_NO_ALLOCATION"
    _, keep = b.deferrals(ctx, p, [held(has_row=False)], {"deferred": {"AAA": row}}, b.new_cands(), None)
    assert keep == {"AAA": row}  # no price today: the hold stays as it was


def test_a_stop_repeats_while_the_stock_is_held(sample):
    b, p = sample.book, sample.cls().rules
    days = [d.isoformat() for d in pd.bdate_range(end=DAY, periods=80).date]
    ctx = Ctx({"AAA": bars(days)}, holdings=(SimpleNamespace(ticker="AAA", qty=5, avg_cost=100.0, opened=days[10]),))
    st = {"positions": {}, "cooldown": {"AAA": {"trigger_date": days[-2], "release_after": DAY}}, "deferred": {}, "last_good": days[-2]}
    got, rows = b.holdings(ctx, p, st, {"LargeCap": ["AAA"]})
    assert got[0]["breach"]["breachDate"] == days[-2] and rows["AAA"]["track_source"] == "ENTRY_DATE"
    st["cooldown"]["AAA"]["trigger_date"] = "2024-06-15"  # a day the track has no bar: today's stop stands in
    got, _ = b.holdings(ctx, p, st, {"LargeCap": ["AAA"]})
    assert got[0]["breach"]["stopPrice"] == got[0]["stop"]


def test_a_holding_without_a_row_today_is_valued_at_its_last_close(sample):
    b, p = sample.book, sample.cls().rules
    days = [d.isoformat() for d in pd.bdate_range(end="2024-06-13", periods=30).date]
    ctx = Ctx({"AAA": bars(days)}, holdings=(SimpleNamespace(ticker="AAA", qty=5, avg_cost=90.0, opened="unknown"),))
    got, rows = b.holdings(ctx, p, {"positions": {"AAA": {"track_start": days[0], "bucket": "MidCap"}}, "cooldown": {}, "deferred": {}},
                           {})
    assert got[0]["stop"] is None and got[0]["close"] == bars(days)["close"].iloc[-1] and "NO_ROW:AAA" in ctx.warnings
    assert rows["AAA"] == {"bucket": "MidCap", "track_start": days[0], "track_source": "FIRST_RUN", "last_seen": DAY}
    ctx = Ctx(holdings=(SimpleNamespace(ticker="BBB", qty=5, avg_cost=90.0, opened=DAY),))
    got, _ = b.holdings(ctx, p, {"positions": {}, "cooldown": {}, "deferred": {}}, {"LargeCap": ["BBB"]})
    assert got[0]["close"] == 90.0  # no bar at all: its cost


def test_sizing_without_a_price_or_with_a_minimum_above_the_name_cap(sample):
    b, p = sample.book, sample.cls().rules
    lim = SimpleNamespace(base_inr=1e6, invested_cap_pct=1.0, name_cap_inr={"LargeCap": 1000.0}, min_new_inr=5000.0, min_adjust_inr=0.0,
                          heat_room_inr=1e9, cash_room_inr=1e6)
    ctx = Ctx(limits=lim)
    out = b.size_targets(ctx, p, {"LargeCap": [{"ticker": "AAA", "rank": 1}]}, {"LargeCap": 1.0}, 1.0, 1e6)
    assert out == [] and ctx.warnings == ["MIN_ORDER_ABOVE_NAME_CAP:LargeCap", "NO_ROW:AAA"]
    assert b.buys(ctx, p, [], {}, {}, [], {}, 1e6, 1.0) == ([], [])


def test_without_a_risk_manager_the_room_is_the_portfolio(sample):
    lim = sample.book.limits(Ctx(nav=5e5, cash=2e5))
    assert (lim.base_inr, lim.cash_room_inr, lim.heat_room_inr, lim.min_new_inr, lim.name_cap_inr) == (5e5, 2e5, math.inf, 0.0, {})


def test_a_short_window_or_bear_history_leaves_nothing_to_rank(sample):
    s = sample.select
    days = [d.isoformat() for d in pd.bdate_range(end=DAY, periods=30).date]
    adj = pd.DataFrame({"AAA": np.linspace(100, 110, 30)}, index=days)
    g = s.gates(adj, adj * 1e6, DAY, 126, 150, 0, 0, 20, "median", 10.0)
    assert g.short and g.frame.empty
    score, tier = s.bear_scores(adj, ["AAA"], dict.fromkeys(("mom20", "mom63", "hit20", "vol20", "dd63"), 0.1),
                                {"short": 20, "long": 63, "hit": 20, "vol": 20, "dd": 63}, 0.0)
    assert score.empty and tier.empty


def test_the_stop_on_a_day_without_a_bar(sample):
    days = [d.isoformat() for d in pd.bdate_range(end=DAY, periods=40).date]
    path = signals.trailing_stop(*sample.book.adjusted(bars(days)), days[5], 3.0, 20, 0.1, 0.2)
    assert path.on("2024-06-15") is None and path.on(DAY) == path.stop[-1]
    assert path.first_breach(None, DAY) is None


def test_the_stop_is_drawn_on_adjusted_prices(sample):
    """A dividend adjustment (adj_close below close) scales the high and low by the same factor before the ATR is taken."""
    days = [d.isoformat() for d in pd.bdate_range(end=DAY, periods=5).date]
    b = bars(days).assign(adj_close=lambda f: f.close * 0.5)
    high, low, close = sample.book.adjusted(b)
    assert list(high) == list(b.high * 0.5) and list(low) == list(b.low * 0.5) and list(close) == list(b.close * 0.5)


def test_with_nothing_eligible_the_day_still_rebalances_and_says_why(sample):
    s = sample.cls()
    days = [d.isoformat() for d in pd.bdate_range(end=DAY, periods=30).date]
    panel = pd.DataFrame({"AAA": np.linspace(100, 110, 30)}, index=days)
    ctx = Ctx(prices=lambda field, tickers, days=None: panel.reindex(columns=tickers).iloc[-days:] * (1e7 if field == "value" else 1),
              universe=lambda kind: {"LargeCap": ["AAA"]})
    ctx.scratch.update(regime={"active": "BULL"}, groups=["LargeCap"])
    u = s.universe(ctx)
    assert u.members == {} and u.left_out == {"AAA": "not enough history"} and "LargeCap" in u.empty_reason


def test_a_zero_price_is_bad_data_not_a_pick(sample):
    days = [d.isoformat() for d in pd.bdate_range(end=DAY, periods=40).date]
    adj = pd.DataFrame({"AAA": np.linspace(100, 110, 40), "BBB": np.linspace(100, 110, 40)}, index=days)
    adj.iloc[-31, 0] = 0.0  # the start of AAA's 30-session lookback: an infinite return
    g = sample.select.gates(adj, adj * 1e7, DAY, 30, 0, 0, 0, 20, "median", 10.0)
    assert not g.complete["AAA"] and g.complete["BBB"]


def test_a_held_stock_keeps_its_place_while_it_ranks_among_the_reserve(sample):
    """keep_rank above top_n (vol_adjusted_monthly: keep 20, buy 10): a held stock stays while it ranks in the reserve and the
    free places go to the best stocks not held; with no reserve the first top_n are chosen."""
    keep = sample.select.keep_held
    picks = {"LargeCap": ["A", "B", "C", "D"], "MidCap": ["M"]}
    assert keep(picks, {"LargeCap": 2, "MidCap": 1}, {"D"}) == {"LargeCap": ["A", "D"], "MidCap": ["M"]}
    assert keep(picks, {"LargeCap": 2, "MidCap": 1}, {"C", "D"}) == {"LargeCap": ["C", "D"], "MidCap": ["M"]}
    assert keep({"LargeCap": ["A", "B"]}, {"LargeCap": 2}, {"Z"}) == {"LargeCap": ["A", "B"]}  # no reserve


def test_a_dropped_stock_is_told_why(sample):
    s = load("momentum_rotation", sample.home, sample.home / "momentum_rotation" / "settings" / "regime_weekly.json").strategy
    reason = s._drop_reason
    assert reason(sample.regime.UNKNOWN, "LargeCap") == "UNKNOWN_REGIME"
    assert reason("BULL", "Unlisted") == "NO_ALLOCATION"
    assert reason("BULL", "LargeCap") in ("NOT_SELECTED", "NO_ALLOCATION")
