import pandas as pd
import pytest

from strategy_sdk import RunPlan, StrategyCheckFailed, api
from strategy_sdk.runner import SessionRunner

from .helpers import DAYS, Calendar, Holding, Market, Minimal, next_session, panel


def market():
    return Market({"close": panel()}, pd.Series([1.0] * len(DAYS), index=DAYS))


class Remembers(Minimal):
    def exits(self, ctx):
        ctx.state["days"] = ctx.state.get("days", 0) + 1
        return super().exits(ctx)


def test_the_runner_keeps_the_memory_across_sessions():
    runner = api.backtest_runner(Remembers())
    assert isinstance(runner, SessionRunner) and runner.mode == "backtest" and runner.portfolio == "backtest"
    for day in DAYS[-3:]:
        ctx = runner.context(day, Calendar(), market(), [Holding("AAA", 1)], 1e5, 1e5, None, lambda side, v: 0.0, {"k": 1})
        assert ctx.extras["k"] == 1 and ctx.charge("BUY", 10) == 0.0
        runner.session(ctx)
    assert runner.state["days"] == 3


def test_a_failed_session_leaves_the_memory_as_it_was():
    class Fails(Remembers):
        def weights(self, ctx, ranked, exits):
            raise ValueError("no")

    runner = SessionRunner(Fails(), "p", state={"days": 5})
    with pytest.raises(StrategyCheckFailed):
        runner.session(runner.context(DAYS[-1], Calendar(), market(), [], 1e5, 1e5))
    assert dict(runner.state) == {"days": 5}


def test_plan_asks_the_schedule_alone():

    class Bad(Minimal):
        def schedule(self, ctx):
            return "yes"

    runner = SessionRunner(Minimal(), "p")
    ctx = runner.context(DAYS[-1], Calendar(), market(), [], 1e5, 1e5)
    assert runner.plan(ctx) == RunPlan(True, True, next_session(ctx)) and runner.plan(ctx).ready
    with pytest.raises(TypeError, match="not RunPlan"):
        SessionRunner(Bad(), "p").plan(ctx)
    with pytest.raises(ValueError, match="ready must be"):
        RunPlan(True, True, DAYS[-1], ready=1)


def test_plan_never_changes_the_kept_memory():
    class Writes(Minimal):
        def schedule(self, ctx):
            ctx.state["asked"] = True
            return super().schedule(ctx)

    runner = SessionRunner(Writes(), "p", state={"days": 2})
    ctx = runner.context(DAYS[-1], Calendar(), market(), [], 1e5, 1e5)
    assert runner.plan(ctx).runs
    assert dict(runner.state) == {"days": 2} and dict(ctx.state) == {"days": 2}


def test_history_sessions_defaults_to_the_warm_up_and_is_checked():
    assert api.history_sessions(Minimal()) == Minimal.warmup_days

    class Longer(Minimal):
        def history_sessions(self):
            return self.warmup_days + 40

    assert api.history_sessions(Longer()) == Minimal.warmup_days + 40
    for bad in (Minimal.warmup_days - 1, 0, 2.5, True, None, 10**6):
        class Bad(Minimal):
            def history_sessions(self, bad=bad):
                return bad

        with pytest.raises(api.StrategyInvalid, match="history_sessions"):
            api.history_sessions(Bad())
