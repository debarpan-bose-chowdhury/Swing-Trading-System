"""Step 3: the session pipeline, its checks (one failing case each) and the trail."""

import math
import sys
from datetime import date

import numpy as np
import pandas as pd
import pytest

from strategy_sdk import (
    Exit,
    ExitPlan,
    LookaheadRefused,
    NoTradeBand,
    Ranked,
    RankRow,
    RunPlan,
    StrategyCheckFailed,
    Target,
    Targets,
    Universe,
    run_session,
)
from strategy_sdk.core.checks import CODES, Checks
from strategy_sdk.core.pipeline import _banded
from strategy_sdk.core.trace import FIELDS, Trail

from .helpers import DAYS, Holding, Market, Minimal, context, next_session, panel

DAY = "2026-02-02"
CLOSE = panel().loc[DAY]  # AAA 122, BBB 123, CCC 124


def failed(strategy=None, data_status=None, **kw) -> StrategyCheckFailed:
    with pytest.raises(StrategyCheckFailed) as e:
        run_session(strategy or Minimal(), context(day=DAY, **kw), data_status)
    return e.value


def codes(decision_or_error) -> list[str]:
    return [c.code for c in decision_or_error.checks]


# --- the happy paths --------------------------------------------------------------------------------------------------------


def test_rebalance_day_buys_the_picks():
    d = run_session(Minimal(), context(day=DAY), None)
    assert [(o.ticker, o.side, o.qty, o.reason, o.stop) for o in d.orders] == [  # AAA and BBB rose most (lowest start)
        ("AAA", "BUY", math.floor(50000 / CLOSE.AAA), "TARGET", 1.0), ("BBB", "BUY", math.floor(50000 / CLOSE.BBB), "TARGET", 1.0)]
    assert all(c.passed for c in d.checks) and set(codes(d)) >= {"DATA_NOT_READY", "SHORT_HISTORY", "EMPTY_UNIVERSE", "BAD_SCORE",
                                                                  "EMPTY_SCORE", "BAD_EXIT", "MISSING_PRICE", "MISSING_STOP", "EMPTY_DECISION"}
    assert set(d.durations) == {"checks", "schedule", "universe", "score", "rank", "exits", "weights", "orders", "total"}
    rows = {r["ticker"]: r for r in d.trail}
    assert rows["CCC"]["status"] == "out" and rows["AAA"]["order_side"] == "BUY" and rows["AAA"]["universe"] == "in"
    assert list(rows["AAA"]) == [f for f in FIELDS if f in rows["AAA"]]


def test_a_day_the_schedule_skips_returns_the_plan_alone():
    class Weekly(Minimal):
        def schedule(self, ctx):
            return RunPlan(False, False, None, reason="not today")

    d = run_session(Weekly(), context(day=DAY), None)
    assert d.plan.reason == "not today" and d.orders == () and d.trail == () and set(d.durations) == {"checks", "schedule", "total"}


class DailyCheck(Minimal):
    """Runs daily, rebalances never: only the exits act."""

    calls: list = []

    def schedule(self, ctx):
        return RunPlan(True, False, next_session(ctx))

    def universe(self, ctx):
        raise AssertionError("not on a day without a rebalance")

    def exits(self, ctx):
        return ExitPlan({"AAA": Exit("STOP", group="Large")}, {"AAA": 100.0, "BBB": 110.0})


def test_a_day_without_rebalance_runs_only_the_exits():
    d = run_session(DailyCheck(), context(day=DAY, holdings=[Holding("AAA", 10), Holding("BBB", 5)]), None)
    assert [(o.ticker, o.side, o.qty, o.reason, o.group) for o in d.orders] == [("AAA", "SELL", 10, "STOP", "Large")]
    assert dict(d.stops) == {"AAA": 100.0, "BBB": 110.0}  # AAA's sale is reviewed against today's holdings, its stop included
    assert "weights" not in d.durations and "universe" not in d.durations


class Book(Minimal):
    """Fixed targets over AAA/BBB/CCC; set targets, exits and band per test."""

    targets: tuple = ()
    band = None
    exit_plan = ExitPlan()

    def exits(self, ctx):
        return self.exit_plan

    def weights(self, ctx, ranked, exits):
        return Targets(self.targets, self.band)


def book(**kw):
    return type("B", (Book,), kw)()


def test_targets_become_changes_from_holdings():
    s = book(targets=(Target("AAA", "All", shares=5, reason="trim", priority=2), Target("BBB", "All", shares=8, stop=100.0),
                      Target("CCC", "All", weight=0.1, stop=100.0)))
    d = run_session(s, context(day=DAY, holdings=[Holding("AAA", 10), Holding("BBB", 3), Holding("DDD", 4)], market=_market_with("DDD")), None)
    got = [(o.ticker, o.side, o.qty, o.reason) for o in d.orders]
    assert got == [("AAA", "SELL", 5, "trim"), ("BBB", "BUY", 5, "TARGET"), ("CCC", "BUY", math.floor(10000 / CLOSE.CCC), "TARGET")]
    assert d.warnings == ("NO_STOP: AAA is held with no stop", "NO_STOP: DDD is held with no stop")


def test_target_matching_holdings_makes_no_order():
    d = run_session(book(targets=(Target("AAA", "All", shares=10),)), context(day=DAY, holdings=[Holding("AAA", 10)]), None)
    assert d.orders == ()


def test_no_trade_band_leaves_small_changes_to_held_stocks():
    hold = [Holding("AAA", 100), Holding("BBB", 100)]
    s = book(targets=(Target("AAA", "All", shares=101, stop=100.0), Target("BBB", "All", shares=150, stop=100.0),
                      Target("CCC", "All", shares=1, stop=100.0)), band=NoTradeBand(relative=0.05, floor_pct=0.002))
    d = run_session(s, context(day=DAY, holdings=hold), None)
    assert [(o.ticker, o.qty) for o in d.orders] == [("BBB", 50), ("CCC", 1)]  # a new stock is never banded
    assert "no-trade band" in {r["ticker"]: r for r in d.trail}["AAA"]["skipped"]
    absolute = book(targets=(Target("AAA", "All", shares=110, stop=100.0),), band=NoTradeBand(absolute_pct=0.2))
    assert run_session(absolute, context(day=DAY, holdings=hold), None).orders == ()


def test_band_edge_counts_as_inside_and_full_sales_are_never_banded():
    hold = [Holding("AAA", 100)]
    gap = 10 * CLOSE.AAA / 100000  # ten shares as a share of the portfolio
    edge = book(targets=(Target("AAA", "All", shares=110, stop=100.0),), band=NoTradeBand(absolute_pct=gap))
    assert run_session(edge, context(day=DAY, holdings=hold), None).orders == ()
    out = book(targets=(Target("AAA", "All", shares=0),), band=NoTradeBand(absolute_pct=0.5))
    assert [(o.side, o.qty) for o in run_session(out, context(day=DAY, holdings=hold), None).orders] == [("SELL", 100)]


def test_a_change_of_exactly_the_bands_share_of_the_target_is_inside():
    """A tenth of a 70% weight is 0.06999... in floats, and 7% of the portfolio was traded (campaign suite 8)."""
    assert _banded(NoTradeBand(relative=0.1), 7000.0, 10, 20, 0.7, 100000.0)
    assert not _banded(NoTradeBand(relative=0.1), 7000.1, 10, 20, 0.7, 100000.0)


def test_weight_trims_round_down_like_buys():
    # 100 held at 122 = 12,200; a 10% weight of 100,000 = 10,000: the gap of 2,200 is 18.03 shares, so 18 are sold, not 19
    d = run_session(book(targets=(Target("AAA", "All", weight=0.1),)), context(day=DAY, holdings=[Holding("AAA", 100)]), None)
    assert [(o.side, o.qty) for o in d.orders] == [("SELL", 18)]
    exact = book(targets=(Target("AAA", "All", weight=CLOSE.AAA * 10 / 100000, stop=1.0),))
    assert [(o.side, o.qty) for o in run_session(exact, context(day=DAY), None).orders] == [("BUY", 10)]  # no lost share to rounding


def test_equal_priorities_keep_the_strategys_order():
    s = book(targets=(Target("CCC", "All", shares=1, stop=1.0), Target("AAA", "All", shares=1, stop=1.0),
                      Target("BBB", "All", shares=1, stop=1.0, priority=1)))
    assert [o.ticker for o in run_session(s, context(day=DAY), None).orders] == ["BBB", "CCC", "AAA"]


def test_decision_stops_include_new_buys():
    s = book(exit_plan=ExitPlan(stops={"AAA": 100.0}), targets=(Target("BBB", "All", shares=1, stop=99.0),))
    d = run_session(s, context(day=DAY, holdings=[Holding("AAA", 1)]), None)
    assert dict(d.stops) == {"AAA": 100.0, "BBB": 99.0} and d.warnings == ()


def test_notes_and_details_reach_the_trail():
    s = book(exit_plan=ExitPlan({"AAA": Exit("STOP", detail={"stop": 99.5})}, notes={"BBB": "DEFERRED: tax"}),
             targets=(Target("CCC", "All", shares=1, stop=1.0, detail={"rank": 1}),), )
    s = type("N", (type(s),), {"weights": lambda self, ctx, r, e: Targets(self.targets, notes={"DDD": "COOLDOWN"})})()
    d = run_session(s, context(day=DAY, holdings=[Holding("AAA", 1), Holding("BBB", 1)]), None)
    rows = {r["ticker"]: r for r in d.trail}
    assert rows["AAA"]["exit_detail"] == {"stop": 99.5} and rows["BBB"]["note"] == "DEFERRED: tax"
    assert rows["CCC"]["target_detail"] == {"rank": 1} and rows["DDD"]["note"] == "COOLDOWN"


def test_partial_exit_then_matching_target():
    s = book(exit_plan=ExitPlan({"AAA": Exit("REDUCE", qty=4)}), targets=(Target("AAA", "All", shares=6),))
    d = run_session(s, context(day=DAY, holdings=[Holding("AAA", 10)]), None)
    assert [(o.ticker, o.side, o.qty, o.reason, o.group) for o in d.orders] == [("AAA", "SELL", 4, "REDUCE", "All")]


def test_sells_before_buys_by_priority_then_ticker():
    s = book(exit_plan=ExitPlan({"BBB": Exit("DROP", priority=5), "AAA": Exit("STOP", priority=1)}),
             targets=(Target("CCC", "All", shares=1, stop=1.0, priority=3),))
    d = run_session(s, context(day=DAY, holdings=[Holding("AAA", 1), Holding("BBB", 1)]), None)
    assert [(o.side, o.ticker) for o in d.orders] == [("SELL", "AAA"), ("SELL", "BBB"), ("BUY", "CCC")]


def test_exit_group_falls_back_to_held():
    s = type("Q", (Quiet,), {"exits": lambda self, ctx: ExitPlan({"AAA": Exit("STOP")})})()
    d = run_session(s, context(day=DAY, holdings=[Holding("AAA", 1)]), None)
    assert [o.group for o in d.orders] == ["held"]


class Quiet(Minimal):
    """Runs daily, never rebalances, no exits."""

    def schedule(self, ctx):
        return RunPlan(True, False, next_session(ctx))


def _market_with(*extra):
    closes = panel(("AAA", "BBB", "CCC", *extra))
    return Market({"close": closes}, pd.Series([1.0] * len(DAYS), index=DAYS))


# --- each check fails ------------------------------------------------------------------------------------------------------


def test_data_not_ready():
    e = failed(data_status="NSE files for 2026-02-02 missing")
    assert (e.check, e.detail) == ("DATA_NOT_READY", "NSE files for 2026-02-02 missing") and codes(e) == ["DATA_NOT_READY"]


def test_short_history():
    class Long(Minimal):
        warmup_days = 4000

    with pytest.raises(StrategyCheckFailed, match="SHORT_HISTORY: .* warm-up needs 4000"):
        run_session(Long(), context(day="1995-01-02"), None)


def test_short_history_counts_only_days_the_store_has_prices_for():
    """A warm-up longer than the store's history fails, though the calendar has the days: sessions before the store's first
    price day (MarketPort.first_day) are never counted."""
    class Long(Minimal):
        warmup_days = 30

    ctx = context()
    run_session(Long(), ctx, None)  # the calendar and the store both reach back far enough
    tenth_last = ctx.sessions(10)[0]
    late = context()
    late._market.first_day = lambda: tenth_last
    with pytest.raises(StrategyCheckFailed, match="SHORT_HISTORY: 10 sessions up to .*, warm-up needs 30"):
        run_session(Long(), late, None)


@pytest.mark.parametrize("section", ["schedule", "universe", "score", "rank", "exits", "weights"])
def test_a_section_that_raises(section):
    def boom(self, ctx, *args):
        raise RuntimeError("bad input")

    e = failed(type("Raises", (Minimal,), {section: boom})())
    assert e.check == "SECTION_ERROR" and e.detail == f"{section}: RuntimeError: bad input" and section in e.durations


@pytest.mark.parametrize("args, shown", [((0,), "SystemExit: 0"), ((), "SystemExit: "), (("done",), "SystemExit: done")])
def test_a_section_that_calls_sys_exit_is_that_strategys_failed_day(args, shown):
    """sys.exit in a strategy never ends the run that called it (a run that ends with exit 0 and no signal file looks like success)."""
    e = failed(type("Exits", (Minimal,), {"score": lambda self, ctx, universe: sys.exit(*args)})())
    assert (e.check, e.detail) == ("SECTION_ERROR", f"score: {shown}")


def test_a_keyboard_interrupt_is_never_swallowed_by_the_pipeline():
    """Ctrl-C reaches the session as KeyboardInterrupt: the operator's stop stops the run (the daily run tells a strategy's own
    raise apart, as only its main thread gets Ctrl-C)."""
    def stop(self, ctx, universe):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        run_session(type("Stops", (Minimal,), {"score": stop})(), context(), None)


@pytest.mark.parametrize("section, value", [("schedule", None), ("universe", {"AAA": "All"}), ("score", [1.0]), ("rank", ()),
                                            ("exits", {}), ("weights", [])])
def test_a_section_that_returns_the_wrong_type(section, value):
    e = failed(type("Wrong", (Minimal,), {section: lambda self, ctx, *a: value})())
    assert e.check == "SECTION_ERROR" and e.detail.startswith(f"{section} returned {type(value).__name__}")


def test_rank_naming_an_unscored_stock():
    class Odd(Minimal):
        def rank(self, ctx, scores, universe):
            return Ranked((RankRow("ZZZ", "All", 1.0, 1, "new"),))

    assert failed(Odd()).detail == "rank names stocks that were not scored: ZZZ"


def test_lookahead():
    e = failed(market=Market({"close": panel()}, pd.Series([1.0] * len(DAYS), index=DAYS), leak=True))
    assert e.check == "LOOKAHEAD" and e.detail.startswith("universe: panel close")


def test_a_strategy_raising_a_check_keeps_it():
    class Picky(Minimal):
        def universe(self, ctx):
            raise StrategyCheckFailed("EMPTY_UNIVERSE", "my own reason")

    assert failed(Picky()).detail == "my own reason"


def test_empty_universe():
    e = failed(type("E", (Minimal,), {"universe": lambda self, ctx: Universe({}, {"AAA": "too new"})})())
    assert e.check == "EMPTY_UNIVERSE" and e.trail[0]["universe"] == "too new"


def test_empty_score():
    e = failed(type("E", (Minimal,), {"score": lambda self, ctx, u: pd.Series(dtype=float)})())
    assert e.check == "EMPTY_SCORE" and e.detail == "none of 3 eligible stocks has a score"


@pytest.mark.parametrize("scores, message", [
    (pd.Series([1.0, 2.0], index=["AAA", "AAA"]), "scored twice: AAA"),
    (pd.Series({"AAA": np.nan, "BBB": 1.0}), "not a finite number: AAA"),
    (pd.Series({"AAA": np.inf}), "not a finite number: AAA"),
    (pd.Series({"AAA": "high"}), "not a finite number: AAA"),
    (pd.Series({"ZZZ": 1.0}), "not in the universe: ZZZ"),
    (pd.Series({f"T{i:02d}": np.nan for i in range(12)}), "and 2 more"),
])
def test_bad_score(scores, message):
    e = failed(type("E", (Minimal,), {"score": lambda self, ctx, u: scores})())
    assert e.check == "BAD_SCORE" and message in e.detail


@pytest.mark.parametrize("plan, message", [
    (ExitPlan({"ZZZ": Exit("STOP")}), "ZZZ: an exit (STOP) for a stock not held"),
    (ExitPlan({"AAA": Exit("STOP", qty=20)}), "AAA: an exit (STOP) of 20 shares, 10 held"),
    (ExitPlan(stops={"AAA": 0.0}), "AAA: stop 0.0 is not a price above 0"),
    (ExitPlan(stops={"AAA": float("nan")}), "AAA: stop nan is not a price above 0"),
])
def test_bad_exit(plan, message):
    e = failed(book(exit_plan=plan), holdings=[Holding("AAA", 10)])
    assert (e.check, e.detail) == ("BAD_EXIT", message)


@pytest.mark.parametrize("targets, message", [
    ((Target("AAA", "All", weight=1.5, stop=1.0),), "AAA: weight 1.5 is not 0 to 1"),
    ((Target("AAA", "All", weight=float("nan"), stop=1.0),), "AAA: weight nan is not 0 to 1"),
    ((Target("AAA", "All", weight=0.6, stop=1.0), Target("BBB", "All", weight=0.6, stop=1.0)), "weights add up to 1.200000, above 1"),
])
def test_bad_target_weights(targets, message):
    e = failed(book(targets=targets))
    assert (e.check, e.detail) == ("BAD_TARGET", message)


def test_the_exit_wins_over_a_target_that_would_buy_back():
    s = book(exit_plan=ExitPlan({"AAA": Exit("STOP")}), targets=(Target("AAA", "All", shares=5, stop=1.0),))
    d = run_session(s, context(day=DAY, holdings=[Holding("AAA", 10)]), None)
    assert [(o.side, o.qty, o.reason) for o in d.orders] == [("SELL", 10, "STOP")]
    assert {r["ticker"]: r for r in d.trail}["AAA"]["skipped"] == "exit STOP sells it today"


def test_target_selling_more_than_its_exit():
    s = book(exit_plan=ExitPlan({"AAA": Exit("REDUCE", qty=4)}), targets=(Target("AAA", "All", shares=3),))
    e = failed(s, holdings=[Holding("AAA", 10)])
    assert (e.check, e.detail) == ("BAD_TARGET", "AAA: a target of 3 shares sells more than its exit (REDUCE), which leaves 6")


def test_share_target_worth_more_than_the_portfolio():
    e = failed(book(targets=(Target("AAA", "All", shares=1000, stop=1.0),)))
    assert e.check == "BAD_TARGET" and "worth more than the portfolio" in e.detail


def test_no_nav():
    e = failed(book(targets=(Target("AAA", "All", weight=0.5, stop=1.0),)), nav=0.0)
    assert e.check == "NO_NAV"


def test_missing_price():
    closes = panel()
    closes.loc[DAY, "BBB"] = np.nan
    e = failed(book(targets=(Target("BBB", "All", shares=1, stop=1.0),), score=lambda self, ctx, u: pd.Series({"AAA": 1.0})),
               market=Market({"close": closes}, pd.Series([1.0] * len(DAYS), index=DAYS)))
    assert (e.check, e.detail) == ("MISSING_PRICE", f"no close on {DAY} for BBB, which a target needs")


def test_held_stock_without_a_price_only_warns():
    closes = panel()
    closes.loc[DAY, "BBB"] = np.nan
    d = run_session(Quiet(), context(day=DAY, holdings=[Holding("BBB", 1)], market=Market({"close": closes}, pd.Series(dtype=float))), None)
    assert d.orders == () and f"NO_PRICE: BBB is held with no close on {DAY}" in d.warnings


def test_held_stocks_without_a_row_or_a_number_only_warn():
    gone = Market({"close": panel().loc[:"2026-01-30"]}, pd.Series(dtype=float))
    assert run_session(Quiet(), context(day=DAY, holdings=[Holding("BBB", 1)], market=gone), None).warnings[0].startswith("NO_PRICE")
    closes = panel().astype(object)
    closes.loc[DAY, "AAA"] = "halted"
    halted = Market({"close": closes}, pd.Series(dtype=float))
    assert run_session(Quiet(), context(day=DAY, holdings=[Holding("AAA", 1)], market=halted), None).warnings[0].startswith("NO_PRICE")


@pytest.mark.parametrize("stop, shown", [(None, "None"), (500.0, "500.0"), (0.0, "0.0")])
def test_missing_stop(stop, shown):
    e = failed(book(targets=(Target("AAA", "All", shares=1, stop=stop),)))
    assert e.check == "MISSING_STOP" and e.detail == f"AAA: a buy at {CLOSE.AAA:.2f} with stop {shown} (needs a price above 0, below the close)"


def test_buy_uses_the_holdings_stop_when_the_target_has_none():
    s = book(exit_plan=ExitPlan(stops={"AAA": 100.0}), targets=(Target("AAA", "All", shares=12),))
    d = run_session(s, context(day=DAY, holdings=[Holding("AAA", 10)]), None)
    assert [(o.qty, o.stop) for o in d.orders] == [(2, 100.0)]


def test_empty_decision():
    e = failed(book(targets=()))
    assert (e.check, e.detail) == ("EMPTY_DECISION",
                                   "no orders and nothing held after a rebalance with stocks eligible, and no reason given for holding cash")


def test_cash_with_a_reason_is_a_decision():
    s = type("C", (Book,), {"weights": lambda self, ctx, r, e: Targets((), cash_reason="regime BEAR allows no stocks")})()
    d = run_session(s, context(day=DAY), None)
    assert d.orders == () and d.cash_reason == "regime BEAR allows no stocks"
    assert next(c for c in d.checks if c.code == "EMPTY_DECISION").detail == "in cash: regime BEAR allows no stocks"
    with pytest.raises(ValueError, match="cash_reason must be text"):
        Targets((), cash_reason=None)


def test_cash_reason_is_ignored_when_something_is_bought():
    s = type("C", (Book,), {"weights": lambda self, ctx, r, e: Targets((Target("AAA", "All", shares=1, stop=1.0),), cash_reason="x")})()
    assert run_session(s, context(day=DAY), None).cash_reason == ""


# --- failure keeps nothing -------------------------------------------------------------------------------------------------


def test_failed_session_puts_the_state_back():
    class Remembers(Book):
        def exits(self, ctx):
            ctx.state["cooldown"] = {"AAA": DAY}
            return ExitPlan()

    ctx = context(day=DAY)
    ctx.state["kept"] = 1
    with pytest.raises(StrategyCheckFailed) as e:
        run_session(Remembers(), ctx, None)
    assert dict(ctx.state) == {"kept": 1} and e.value.check == "EMPTY_DECISION"
    assert [c.passed for c in e.value.checks][-1] is False and e.value.trail


def test_successful_session_keeps_the_state():
    class Remembers(Minimal):
        def exits(self, ctx):
            ctx.state["seen"] = ctx.day
            return ExitPlan()

    ctx = context(day=DAY)
    run_session(Remembers(), ctx, None)
    assert ctx.state["seen"] == DAY


def test_later_sections_see_the_plan_and_exits():
    seen = {}

    class Looks(Minimal):
        def weights(self, ctx, ranked, exits):
            seen.update(plan=ctx.plan, exits=ctx.exits_plan, arg=exits)
            return super().weights(ctx, ranked, exits)

    run_session(Looks(), context(day=DAY), None)
    assert seen["plan"].rebalance and seen["exits"] is seen["arg"]


# --- the parts -------------------------------------------------------------------------------------------------------------


def test_checks_refuse_unknown_codes():
    with pytest.raises(ValueError, match="unknown check"):
        Checks().passed("MADE_UP")


def test_every_check_has_a_failing_case_here():
    import inspect
    import re
    import sys

    source = inspect.getsource(sys.modules[__name__]).replace(inspect.getsource(test_every_check_has_a_failing_case_here), "")
    lines = [ln for ln in source.splitlines() if ".check" in ln or "match=" in ln or "check, message" in ln or '"' in ln and "_ERROR" in ln]
    asserted = {c for ln in lines for c in re.findall(r'"([A-Z_]{4,})', ln)}
    assert set(CODES) <= asserted, sorted(set(CODES) - asserted)


def test_trail_keeps_plain_values():
    t = Trail()
    t.note("AAA", score=np.float64(1.23456789), held_qty=np.int64(5), price=float("nan"), rank_reason="x", stop=None,
           exit_detail={"lots": (1, np.int64(2))})
    t.note("AAA", status="new")
    t.note("BBB", group=object())
    row = t.rows()[0]
    assert dict(row) == {"ticker": "AAA", "held_qty": 5, "price": None, "score": 1.234568, "status": "new", "rank_reason": "x",
                         "exit_detail": {"lots": [1, 2]}, "stop": None}
    assert isinstance(t.rows()[1]["group"], str) and "AAA" in t and t.group("ZZZ") == ""
    with pytest.raises(KeyError, match="unknown fields colour"):
        t.note("AAA", colour="red")


def test_decision_is_plain_json():
    import json

    d = run_session(Minimal(), context(day=DAY), None)
    json.dumps([dict(r) for r in d.trail])


def test_lookahead_refused_is_exported():
    assert issubclass(LookaheadRefused, Exception)


# --- errors outside the sections and odd values ----------------------------------------------------------------------------


class Remembering(Quiet):
    def exits(self, ctx):
        ctx.state["cooldown"] = {"AAA": DAY}
        return ExitPlan()


def test_a_data_port_error_is_a_failed_day_with_the_state_put_back():
    class Broken(Market):
        def panel(self, field_name, tickers, start, end):
            raise KeyError("store closed")

    ctx = context(day=DAY, holdings=[Holding("AAA", 1)], market=Broken())
    with pytest.raises(StrategyCheckFailed) as e:
        run_session(Remembering(), ctx, None)
    assert (e.value.check, e.value.detail) == ("SESSION_ERROR", "KeyError: 'store closed'") and dict(ctx.state) == {}
    assert "total" in e.value.durations


def test_lookahead_at_the_price_read():
    leaky = Market({"close": panel()}, pd.Series(dtype=float), leak=True)
    e = failed(Remembering(), holdings=[Holding("AAA", 1)], market=leaky)
    assert e.check == "LOOKAHEAD" and e.detail.startswith("session: panel close")


def test_failure_carries_the_warnings():
    class Warns(Book):
        def exits(self, ctx):
            ctx.warn("SOMETHING_ODD")
            return ExitPlan()

    assert failed(Warns()).warnings == ("SOMETHING_ODD",)


def test_a_strategy_raising_an_unknown_check():
    class Picky(Minimal):
        def universe(self, ctx):
            raise StrategyCheckFailed("MY_CHECK", "too quiet")

    e = failed(Picky())
    assert (e.check, e.detail) == ("SECTION_ERROR", "universe: MY_CHECK: too quiet") and not e.checks[-1].passed


@pytest.mark.parametrize("plan, message", [
    (ExitPlan({"AAA": Exit("STOP", priority="1")}), "exits: AAA priority '1' is not a whole number"),
    (ExitPlan({"AAA": Exit("STOP", group=None)}), "exits: AAA group None is not text"),
])
def test_odd_exit_values(plan, message):
    e = failed(book(exit_plan=plan), holdings=[Holding("AAA", 10)])
    assert (e.check, e.detail) == ("SECTION_ERROR", message)


@pytest.mark.parametrize("target, check, message", [
    (Target("AAA", None, shares=1, stop=1.0), "SECTION_ERROR", "weights: AAA group None is not text"),
    (Target("AAA", "All", shares=1, stop=1.0, priority=1.5), "SECTION_ERROR", "weights: AAA priority 1.5 is not a whole number"),
    (Target("AAA", "All", weight=True, stop=1.0), "BAD_TARGET", "AAA: weight True is not 0 to 1"),
    (Target("AAA", "All", shares=1, stop=True), "MISSING_STOP", "AAA: a buy at 122.00 with stop True (needs a price above 0, below the close)"),
])
def test_odd_target_values(target, check, message):
    e = failed(book(targets=(target,)))
    assert (e.check, e.detail) == (check, message)


def test_numpy_stops_are_prices():
    d = run_session(book(targets=(Target("AAA", "All", shares=1, stop=np.float32(100.0)),)), context(day=DAY), None)
    assert d.orders[0].stop == 100.0 and isinstance(d.orders[0].stop, float)


def test_sections_see_the_days_universe_and_picks_and_report_facts():
    seen = {}

    class Looks(Minimal):
        def exits(self, ctx):
            seen.update(eligible=ctx.eligible, ranked=ctx.ranked)
            ctx.report("regime", "BULL")
            return ExitPlan()

    d = run_session(Looks(), context(day=DAY), None)
    assert set(seen["eligible"].members) == {"AAA", "BBB", "CCC"} and len(seen["ranked"].rows) == 3
    assert dict(d.facts) == {"regime": "BULL"}
    ctx = context(day=DAY)
    assert ctx.eligible is None and ctx.ranked is None and ctx.facts == {}
    with pytest.raises(ValueError, match="report: key must be text"):
        ctx.report("", 1)


def test_facts_reach_a_day_the_schedule_skips():
    class Skips(Minimal):
        def schedule(self, ctx):
            ctx.report("why", "holiday")
            return RunPlan(False, False, None)

    assert dict(run_session(Skips(), context(day=DAY), None).facts) == {"why": "holiday"}


def test_prices_since_a_day():
    ctx = context(day=DAY)
    assert ctx.prices(since="2026-01-28").index[0] == "2026-01-28"
    with pytest.raises(ValueError, match="give days or since"):
        ctx.prices(days=2, since="2026-01-28")


def test_scratch_carries_a_sections_work_to_a_later_section():
    class Shares(Minimal):
        def score(self, ctx, universe):
            ctx.scratch["seen"] = sorted(universe.members)
            return super().score(ctx, universe)

        def weights(self, ctx, ranked, exits):
            assert ctx.scratch["seen"] == ["AAA", "BBB", "CCC"]
            return super().weights(ctx, ranked, exits)

    assert run_session(Shares(), context(day=DAY), None).orders


def test_a_failed_day_keeps_what_was_reported():
    class Fails(Minimal):
        def schedule(self, ctx):
            ctx.report("regime", "BEAR")
            raise ValueError("boom")

    with pytest.raises(StrategyCheckFailed) as e:
        run_session(Fails(), context(day=DAY), None)
    assert e.value.facts == {"regime": "BEAR"}


def test_an_empty_universe_with_a_reason_still_runs_the_exits_and_weights():
    seen = {}

    class NoneToday(Minimal):
        def universe(self, ctx):
            return Universe({}, {"AAA": "short history"}, empty_reason="not enough history yet")

        def score(self, ctx, universe):
            raise AssertionError("not scored")

        def exits(self, ctx):
            seen["ranked"] = ctx.ranked
            return ExitPlan({"AAA": Exit("DROP")}, {"AAA": 90.0})

        def weights(self, ctx, ranked, exits):
            seen["weights"] = ranked
            return Targets((), cash_reason="nothing eligible")

    d = run_session(NoneToday(), context(day=DAY, holdings=[Holding("AAA", 5)]), None)
    assert seen["ranked"].rows == () and seen["weights"].rows == ()
    assert [(o.ticker, o.side, o.reason) for o in d.orders] == [("AAA", "SELL", "DROP")]
    assert any(c.code == "EMPTY_UNIVERSE" and c.passed and "not enough history yet" in c.detail for c in d.checks)


def test_an_empty_universe_without_a_reason_fails():
    class NoneToday(Minimal):
        def universe(self, ctx):
            return Universe({})

    with pytest.raises(StrategyCheckFailed) as e:
        run_session(NoneToday(), context(day=DAY), None)
    assert e.value.check == "EMPTY_UNIVERSE"


class AtClose(Minimal):
    def schedule(self, ctx):
        return RunPlan(True, True, ctx.day, "close")


@pytest.mark.parametrize("mode", ["live", "paper", "shadow"])
def test_orders_at_the_close_fail_a_daily_run(mode):
    e = failed(AtClose(), mode=mode)
    assert (e.check, e.detail) == ("CLOSE_NOT_LIVE", f"orders planned at the close of {DAY} in a {mode} run, which starts after the close")


class NextDay(Minimal):
    def schedule(self, ctx):
        from datetime import date

        return RunPlan(True, True, ctx.calendar.execution_date(date.fromisoformat(ctx.day)).isoformat())


def test_orders_at_the_close_run_in_a_backtest_and_the_next_open_passes_the_checks_in_a_daily_run():
    assert "CLOSE_NOT_LIVE" not in codes(run_session(AtClose(), context(day=DAY, mode="backtest")))
    d = run_session(NextDay(), context(day=DAY, mode="live"))
    assert next(c for c in d.checks if c.code == "CLOSE_NOT_LIVE").passed and next(c for c in d.checks if c.code == "EXECUTE_DAY").passed


class SameDay(Minimal):
    def schedule(self, ctx):
        return RunPlan(True, True, ctx.day)


@pytest.mark.parametrize("mode", ["live", "paper", "shadow"])
def test_orders_for_the_run_day_or_a_holiday_fail_a_daily_run(mode):
    e = failed(SameDay(), mode=mode)
    assert (e.check, e.detail) == ("EXECUTE_DAY", f"orders planned for {DAY}, which is not a trading day after the run day {DAY}")
    assert "EXECUTE_DAY" not in codes(run_session(SameDay(), context(day=DAY, mode="backtest")))  # a backtest fills as it plans


def _loop(m):
    m["l"].append(m["l"])


@pytest.mark.parametrize("change, shown", [
    (lambda m: m.update(TCS=np.int64(3)), "state.m.TCS: int64 is not plain JSON"),
    (lambda m: m["l"].append(date(2026, 12, 24)), "state.m.l[1]: date is not plain JSON"),
    (lambda m: m["l"].append(pd.Timestamp("2026-12-24")), "state.m.l[1]: Timestamp is not plain JSON"),
    (lambda m: m.update(s={1, 2}), "state.m.s: set is not plain JSON"),
    (lambda m: m.update(x=float("nan")), "state.m.x: nan is not a JSON number"),
    (lambda m: m.update({5: "x"}), "state.m: key 5 must be text"),
    (lambda m: m.update(n=10**5000), "state.m: Exceeds the limit"),
    (lambda m: m.update(t="\ud800"), "cannot be saved as text"),
    (_loop, "state.m: a value that contains itself"),
])  # fmt: skip
def test_memory_changed_in_place_to_what_cannot_be_saved_is_that_strategys_failed_day(change, shown):
    """D01: only an assignment to ctx.state checks its value, so a value put into a stored list or object passed the session and stopped
    the daily run at the save: exit 1, no signal file, and the risk manager's sells lost."""
    ctx = context()
    ctx.state["m"] = {"l": [1]}

    def score(self, ctx, universe):
        change(ctx.state["m"])
        return Minimal.score(self, ctx, universe)

    with pytest.raises(StrategyCheckFailed) as e:
        run_session(type("Forgets", (Minimal,), {"score": score})(), ctx, None)
    assert e.value.check == "SECTION_ERROR" and e.value.detail.startswith("memory (ctx.state): ") and shown in e.value.detail
    assert dict(ctx.state) == {"m": {"l": [1]}}  # as before the session


def test_a_plain_change_in_place_is_kept():
    ctx = context()
    ctx.state["m"] = {"l": [1]}

    def score(self, ctx, universe):
        ctx.state["m"]["l"].append(2)
        ctx.state["m"]["TCS"] = 3.5
        return Minimal.score(self, ctx, universe)

    run_session(type("Keeps", (Minimal,), {"score": score})(), ctx, None)
    assert dict(ctx.state) == {"m": {"l": [1, 2], "TCS": 3.5}}
