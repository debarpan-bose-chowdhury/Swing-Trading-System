"""The four overfitting checks: PBO by CSCV is about one half on pure noise and near zero with one skilled try, the deflated
Sharpe matches a hand-computed value and falls as the lifetime try count grows, retention compares test to train CAGR over
rolling folds with the purge left out, the plateau share counts neighbours within the tolerance, and the gate names every
check with its value, limit and reason."""

import itertools
import math
import time
from statistics import NormalDist

import numpy as np
import pandas as pd
import pytest

from evaluator import api
from evaluator.core.overfitting import deflated_sharpe, pbo, plateau, retention

CHECKS = {"pbo", "deflatedSharpe", "retention", "plateau"}


def _noise(rows=2048, columns=64, seed=1):
    return pd.DataFrame(np.random.default_rng(seed).normal(0.0, 0.01, (rows, columns)))


def test_pbo_noise_near_half():
    """PBO on pure noise averages one half but spreads widely by seed (about 0.48, sd 0.17, over 300 seeds)."""
    started = time.perf_counter()
    value = pbo(_noise())
    assert time.perf_counter() - started < 5.0
    assert 0.3 <= value <= 0.7


def test_pbo_skill_low():
    matrix = _noise()
    matrix[5] += 0.002
    assert pbo(matrix) <= 0.05


def _brute_force_pbo(matrix: pd.DataFrame, blocks: int) -> float:
    values = matrix.to_numpy()
    size = len(values) // blocks
    values = values[len(values) - size * blocks :]
    rows = np.arange(blocks * size).reshape(blocks, size)
    overfit = []
    for chosen in itertools.combinations(range(blocks), blocks // 2):
        inside = values[np.concatenate([rows[b] for b in chosen])]
        outside = values[np.concatenate([rows[b] for b in range(blocks) if b not in chosen])]
        best = (inside.mean(axis=0) / inside.std(axis=0, ddof=1)).argmax()
        out_sharpe = outside.mean(axis=0) / outside.std(axis=0, ddof=1)
        share = ((out_sharpe < out_sharpe[best]).sum() + 1) / (values.shape[1] + 1)
        overfit.append(math.log(share / (1 - share)) <= 0)
    return float(np.mean(overfit))


@pytest.mark.parametrize("blocks", [8, 16])
def test_pbo_matches_brute_force(blocks):
    matrix = pd.DataFrame(np.random.default_rng(4).normal(0.0002, 0.01, (203, 7)))
    assert pbo(matrix, blocks=blocks) == pytest.approx(_brute_force_pbo(matrix, blocks), abs=1e-12)


def test_pbo_drops_remainder_rows_at_the_start():
    matrix = _noise(rows=2048 + 7, columns=8)
    assert pbo(matrix) == pbo(matrix.iloc[7:])
    assert pbo(matrix) != pbo(matrix.iloc[:2048])


@pytest.mark.parametrize(("rows", "columns", "needs"), [(31, 4, "32"), (2048, 1, "2 tries")])
def test_pbo_needs_rows_and_columns(rows, columns, needs):
    with pytest.raises(ValueError, match=needs):
        pbo(_noise(rows, columns))


def _sharpe_point_one():
    """1000 returns with per-period Sharpe 0.1 (sample std), skew 0 and kurtosis 3: 100 each of +-1 and +-phi, 600 zeros,
    scaled by 1% and shifted by the mean (x = phi**2 solves x**2 - 3x + 1 = 0, which makes the kurtosis exactly 3)."""
    phi = (1 + math.sqrt(5)) / 2
    base = 0.01 * np.array([1.0] * 100 + [-1.0] * 100 + [phi] * 100 + [-phi] * 100 + [0.0] * 600)
    return pd.Series(base + 0.1 * base.std(ddof=1))


def test_dsr_known_value():
    returns = _sharpe_point_one()
    expected = NormalDist().cdf(0.1 * math.sqrt(999) / math.sqrt(1 + 0.5 * 0.01))
    assert deflated_sharpe(returns, [0.05, 0.1], 1) == pytest.approx(expected, abs=1e-9)


def test_dsr_falls_with_n():
    returns = _sharpe_point_one()
    sharpes = [0.0, 0.02, 0.05, 0.1]
    values = [deflated_sharpe(returns, sharpes, n) for n in (1, 10, 100, 1000)]
    assert values == sorted(values, reverse=True)
    assert values[0] > values[-1]


def test_dsr_refuses_flat_returns():
    with pytest.raises(ValueError, match="the best try's returns are flat"):
        deflated_sharpe(pd.Series([0.001] * 100), [0.1, 0.2], 5)


def _daily(rate: float, sessions: int) -> list[float]:
    return [(1 + rate) ** (1 / 252) - 1] * sessions


def test_retention_known():
    returns = pd.Series(_daily(0.10, 5 * 252) + [-0.5] * 21 + _daily(0.05, 252))
    assert retention(returns, purge_sessions=21) == pytest.approx(0.5, rel=1e-9)


def test_retention_rolls_folds():
    years = [0.10, 0.10, 0.10, 0.10, 0.10, 0.05, 0.05]
    returns = pd.Series([r for rate in years for r in _daily(rate, 252)])
    train = [(1.10**5) ** (1 / 5) - 1, (1.10**4 * 1.05) ** (1 / 5) - 1]
    assert retention(returns, purge_sessions=0) == pytest.approx(0.05 / (sum(train) / 2), rel=1e-9)


def test_retention_negative_train():
    returns = pd.Series(_daily(-0.10, 5 * 252) + _daily(0.05, 252))
    with pytest.raises(ValueError, match="^train CAGR not positive$"):
        retention(returns, purge_sessions=0)


def test_retention_no_fold_fits():
    with pytest.raises(ValueError, match="^no 5-year train and 1-year test fold fits in 1512 days of returns with a purge of 1$"):
        retention(pd.Series(_daily(0.10, 6 * 252)), purge_sessions=1)


def test_plateau_share():
    assert plateau(1.0, [0.995, 0.99, 0.98, 1.2, None, -math.inf], tolerance=0.01) == pytest.approx(3 / 6)
    with pytest.raises(ValueError, match="^the best setting has no neighbours one grid step away$"):
        plateau(1.0, [], tolerance=0.01)


def _judge(**changes):
    inputs = {
        "matrix": _noise(columns=8),
        "best_returns": _sharpe_point_one(),
        "n": 1,
        "purge_sessions": 0,
        "best_value": 1.0,
        "neighbour_values": [1.0, 0.995],
        "tolerance": 0.01,
    }
    return api.overfitting(api.settings({})).judge(**(inputs | changes))


def test_gate_names_every_check():
    result = _judge()
    assert set(result.checks) == CHECKS
    for check in result.checks.values():
        assert set(check) == {"value", "limit", "rule", "label", "passed", "reason"}
    assert result.checks["plateau"] == {"value": 1.0, "limit": 0.8, "rule": "at least", "label": "plateau share", "passed": True, "reason": None}
    assert {name: check["rule"] for name, check in result.checks.items()} == {
        "pbo": "at most", "deflatedSharpe": "at least", "retention": "at least", "plateau": "at least"}
    assert result.checks["pbo"]["limit"] == 0.2 and result.checks["deflatedSharpe"]["limit"] == 0.95
    assert result.passed is False


def test_gate_check_that_cannot_be_computed_fails_with_reason():
    result = _judge(matrix=_noise(rows=20, columns=8), neighbour_values=[])
    assert result.checks["pbo"]["passed"] is False and "32" in result.checks["pbo"]["reason"]
    assert result.checks["plateau"]["value"] is None and "neighbours" in result.checks["plateau"]["reason"]
    retention_check = result.checks["retention"]
    assert retention_check["value"] is None and "fold" in retention_check["reason"]


def test_gate_retention_reason_train_not_positive():
    returns = pd.Series(_daily(-0.10, 5 * 252) + _daily(0.05, 252))
    check = _judge(best_returns=returns).checks["retention"]
    assert (check["value"], check["passed"], check["reason"]) == (None, False, "train CAGR not positive")


def test_gate_passes_when_all_four_pass():
    matrix = _noise(columns=8)
    matrix[3] += 0.003
    best = pd.Series(np.random.default_rng(1).normal(0.003, 0.01, 7 * 252))
    result = _judge(matrix=matrix, best_returns=best)
    assert all(check["passed"] for check in result.checks.values()), result.checks
    assert result.passed is True


def test_the_checks_refuse_inputs_they_cant_judge():
    """Each check names what it needs rather than give a number from too little data."""
    from evaluator.core.overfitting import sharpe

    one = pd.Series([0.01])
    with pytest.raises(ValueError, match=r"a Sharpe ratio needs at least 2 days of returns \(got 1\)"):
        sharpe(one)
    matrix = pd.DataFrame(np.random.default_rng(1).normal(size=(64, 4)))
    with pytest.raises(ValueError, match=r"PBO needs an even number of blocks \(got 3\)"):
        pbo(matrix, blocks=3)
    returns = pd.Series(np.random.default_rng(2).normal(0.001, 0.01, 300))
    with pytest.raises(ValueError, match=r"needs at least 1 lifetime try \(got 0\)"):
        deflated_sharpe(returns, [1.0], 0)
    with pytest.raises(ValueError, match=r"needs at least 2 days of returns \(got 1\)"):
        deflated_sharpe(one, [1.0], 3)
