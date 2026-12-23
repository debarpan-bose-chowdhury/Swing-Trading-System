"""The Strategy SDK's one entry point (design 6.4) for the live run, the backtest, HPO, risk accept and the Engine to come.

    home = api.home()                                   # STRATEGY_HOME, checked
    api.discover(home)                                  # every strategy: name, version, fingerprint, settings, or its problem
    loaded = api.load("momentum_rotation", home, settings_file)
    api.fingerprint("momentum_rotation", home)          # what risk accept records and the run compares
    decision = api.run_session(loaded.strategy, ctx)    # one session (strategy_sdk.core.pipeline)
    api.settings_space(loaded.cls)                      # the settings and ranges HPO searches
    runner = api.backtest_runner(loaded.strategy)       # session after session for one portfolio, memory kept (backtest, HPO)

The live run's day data adapter (open_day) joins in a later build step."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from strategy_sdk.core.errors import StrategyInvalid
from strategy_sdk.core.fingerprint import fingerprint as _fingerprint
from strategy_sdk.core.params import Param
from strategy_sdk.core.pipeline import run_session
from strategy_sdk.core.strategy import MAX_WARMUP_DAYS, Strategy
from strategy_sdk.loader import Found, HomeRefused, Loaded, discover, folder_of, load, read_settings, resolve_home
from strategy_sdk.runner import SessionRunner

__all__ = ["Found", "HomeRefused", "Loaded", "SessionRunner", "backtest_runner", "discover", "fingerprint", "home", "load", "read_settings", "run_session",
           "settings_space"]


def home(env: Mapping[str, str] | None = None) -> Path:
    """STRATEGY_HOME from env (default: the process's), checked: HomeRefused naming the problem."""
    return resolve_home(env)


def fingerprint(name: str, home: Path) -> str:
    """The named strategy's fingerprint (sha256 over its folder's files)."""
    return _fingerprint(folder_of(name, home))


def settings_space(cls: type[Strategy]) -> dict[str, Param]:
    """The strategy's declared settings, each with its range and step: what HPO searches."""
    return dict(cls.params)


def history_sessions(strategy: Strategy) -> int:
    """strategy.history_sessions(), checked: a whole number at least warmup_days and at most MAX_WARMUP_DAYS (StrategyInvalid
    otherwise, naming the strategy)."""
    got = strategy.history_sessions()
    if not (isinstance(got, int) and not isinstance(got, bool) and strategy.warmup_days <= got <= MAX_WARMUP_DAYS):
        raise StrategyInvalid(f"{strategy.name}: history_sessions() must be a whole number from warmup_days ({strategy.warmup_days}) "
                              f"to {MAX_WARMUP_DAYS} (got {got!r})")
    return got


def backtest_runner(strategy: Strategy, portfolio: str = "backtest") -> SessionRunner:
    """A runner for a backtest or an HPO try: one portfolio, the strategy's memory kept across sessions, mode backtest."""
    return SessionRunner(strategy, portfolio, "backtest")
