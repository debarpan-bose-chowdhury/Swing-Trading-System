"""Goals: the registry, directions, plateau tolerances, caps and scoring; the ports' result type."""

import math
import pickle

import numpy as np
import pandas as pd

from hpo.core.objectives import CAP_KEYS, DEFAULT_CAPS, DEFAULT_GOAL, GOALS, METRIC_KEYS, score
from hpo.core.ports import TrialResult


def test_goal_registry():
    assert set(GOALS) == {
        "windows.medianExcess",
        "windows.share",
        "postTax.cagr",
        "postTax.sharpe",
        "postTax.sortino",
        "postTax.calmar",
        "postTax.maxDrawdown",
        "postTax.ulcerIndex",
    }
    assert DEFAULT_GOAL == "windows.medianExcess"
    assert GOALS["postTax.ulcerIndex"].maximise is False
    assert all(goal.maximise for name, goal in GOALS.items() if name != "postTax.ulcerIndex")
    assert all(goal.name == name == goal.key for name, goal in GOALS.items())
    assert score(GOALS["postTax.ulcerIndex"], {"postTax.ulcerIndex": 0.1}, {}) == (-0.1, True)


def test_goal_tolerances():
    expected = {
        "windows.medianExcess": 0.01,
        "postTax.cagr": 0.01,
        "postTax.sharpe": 0.1,
        "postTax.sortino": 0.1,
        "postTax.calmar": 0.1,
        "windows.share": 0.1,
        "postTax.maxDrawdown": 0.02,
        "postTax.ulcerIndex": 0.02,
    }
    assert {name: goal.tolerance for name, goal in GOALS.items()} == expected


def test_score_maximised_goal():
    assert score(GOALS["postTax.cagr"], {"postTax.cagr": 0.12}, {}) == (0.12, True)


def test_caps():
    goal = GOALS[DEFAULT_GOAL]
    metrics = {"windows.medianExcess": 0.03, "postTax.maxDrawdown": -0.4}
    assert score(goal, metrics, {"postTax.maxDrawdown": {"min": -0.35}}) == (-math.inf, False)
    assert score(goal, metrics, {"postTax.maxDrawdown": {"min": -0.45}}) == (0.03, True)
    assert score(goal, metrics, {"postTax.maxDrawdown": {"min": -0.4, "max": -0.4}}) == (0.03, True)
    assert score(goal, metrics, {"postTax.maxDrawdown": {"max": -0.45}}) == (-math.inf, False)


def test_missing_metric_is_infeasible():
    goal = GOALS["postTax.sharpe"]
    assert score(goal, {}, {}) == (-math.inf, False)
    assert score(goal, {"postTax.sharpe": None}, {}) == (-math.inf, False)
    assert score(goal, {"postTax.sharpe": float("nan")}, {}) == (-math.inf, False)
    capped = {"postTax.maxDrawdown": {"min": -0.35}}
    assert score(goal, {"postTax.sharpe": 1.0}, capped) == (-math.inf, False)
    assert score(goal, {"postTax.sharpe": 1.0, "postTax.maxDrawdown": None}, capped) == (-math.inf, False)
    assert score(goal, {"postTax.sharpe": 1.0, "postTax.maxDrawdown": float("nan")}, capped) == (-math.inf, False)


def test_trial_result_pickles():
    returns = pd.Series([0.01, -0.005], index=["2020-01-01", "2020-01-02"])
    result = TrialResult(returns, {"postTax.cagr": 0.1, "postTax.sharpe": None}, 12, "abc", 252, {"code": "sha"})
    back = pickle.loads(pickle.dumps(result))
    pd.testing.assert_series_equal(back.returns, returns)
    assert (back.metrics, back.trades, back.try_key, back.lookback_sessions, back.manifest) == (
        result.metrics,
        12,
        "abc",
        252,
        {"code": "sha"},
    )


def test_numpy_nan_is_missing():
    goal = GOALS["postTax.sharpe"]
    assert score(goal, {"postTax.sharpe": np.float32("nan")}, {}) == (-math.inf, False)
    assert score(goal, {"postTax.sharpe": np.float32(1.5)}, {}) == (1.5, True)


def test_shown_gives_a_score_back_in_the_goals_own_units():
    assert GOALS["postTax.ulcerIndex"].shown(-0.05) == 0.05
    assert GOALS["windows.medianExcess"].shown(0.031) == 0.031
    shown = GOALS["postTax.ulcerIndex"].shown(0.0)
    assert shown == 0.0 and math.copysign(1.0, shown) == 1.0
    value, _ = score(GOALS["postTax.ulcerIndex"], {"postTax.ulcerIndex": 0.07}, {})
    assert GOALS["postTax.ulcerIndex"].shown(value) == 0.07


def test_default_caps_catch_a_run_stuck_in_cash():
    goal = GOALS[DEFAULT_GOAL]
    assert DEFAULT_CAPS == {"exposure.investedShare": {"min": 0.2}, "exposure.longestCashSessions": {"max": 252}}
    invested = {"windows.medianExcess": 0.02, "exposure.investedShare": 0.8, "exposure.longestCashSessions": 30}
    assert score(goal, invested, DEFAULT_CAPS) == (0.02, True)
    assert score(goal, invested | {"exposure.longestCashSessions": 300}, DEFAULT_CAPS) == (-math.inf, False)
    assert score(goal, invested | {"exposure.investedShare": 0.1}, DEFAULT_CAPS) == (-math.inf, False)
    assert score(goal, {"windows.medianExcess": 0.02}, DEFAULT_CAPS) == (-math.inf, False)


def test_exposure_metrics_are_cap_keys_not_goals():
    assert {"exposure.investedShare", "exposure.longestCashSessions"} <= CAP_KEYS
    assert METRIC_KEYS <= CAP_KEYS
    assert not {"exposure.investedShare", "exposure.longestCashSessions"} & set(GOALS)
