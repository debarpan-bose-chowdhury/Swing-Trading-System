"""Fakes for the runner tests: an evaluator whose returns are drawn from a seed derived from the settings (the same settings
always give the same run; settings near a = 6, b = 0.5 drift up a little), a picklable factory for the spawn pool, a tunable
with three settings and one constraint, a holdout guard locked from 2026-01-01 that reports how often it was opened, and an
engine (FakeEngine, registered by the CLI tests under the name "fake") that sets them up for the CLI. FakeEvaluator refuses any
day on or after the guard's day and raises ValueError("rejected") when the setting "boom" is 1. Its runs stay invested, so
they pass the default exposure caps."""

import hashlib
import json
import os
from pathlib import Path

import numpy as np
import pandas as pd

from evaluator import api as evaluator
from hpo.core.ports import TrialResult
from hpo.engines import Setup, shell_arg

LOCKED = "2026-01-01"
START = "2018-01-01"
LOOKBACK = 21
_DAYS = 252
_HURDLE = 0.05
OVERFITTING = evaluator.overfitting(evaluator.settings({}))  # the Evaluator's four checks with the shipped limits


def _seed(params: dict) -> int:
    return int(hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()[:16], 16)


def _metrics(returns: pd.Series) -> dict[str, float]:
    nav = (1.0 + returns).cumprod()
    excess = (1.0 + returns).groupby(returns.index.str[:4]).prod() - 1.0 - _HURDLE
    return {
        "postTax.cagr": float(nav.iloc[-1] ** (_DAYS / len(returns)) - 1.0),
        "postTax.sharpe": float(returns.mean() / returns.std() * np.sqrt(_DAYS)),
        "postTax.maxDrawdown": float((nav / nav.cummax() - 1.0).min()),
        "windows.medianExcess": float(excess.median()),
        "windows.share": float((excess > 0).mean()),
        "exposure.investedShare": 0.9,
        "exposure.longestCashSessions": 0.0,
    }


class FakeEvaluator:
    """Deterministic daily returns on weekdays start..end: noise from the settings' seed plus a drift that peaks at a = 6,
    b = 0.5."""

    def __init__(self, strategy: str = "fake"):
        self.strategy = strategy

    def evaluate(self, params: dict, start: str, end: str) -> TrialResult:
        if end >= LOCKED:
            raise AssertionError(f"the fake was asked to read {end}, on or after the holdout start {LOCKED}")
        if params.get("boom") == 1:
            raise ValueError("rejected")
        dates = pd.bdate_range(start, end)
        drift = 0.0006 - 0.00002 * (params.get("a", 6) - 6) ** 2 - 0.0008 * (params.get("b", 0.5) - 0.5) ** 2
        rng = np.random.default_rng(_seed(params))
        returns = pd.Series(drift + rng.normal(0.0, 0.01, len(dates)), index=pd.Index(dates.strftime("%Y-%m-%d"), name="date"))
        key = hashlib.sha256(json.dumps({"strategy": self.strategy, "params": params}, sort_keys=True).encode()).hexdigest()
        return TrialResult(returns=returns, metrics=_metrics(returns), trades=10, try_key=key, lookback_sessions=LOOKBACK, manifest={"pid": os.getpid()})


class FakeFactory:
    """Builds a FakeEvaluator; module-level so it pickles into a spawn worker."""

    def __call__(self) -> FakeEvaluator:
        return FakeEvaluator()


def fake_factory() -> FakeFactory:
    return FakeFactory()


class FakeTunable:
    """Settings a (0..12), b (0.0..1.0 by 0.1) and boom (0..1), with a + boom <= 12."""

    def space(self, strategy: str) -> tuple[list[dict], list[dict]]:
        items = [
            {"name": "a", "kind": "int", "low": 0, "high": 12, "step": 1},
            {"name": "b", "kind": "float", "low": 0.0, "high": 1.0, "step": 0.1},
            {"name": "boom", "kind": "int", "low": 0, "high": 1, "step": 1},
        ]
        return items, [{"terms": {"a": 1.0, "boom": 1.0}, "high": 12.0}]

    def defaults(self, strategy: str, overlays: list[str]) -> dict:
        return {"a": 6, "b": 0.5, "boom": 0}


class FakeGuard:
    """Locked from day; says the holdout has been opened `opened` times."""

    def __init__(self, day: str = LOCKED, opened: int = 0):
        self.day = day
        self.opened = opened

    def first_locked_day(self) -> str:
        return self.day

    def openings(self, strategy: str) -> int:
        return self.opened


class FakeEngine:
    """The fakes as an engine. The guard, the factory and the fingerprint are attributes a test may swap; the candidate
    overlay sets overrides.risk.a; the holdout command is a made-up one that names the candidate and the strategy."""

    errors = ()
    gates = ()

    def __init__(self):
        self.guard = FakeGuard()
        self.factory = FakeEvaluator
        self.fingerprint = "a" * 64
        self.specs = []

    def build_setup(self, spec) -> Setup:
        self.specs.append(spec)
        return Setup(tunable=FakeTunable(), guard=self.guard, factory=self.factory, start=START,
                     candidate=lambda params: {"overrides": {"risk": {"a": params["a"]}, "analyst": {}}}, fingerprint=self.fingerprint)

    def holdout_command(self, spec, candidate: Path, openings: int) -> str:
        command = f"fake-backtest --overlay {shell_arg(Path(candidate).as_posix())} --strategy {spec.strategy} --open-holdout"
        return command + (f' --reopen-holdout "hpo study {spec.name}"' if openings else "")

    def seeds(self) -> list[tuple[str, str, str]]:
        return []


ENGINE = FakeEngine()
