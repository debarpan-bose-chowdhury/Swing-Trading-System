import pytest

from strategy_sdk import Decision, Exit, ExitPlan, NoTradeBand, Ranked, RankRow, RunPlan, StrategyCheckFailed, Target, Universe


def test_universe_groups_sorted_and_frozen():
    u = Universe({"BBB": "Mid", "AAA": "Large", "CCC": "Mid"}, {"DDD": "too new"}, "test")
    assert u.groups() == {"Large": ["AAA"], "Mid": ["BBB", "CCC"]} and u.left_out["DDD"] == "too new"
    with pytest.raises(TypeError):
        u.members["EEE"] = "Small"


def test_ranked_picked():
    r = Ranked((RankRow("AAA", "All", 2.0, 1, "kept"), RankRow("BBB", "All", 1.0, 2, "new"), RankRow("CCC", "All", 0.5, 3, "out")))
    assert [x.ticker for x in r.picked()] == ["AAA", "BBB"]


def test_exit_and_target_details_frozen():
    plan = ExitPlan({"AAA": Exit("STOP", detail={"stop": 90.0})}, {"AAA": 90.0})
    t = Target("AAA", "All", weight=0.5, detail={"why": "top"})
    for frozen in (plan.sells, plan.stops, plan.sells["AAA"].detail, t.detail):
        with pytest.raises(TypeError):
            frozen["x"] = 1


def test_decision_frozen_maps():
    d = Decision(RunPlan(True, False, "2026-02-03"), stops={"AAA": 90.0}, durations={"score": 0.1})
    with pytest.raises(TypeError):
        d.stops["BBB"] = 1.0
    assert d.plan.execute_at == "open" and d.orders == ()


def test_check_failed_carries_code_and_detail():
    e = StrategyCheckFailed("MISSING_PRICE", "AAA on 2026-02-02")
    assert (e.check, e.detail, str(e)) == ("MISSING_PRICE", "AAA on 2026-02-02", "MISSING_PRICE: AAA on 2026-02-02")


def test_an_empty_reason_is_text_for_an_empty_universe_only():
    from strategy_sdk import Universe
    assert Universe({}, empty_reason="warming up").empty_reason == "warming up"
    with pytest.raises(ValueError, match="no stock in it"):
        Universe({"AAA": "All"}, empty_reason="x")
    with pytest.raises(ValueError, match="must be text"):
        Universe({}, empty_reason=1)


def test_a_band_that_is_no_number_is_refused():
    assert NoTradeBand(0.2, 0.01, 0).relative == 0.2
    for bad in (float("nan"), float("inf"), -0.1, "0.1", None, True):
        with pytest.raises(ValueError, match="NoTradeBand: floor_pct"):
            NoTradeBand(floor_pct=bad)
