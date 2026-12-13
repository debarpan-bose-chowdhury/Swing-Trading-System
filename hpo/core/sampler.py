"""The sampler: asks a batch of new points of a search space and is told how each one scored. OptunaSampler wraps an
in-memory Optuna study (TPE, random, grid or CMA-ES, picked by name from SAMPLERS); make_sampler builds a fresh one for
each batch from the study's history, so a resumed study asks exactly what a straight run asks.

Every asked point is on the space's step grid, meets its constraints and is new: never a tried point (failed ones
included) and never one already asked in the batch. Backtests are deterministic, so a repeat would only waste a try.
Points are compared after grid rounding. Optuna sees a float setting with a step as the whole-number index of its grid
point, so every sampler stays on the grid and each value comes back as low + index * step rounded to 12 decimals (0.6,
never 0.6000000000000001); a float without a step is rounded to 12 decimals and kept inside its limits.

When Optuna asks a point that breaks a constraint, it is told as infeasible (Optuna's constraint value set to how far it
breaks them, scored as the worst finished try minus that amount) so TPE learns to avoid that region and CMA-ES ranks it
below every finished try. When Optuna asks a repeat, it is told what that point scored (as failed when the earlier ask is
still running) and asked again. Both share 50 re-asks per point. When they run out (TPE and CMA-ES converge and keep
re-finding tried points), the slot takes a fallback point picked from the batch seed, which is enqueued in the Optuna
study and asked there so the study holds it like any other ask:
- a fully discrete space of at most 100,000 grid points: its grid is listed once per sampler (constraints applied),
  shuffled by the seed, and the slot takes the first point that is neither tried nor asked in the batch. When there is
  none, the batch ends short, so `ask(n)` returning fewer than n points (possibly none) means the space is used up.
- a bigger grid, or a float without a step: up to 1,000 seeded random draws (on the grid; uniform, or log-uniform, for
  a float without a step) for a feasible point that is neither tried nor asked. When none is found, the batch ends short,
  and fewer than n points means the space is probably used up.
The grid sampler never needs the fallback: it asks the next untried grid point directly. Every kind refuses with
SpaceError when no point of the space meets the constraints (nothing asked, tried or found by the fallback does).

History values: None is a failed try (told as failed, like NaN), -inf is a try that broke a cap (told as infeasible with
the worst finished score minus one, so TPE learns to avoid it), a finite number is a score. A tried point that the space
no longer holds (the study was narrowed) is refused, not dropped.

The grid sampler lists every grid point of the space that meets the constraints, in an order shuffled by the seed, and asks
the first ones not yet tried; when none is left, the batch ends with what was found. CMA-ES keeps its state in the trials
of one Optuna study, which a fresh study per batch loses, so from 10 finished tries on it starts each batch from the
distribution of the best tenth of them (Optuna's warm start, `source_trials`)."""

import functools
import itertools
import math
import random
import warnings
from collections.abc import Callable, Sequence
from typing import Protocol

import optuna
from optuna.distributions import BaseDistribution, CategoricalDistribution, FloatDistribution, IntDistribution
from optuna.samplers import BaseSampler, CmaEsSampler, RandomSampler, TPESampler
from optuna.trial import FrozenTrial, TrialState

from hpo.core.space import Choice, FloatParam, IntParam, Param, SearchSpace, SpaceError

_DECIMALS = 12
_REASKS = 50
_MAX_GRID = 100_000
_DRAWS = 1_000
_WARM_START = 10
_SPACE = "space"
_CAP = "cap"
_CAP_VIOLATION = 1.0


class Sampler(Protocol):
    def ask(self, n: int) -> list[dict]:
        """Up to n new points of the space (never a tried point or a repeat within the batch), each on its grid and meeting
        its constraints. Fewer than n (possibly none) means the space is used up: exactly so for a fully discrete space
        of at most 100,000 grid points, probably so for a bigger grid or a float without a step. Raises SpaceError when
        no point meets the constraints."""
        ...

    def tell(self, params: dict, value: float | None) -> None:
        """How a point scored (higher is better); None means the try failed."""
        ...


def _distribution(p: Param) -> BaseDistribution:
    if isinstance(p, IntParam):
        return IntDistribution(p.low, p.high, step=p.step)
    if isinstance(p, FloatParam):
        if p.step is not None:
            return IntDistribution(0, _steps(p) - 1)
        return FloatDistribution(p.low, p.high, log=p.log)
    return CategoricalDistribution(p.choices)


def _steps(p: FloatParam) -> int:
    return round((p.high - p.low) / p.step) + 1


def _axis(p: Param) -> Sequence | None:
    """The values Optuna sees for a setting on its grid (a range for numbers, so a wide setting costs nothing to hold);
    None for a float without a step, which has no grid."""
    if isinstance(p, IntParam):
        return range(p.low, p.high + 1, p.step)
    if isinstance(p, FloatParam):
        return None if p.step is None else range(_steps(p))
    return p.choices


def _grid_size(space: SearchSpace) -> int | None:
    """How many grid points the space has (constraints ignored); None when a float setting has no step."""
    axes = [_axis(p) for p in space.params]
    return None if any(axis is None for axis in axes) else math.prod(len(axis) for axis in axes)


def _feasible_grid(space: SearchSpace, seed: int) -> list[tuple]:
    """Every grid point of a fully discrete space that meets its constraints, as the values Optuna sees, shuffled by the
    seed."""
    params = space.params
    points = [v for v in itertools.product(*(_axis(p) for p in params)) if space.contains(_point(params, v))]
    random.Random(seed).shuffle(points)
    return points


def _point(params: tuple[Param, ...], values) -> dict:
    return {p.name: _from_optuna(p, x) for p, x in zip(params, values, strict=True)}


def _draw(p: Param, rng: random.Random):
    """A random value of a setting as Optuna sees it: on the grid, or uniform (log-uniform) for a float without a step."""
    if isinstance(p, FloatParam) and p.step is None:
        return math.exp(rng.uniform(math.log(p.low), math.log(p.high))) if p.log else rng.uniform(p.low, p.high)
    return rng.choice(_axis(p))


def _to_optuna(p: Param, value):
    if isinstance(p, IntParam):
        return int(value)
    if isinstance(p, FloatParam):
        if p.step is not None:
            return round((value - p.low) / p.step)
        return min(max(float(value), p.low), p.high)
    return value


def _from_optuna(p: Param, value):
    if isinstance(p, IntParam):
        return int(value)
    if isinstance(p, FloatParam):
        if p.step is not None:
            return round(p.low + int(value) * p.step, _DECIMALS)
        return min(max(round(float(value), _DECIMALS), p.low), p.high)
    return value


class _GridSampler(BaseSampler):
    """Every grid point of the space that meets its constraints, shuffled by the seed; asks the first one no trial of the
    study holds yet."""

    def __init__(self, space: SearchSpace, seed: int):
        self._names = space.names()
        self._distributions = {p.name: _distribution(p) for p in space.params}
        for p in space.params:
            if _axis(p) is None:
                raise SpaceError(f"{p.name}: the grid sampler needs a step on every float setting")
        size = _grid_size(space)
        if size > _MAX_GRID:
            raise SpaceError(f"the grid has {size} points, more than {_MAX_GRID}; narrow the settings or use another sampler")
        self._points = _feasible_grid(space, seed)

    def infer_relative_search_space(self, study, trial) -> dict[str, BaseDistribution]:
        return dict(self._distributions)

    def empty(self) -> bool:
        return not self._points

    def next_point(self, study, number: int | None = None) -> dict | None:
        """The first grid point that no trial of the study (other than trial `number`) holds, or None."""
        tried = {tuple(t.params.get(name) for name in self._names) for t in study.get_trials(deepcopy=False) if t.number != number}
        for point in self._points:
            if point not in tried:
                return dict(zip(self._names, point, strict=True))
        return None

    def sample_relative(self, study, trial, search_space) -> dict:
        point = self.next_point(study, trial.number)
        if point is None:
            raise SpaceError(f"the grid is used up: all {len(self._points)} points that meet the constraints have been asked")
        return point

    def sample_independent(self, study, trial, param_name, param_distribution):
        raise SpaceError(f"{param_name}: not a setting of the grid")


def _tpe(space: SearchSpace, seed: int, finished: list[FrozenTrial]) -> BaseSampler:
    return TPESampler(constant_liar=True, multivariate=True, seed=seed)


def _random(space: SearchSpace, seed: int, finished: list[FrozenTrial]) -> BaseSampler:
    return RandomSampler(seed=seed)


def _grid(space: SearchSpace, seed: int, finished: list[FrozenTrial]) -> BaseSampler:
    return _GridSampler(space, seed)


def _cmaes(space: SearchSpace, seed: int, finished: list[FrozenTrial]) -> BaseSampler:
    numeric = {p.name: _distribution(p) for p in space.params if not isinstance(p, Choice)}
    numeric = {name: d for name, d in numeric.items() if not d.single()}
    source = None
    if numeric and len(finished) >= _WARM_START:
        source = [optuna.trial.create_trial(value=t.value, params={n: t.params[n] for n in numeric}, distributions=numeric) for t in finished]
    return CmaEsSampler(seed=seed, warn_independent_sampling=False, source_trials=source)


SAMPLERS: dict[str, Callable[[SearchSpace, int, list[FrozenTrial]], BaseSampler]] = {
    "tpe": _tpe,
    "random": _random,
    "grid": _grid,
    "cmaes": _cmaes,
}


class OptunaSampler:
    """A Sampler over an in-memory Optuna study that maximises. `history` (tried points and their values, in order) is told
    before the Optuna sampler is built, so samplers that start from history (CMA-ES) see it."""

    def __init__(self, space: SearchSpace, kind: str, seed: int, history: list[tuple[dict, float | None]] = ()):
        if kind not in SAMPLERS:
            raise SpaceError(f"unknown sampler {kind!r} (allowed: {', '.join(SAMPLERS)})")
        optuna.logging.set_verbosity(optuna.logging.WARNING)
        self._space = space
        self._seed = seed
        self._distributions = {p.name: _distribution(p) for p in space.params}
        self._tried: dict[tuple, float | None] = {}
        worst = min((float(v) for _, v in history if _finite(v)), default=0.0)
        told = []
        for params, value in history:
            told.append(self._trial(params, value, worst))
            self._tried[self._key(params)] = value
        finished = [t for t in told if t.state == TrialState.COMPLETE and not t.constraints]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", optuna.exceptions.ExperimentalWarning)
            self._sampler = SAMPLERS[kind](space, seed, finished)
        self._study = optuna.create_study(direction="maximize", sampler=self._sampler)
        for trial in told:
            self._study.add_trial(trial)
        self._pending: list[tuple[optuna.trial.Trial, dict, tuple]] = []
        self._next = 0
        self._draws = random.Random(seed)

    def ask(self, n: int) -> list[dict]:
        points = []
        for _ in range(n):
            point = self._ask_one()
            if point is None:
                break
            points.append(point)
        return points

    def tell(self, params: dict, value: float | None) -> None:
        self._check(params)
        key = self._key(params)
        for i, (trial, _, pending) in enumerate(self._pending):
            if pending == key:
                del self._pending[i]
                self._finish(trial, value)
                break
        else:
            self._study.add_trial(self._trial(params, value, self._worst()))
        self._tried[key] = value

    def _ask_one(self) -> dict | None:
        if isinstance(self._sampler, _GridSampler):
            if self._sampler.empty():
                raise SpaceError("could not find a point that meets the constraints")
            if self._sampler.next_point(self._study) is None:
                return None
        for _ in range(1 + _REASKS):
            trial = self._study.ask(self._distributions)
            point = {p.name: _from_optuna(p, trial.params[p.name]) for p in self._space.params}
            if not self._space.contains(point):
                self._reject(trial, _SPACE, _violation(self._space, point))
                continue
            key = self._key(point)
            if key in self._tried:
                self._finish(trial, self._tried[key])
            elif any(pending == key for _, _, pending in self._pending):
                self._study.tell(trial, state=TrialState.FAIL)
            else:
                self._pending.append((trial, point, key))
                return point
        point = self._fallback()
        if point is not None:
            self._study.enqueue_trial({p.name: _to_optuna(p, point[p.name]) for p in self._space.params})
            self._pending.append((self._study.ask(self._distributions), point, self._key(point)))
            return point
        if self._tried or self._pending:
            return None
        raise SpaceError("could not find a point that meets the constraints")

    @functools.cached_property
    def _grid(self) -> list[tuple] | None:
        """The space's feasible grid shuffled by the seed, listed on first use; None when it is too big to list or a float
        setting has no step."""
        size = _grid_size(self._space)
        return _feasible_grid(self._space, self._seed) if size is not None and size <= _MAX_GRID else None

    def _fallback(self) -> dict | None:
        """A feasible point that is neither tried nor asked in this batch, for a slot whose re-asks ran out, picked from the
        seed: the next such point of the shuffled grid, or else the first of up to 1,000 random draws; None when there is
        none (for the grid: the space is used up)."""
        taken = self._tried.keys() | {key for _, _, key in self._pending}
        params = self._space.params
        if self._grid is not None:
            while self._next < len(self._grid):
                point = _point(params, self._grid[self._next])
                self._next += 1
                if self._key(point) not in taken:
                    return point
            return None
        for _ in range(_DRAWS):
            point = _point(params, [_draw(p, self._draws) for p in params])
            if self._space.contains(point) and self._key(point) not in taken:
                return point
        return None

    def _finish(self, trial: optuna.trial.Trial, value: float | None) -> None:
        if _finite(value):
            self._study.tell(trial, float(value))
        elif value == -math.inf:
            self._reject(trial, _CAP, _CAP_VIOLATION)
        else:
            self._study.tell(trial, state=TrialState.FAIL)

    def _reject(self, trial: optuna.trial.Trial, name: str, violation: float) -> None:
        trial.set_constraint(name, violation)
        with warnings.catch_warnings():
            warnings.filterwarnings("ignore", message="Constraints have been set", category=UserWarning)
            self._study.tell(trial, self._worst() - violation)

    def _worst(self) -> float:
        values = [t.value for t in self._study.get_trials(deepcopy=False, states=(TrialState.COMPLETE,)) if not t.constraints]
        return min(values, default=0.0)

    def _key(self, point: dict) -> tuple:
        """The point after grid rounding, so 0.1 and 0.1000000000001 are the same point."""
        return tuple(_from_optuna(p, _to_optuna(p, point[p.name])) for p in self._space.params)

    def _check(self, params: dict) -> None:
        if not self._space.contains(params):
            raise SpaceError(f"a tried point is outside the search space (was the study narrowed?): {params}")

    def _trial(self, params: dict, value: float | None, worst: float) -> FrozenTrial:
        self._check(params)
        internal = {p.name: _to_optuna(p, params[p.name]) for p in self._space.params}
        if _finite(value):
            return optuna.trial.create_trial(value=float(value), params=internal, distributions=self._distributions)
        if value == -math.inf:
            return optuna.trial.create_trial(
                value=worst - _CAP_VIOLATION, params=internal, distributions=self._distributions, constraints={_CAP: _CAP_VIOLATION}
            )
        return optuna.trial.create_trial(state=TrialState.FAIL, params=internal, distributions=self._distributions)


def _violation(space: SearchSpace, point: dict) -> float:
    """How far a point lies outside the space's constraints (positive; 1.0 when it breaks no constraint but the space still
    refuses it)."""
    total = 0.0
    for c in space.constraints:
        value = sum(coef * point[name] for name, coef in c.terms.items())
        total += max(0.0, (c.low - value) if c.low is not None else 0.0, (value - c.high) if c.high is not None else 0.0)
    return total or 1.0


def _finite(value) -> bool:
    return value is not None and math.isfinite(value)


def make_sampler(space: SearchSpace, kind: str, seed: int, history: list[tuple[dict, float | None]], batch: int) -> Sampler:
    """A fresh sampler for one batch: `history` re-told in order, seeded with seed * 1_000_003 + batch (taken modulo 2**32,
    the range numpy's generators take)."""
    return OptunaSampler(space, kind, (seed * 1_000_003 + batch) % 2**32, history)
