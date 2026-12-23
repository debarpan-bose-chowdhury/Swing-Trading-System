"""Finding and loading strategies (design 6.3, 6.9): every strategy lives in STRATEGY_HOME, one folder per strategy, outside the
repository (it is public) and outside OneDrive (a sync client can lock or roll back a file mid-run).

    STRATEGY_HOME/
      momentum_rotation/        the folder's name is the strategy's name
        strategy.py             defines exactly one Strategy subclass with that name; may import the folder's other modules
        rules.py                (relative imports: from . import rules)
      _state/                   each portfolio's saved strategy memory (names starting with _ or . are not strategies)

Loading checks, in order, and refuses naming every problem: the folder and its strategy.py exist; the file imports; it defines one
Strategy subclass; the class fills in the ten sections (check_class); its name is the folder's. A settings file is
{"strategy": NAME, "params": {...}}, checked against the declared settings by name. Matching the version against account.json's
pin is the risk manager's rule (risk.core.account.pin_matches): the loader reports the version."""

from __future__ import annotations

import importlib
import json
import os
import re
import sys
import tempfile
import types
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from strategy_sdk.core.errors import SettingsInvalid, StrategyInvalid
from strategy_sdk.core.fingerprint import fingerprint
from strategy_sdk.core.params import Param, Settings
from strategy_sdk.core.strategy import NAME, Strategy, check_class

VARIABLE = "STRATEGY_HOME"
ENTRY = "strategy.py"
REPO = Path(__file__).resolve().parent.parent
ENCODING = "utf-8-sig"  # Notepad may save a byte order mark
_ONEDRIVE = re.compile(r"onedrive( - .+)?", re.IGNORECASE)
_PACKAGE = "strategy_home_{name}"


class HomeRefused(Exception):
    """STRATEGY_HOME is unset, relative, missing, inside the repository or under OneDrive; the message names the path."""


@dataclass(frozen=True)
class Found:
    """One strategy folder in STRATEGY_HOME: name, folder, fingerprint, and either the class's version and settings (it loaded) or
    the problem that stopped it."""

    name: str
    folder: Path
    fingerprint: str
    version: str | None = None
    params: Mapping[str, Param] = field(default_factory=dict)
    problem: str | None = None


@dataclass(frozen=True)
class Loaded:
    """A strategy that passed every load check, with its settings applied: the instance, its class, folder and fingerprint (taken
    before the import, so the code that ran is the code fingerprinted, unless the folder changed in between)."""

    strategy: Strategy
    cls: type[Strategy]
    folder: Path
    fingerprint: str

    @property
    def name(self) -> str:
        return self.cls.name

    @property
    def version(self) -> str:
        return self.cls.version


def resolve_home(env: Mapping[str, str] | None = None, repo: Path = REPO) -> Path:
    """STRATEGY_HOME from env (default: the process's), resolved; HomeRefused naming the variable and the path."""
    env = os.environ if env is None else env
    text = env.get(VARIABLE, "")
    if not text.strip():
        raise HomeRefused(f"{VARIABLE} is not set: point it at a folder outside the repository and outside OneDrive")
    if any(_ONEDRIVE.fullmatch(part.strip()) for part in re.split(r"[\\/]", text)):
        raise HomeRefused(f"{VARIABLE} must be outside OneDrive (a sync client can lock or roll back a file mid-run): {text}")
    path = Path(text).expanduser()
    if not path.is_absolute():
        raise HomeRefused(f"{VARIABLE} must be an absolute path: {text}")
    path = path.resolve()
    synced = [Path(v).expanduser().resolve() for k, v in env.items() if k.lower().startswith("onedrive") and v.strip()]
    if any(path.is_relative_to(s) for s in synced):
        raise HomeRefused(f"{VARIABLE} must be outside OneDrive (a sync client can lock or roll back a file mid-run): {text}")
    if path.is_relative_to(Path(repo).resolve()):
        raise HomeRefused(f"{VARIABLE} must be outside the repository {repo} (it is public): {text}")
    if not path.is_dir():
        raise HomeRefused(f"{VARIABLE} is not a folder: {path}")
    return path


def folders(home: Path) -> list[Path]:
    """The strategy folders in home, sorted by name (folders starting with _ or . are the SDK's own or hidden)."""
    return sorted(p for p in Path(home).iterdir() if p.is_dir() and not p.name.startswith(("_", ".")))


def folder_of(name: str, home: Path) -> Path:
    """The folder of the named strategy; StrategyInvalid when the name is not a strategy name or has no folder."""
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise StrategyInvalid(f"{name!r} is not a strategy name (lower case letters, digits and _, starting with a letter)")
    folder = Path(home) / name
    if not (folder / ENTRY).is_file():
        raise StrategyInvalid(f"{name}: no {ENTRY} in {folder}")
    return folder


def discover(home: Path) -> list[Found]:
    """Every strategy folder in home, loaded to read its version and settings; a folder that does not load shows its problem."""
    out = []
    for folder in folders(home):
        try:
            code_print = fingerprint(folder)
        except (OSError, ValueError) as e:
            out.append(Found(folder.name, folder, "", problem=str(e)))
            continue
        try:
            cls = load_class(folder.name, home)
        except StrategyInvalid as e:
            out.append(Found(folder.name, folder, code_print, problem=str(e)))
            continue
        out.append(Found(folder.name, folder, code_print, cls.version, dict(cls.params)))
    return out


def load_class(name: str, home: Path) -> type[Strategy]:
    """Import the named strategy fresh from its folder and return its class, every load check passed."""
    folder = folder_of(name, home)
    package = _PACKAGE.format(name=name)
    for key in [k for k in sys.modules if k == package or k.startswith(package + ".")]:
        del sys.modules[key]  # a fresh import: never the code of an earlier load
    pkg = types.ModuleType(package)
    pkg.__path__ = [str(folder)]
    pkg.__package__ = package
    sys.modules[package] = pkg
    try:
        with _fresh_bytecode():
            module = importlib.import_module(f"{package}.strategy")
    except Exception as e:  # noqa: BLE001 - the owner's code: any error is that strategy's refusal, named
        raise StrategyInvalid(f"{name}: {ENTRY} does not import ({type(e).__name__}: {e})") from e
    classes = [c for c in vars(module).values()
               if isinstance(c, type) and issubclass(c, Strategy) and c is not Strategy and c.__module__ == module.__name__]
    if len(classes) != 1:
        found = ", ".join(sorted(c.__name__ for c in classes)) or "none"
        raise StrategyInvalid(f"{name}: {ENTRY} must define exactly one Strategy subclass (found {found})")
    cls = classes[0]
    check_class(cls)
    if cls.name != name:
        raise StrategyInvalid(f"{name}: the class's name is {cls.name!r}; it must be its folder's name")
    return cls


def load(name: str, home: Path, settings: str | Path | Mapping[str, object] | None = None) -> Loaded:
    """The named strategy, loaded and built with its settings (a settings file's path, its params as a mapping, or None for the
    declared defaults)."""
    folder = folder_of(name, home)
    code_print = fingerprint(folder)
    cls = load_class(name, home)
    params = read_settings(settings, cls) if isinstance(settings, (str, Path)) else settings
    return Loaded(cls(params), cls, folder, code_print)


def read_settings(path: str | Path, cls: type[Strategy]) -> dict[str, object]:
    """The params of a settings file for cls; SettingsInvalid naming the file and the key."""
    p = Path(path)
    where = p.name
    try:
        doc = json.loads(p.read_text(encoding=ENCODING), object_pairs_hook=_unique)
    except FileNotFoundError:
        raise SettingsInvalid(f"{where}: not found at {p}") from None
    except (OSError, UnicodeDecodeError) as e:
        raise SettingsInvalid(f"{where}: cannot be read ({e})") from None
    except json.JSONDecodeError as e:
        raise SettingsInvalid(f"{where}: not valid JSON (line {e.lineno}, column {e.colno}: {e.msg})") from None
    if not isinstance(doc, dict) or set(doc) != {"strategy", "params"}:
        keys = sorted(doc) if isinstance(doc, dict) else type(doc).__name__
        raise SettingsInvalid(f"{where}: must be an object with exactly strategy and params (got {keys})")
    if doc["strategy"] != cls.name:
        raise SettingsInvalid(f"{where}: is for {doc['strategy']!r}, not {cls.name}")
    if not isinstance(doc["params"], dict):
        raise SettingsInvalid(f"{where}: params must be an object")
    Settings.build(cls.params, doc["params"], where=f"{cls.name} ({where})")
    return dict(doc["params"])


@contextmanager
def _fresh_bytecode() -> Iterator[None]:
    """Compile the strategy's files into a new, empty cache folder for this import: Python's own cache checks a source file's
    modified time in whole seconds and its size, so an edit of the same size within a second would run the old code. It also
    keeps __pycache__ folders out of STRATEGY_HOME."""
    before = sys.pycache_prefix
    with tempfile.TemporaryDirectory(prefix="strategy_sdk_") as cache:
        sys.pycache_prefix = cache
        importlib.invalidate_caches()
        try:
            yield
        finally:
            sys.pycache_prefix = before


def _unique(pairs: list[tuple[str, object]]) -> dict:
    keys = [k for k, _ in pairs]
    twice = sorted({k for k in keys if keys.count(k) > 1})
    if twice:
        raise SettingsInvalid(f"a key is given twice: {', '.join(twice)}")
    return dict(pairs)
