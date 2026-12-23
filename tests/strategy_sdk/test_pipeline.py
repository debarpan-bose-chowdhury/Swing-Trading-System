"""Step 3: the session pipeline, its checks (one failing case each) and the trail."""

import math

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
from strategy_sdk.core.trace import FIELDS, Trail

from .helpers import DAYS, Holding, Market, Minimal, context, panel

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
    assert set(d.durations) == {"schedule", "universe", "score", "rank", "exits", "weights", "orders"}
    rows = {r["ticker"]: r for r in d.trail}
    assert rows["CCC"]["status"] == "out" and rows["AAA"]["order_side"] == "BUY" and rows["AAA"]["universe"] == "in"
    assert list(rows["AAA"]) == [f for f in FIELDS if f in rows["AAA"]]


def test_a_day_the_schedule_skips_returns_the_plan_alone():
    class Weekly(Minimal):
        def schedule(self, ctx):
            return RunPlan(False, False, None, reason="not today")

    d = run_session(Weekly(), context(day=DAY), None)
    assert d.plan.reason == "not today" and d.orders == () and d.trail == () and set(d.durations) == {"schedule"}


class DailyCheck(Minimal):
    """Runs daily, rebalances never: only the exits act."""

    calls: list = []

    def schedule(self, ctx):
        return RunPlan(True, False, ctx.day)

    def universe(self, ctx):
        raise AssertionError("not on a day without a rebalance")

    def exits(self, ctx):
        return ExitPlan({"AAA": Exit("STOP", group="Large")}, {"AAA": 100.0, "BBB": 110.0})


def test_a_day_without_rebalance_runs_only_the_exits():
    d = run_session(DailyCheck(), context(day=DAY, holdings=[Holding("AAA", 10), Holding("BBB", 5)]), None)
    assert [(o.ticker, o.side, o.qty, o.reason, o.group) for o in d.orders] == [("AAA", "SELL", 10, "STOP", "Large")]
    assert dict(d.stops) == {"BBB": 110.0}  # AAA is sold, so its stop goes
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


def test_no_trade_band_and_floor_drop_small_changes():
    hold = [Holding("AAA", 100), Holding("BBB", 100)]
    s = book(targets=(Target("AAA", "All", shares=101, stop=100.0), Target("BBB", "All", shares=150, stop=100.0),
                      Target("CCC", "All", shares=1, stop=100.0)), band=NoTradeBand(relative=0.05, floor_pct=0.002))
    d = run_session(s, context(day=DAY, holdings=hold), None)
    assert [(o.ticker, o.qty) for o in d.orders] == [("BBB", 50)]
    rows = {r["ticker"]: r for r in d.trail}
    assert rows["AAA"]["skipped"].startswith("below the floor") and rows["CCC"]["skipped"].startswith("below the floor")
    relative = book(targets=(Target("AAA", "All", shares=101, stop=100.0),), band=NoTradeBand(relative=0.05))
    d = run_session(relative, context(day=DAY, holdings=hold), None)
    assert d.orders == () and "no-trade band" in {r["ticker"]: r for r in d.trail}["AAA"]["skipped"]
    absolute = book(targets=(Target("AAA", "All", shares=110, stop=100.0),), band=NoTradeBand(absolute_pct=0.2))
    assert run_session(absolute, context(day=DAY, holdings=hold), None).orders == ()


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
        return RunPlan(True, False, ctx.day)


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


@pytest.mark.parametrize("section", ["schedule", "universe", "score", "rank", "exits", "weights"])
def test_a_section_that_raises(section):
    def boom(self, ctx, *args):
        raise RuntimeError("bad input")

    e = failed(type("Raises", (Minimal,), {section: boom})())
    assert e.check == "SECTION_ERROR" and e.detail == f"{section}: RuntimeError: bad input" and section in e.durations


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


def test_target_on_a_stock_the_exits_sell():
    s = book(exit_plan=ExitPlan({"AAA": Exit("STOP")}), targets=(Target("AAA", "All", shares=5, stop=1.0),))
    e = failed(s, holdings=[Holding("AAA", 10)])
    assert (e.check, e.detail) == ("BAD_TARGET", "AAA: a target of 5 shares and an exit (STOP) leaving 0")


def test_no_nav():
    e = failed(book(targets=(Target("AAA", "All", weight=0.5, stop=1.0),)), nav=0.0)
    assert e.check == "NO_NAV"


def test_missing_price():
    closes = panel()
    closes.loc[DAY, "BBB"] = np.nan
    e = failed(Quiet(), holdings=[Holding("BBB", 1)], market=Market({"close": closes}, pd.Series([1.0] * len(DAYS), index=DAYS)))
    assert (e.check, e.detail) == ("MISSING_PRICE", f"no close on {DAY} for BBB")


def test_missing_price_when_the_day_has_no_row():
    closes = panel().loc[:"2026-01-30"]
    e = failed(Quiet(), holdings=[Holding("BBB", 1)], market=Market({"close": closes}, pd.Series(dtype=float)))
    assert e.check == "MISSING_PRICE"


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
    assert (e.check, e.detail) == ("EMPTY_DECISION", "no orders and nothing held after a rebalance with stocks eligible")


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


def test_checks_refuse_unknown_codes_and_every_code_is_tested():
    with pytest.raises(ValueError, match="unknown check"):
        Checks().passed("MADE_UP")
    tested = {"DATA_NOT_READY", "SECTION_ERROR", "LOOKAHEAD", "SHORT_HISTORY", "EMPTY_UNIVERSE", "EMPTY_SCORE", "BAD_SCORE",
              "BAD_EXIT", "BAD_TARGET", "NO_NAV", "MISSING_PRICE", "MISSING_STOP", "EMPTY_DECISION"}
    assert tested == set(CODES)


def test_trail_keeps_plain_values():
    t = Trail()
    t.note("AAA", score=np.float64(1.23456789), held_qty=np.int64(5), price=float("nan"), rank_reason="x", stop=None)
    t.note("AAA", status="new")
    t.note("BBB", group=object())
    row = t.rows()[0]
    assert dict(row) == {"ticker": "AAA", "held_qty": 5, "price": None, "score": 1.234568, "status": "new", "rank_reason": "x",
                         "stop": None}
    assert isinstance(t.rows()[1]["group"], str) and "AAA" in t and t.group("ZZZ") == ""
    with pytest.raises(KeyError, match="unknown fields colour"):
        t.note("AAA", colour="red")


def test_decision_is_plain_json():
    import json

    d = run_session(Minimal(), context(day=DAY), None)
    json.dumps([dict(r) for r in d.trail])


def test_lookahead_refused_is_exported():
    assert issubclass(LookaheadRefused, Exception)


def test_missing_price_when_the_close_is_not_a_number():
    closes = panel().astype(object)
    closes.loc[DAY, "AAA"] = "halted"
    e = failed(Quiet(), holdings=[Holding("AAA", 1)], market=Market({"close": closes}, pd.Series(dtype=float)))
    assert (e.check, e.detail) == ("MISSING_PRICE", f"no close on {DAY} for AAA")
