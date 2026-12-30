"""The Strategy SDK's one entry point (design 6.4) for the live run, the backtest, HPO, risk accept and the Engine to come.

    home = api.home()                                   # STRATEGY_HOME, checked
    api.discover(home)                                  # every strategy: name, version, fingerprint, settings, or its problem
    loaded = api.load("momentum_rotation", home, settings_file)
    api.fingerprint("momentum_rotation", home)          # what risk accept records and the run compares
    decision = api.run_session(loaded.strategy, ctx)    # one session (strategy_sdk.core.pipeline)
    api.settings_space(loaded.cls)                      # the settings and ranges HPO searches
    runner = api.backtest_runner(loaded.strategy)       # session after session for one portfolio, memory kept (backtest, HPO)

The daily run (live, shadow and each paper entry) loads a strategy with the settings document the risk manager accepted, and keeps
each portfolio's memory in STRATEGY_HOME/_state between days:

    loaded = api.load_document("momentum_rotation", home, accepted_values_doc, "values/regime_weekly.json (live)")
    label = "momentum_rotation.regime_weekly"           # the account entry: strategy and settings file (risk StrategyRef.label)
    store = api.StateStore(home)
    saved = store.load("live", loaded.name, label, loaded.strategy.version, day)  # memory and stops (a rerun: from before the day)
    runner = api.daily_runner(loaded.strategy, "live", "live", saved)
    ...                                                   # the session; then, once the day's signals are written:
    store.save("live", loaded.name, label, loaded.strategy.version, day, saved.state, runner.state, saved.stops, decision.stops)

The caller's adapter gives the market data (a MarketPort over the market data layer), the holdings, cash and NAV."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from strategy_sdk.core.context import Mode
from strategy_sdk.core.errors import LookaheadRefused, SettingsInvalid, StateInvalid, StrategyCheckFailed, StrategyInvalid
from strategy_sdk.core.fingerprint import fingerprint as _fingerprint
from strategy_sdk.core.params import Param
from strategy_sdk.core.pipeline import run_session
from strategy_sdk.core.state import StrategyState
from strategy_sdk.core.strategy import MAX_WARMUP_DAYS, Strategy
from strategy_sdk.core.types import Check, Decision, Order, RunPlan
from strategy_sdk.loader import Found, HomeRefused, Loaded, discover, folder_of, load, load_document, read_settings, resolve_home
from strategy_sdk.runner import SessionRunner
from strategy_sdk.store import Saved, StateStore

__all__ = ["Check", "Decision", "Found", "HomeRefused", "Loaded", "LookaheadRefused", "Order", "PROCESS_ENV", "RunPlan", "Saved", "SessionRunner",
           "SettingsInvalid", "StateInvalid", "StateStore", "StrategyCheckFailed", "StrategyInvalid", "StrategyState",
           "backtest_runner", "daily_runner", "discover", "dry_run_world", "fingerprint", "history_sessions", "home", "load", "load_document",
           "read_settings", "run_session", "settings_space"]

# all a process that runs strategy code sees of its caller's environment (the daily run, risk accept):
# what Python and the system need to start (no secret, no home of a record)
PROCESS_ENV = frozenset({"PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
                     "TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "LANG", "LC_ALL", "LC_CTYPE", "TZ",
                     "PYTHONUTF8", "PYTHONIOENCODING", "PYTHONHASHSEED", "PYTHONDONTWRITEBYTECODE", "PYTHONPATH", "VIRTUAL_ENV"})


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


def daily_runner(strategy: Strategy, portfolio: str, mode: Mode, saved: Saved) -> SessionRunner:
    """A runner for one day of the daily run (mode live, paper or shadow) with the memory the store gave for that day."""
    if mode == "backtest":
        raise ValueError("daily_runner is for the live, paper and shadow runs: a backtest uses backtest_runner")
    return SessionRunner(strategy, portfolio, mode, saved.state)


def dry_run_world(name: str) -> tuple[str, object, object, str]:
    """A fixed world for another layer's dry run of one session (the Engine's health check): (the day, a weekday calendar, a market
    of three rising stocks, the text of the template strategy `new` writes, named name). Nothing in it is real data."""
    from strategy_sdk.health import SAMPLE_DAY, SampleMarket, WeekdayCalendar
    from strategy_sdk.template import TEMPLATE

    class_name = "".join(part.title() for part in name.split("_"))
    return SAMPLE_DAY, WeekdayCalendar(), SampleMarket(), TEMPLATE.format(name=name, class_name=class_name)
