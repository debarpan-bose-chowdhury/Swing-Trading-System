import pandas as pd
import pytest

from strategy_sdk import RunPlan, StrategyCheckFailed, api
from strategy_sdk.runner import SessionRunner

from .helpers import DAYS, Calendar, Holding, Market, Minimal, panel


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
    assert runner.plan(ctx) == RunPlan(True, True, DAYS[-1]) and runner.plan(ctx).ready
    with pytest.raises(TypeError, match="not RunPlan"):
        SessionRunner(Bad(), "p").plan(ctx)
    with pytest.raises(ValueError, match="ready must be"):
        RunPlan(True, True, DAYS[-1], ready=1)
