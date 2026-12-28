"""Engines chosen by name. An engine is what the CLI needs to run a study on one backtest engine: the study's Setup (the
core's three ports, the in-sample start, the candidate overlay and a fingerprint of the configs), the command that opens
the holdout for a candidate, the designs already run by hand and the engine's own refusals. ENGINES maps each name a study
file may give to "module:attribute"; load_engine imports only the engine asked for, so the CLI never imports an engine a
study doesn't use. A study that names no engine runs on DEFAULT. shell_arg is the quoting rule for the commands an engine
prints."""

import importlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from hpo.core.ports import EvaluatorFactory, HoldoutGuard, Tunable
from hpo.core.study import StudySpec

ENGINES: dict[str, str] = {"swing": "hpo.adapters.swing:ENGINE"}
DEFAULT = "swing"
SHELL_SPECIAL = set('&^|%<>()";')


@dataclass(frozen=True)
class Setup:
    """What a study needs from the engine: its ports, its in-sample start, the candidate overlay a set of settings gives (the
    keys written into candidate.json beside its note) and the
    fingerprint of the configs, data and code it runs on (a change refuses a resume)."""

    tunable: Tunable
    guard: HoldoutGuard
    factory: EvaluatorFactory
    start: str
    candidate: Callable[[dict], dict]
    fingerprint: str | None = None


@runtime_checkable
class Engine(Protocol):
    errors: tuple[type[Exception], ...]
    """The engine's own refusals (missing data, a config it won't run): the CLI prints them as one line and exits 1."""
    gates: tuple[type[Exception], ...]
    """The engine's "not ready yet" errors (an upstream input missing): the CLI prints them as a gate not met and exits 3."""

    def build_setup(self, spec: StudySpec) -> Setup:
        """The study's setup; refuses (ValueError or one of errors) a study the engine can't run as written."""
        ...

    def holdout_command(self, spec: StudySpec, candidate: Path, openings: int) -> str | None:
        """The command Deba runs to open the holdout for the candidate overlay (openings: how often the strategy's holdout was
        opened before); None for an engine without a holdout, and the CLI then prints none."""
        ...

    def seeds(self) -> list[tuple[str, str, str]]:
        """The designs already run by hand, as (strategy, label, lifetime try key), for seed-ledger; [] when there are none."""
        ...


class UnknownEngine(ValueError):
    """A name ENGINES doesn't hold, or an entry that can't be loaded."""


def load_engine(name: str) -> Engine:
    """The engine registered under name, imported now."""
    if name not in ENGINES:
        raise UnknownEngine(f"engine: unknown engine {name!r} (known: {', '.join(sorted(ENGINES))})")
    module, _, attribute = ENGINES[name].partition(":")
    try:
        return getattr(importlib.import_module(module), attribute)
    except (ImportError, AttributeError) as error:
        raise UnknownEngine(f"engine {name}: can't load {ENGINES[name]} ({error})") from error


def shell_arg(text: str) -> str:
    """text as one shell argument: quoted when it holds whitespace or a character a shell (cmd.exe included) treats as
    special. A double quote can't be quoted this way; the CLI refuses the paths that would need it."""
    return f'"{text}"' if any(c.isspace() or c in SHELL_SPECIAL for c in text) else text
