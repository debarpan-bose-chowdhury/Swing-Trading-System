"""Finding and loading strategies (design 6.3, 6.9): every strategy lives in STRATEGY_HOME, one folder per strategy, outside the
repository (it is public) and outside OneDrive (a sync client can lock or roll back a file mid-run).

    STRATEGY_HOME/
      momentum_rotation/        the folder's name is the strategy's name
        strategy.py             defines exactly one Strategy subclass with that name; may import the folder's other modules
        rules.py                (relative imports: from . import rules)
        universe.csv            files the strategy reads (a universe list, for one) live in its folder, so the code lock covers them
      _state/                   each portfolio's saved strategy memory (names starting with _ or . are not strategies)

Loading checks, in order, and refuses naming every problem: the folder and its strategy.py exist; the file imports; it defines one
Strategy subclass; the class fills in the ten sections (check_class); its name is the folder's. A settings file is
{"strategy": NAME, "params": {...}}, checked against the declared settings by name. Matching the version against account.json's
pin is the risk manager's rule (risk.core.account.pin_matches): the loader reports the version.

A strategy's modules are imported from their .py source only, through the SDK's own finder: no bytecode cache is read or written
(Python's checks a file's time in whole seconds and its size, so an edit within a second could run old code, and a stray .pyc in
the folder could run code the fingerprint never saw), and STRATEGY_HOME stays free of __pycache__ folders. The fingerprint is taken
before and after the import; a folder that changed in between is refused.

A strategy imports only its own modules, relatively. Another strategy's (import strategy_home_beta.rules) are refused by name whatever
was loaded before, at load and in a section, since the importing strategy's fingerprint does not cover them. This guards against a
mistake and is no sandbox: code that opens another folder's file and runs it (exec), puts the folder on sys.path, or searches
sys.modules is not stopped."""

from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import importlib.util
import json
import os
import re
import secrets
import sys
import types
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from strategy_sdk.core.errors import SettingsInvalid, StrategyInvalid
from strategy_sdk.core.fingerprint import SKIPPED_DIRS, fingerprint
from strategy_sdk.core.params import Param, Settings
from strategy_sdk.core.strategy import NAME, Strategy, check_class

VARIABLE = "STRATEGY_HOME"
ENTRY = "strategy.py"
REPO = Path(__file__).resolve().parent.parent
ENCODING = "utf-8-sig"  # Notepad may save a byte order mark
_ONEDRIVE = re.compile(r"onedrive( - .+)?", re.IGNORECASE)
_PREFIX = "strategy_home_"
# The package a strategy's modules are loaded as. The random end keeps one strategy's modules out of another's reach by name: under a
# plain name Python takes a module loaded earlier in the process from sys.modules without asking any finder.
_PACKAGE = _PREFIX + "{name}_" + secrets.token_hex(4)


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
    _forget(package)  # a fresh import: never the code of an earlier load
    _FINDER.folders[package] = folder.resolve()
    pkg = types.ModuleType(package)
    pkg.__path__ = [str(folder)]
    pkg.__package__ = package
    sys.modules[package] = pkg
    try:
        module = importlib.import_module(f"{package}.strategy")
    except (Exception, SystemExit) as e:  # noqa: BLE001 - the owner's code: any error (sys.exit too) is that strategy's refusal, named
        _forget(package)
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
    cls, folder, code_print = _checked_class(name, home)
    params = read_settings(settings, cls) if isinstance(settings, (str, Path)) else settings
    return Loaded(_built(cls, params), cls, folder, code_print)


def load_document(name: str, home: Path, doc: object, where: str, fingerprint_expected: str | None = None) -> Loaded:
    """The named strategy built with a settings document already read ({"strategy": name, "params": {...}}, as the risk manager
    keeps an accepted values file): checked as a settings file is, SettingsInvalid naming where. fingerprint_expected: the code the
    caller checked (the daily run's code lock): a folder whose fingerprint is another one is refused before any of its code is
    imported (StrategyInvalid)."""
    if fingerprint_expected is not None and fingerprint(folder_of(name, home)) != fingerprint_expected:
        raise StrategyInvalid(f"{name}: its code is not the code that was checked; nothing of it was imported")
    cls, folder, code_print = _checked_class(name, home)
    if fingerprint_expected is not None and code_print != fingerprint_expected:
        raise StrategyInvalid(f"{name}: its code changed while it loaded; load it again")
    return Loaded(_built(cls, check_settings(doc, cls, where)), cls, folder, code_print)


def _built(cls: type[Strategy], params: Mapping[str, object] | None) -> Strategy:
    """cls(params): the strategy's own __init__ runs here, so any error of it is StrategyInvalid naming the strategy (the daily
    run and HPO name it and go on), apart from the SDK's own refusals of the settings."""
    try:
        return cls(params)
    except (SettingsInvalid, StrategyInvalid):
        raise
    except (Exception, SystemExit) as e:  # noqa: BLE001 - the strategy's own code: any error (sys.exit too) is named, never a crash
        raise StrategyInvalid(f"{cls.name}: building it with its settings failed ({type(e).__name__}: {e})") from e


def _checked_class(name: str, home: Path) -> tuple[type[Strategy], Path, str]:
    """(class, folder, fingerprint taken before the import); StrategyInvalid when the folder changed while it loaded."""
    folder = folder_of(name, home)
    code_print = fingerprint(folder)
    cls = load_class(name, home)
    if fingerprint(folder) != code_print:
        raise StrategyInvalid(f"{name}: its folder changed while it loaded; load it again")
    return cls, folder, code_print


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
    except RecursionError:
        raise SettingsInvalid(f"{where}: not valid JSON (nested too deeply)") from None
    except SettingsInvalid as e:  # _unique's, which does not know the file
        raise SettingsInvalid(f"{where}: {e}") from None
    return check_settings(doc, cls, where)


def check_settings(doc: object, cls: type[Strategy], where: str) -> dict[str, object]:
    """The params of a settings document for cls: exactly strategy (cls's name) and params, each param declared, of its type and in
    its range; SettingsInvalid naming where and the key."""
    if not isinstance(doc, Mapping) or set(doc) != {"strategy", "params"}:
        keys = sorted(doc) if isinstance(doc, Mapping) else type(doc).__name__
        raise SettingsInvalid(f"{where}: must be an object with exactly strategy and params (got {keys})")
    if doc["strategy"] != cls.name:
        raise SettingsInvalid(f"{where}: is for {doc['strategy']!r}, not {cls.name}")
    if not isinstance(doc["params"], Mapping):
        raise SettingsInvalid(f"{where}: params must be an object")
    Settings.build(cls.params, doc["params"], where=f"{cls.name} ({where})")
    return dict(doc["params"])


class _SourceLoader(importlib.abc.Loader):
    """Runs a strategy module from its .py source: compiled in memory, never cached."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def create_module(self, spec: importlib.machinery.ModuleSpec) -> None:
        return None  # the default module

    def exec_module(self, module: types.ModuleType) -> None:
        code = compile(self.path.read_bytes(), str(self.path), "exec", dont_inherit=True)
        exec(code, module.__dict__)  # noqa: S102 - the owner's strategy code, the very thing this loader is for


class _SourceFinder(importlib.abc.MetaPathFinder):
    """Finds the modules of a loaded strategy's package in its folder, as .py files only (module.py or package/__init__.py)."""

    def __init__(self) -> None:
        self.folders: dict[str, Path] = {}

    def find_spec(self, fullname: str, path: Sequence[str] | None, target: types.ModuleType | None = None) -> importlib.machinery.ModuleSpec | None:
        top, _, rest = fullname.partition(".")
        folder = self.folders.get(top)
        if folder is None and top.startswith(_PREFIX):
            raise ModuleNotFoundError(f"a strategy imports only its own folder's modules, relatively (from . import rules); "
                                      f"{top.removeprefix(_PREFIX)}, asked for by name, may be another strategy, whose code this one's code "
                                      "lock does not cover", name=fullname)
        if folder is None or not rest:
            return None
        if hidden := [p for p in rest.split(".") if p in SKIPPED_DIRS or p.startswith(".")]:  # the code lock does not cover them
            raise ModuleNotFoundError(f"{rest} is not part of the strategy's code (its fingerprint leaves {hidden[0]} out)", name=fullname)
        base = folder.joinpath(*rest.split("."))
        if (base / "__init__.py").is_file():
            return importlib.util.spec_from_file_location(fullname, base / "__init__.py", loader=_SourceLoader(base / "__init__.py"),
                                                          submodule_search_locations=[str(base)])
        if base.with_suffix(".py").is_file():
            return importlib.util.spec_from_file_location(fullname, base.with_suffix(".py"), loader=_SourceLoader(base.with_suffix(".py")))
        raise ModuleNotFoundError(f"no {rest.replace('.', '/')}.py in {folder}", name=fullname)


_FINDER = _SourceFinder()
sys.meta_path.insert(0, _FINDER)


def _forget(package: str) -> None:
    for key in [k for k in sys.modules if k == package or k.startswith(package + ".")]:
        del sys.modules[key]


def _unique(pairs: list[tuple[str, object]]) -> dict:
    keys = [k for k, _ in pairs]
    twice = sorted({k for k in keys if keys.count(k) > 1})
    if twice:
        raise SettingsInvalid(f"a key is given twice: {', '.join(twice)}")
    return dict(pairs)
