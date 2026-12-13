"""The sampler: asks a batch of points of a search space and is told how each one scored. OptunaSampler wraps an
in-memory Optuna study (TPE, random, grid or CMA-ES, picked by name from SAMPLERS); make_sampler builds a fresh one for
each batch from the study's history, so a resumed study asks exactly what a straight run asks.

Every asked point is on the space's step grid and meets its constraints. Optuna sees a float setting with a step as the
whole-number index of its grid point, so every sampler stays on the grid and each value comes back as low + index * step
rounded to 12 decimals (0.6, never 0.6000000000000001); a float without a step is rounded to 12 decimals and kept inside
its limits. A point that breaks a constraint is told to Optuna as an infeasible try (Optuna's constraint value set to how
far it breaks them, scored as the worst finished try) so TPE learns to avoid that region, and the slot is asked again, up
to 50 times.

A failed try (None) and a try whose value isn't a finite number (NaN or -inf, as an infeasible try scores) are told as
failed. A tried point that the space no longer holds (the study was narrowed) is refused, not dropped.

The grid sampler lists every grid point of the space that meets the constraints, in an order shuffled by the seed, and asks
the first ones not yet tried; when none is left it refuses rather than repeat one. CMA-ES keeps its state in the trials of
one Optuna study, which a fresh study per batch loses, so from 10 finished tries on it starts each batch from the
distribution of the best tenth of them (Optuna's warm start, `source_trials`)."""

import itertools
import math
import random
import warnings
from collections.abc import Callable
from typing import Protocol

import optuna
from optuna.distributions import BaseDistribution, CategoricalDistribution, FloatDistribution, IntDistribution
from optuna.samplers import BaseSampler, CmaEsSampler, RandomSampler, TPESampler
from optuna.trial import FrozenTrial, TrialState

from hpo.core.space import Choice, FloatParam, IntParam, Param, SearchSpace, SpaceError

_DECIMALS = 12
_REASKS = 50
_MAX_GRID = 100_000
_WARM_START = 10


class Sampler(Protocol):
    def ask(self, n: int) -> list[dict]:
        """n points of the space, each on its grid and meeting its constraints."""
        ...

    def tell(self, params: dict, value: float | None) -> None:
        """How a point scored (higher is better); None means the try failed."""
        ...


def _distribution(p: Param) -> BaseDistribution:
    if isinstance(p, IntParam):
        return IntDistribution(p.low, p.high, step=p.step)
    if isinstance(p, FloatParam):
        if p.step is not None:
            return IntDistribution(0, _grid_size(p) - 1)
        return FloatDistribution(p.low, p.high, log=p.log)
    return CategoricalDistribution(p.choices)


def _grid_size(p: FloatParam) -> int:
    return round((p.high - p.low) / p.step) + 1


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
        axes = [self._axis(p) for p in space.params]
        size = math.prod(len(axis) for axis in axes)
        if size > _MAX_GRID:
            raise SpaceError(f"the grid has {size} points, more than {_MAX_GRID}; narrow the settings or use another sampler")
        params = space.params
        self._points = [v for v in itertools.product(*axes) if space.contains({p.name: _from_optuna(p, x) for p, x in zip(params, v, strict=True)})]
        random.Random(seed).shuffle(self._points)

    @staticmethod
    def _axis(p: Param) -> list:
        if isinstance(p, IntParam):
            return list(range(p.low, p.high + 1, p.step))
        if isinstance(p, FloatParam):
            if p.step is None:
                raise SpaceError(f"{p.name}: the grid sampler needs a step on every float setting")
            return list(range(_grid_size(p)))
        return list(p.choices)

    def infer_relative_search_space(self, study, trial) -> dict[str, BaseDistribution]:
        return dict(self._distributions)

    def sample_relative(self, study, trial, search_space) -> dict:
        tried = {tuple(t.params.get(name) for name in self._names) for t in study.get_trials(deepcopy=False) if t.number != trial.number}
        for point in self._points:
            if point not in tried:
                return dict(zip(self._names, point, strict=True))
        raise SpaceError(f"the grid is used up: all {len(self._points)} points that meet the constraints have been asked")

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
        self._distributions = {p.name: _distribution(p) for p in space.params}
        told = [self._trial(params, value) for params, value in history]
        finished = [t for t in told if t.state == TrialState.COMPLETE]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", optuna.exceptions.ExperimentalWarning)
            sampler = SAMPLERS[kind](space, seed, finished)
        self._study = optuna.create_study(direction="maximize", sampler=sampler)
        for trial in told:
            self._study.add_trial(trial)
        self._pending: list[tuple[optuna.trial.Trial, dict]] = []

    def ask(self, n: int) -> list[dict]:
        return [self._ask_one() for _ in range(n)]

    def tell(self, params: dict, value: float | None) -> None:
        for i, (trial, point) in enumerate(self._pending):
            if point == params:
                del self._pending[i]
                if _finite(value):
                    self._study.tell(trial, float(value))
                else:
                    self._study.tell(trial, state=TrialState.FAIL)
                return
        self._study.add_trial(self._trial(params, value))

    def _ask_one(self) -> dict:
        for _ in range(1 + _REASKS):
            trial = self._study.ask(self._distributions)
            point = {p.name: _from_optuna(p, trial.params[p.name]) for p in self._space.params}
            if self._space.contains(point):
                self._pending.append((trial, point))
                return point
            trial.set_constraint("space", _violation(self._space, point))
            with warnings.catch_warnings():
                warnings.filterwarnings("ignore", message="Constraints have been set", category=UserWarning)
                self._study.tell(trial, self._worst())
        raise SpaceError("could not find a point that meets the constraints")

    def _worst(self) -> float:
        values = [t.value for t in self._study.get_trials(deepcopy=False, states=(TrialState.COMPLETE,)) if not t.constraints]
        return min(values, default=0.0)

    def _trial(self, params: dict, value: float | None) -> FrozenTrial:
        if not self._space.contains(params):
            raise SpaceError(f"a tried point is outside the search space (was the study narrowed?): {params}")
        internal = {p.name: _to_optuna(p, params[p.name]) for p in self._space.params}
        if _finite(value):
            return optuna.trial.create_trial(value=float(value), params=internal, distributions=self._distributions)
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
