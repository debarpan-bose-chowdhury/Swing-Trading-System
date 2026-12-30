"""The study file: a JSON object naming the strategy, its overlays, the settings to tune (each may narrow low/high, and may tie
several of the strategy's settings to one value by listing them under "settings"), the goal,
caps, sampler, number of tries, seed, workers and the engine that runs it (a name, None when the file names none; which
names exist is the caller's business). load_study checks its shape and the hard caps, and puts the study's caps over the
default caps bound by bound (a study may add a bound or tighten a default one, never loosen it); narrowing against the
strategy's own limits happens in the runner."""

import copy
import os
import re
from dataclasses import dataclass
from pathlib import Path

from hpo.core.files import DuplicateName, loads_unique
from hpo.core.objectives import CAP_KEYS, DEFAULT_CAPS, DEFAULT_GOAL, GOALS
from hpo.core.sampler import SAMPLERS as _SAMPLER_REGISTRY
from hpo.core.space import is_int, is_real

MAX_PARAMS = 8
MAX_TRIES = 200
MAX_WORKERS = 32
MAX_SEED = 2**32 - 1  # the most the samplers' random generator takes
SAMPLERS = tuple(_SAMPLER_REGISTRY)

_NAME = re.compile(r"[a-z0-9_]+")
_REQUIRED = ("name", "strategy", "params", "tries")
_KEYS = set(_REQUIRED) | {"overlays", "goal", "caps", "sampler", "seed", "workers", "engine"}
_NARROW_KEYS = {"low", "high"}
_ENTRY_KEYS = _NARROW_KEYS | {"settings"}  # settings: the strategy's settings a tie sets to one value (what each means is the engine's)
_CAP_KEYS = {"min", "max"}


class StudyError(ValueError):
    """A study file the engine refuses; the message names the field."""


@dataclass(frozen=True)
class StudySpec:
    name: str
    strategy: str
    overlays: tuple[str, ...]
    params: dict[str, dict]
    goal: str
    caps: dict[str, dict]
    sampler: str
    tries: int
    seed: int
    workers: int
    engine: str | None = None


def _int(data: dict, key: str, default: int | None, low: int, high: int | None = None) -> int:
    value = data.get(key, default)
    span = f"{low}..{high}" if high is not None else f">= {low}"
    if not is_int(value) or value < low or (high is not None and value > high):
        raise StudyError(f"{key}: must be a whole number {span} (got {value!r})")
    return int(value)


def _text(data: dict, key: str) -> str:
    value = data[key]
    if not isinstance(value, str) or not value.strip():
        raise StudyError(f"{key}: must be a non-empty string (got {value!r})")
    return value


def _name(data: dict, key: str) -> str:
    value = data[key]
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise StudyError(f"{key}: must match [a-z0-9_]+ (got {value!r})")
    return value


def _overlays(data: dict) -> tuple[str, ...]:
    value = data.get("overlays", [])
    if not isinstance(value, list) or not all(isinstance(item, str) and item for item in value):
        raise StudyError(f"overlays: must be a list of non-empty strings (got {value!r})")
    return tuple(value)


def _params(data: dict) -> dict[str, dict]:
    value = data["params"]
    if not isinstance(value, dict) or not 1 <= len(value) <= MAX_PARAMS:
        count = len(value) if isinstance(value, dict) else type(value).__name__
        raise StudyError(f"params: must be an object of 1 to {MAX_PARAMS} settings (got {count})")
    params = {}
    for name, narrow in value.items():
        if not name:
            raise StudyError("params: a setting name is empty")
        if not isinstance(narrow, dict):
            raise StudyError(f"params.{name}: must be an object holding at most low, high and settings (got {narrow!r})")
        stray = set(narrow) - _ENTRY_KEYS
        if stray:
            raise StudyError(f"params.{name}: unknown keys {', '.join(sorted(stray))} (only low, high and settings)")
        tied = narrow.get("settings")
        if tied is not None and not (isinstance(tied, list) and len(tied) >= 2 and all(isinstance(t, str) and t for t in tied)
                                     and len(set(tied)) == len(tied)):
            raise StudyError(f"params.{name}.settings: a tie lists two or more different setting names (got {tied!r})")
        params[name] = copy.deepcopy(narrow)
    return params


def _choice(data: dict, key: str, default: str, allowed) -> str:
    value = data.get(key, default)
    if value not in allowed:
        raise StudyError(f"{key}: must be one of {', '.join(allowed)} (got {value!r})")
    return value


def _caps(data: dict) -> dict[str, dict]:
    value = data.get("caps", {})
    if not isinstance(value, dict):
        raise StudyError(f"caps: must be an object of metric -> {{min, max}} (got {value!r})")
    caps = {}
    for key, cap in value.items():
        if key not in CAP_KEYS:
            raise StudyError(f"caps: unknown metric {key!r} (one of {', '.join(sorted(CAP_KEYS))})")
        if not isinstance(cap, dict) or not cap or set(cap) - _CAP_KEYS:
            raise StudyError(f"caps.{key}: must be an object holding min and/or max (got {cap!r})")
        if not all(is_real(bound) for bound in cap.values()):
            raise StudyError(f"caps.{key}: min and max must be finite numbers (got {cap!r})")
        default = DEFAULT_CAPS.get(key, {})
        if "min" in cap and "min" in default and cap["min"] < default["min"]:
            raise StudyError(f"caps.{key}: min {cap['min']} loosens the default min {default['min']}; a study can only tighten it")
        if "max" in cap and "max" in default and cap["max"] > default["max"]:
            raise StudyError(f"caps.{key}: max {cap['max']} loosens the default max {default['max']}; a study can only tighten it")
        merged = dict(default) | cap
        if "min" in merged and "max" in merged and merged["min"] > merged["max"]:
            raise StudyError(f"caps.{key}: min {merged['min']} is above max {merged['max']}")
        caps[key] = {bound: merged[bound] for bound in ("min", "max") if bound in merged}
    return copy.deepcopy(DEFAULT_CAPS) | caps


def load_study(path) -> StudySpec:
    """Read and check a study file; raise StudyError naming the field on any problem."""
    base = os.path.realpath(os.getcwd())
    full = os.path.realpath(os.path.join(base, path))
    if not full.startswith(base + os.sep):
        raise StudyError(f"{path}: a study file must be inside the working directory ({base})")
    path = Path(full)
    try:
        with open(full, "rb") as f:  # bytes: json reads a byte order mark (Notepad's) too
            data = loads_unique(f.read())
    except DuplicateName as error:
        raise StudyError(f"{path}: the name {error.args[0]!r} appears twice in one object") from None
    except RecursionError:
        raise StudyError(f"{path}: can't read the study file (nested too deeply)") from None
    except (OSError, ValueError) as error:
        raise StudyError(f"{path}: can't read the study file ({error})") from error
    if not isinstance(data, dict):
        raise StudyError(f"{path}: a study file must hold a JSON object (got {type(data).__name__})")
    stray = set(data) - _KEYS
    if stray:
        raise StudyError(f"unknown keys {', '.join(sorted(stray))} (allowed: {', '.join(sorted(_KEYS))})")
    missing = [key for key in _REQUIRED if key not in data]
    if missing:
        raise StudyError(f"missing required keys {', '.join(missing)}")
    return StudySpec(
        name=_name(data, "name"),
        strategy=_text(data, "strategy"),
        overlays=_overlays(data),
        params=_params(data),
        goal=_choice(data, "goal", DEFAULT_GOAL, tuple(GOALS)),
        caps=_caps(data),
        sampler=_choice(data, "sampler", "tpe", SAMPLERS),
        tries=_int(data, "tries", None, 1, MAX_TRIES),
        seed=_int(data, "seed", 0, 0, MAX_SEED),
        workers=_int(data, "workers", 1, 1, MAX_WORKERS),
        engine=_name(data, "engine") if "engine" in data else None,
    )
