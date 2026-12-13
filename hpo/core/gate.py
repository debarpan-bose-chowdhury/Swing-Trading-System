"""The four overfitting checks and the gate that judges them: the probability of backtest overfitting by combinatorially
symmetric cross-validation (Bailey et al. 2017), the deflated Sharpe ratio (Bailey and Lopez de Prado 2014), out-of-sample
to in-sample CAGR retention over rolling folds with a purge, and the plateau share of the best setting's neighbours. Sharpe
ratios are per period (mean over sample standard deviation); skew and kurtosis are population moments, kurtosis not
excess."""

import itertools
import math
from dataclasses import dataclass, field
from statistics import NormalDist

import numpy as np
import pandas as pd

_EULER_GAMMA = 0.5772156649
_FLAT = 1e-12
_SLACK = 1e-12
_TRAIN_YEARS, _TEST_YEARS, _STEP_YEARS, _DAYS = 5, 1, 1, 252
CHECK_LABELS = {"pbo": "PBO", "deflatedSharpe": "deflated Sharpe", "retention": "retention", "plateau": "plateau share"}


def _sharpe(sums: np.ndarray, squares: np.ndarray, n: int) -> np.ndarray:
    """Per-period Sharpe from sums and sums of squares over n periods; 0 where the returns are flat."""
    mean = sums / n
    variance = np.maximum(squares - n * mean**2, 0.0) / (n - 1)
    flat = variance <= _FLAT * np.maximum(squares / n, _FLAT)
    return np.where(flat, 0.0, mean / np.sqrt(np.where(flat, 1.0, variance)))


def sharpe(returns: pd.Series) -> float:
    """The per-period Sharpe of one series (NaN days dropped)."""
    values = pd.Series(returns).dropna().to_numpy(dtype=float)
    if len(values) < 2:
        raise ValueError(f"a Sharpe ratio needs at least 2 days of returns (got {len(values)})")
    return float(_sharpe(values.sum(), (values**2).sum(), len(values)))


def pbo(matrix: pd.DataFrame, blocks: int = 16) -> float:
    """The share of in-sample/out-of-sample splits in which the in-sample best try ranks in the bottom half out of sample.
    Rows with a missing value are dropped; the rows left over after equal blocks are dropped from the start."""
    values = pd.DataFrame(matrix).dropna().to_numpy(dtype=float)
    rows, columns = values.shape
    if blocks < 2 or blocks % 2:
        raise ValueError(f"PBO needs an even number of blocks (got {blocks})")
    if columns < 2:
        raise ValueError(f"PBO needs at least 2 tries (got {columns})")
    if rows < 2 * blocks:
        raise ValueError(f"PBO needs at least {2 * blocks} days of returns (got {rows})")
    size = rows // blocks
    cut = values[rows - size * blocks :].reshape(blocks, size, columns)
    sums, squares = cut.sum(axis=1), (cut**2).sum(axis=1)
    chosen = np.array(list(itertools.combinations(range(blocks), blocks // 2)))
    inside = np.zeros((len(chosen), blocks))
    inside[np.arange(len(chosen))[:, None], chosen] = 1.0
    half = size * blocks // 2
    in_sample = _sharpe(inside @ sums, inside @ squares, half)
    out_sample = _sharpe((1.0 - inside) @ sums, (1.0 - inside) @ squares, half)
    picked = out_sample[np.arange(len(chosen)), in_sample.argmax(axis=1)][:, None]
    rank = (out_sample < picked).sum(axis=1) + ((out_sample == picked).sum(axis=1) + 1) / 2
    share = rank / (columns + 1)
    return float((np.log(share / (1.0 - share)) <= 0).mean())


def _expected_max_sharpe(sharpes: list[float], n: int) -> float:
    if n <= 1 or len(sharpes) < 2:
        return 0.0
    normal = NormalDist()
    spread = math.sqrt(float(np.var(np.asarray(sharpes, dtype=float), ddof=1)))
    return spread * ((1 - _EULER_GAMMA) * normal.inv_cdf(1 - 1 / n) + _EULER_GAMMA * normal.inv_cdf(1 - 1 / (n * math.e)))


def deflated_sharpe(best: pd.Series, sharpes: list[float], n: int) -> float:
    """The probability that the best try's true Sharpe beats the best of n tries with Sharpes spread like `sharpes`."""
    if n < 1:
        raise ValueError(f"the deflated Sharpe needs at least 1 lifetime try (got {n})")
    values = pd.Series(best).dropna().to_numpy(dtype=float)
    periods = len(values)
    if periods < 2:
        raise ValueError(f"the deflated Sharpe needs at least 2 days of returns (got {periods})")
    deviations = values - values.mean()
    second = float((deviations**2).mean())
    if second <= _FLAT * max(float((values**2).mean()), _FLAT):
        raise ValueError("the best try's returns are flat, so its Sharpe ratio is undefined")
    ratio = sharpe(pd.Series(values))
    skew = float((deviations**3).mean()) / second**1.5
    kurtosis = float((deviations**4).mean()) / second**2
    spread = 1 - skew * ratio + (kurtosis - 1) / 4 * ratio**2
    if spread <= 0:
        raise ValueError("the best try's skew and kurtosis leave the deflated Sharpe undefined")
    return NormalDist().cdf((ratio - _expected_max_sharpe(sharpes, n)) * math.sqrt(periods - 1) / math.sqrt(spread))


def _folds(sessions: int, purge: int, train: int, test: int, step: int) -> list[tuple[int, int, int, int]]:
    """(train start, train end, test start, test end) row bounds of every fold that fits."""
    folds, start = [], 0
    while start + train + purge + test <= sessions:
        folds.append((start, start + train, start + train + purge, start + train + purge + test))
        start += step
    return folds


def _cagr(values: np.ndarray, days: int) -> float:
    growth = float(np.prod(1.0 + values))
    return growth ** (days / len(values)) - 1.0 if growth > 0 else -1.0


def retention(returns: pd.Series, purge_sessions: int, train_years=_TRAIN_YEARS, test_years=_TEST_YEARS, step_years=_STEP_YEARS, days=_DAYS) -> float | None:
    """Mean test CAGR over mean train CAGR across folds from the first day: train train_years * days sessions, skip
    purge_sessions, test the next test_years * days, step step_years * days. None when no fold fits or the mean train CAGR
    is not positive."""
    return _retention(returns, purge_sessions, train_years, test_years, step_years, days)[0]


def _retention(returns: pd.Series, purge_sessions: int, train_years: int, test_years: int, step_years: int, days: int) -> tuple[float | None, str | None]:
    """retention's value, with the reason when it is None."""
    values = pd.Series(returns).dropna().to_numpy(dtype=float)
    purge = max(int(purge_sessions), 0)
    folds = _folds(len(values), purge, train_years * days, test_years * days, step_years * days)
    if not folds:
        return None, f"no {train_years}-year train and {test_years}-year test fold fits in {len(values)} days of returns with a purge of {purge_sessions}"
    train = float(np.mean([_cagr(values[a:b], days) for a, b, _, _ in folds]))
    test = float(np.mean([_cagr(values[c:d], days) for _, _, c, d in folds]))
    return (test / train, None) if train > 0 else (None, "train CAGR not positive")


def plateau(best_value: float, neighbour_values: list[float], tolerance: float) -> float:
    """The share of neighbours scoring at least best_value - tolerance (higher is better; None, NaN and -inf are below)."""
    if not neighbour_values:
        raise ValueError("the best setting has no neighbours one grid step away")
    bar = best_value - tolerance - _SLACK
    above = [value for value in neighbour_values if value is not None and not math.isnan(value) and value >= bar]
    return len(above) / len(neighbour_values)


@dataclass(frozen=True)
class GateResult:
    """Each check's value, limit, whether it passed and, when it didn't, why; passed when all four did."""

    checks: dict[str, dict] = field(default_factory=dict)
    passed: bool = False

    def failed(self) -> list[str]:
        return [name for name, check in self.checks.items() if not check["passed"]]


def _check(value: float | None, limit: float, at_most: bool, name: str, reason: str | None = None) -> dict:
    if value is None:
        return {"value": None, "limit": limit, "passed": False, "reason": reason}
    passed = value <= limit if at_most else value >= limit
    side = "above" if at_most else "below"
    return {"value": value, "limit": limit, "passed": passed, "reason": None if passed else f"{CHECK_LABELS[name]} {value:.3g} is {side} {limit}"}


def _computed(name: str, compute, limit: float, at_most: bool = False) -> dict:
    try:
        value = compute()
    except ValueError as error:
        return _check(None, limit, at_most, name, str(error))
    return _check(value, limit, at_most, name)


@dataclass(frozen=True)
class Gate:
    pbo_max: float = 0.2
    dsr_min: float = 0.95
    retention_min: float = 0.6
    plateau_min: float = 0.8

    def judge(
        self,
        *,
        matrix: pd.DataFrame,
        best_returns: pd.Series,
        n: int,
        purge_sessions: int,
        best_value: float,
        neighbour_values: list[float],
        tolerance: float,
    ) -> GateResult:
        """Run the four checks: PBO on the matrix of feasible tries' returns, the deflated Sharpe of the best try against
        the matrix's per-try Sharpes and n lifetime tries, the best try's retention and its neighbours' plateau share."""
        checks = {
            "pbo": _computed("pbo", lambda: pbo(matrix), self.pbo_max, at_most=True),
            "deflatedSharpe": _computed("deflatedSharpe", lambda: deflated_sharpe(best_returns, [sharpe(matrix[c]) for c in matrix], n), self.dsr_min),
            "retention": self._retention(best_returns, purge_sessions),
            "plateau": _computed("plateau", lambda: plateau(best_value, neighbour_values, tolerance), self.plateau_min),
        }
        return GateResult(checks, all(check["passed"] for check in checks.values()))

    def _retention(self, returns: pd.Series, purge_sessions: int) -> dict:
        value, reason = _retention(returns, purge_sessions, _TRAIN_YEARS, _TEST_YEARS, _STEP_YEARS, _DAYS)
        return _check(value, self.retention_min, False, "retention", reason)
