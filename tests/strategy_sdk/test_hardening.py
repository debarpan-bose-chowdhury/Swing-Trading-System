"""Cases from the step 1 review: the context cannot be moved past its day, settings and results survive copy and pickle, sections
must be methods with the right arguments, the result types refuse values that break their rules, and state keeps plain JSON."""

import copy
import dataclasses
import pickle

import pandas as pd
import pytest

from strategy_sdk import (
    Decision,
    Exit,
    ExitPlan,
    LookaheadRefused,
    Order,
    Param,
    Ranked,
    RankRow,
    RunPlan,
    Settings,
    SettingsInvalid,
    StateInvalid,
    StrategyInvalid,
    StrategyState,
    Target,
    Targets,
    Universe,
)

from .helpers import DAYS, Calendar, Market, Minimal, context, panel

# --- the context stays on its day -------------------------------------------------------------------------------------------


def test_context_is_frozen():
    ctx = context()
    for name, value in (("day", "2026-03-31"), ("holdings", ()), ("nav", 1.0), ("cash", 1.0)):
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(ctx, name, value)
    with pytest.raises(AttributeError):
        ctx.plan = RunPlan(True, True, ctx.day)


def test_context_has_no_public_market_port():
    assert not hasattr(context(), "market")


def test_universe_asks_the_market_for_the_day():
    seen = {}

    class Spy(Market):
        def universe(self, kind, rules, day):
            seen.update(kind=kind, rules=rules, day=day)
            return {"Large": ["BBB", "AAA"]}

    ctx = context(day="2026-02-10", market=Spy({"close": panel()}, pd.Series([1.0] * len(DAYS), index=DAYS)))
    assert ctx.universe("nifty", {"top": 2}) == {"Large": ["AAA", "BBB"]}
    assert seen == {"kind": "nifty", "rules": {"top": 2}, "day": "2026-02-10"}


def test_cut_reads_timestamps_and_allows_the_day_itself():
    stamps = pd.DatetimeIndex(pd.to_datetime(DAYS))
    market = Market({"close": panel().set_axis(stamps)}, pd.Series([1.0] * len(DAYS), index=stamps))
    ctx = context(day="2026-02-02", market=market)
    assert len(ctx.prices()) == DAYS.index("2026-02-02") + 1
    leaky = Market({"close": panel().set_axis(stamps)}, pd.Series([1.0] * len(DAYS), index=stamps), leak=True)
    with pytest.raises(LookaheadRefused):
        context(day="2026-02-02", market=leaky).prices()


def test_days_must_be_whole_and_sessions_are_cached():
    calls = []

    class Counting(Calendar):
        def sessions_between(self, after, through):
            calls.append(through)
            return super().sessions_between(after, through)

    ctx = context()
    object.__setattr__(ctx, "_calendar", Counting())
    for bad in (0, -1, 1.5, True):
        with pytest.raises(ValueError, match="days must be a whole number"):
            ctx.prices(days=bad)
    ctx.prices(days=3)
    ctx.index("nifty", days=3)
    assert len(calls) == 1 and ctx.calendar is not None


def test_section_answers_are_recorded_for_later_sections():
    ctx = context()
    plan = RunPlan(True, True, ctx.day)
    ctx._record("plan", plan)
    ctx._record("exits", ExitPlan())
    assert ctx.plan is plan and ctx.exits_plan == ExitPlan()


# --- settings ---------------------------------------------------------------------------------------------------------------


def test_settings_copy_and_pickle():
    s = Settings.build({"a": Param.int(1, 5, default=2)}, {"a": 3}, where="t")
    for twin in (copy.copy(s), copy.deepcopy(s), pickle.loads(pickle.dumps(s))):
        assert twin == s and twin.a == 3
    with pytest.raises(AttributeError):
        del s.a
    with pytest.raises(AttributeError):
        s._missing  # noqa: B018 - reading a private name must not recurse


def test_float_default_stored_as_float():
    p = Param.float(0, 10, default=1)
    assert isinstance(p.default, float) and p.default == 1.0


def test_float_grid_relative_and_snapped():
    big = Param.float(1e9, 2e9, step=0.1, default=1e9)
    assert big.check("x", 1e9 + 0.3) == pytest.approx(1e9 + 0.3)
    p = Param.float(0.0, 1.0, step=0.1, default=0.0)
    assert p.check("x", 0.1 + 0.2) == 0.3
    with pytest.raises(SettingsInvalid, match="off the grid"):
        p.check("x", 0.35)


def test_float_grid_high_off_grid_is_reachable_up_to_last_point():
    p = Param.float(0.0, 1.0, step=0.3, default=0.0)
    assert p.grid()[-1] == pytest.approx(0.9)


def test_choice_options_must_be_plain_scalars():
    with pytest.raises(SettingsInvalid, match="options must be text, numbers or bools"):
        Param.choice([None, "a"], default="a")
    with pytest.raises(SettingsInvalid, match="options must be text, numbers or bools"):
        Param.choice([object(), "a"], default="a")


def test_empty_params_gives_empty_settings():
    class NoSettings(Minimal):
        name = "no_settings"
        params = {}

        def score(self, ctx, universe):
            return pd.Series(dtype=float)

    assert dict(NoSettings().p) == {}


# --- sections must be methods with the right arguments ----------------------------------------------------------------------


def test_section_set_to_a_value_refused():
    class Broken(Minimal):
        exits = None

    with pytest.raises(StrategyInvalid, match="section exits must be a method"):
        Broken()


def test_section_with_wrong_arguments_refused():
    class Broken(Minimal):
        def score(self, ctx):
            return pd.Series(dtype=float)

        def weights(self, ctx, ranked, exits, extra):
            return Targets(())

    with pytest.raises(StrategyInvalid) as e:
        Broken()
    assert "section score must take 2 arguments after self (got 1)" in str(e.value)
    assert "section weights must take 3 arguments after self (got 4)" in str(e.value)


def test_section_with_defaults_or_star_args_accepted():
    class Flexible(Minimal):
        def score(self, ctx, universe, extra=None):
            return super().score(ctx, universe)

        def rank(self, *args):
            return super().rank(*args)

    Flexible()


def test_setting_named_like_a_settings_method_refused():
    class Shadowed(Minimal):
        params = {"items": Param.int(1, 5, default=2)}

    with pytest.raises(StrategyInvalid, match="setting name 'items' is taken"):
        Shadowed()


# --- result types refuse broken values --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "build, message",
    [
        (lambda: RunPlan(False, True, None), "cannot rebalance"),
        (lambda: RunPlan(True, False, "2026-02-02", execute_at="noon"), "execute_at"),
        (lambda: RunPlan(True, False, None), "needs execute_on"),
        (lambda: RunPlan(1, False, "2026-02-02"), "true or false"),
        (lambda: Target("AAA", "All"), "not both or neither"),
        (lambda: Target("AAA", "All", weight=0.5, shares=3), "not both or neither"),
        (lambda: Target("AAA", "All", shares=-1), "shares must be a whole number"),
        (lambda: Target("AAA", "All", shares=1.5), "shares must be a whole number"),
        (lambda: RankRow("AAA", "All", 1.0, 1, "maybe"), "status must be one of"),
        (lambda: RankRow("AAA", "All", 1.0, 0, "new"), "rank must be a whole number"),
        (lambda: Exit("STOP", qty=0), "qty must be a whole number"),
        (lambda: Exit(""), "a reason is required"),
        (lambda: Order("AAA", "All", "HOLD", 1, "x"), "side must be BUY or SELL"),
        (lambda: Order("AAA", "All", "BUY", 0, "x"), "qty must be a whole number"),
        (lambda: Order("AAA", "All", "BUY", True, "x"), "qty must be a whole number"),
        (lambda: Universe({"AAA": "All"}, {"AAA": "too new"}), "both in and left out"),
        (lambda: Targets((Target("AAA", "All", weight=0.5), Target("AAA", "All", weight=0.5))), "more than once"),
    ],
)
def test_types_refuse_broken_values(build, message):
    with pytest.raises(ValueError, match=message):
        build()


def test_lists_become_tuples():
    rows = [RankRow("AAA", "All", 1.0, 1, "new")]
    assert isinstance(Ranked(rows).rows, tuple)
    assert isinstance(Targets([Target("AAA", "All", weight=1.0)]).items, tuple)


def test_results_survive_pickle():
    plan = RunPlan(True, True, "2026-02-02")
    values = [
        plan,
        Universe({"AAA": "All"}, {"BBB": "new"}, "t"),
        ExitPlan({"AAA": Exit("STOP", detail={"stop": 9.0})}, {"AAA": 9.0}),
        Target("AAA", "All", weight=0.5, detail={"why": "top"}),
        Decision(plan, (Order("AAA", "All", "BUY", 1, "new"),), {"AAA": 9.0}, ({"ticker": "AAA"},), durations={"score": 0.1}),
    ]
    for v in values:
        assert pickle.loads(pickle.dumps(v)) == v


def test_a_real_trail_and_a_failed_check_survive_pickle():
    from strategy_sdk import StrategyCheckFailed
    from strategy_sdk.core.trace import Trail

    trail = Trail()
    trail.note("AAA", group="All", score=0.5)
    rows = trail.rows()
    assert pickle.loads(pickle.dumps(rows)) == rows == ({"ticker": "AAA", "group": "All", "score": 0.5},)
    e = StrategyCheckFailed("EMPTY_UNIVERSE", "no stock", trail=rows, warnings=("W",), facts={"regime": {"active": "BULL"}})
    back = pickle.loads(pickle.dumps(e))
    assert (back.check, back.detail, back.trail, back.warnings, back.facts, str(back)) == (
        "EMPTY_UNIVERSE", "no stock", rows, ("W",), {"regime": {"active": "BULL"}}, "EMPTY_UNIVERSE: no stock")


# --- state keeps plain JSON -------------------------------------------------------------------------------------------------


def test_state_detaches_and_normalises_values():
    st = StrategyState()
    held = [1, (2, 3)]
    st["a"] = held
    held.append(4)
    assert st["a"] == [1, [2, 3]]


def test_state_changed_in_place_refused_on_save():
    st = StrategyState()
    st["a"] = []
    st["a"].append({1})
    with pytest.raises(StateInvalid, match="not plain JSON"):
        st.to_json()


def test_state_refuses_self_containing_value():
    loop: list = []
    loop.append(loop)
    with pytest.raises(StateInvalid):
        StrategyState()["a"] = loop


def test_state_iterates_like_a_dict():
    st = StrategyState()
    st["b"], st["a"] = 1, 2
    assert list(st) == ["b", "a"] and len(st) == 2
