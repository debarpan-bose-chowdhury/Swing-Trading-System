"""The lifetime try ledger: tries.json holds, per strategy, every distinct try key ever run, so the deflated Sharpe check
can count a strategy's lifetime tries. The file only grows: each add takes the lock file <path>.lock, re-reads the file,
refuses to go on if a key this ledger has seen is gone, and writes the merged keys atomically (temp file, then replace)."""

import json
import os
from collections.abc import Iterable
from contextlib import suppress
from pathlib import Path

from hpo.core.store import exclusive_lock


class TryLedger:
    """The try keys of every strategy, kept in the JSON file at path."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = self.path.with_name(self.path.name + ".lock")
        self._seen: dict[str, set[str]] = {}

    def count(self, strategy: str) -> int:
        return len(self.keys(strategy))

    def keys(self, strategy: str) -> set[str]:
        strategy = _strategy(strategy)
        return set(self._read().get(strategy, set()))

    def add(self, strategy: str, keys: Iterable[str]) -> int:
        """Record the keys under strategy and return its new count; a key already there counts once."""
        strategy = _strategy(strategy)
        new = _keys(keys)
        with exclusive_lock(self._lock):
            strategies = self._read()
            known = strategies.get(strategy, set())
            if new <= known:
                return len(known)
            strategies[strategy] = known | new
            self._write(strategies)
            self._remember(strategies)
            return len(strategies[strategy])

    def _read(self) -> dict[str, set[str]]:
        """The file's keys per strategy; raises RuntimeError when a key this ledger has seen is missing."""
        strategies = _load(self.path)
        for name, seen in self._seen.items():
            if seen - strategies.get(name, set()):
                raise RuntimeError(f"tries ledger shrank: {self.path} lost keys of {name!r} that this run has seen")
        self._remember(strategies)
        return strategies

    def _remember(self, strategies: dict[str, set[str]]) -> None:
        for name, keys in strategies.items():
            self._seen.setdefault(name, set()).update(keys)

    def _write(self, strategies: dict[str, set[str]]) -> None:
        text = json.dumps({"strategies": {name: sorted(keys) for name, keys in strategies.items()}}, indent=2, sort_keys=True) + "\n"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        try:
            with open(temp, "w", encoding="ascii", newline="\n") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temp, self.path)
        except BaseException:
            with suppress(OSError):
                temp.unlink()
            raise


def _load(path: Path) -> dict[str, set[str]]:
    try:
        data = json.loads(path.read_bytes())
    except FileNotFoundError:
        return {}
    except ValueError as error:
        raise ValueError(f"{path}: not JSON ({error})") from None
    if not isinstance(data, dict) or set(data) != {"strategies"} or not isinstance(data["strategies"], dict):
        raise ValueError(f'{path}: expected {{"strategies": {{name: [keys]}}}} and nothing else')
    strategies = {}
    for name, keys in data["strategies"].items():
        if not name.strip() or name != name.strip():
            raise ValueError(f"{path}: strategy name {name!r} is empty or has surrounding spaces")
        if not isinstance(keys, list) or not all(isinstance(key, str) and key for key in keys):
            raise ValueError(f"{path}: the keys of {name!r} must be a list of non-empty strings")
        strategies[name] = set(keys)
    return strategies


def _strategy(name: object) -> str:
    if not isinstance(name, str) or not name.strip() or name != name.strip():
        raise ValueError(f"strategy name must be a non-empty string without surrounding spaces, got {name!r}")
    return name


def _keys(keys: Iterable[str]) -> set[str]:
    if isinstance(keys, str):
        raise ValueError("keys must be an iterable of try keys, not one string")
    keys = list(keys)
    for key in keys:
        if not isinstance(key, str) or not key:
            raise ValueError(f"a try key must be a non-empty string, got {key!r}")
    return set(keys)
