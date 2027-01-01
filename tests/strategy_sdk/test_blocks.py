"""Step 2 blocks: schedules, universes, scores, ranking and signals."""

import math
import os

import numpy as np
import pandas as pd
import pytest

from strategy_sdk import Ranked, RankRow, Universe, ranking, schedules, scores, signals, universes
from strategy_sdk.core.universes import UniverseFileInvalid

from .helpers import DAYS, Calendar, Market, context, panel

# --- schedules --------------------------------------------------------------------------------------------------------------

HOLIDAY_FRIDAY = Calendar([d for d in DAYS if d != "2026-01-09"])
WITH_SATURDAY = Calendar(sorted([*DAYS, "2026-01-10"]))


def test_week_rebalance_day_is_last_weekday_session():
    assert schedules.week_rebalance_day(Calendar(), "2026-01-05") == "2026-01-09"
    assert schedules.week_rebalance_day(HOLIDAY_FRIDAY, "2026-01-05") == "2026-01-08"
    assert schedules.week_rebalance_day(Calendar(["2026-01-05"]), "2026-01-14") is None
    assert schedules.is_week_end(Calendar(), "2026-01-09") and not schedules.is_week_end(Calendar(), "2026-01-08")


def test_month_end_is_last_week_end_of_month():
    cal = Calendar()
    assert schedules.is_month_end(cal, "2026-01-30")
    assert not schedules.is_month_end(cal, "2026-01-23")
    assert not schedules.is_month_end(cal, "2026-01-29")  # not a week end at all


def test_month_end_skips_weeks_without_sessions():
    cal = Calendar([d for d in DAYS if not ("2026-02-02" <= d <= "2026-02-06")])
    assert schedules.is_month_end(cal, "2026-01-30")


def test_next_session_skips_weekends_holidays_and_weekend_sessions():
    assert schedules.next_session(Calendar(), "2026-01-09") == "2026-01-12"
    assert schedules.next_session(WITH_SATURDAY, "2026-01-09") == "2026-01-12"
    assert schedules.next_session(Calendar([d for d in DAYS if d != "2026-01-12"]), "2026-01-09") == "2026-01-13"


def test_rebalances_by_frequency():
    cal = Calendar()
    assert schedules.rebalances(cal, "2026-01-07", "daily")
    assert not schedules.rebalances(cal, "2026-01-07", "weekly") and schedules.rebalances(cal, "2026-01-09", "weekly")
    assert schedules.rebalances(cal, "2026-01-30", "monthly") and not schedules.rebalances(cal, "2026-01-09", "monthly")
    assert not schedules.rebalances(WITH_SATURDAY, "2026-01-10", "daily")
    with pytest.raises(ValueError, match="frequency must be one of"):
        schedules.rebalances(cal, "2026-01-09", "hourly")


def test_every_plans():
    plan = schedules.every(context(day="2026-01-09"), "weekly")
    assert (plan.runs, plan.rebalance, plan.execute_on, plan.execute_at) == (True, True, "2026-01-12", "open")
    check = schedules.every(context(day="2026-01-07"), "weekly")
    assert (check.runs, check.rebalance, check.execute_on) == (True, False, "2026-01-08")
    assert "daily check" in check.reason
    skip = schedules.every(context(day="2026-01-07"), "weekly", runs="rebalance_days")
    assert (skip.runs, skip.rebalance, skip.execute_on) == (False, False, None)
    close = schedules.every(context(day="2026-01-09"), "daily", execute_at="close")
    assert close.execute_at == "close"
    with pytest.raises(ValueError, match="runs must be"):
        schedules.every(context(), "weekly", runs="sometimes")


def test_every_on_a_day_that_is_not_a_weekday_session():
    ctx = context(day="2026-01-10")
    object.__setattr__(ctx, "_calendar", WITH_SATURDAY)
    assert schedules.every(ctx, "daily").runs is False
    ctx = context(day="2026-01-03")  # a Saturday the calendar does not trade
    assert schedules.every(ctx, "daily") == schedules.every(ctx, "daily") and not schedules.every(ctx, "daily").runs


# --- universes --------------------------------------------------------------------------------------------------------------


def _ctx_with_universes(**kw):
    return context(market=Market({"close": panel()}, pd.Series([1.0] * len(DAYS), index=DAYS), universes=kw))


def test_from_store_renames_groups():
    ctx = _ctx_with_universes(live={"Large": ["BBB", "AAA"], "Mid": ["CCC"]})
    u = universes.from_store(ctx, "live", groups={"Large": "LargeCap"})
    assert dict(u.members) == {"AAA": "LargeCap", "BBB": "LargeCap", "CCC": "Mid"} and u.source == "store:live"


def test_from_store_refuses_a_stock_in_two_groups():
    with pytest.raises(ValueError, match="AAA is in both"):
        universes.from_store(_ctx_with_universes(live={"Large": ["AAA"], "Mid": ["AAA"]}), "live")


def _write(tmp_path, text, name="u.csv"):
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return p


def test_from_file_dated(tmp_path):
    p = _write(tmp_path, "symbol,group,from,to\nAAA,Large,2026-01-01,\nbbb,Mid,2025-01-01,2026-01-31\nCCC,Mid,2026-03-01,\n"
                         "BBB,Large,2026-02-15,\n")
    ctx = context(day="2026-02-02")
    u = universes.from_file(ctx, p)
    assert dict(u.members) == {"AAA": "Large"}
    assert u.left_out["BBB"].startswith("NOT_MEMBER") and u.left_out["CCC"].startswith("NOT_MEMBER")
    assert ctx.warnings == [] and u.source == "file:u.csv"
    assert dict(universes.from_file(context(day="2026-02-20"), p).members) == {"AAA": "Large", "BBB": "Large"}


def test_from_file_undated_warns(tmp_path):
    p = _write(tmp_path, "symbol\nAAA\nBBB\n", "today.csv")
    ctx = context(mode="backtest")
    assert dict(universes.from_file(ctx, p).members) == {"AAA": "All", "BBB": "All"}
    assert ctx.warnings[0].startswith("SURVIVORSHIP_RISK: today.csv")
    live = context()
    universes.from_file(live, p)
    assert live.warnings == []  # today's list is right for today's run


def test_from_file_rereads_a_changed_file(tmp_path):
    p = _write(tmp_path, "symbol\nAAA\n")
    assert list(universes.from_file(context(), p).members) == ["AAA"]
    p.write_text("symbol\nAAA\nCCC\n", encoding="utf-8")
    os.utime(p, ns=(p.stat().st_atime_ns, p.stat().st_mtime_ns + 10**9))
    assert sorted(universes.from_file(context(), p).members) == ["AAA", "CCC"]


def test_from_file_names_a_file_that_is_not_utf8(tmp_path):
    p = tmp_path / "u.csv"
    p.write_bytes("symbol,group\nAAA,caf\xe9\n".encode("cp1252"))  # Excel's plain CSV
    with pytest.raises(UniverseFileInvalid, match="u.csv: not UTF-8 text; in Excel use Save As"):
        universes.from_file(context(), p)


@pytest.mark.parametrize(
    "text, message",
    [
        ("", "no symbol column \\(got nothing\\)"),
        ("symbol\n\n", "no rows"),
        ("symbol,symbol\nAAA,AAA\n", "named twice"),
        ("symbol\nAAA,BBB\n", "line 2: more cells than columns"),
        ("symbol\n\nAAA\n\nbad name\n", "line 5: symbol 'bad name'"),
        ("ticker\nAAA\n", "no symbol column"),
        ("symbol,weight\nAAA,1\n", "unknown columns 'weight'"),
        ("symbol\nAAA\nZZZ\n", "does not know: ZZZ"),
        ("symbol\naa a\n", "line 2: symbol 'aa a'"),
        ("symbol,group\nAAA,1st\n", "line 2: group '1st'"),
        ("symbol,from\nAAA,02/01/2026\n", "line 2: from '02/01/2026'"),
        ("symbol,from\nAAA,2026-02-30\n", "line 2: from '2026-02-30'"),
        ("symbol,from,to\nAAA,2026-02-01,2026-01-01\n", "line 2: to 2026-01-01 is before from 2026-02-01"),
        ("symbol,from,to\nAAA,2026-01-01,2026-02-01\nAAA,2026-01-15,\n", "AAA has overlapping spells"),
        ("symbol,from,to\nAAA,2026-01-01,\nAAA,2026-02-15,\n", "AAA has overlapping spells"),
    ],
)
def test_from_file_refuses_bad_files(tmp_path, text, message):
    with pytest.raises(UniverseFileInvalid, match=message):
        universes.from_file(context(), _write(tmp_path, text))


def test_require_history():
    closes = panel(("AAA", "BBB", "CCC", "DDD"))
    closes.loc[:"2026-01-20", "BBB"] = np.nan  # short history
    closes.loc["2026-02-02", "CCC"] = np.nan  # no row on the day
    ctx = context(day="2026-02-02", market=Market({"close": closes}, pd.Series(dtype=float)))
    u = Universe({"AAA": "All", "BBB": "All", "CCC": "All", "EEE": "All"})
    got = universes.require_history(ctx, u, 15)
    assert list(got.members) == ["AAA"]
    assert got.left_out["BBB"] == "SHORT_HISTORY: 9 of 15 rows"
    assert got.left_out["CCC"].startswith("NO_ROW") and got.left_out["EEE"].startswith("NO_ROW")
    assert universes.require_history(ctx, Universe({}), 5) == Universe({})
    with pytest.raises(ValueError, match="rows must be a whole number"):
        universes.require_history(ctx, u, 0)


def test_require_history_when_the_day_has_no_rows():
    closes = panel().loc[:"2026-01-30"]
    ctx = context(day="2026-02-02", market=Market({"close": closes}, pd.Series(dtype=float)))
    got = universes.require_history(ctx, Universe({"AAA": "All"}), 5)
    assert got.left_out["AAA"].startswith("NO_ROW")


def test_require_liquidity():
    value = pd.DataFrame({"AAA": 5e7, "BBB": 1e6, "CCC": 5e7}, index=DAYS)
    value.loc["2026-02-02", "CCC"] = np.nan
    ctx = context(day="2026-02-02", market=Market({"close": panel(), "value": value}, pd.Series(dtype=float)))
    u = Universe({"AAA": "All", "BBB": "All", "CCC": "All", "DDD": "All"})
    got = universes.require_liquidity(ctx, u, 1e7, 20)
    assert list(got.members) == ["AAA"]
    assert got.left_out["BBB"] == "ILLIQUID: median traded value Rs 0.10 cr over 20 days (needs Rs 1.00 cr)"
    assert "unknown" in got.left_out["DDD"] and "CCC" in got.left_out
    assert list(universes.require_liquidity(ctx, u, 1e7, 20, statistic="mean").members) == ["AAA"]
    assert universes.require_liquidity(ctx, Universe({}), 1, 5) == Universe({})
    with pytest.raises(ValueError, match="statistic must be"):
        universes.require_liquidity(ctx, u, 1e7, 20, statistic="max")


# --- scores -----------------------------------------------------------------------------------------------------------------

PX = pd.DataFrame({"AAA": [100.0, 110.0, 121.0, 133.1], "BBB": [100.0, 90.0, 99.0, 99.0], "CCC": [np.nan, 1.0, 1.0, 1.0]})


def test_momentum_and_skip():
    m = scores.momentum(PX, 3)
    assert m["AAA"] == pytest.approx(0.331) and m["BBB"] == pytest.approx(-0.01) and math.isnan(m["CCC"])
    assert scores.momentum(PX, 2, skip=1)["AAA"] == pytest.approx(0.21)
    assert scores.momentum(PX, 5).isna().all()
    with pytest.raises(ValueError, match="skip must be"):
        scores.momentum(PX, 2, skip=-1)
    with pytest.raises(ValueError, match="window must be"):
        scores.momentum(PX, 0)


def test_volatility_and_per_risk():
    v = scores.volatility(PX, 3)
    assert v["AAA"] == pytest.approx(0.0, abs=1e-12) and v["BBB"] > 0 and math.isnan(v["CCC"])
    assert scores.volatility(PX, 4).isna().all()
    r = scores.per_risk(pd.Series({"AAA": 1.0, "BBB": 1.0}), pd.Series({"AAA": 0.0, "BBB": 0.5}))
    assert math.isnan(r["AAA"]) and r["BBB"] == 2.0


def test_moving_average_and_above():
    ma = scores.moving_average(PX, 2)
    assert ma["AAA"] == pytest.approx(127.05) and scores.moving_average(PX, 5).isna().all()
    up = scores.above(PX, ma)
    assert up.to_dict() == {"AAA": True, "BBB": False, "CCC": False}  # BBB sits on its average
    assert scores.above(PX, ma, buffer=0.1)["AAA"] is np.False_
    assert not scores.above(PX.iloc[:0], ma).any()


def test_drawdown_and_hit_rate():
    dd = scores.drawdown(PX, 4)
    assert dd["AAA"] == 0.0 and dd["BBB"] == pytest.approx(-0.01) and math.isnan(dd["CCC"])
    assert scores.drawdown(PX, 5).isna().all()
    hr = scores.hit_rate(PX, 3)
    assert hr["AAA"] == 1.0 and hr["BBB"] == pytest.approx(1 / 3) and math.isnan(hr["CCC"])
    assert scores.hit_rate(PX, 4).isna().all()


def test_finite_drops_nan_and_infinity():
    got = scores.finite(pd.Series({"AAA": 1.0, "BBB": np.nan, "CCC": np.inf, "DDD": "x"}))
    assert got.to_dict() == {"AAA": 1.0}


# --- ranking ----------------------------------------------------------------------------------------------------------------

U = Universe({"AAA": "Large", "BBB": "Large", "CCC": "Large", "DDD": "Large", "EEE": "Mid", "FFF": "Mid"})
S = pd.Series({"AAA": 4.0, "BBB": 3.0, "CCC": 2.0, "DDD": 1.0, "EEE": 2.0, "FFF": 2.0})


def _status(r: Ranked) -> dict[str, str]:
    return {x.ticker: x.status for x in r.rows}


def test_top_n_without_reserve():
    r = ranking.top_n(S, U, {"Large": 2, "Mid": 1})
    assert _status(r) == {"AAA": "new", "BBB": "new", "CCC": "out", "DDD": "out", "EEE": "new", "FFF": "out"}
    assert [x.rank for x in r.rows if x.group == "Mid"] == [1, 2]  # tie broken by ticker


def test_top_n_keeps_held_within_the_reserve():
    r = ranking.top_n(S, U, 2, keep_rank=3, held={"CCC", "DDD"})
    assert _status(r)["CCC"] == "kept" and _status(r)["DDD"] == "out" and _status(r)["AAA"] == "new"
    assert _status(r)["BBB"] == "out"  # one free place after CCC is kept
    assert "held, rank 4 below 3" in next(x.reason for x in r.rows if x.ticker == "DDD")
    held_top = ranking.top_n(S, U, 2, held={"AAA"})
    assert _status(held_top)["AAA"] == "kept" and _status(held_top)["BBB"] == "new"


def test_top_n_group_not_named_holds_none():
    r = ranking.top_n(S, U, {"Large": 1})
    assert [x.ticker for x in r.picked()] == ["AAA"]


@pytest.mark.parametrize(
    "scores_, kw, error, message",
    [
        (S, {"n": 3, "keep_rank": 2}, ValueError, "keep_rank 2 is below n 3"),
        (S.astype(object).where(S.index != "AAA", np.nan), {"n": 1}, ValueError, "finite numbers: AAA"),
        (pd.Series({"ZZZ": 1.0}), {"n": 1}, ValueError, "not in the universe: ZZZ"),
        (pd.Series([1.0, 2.0], index=["AAA", "AAA"]), {"n": 1}, ValueError, "repeat a ticker"),
        ({"AAA": 1.0}, {"n": 1}, TypeError, "pandas Series"),
        (S, {"n": -1}, ValueError, "n must be a whole number"),
    ],
)
def test_top_n_refuses(scores_, kw, error, message):
    with pytest.raises(error, match=message):
        ranking.top_n(scores_, U, **kw)


def test_equal_weight():
    t = ranking.equal_weight(ranking.top_n(S, U, 2), total=0.8, priority=3)
    assert [(x.ticker, x.weight, x.priority, x.reason) for x in t.items] == [
        ("AAA", 0.2, 3, "new"), ("BBB", 0.2, 3, "new"), ("EEE", 0.2, 3, "new"), ("FFF", 0.2, 3, "new")]
    assert ranking.equal_weight(Ranked(())).items == ()
    with_stops = ranking.equal_weight(ranking.top_n(S, U, 1), stops={"AAA": 3.0})
    assert [(x.ticker, x.stop) for x in with_stops.items] == [("AAA", 3.0), ("EEE", None)]
    with pytest.raises(ValueError, match="total must be"):
        ranking.equal_weight(Ranked(()), total=1.5)


def test_group_weights_cash_and_spread():
    r = ranking.top_n(S, U, {"Large": 2})
    cash = ranking.group_weights(r, {"Large": 0.6, "Mid": 0.4})
    assert [(x.ticker, x.weight) for x in cash.items] == [("AAA", 0.3), ("BBB", 0.3)]
    spread = ranking.group_weights(r, {"Large": 0.6, "Mid": 0.4}, unused="spread")
    assert [x.weight for x in spread.items] == pytest.approx([0.5, 0.5])
    assert ranking.group_weights(Ranked(()), {"Large": 1.0}, unused="spread").items == ()
    for bad in ({"Large": 0.7, "Mid": 0.5}, {"Large": -0.1}, {"Large": "x"}):
        with pytest.raises(ValueError, match="shares must each be"):
            ranking.group_weights(r, bad)
    with pytest.raises(ValueError, match="unused must be"):
        ranking.group_weights(r, {"Large": 1.0}, unused="drop")


def test_rank_rows_reasons():
    r = ranking.top_n(S, U, 1)
    reasons = {x.ticker: x.reason for x in r.rows}
    assert reasons["AAA"] == "rank 1, 1 to hold" and reasons["BBB"] == "rank 2, places full (1 to hold)"
    assert isinstance(r.rows[0], RankRow)


# --- signals ----------------------------------------------------------------------------------------------------------------

IDX = ["2026-01-01", "2026-01-02", "2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"]
HIGH = pd.Series([11.0, 12.0, 13.0, 14.0, 12.0, 11.0], index=IDX)
LOW = pd.Series([9.0, 10.0, 11.0, 12.0, 10.0, 9.0], index=IDX)
CLOSE = pd.Series([10.0, 11.0, 12.0, 13.0, 11.0, 9.5], index=IDX)


def test_true_range_and_atr():
    tr = signals.true_range(HIGH, LOW, CLOSE)
    assert math.isnan(tr.iloc[0]) and tr.iloc[1:].tolist() == [2.0, 2.0, 2.0, 3.0, 2.0]
    a = signals.atr(HIGH, LOW, CLOSE, 2)
    assert a.iloc[:2].isna().all() and a.iloc[2] == 2.0 and a.iloc[4] == 2.5
    with pytest.raises(ValueError, match="period must be"):
        signals.atr(HIGH, LOW, CLOSE, 0)


def test_stop_width():
    assert signals.stop_width(2.0, 100.0, 3.0, 0.05, 0.15) == pytest.approx(0.06)
    assert signals.stop_width(0.1, 100.0, 3.0, 0.05, 0.15) == 0.05
    assert signals.stop_width(9.0, 100.0, 3.0, 0.05, 0.15) == 0.15
    assert signals.stop_width(float("nan"), 100.0, 3.0, 0.05, 0.15) == 0.15
    with pytest.raises(ValueError, match="stop widths"):
        signals.stop_width(1.0, 100.0, 3.0, 0.2, 0.1)


def test_trailing_stop_ratchets_and_breaches():
    path = signals.trailing_stop(HIGH, LOW, CLOSE, "2026-01-02", 1.0, 2, 0.05, 0.3)
    assert path.dates == tuple(IDX[1:])
    assert path.stop[0] == pytest.approx(11.0 * 0.7)  # no ATR yet: the widest width
    assert (np.diff(path.stop) >= 0).all()  # never falls
    assert path.on("2026-01-06") == pytest.approx(13.0 - 2.0) and path.on("2026-01-01") is None
    assert path.first_breach(None, "2026-01-08") == ("2026-01-08", pytest.approx(11.0))
    assert path.first_breach("2026-01-02", "2026-01-06") is None
    assert path.first_breach("2026-01-02", "2026-01-08")[0] == "2026-01-07"  # a close on the stop is a breach
    assert path.first_breach(None, "2026-01-06") is None


def test_trailing_stop_with_timestamps_and_empty_path():
    stamped = [s.set_axis(pd.to_datetime(IDX)) for s in (HIGH, LOW, CLOSE)]
    assert signals.trailing_stop(*stamped, "2026-01-05", 1.0, 2, 0.05, 0.3).dates[0] == "2026-01-05"
    empty = signals.trailing_stop(HIGH, LOW, CLOSE, "2027-01-01", 1.0, 2, 0.05, 0.3)
    assert empty.dates == () and empty.first_breach(None, "2027-01-01") is None


def test_to_raw():
    assert signals.to_raw(90.0, 100.0, 50.0) == 180.0
    with pytest.raises(ValueError, match="closes must be above 0"):
        signals.to_raw(90.0, 0.0, 50.0)


# --- cases from the step 2 review -------------------------------------------------------------------------------------------


def test_schedules_accept_dates_and_timestamps():
    cal = Calendar()
    for day in (pd.Timestamp("2026-01-09"), pd.Timestamp("2026-01-09 15:30").to_pydatetime(), pd.Timestamp("2026-01-09").date()):
        assert schedules.is_week_end(cal, day) and schedules.next_session(cal, day) == "2026-01-12"


def test_month_end_across_the_year():
    december = Calendar(sorted({*DAYS, "2025-12-26"}))  # the week holding Dec 31 ends on Jan 2, so Dec 26 ends December
    assert schedules.is_month_end(december, "2025-12-26")
    assert not schedules.is_month_end(december, "2026-01-02")  # the next week end, Jan 9, is in January too


def test_execute_at_close_is_the_same_day():
    plan = schedules.every(context(day="2026-01-09"), "weekly", execute_at="close")
    assert (plan.execute_on, plan.execute_at) == ("2026-01-09", "close")


def test_on_weekdays():
    tue = schedules.on_weekdays(context(day="2026-01-06"), ["tue", "FRI"])
    assert tue.rebalance and tue.reason == "TUE/FRI rebalance day"
    wed = schedules.on_weekdays(context(day="2026-01-07"), ["TUE"], runs="rebalance_days")
    assert not wed.runs
    for bad in ([], ["SAT"], ["Monday"]):
        with pytest.raises(ValueError, match="weekdays must be some of"):
            schedules.on_weekdays(context(), bad)


def test_context_mode_checked():
    with pytest.raises(ValueError, match="mode must be one of"):
        context(mode="demo")


def test_sessions_window_widens_and_stops_at_the_calendar_start():
    ctx = context(day="2026-03-31")
    assert len(ctx.sessions(500)) == 500  # reaches back past the test span into the real rules
    assert ctx.sessions(3) == ["2026-03-27", "2026-03-30", "2026-03-31"]
    early = context(day="1990-01-05")
    assert early.sessions(50)[0] == "1990-01-01"


def test_numpy_dtypes_are_numbers():
    closes = panel().astype("float32")
    value = pd.DataFrame({"AAA": 50_000_000, "BBB": 50_000_000, "CCC": 1}, index=DAYS).astype("int64")
    ctx = context(day="2026-02-02", market=Market({"close": closes, "value": value}, pd.Series(dtype=float)))
    u = Universe({"AAA": "All", "BBB": "All", "CCC": "All"})
    assert list(universes.require_history(ctx, u, 10).members) == ["AAA", "BBB", "CCC"]
    assert list(universes.require_liquidity(ctx, u, 1e7, 10).members) == ["AAA", "BBB"]


def test_require_liquidity_refuses_a_bad_minimum():
    for bad in (float("nan"), -1, "1"):
        with pytest.raises(ValueError, match="min_value must be"):
            universes.require_liquidity(context(), Universe({"AAA": "All"}), bad, 5)


def test_csv_bom_whitespace_trailing_comma_and_repeats(tmp_path):
    p = tmp_path / "u.csv"
    p.write_bytes("\ufeffSymbol , Group ,\n aaa , Large ,\n,,\nAAA,Large,\nBBB,,\n".encode())
    u = universes.from_file(context(), p)
    assert dict(u.members) == {"AAA": "Large", "BBB": "All"}


def test_csv_empty_dates_count_as_undated_and_spells_all_shown(tmp_path):
    undated = _write(tmp_path, "symbol,from,to\nAAA,,\n", "a.csv")
    ctx = context(mode="backtest")
    universes.from_file(ctx, undated)
    assert ctx.warnings and ctx.warnings[0].startswith("SURVIVORSHIP_RISK")
    spells = _write(tmp_path, "symbol,from,to\nBBB,2025-01-01,2025-06-30\nBBB,2026-03-01,\n", "b.csv")
    assert universes.from_file(context(), spells).left_out["BBB"] == "NOT_MEMBER: listed 2025-01-01 to 2025-06-30, 2026-03-01 to now"


def test_keep_rank_mapping_defaults_to_n():
    r = ranking.top_n(S, U, {"Large": 2, "Mid": 1}, keep_rank={"Large": 3}, held={"CCC", "FFF"})
    assert _status(r)["CCC"] == "kept" and _status(r)["FFF"] == "out" and _status(r)["EEE"] == "new"


def test_group_weights_refuses_picks_without_a_share():
    r = ranking.top_n(S, U, {"Large": 1, "Mid": 1})
    for shares in ({"Large": 1.0}, {"Large": 1.0, "Mid": 0.0}):
        with pytest.raises(ValueError, match="no share: Mid"):
            ranking.group_weights(r, shares)
    assert {x.priority for x in ranking.group_weights(r, {"Large": 0.5, "Mid": 0.5}, priority=2).items} == {2}
    assert [x.stop for x in ranking.group_weights(r, {"Large": 0.5, "Mid": 0.5}, stops={"EEE": 1.5}).items] == [None, 1.5]


def test_distance_and_windows():
    ma = scores.moving_average(PX, 2)
    d = scores.distance(PX, ma)
    assert d["AAA"] == pytest.approx(133.1 / 127.05 - 1) and math.isnan(scores.distance(PX, ma * 0)["AAA"])
    assert scores.distance(PX.iloc[:0], ma).isna().all()
    for fn in (scores.volatility, scores.hit_rate):
        with pytest.raises(ValueError, match=r"window must be a whole number of rows from 1 \(got 0\)"):
            fn(PX, 0)


def test_atr_with_a_missing_close_and_a_nan_close_width():
    close = CLOSE.copy()
    close.iloc[2] = np.nan
    a = signals.atr(HIGH, LOW, close, 2)
    assert not math.isnan(a.iloc[2]) and a.iloc[3:5].isna().all() and not math.isnan(a.iloc[5])  # a gap spoils two bars
    assert signals.stop_width(2.0, float("nan"), 3.0, 0.05, 0.15) == 0.15


def test_finite_reads_any_number():
    from strategy_sdk.core.universes import _finite

    assert _finite(np.int64(3)) and _finite(np.float32(1.5)) and not _finite("x") and not _finite(None) and not _finite(np.nan)
