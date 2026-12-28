"""A strategy's memory between sessions (ctx.state), such as cooldown dates or the day a stock was first bought.

The SDK keeps one StrategyState per strategy and portfolio; the daily run saves it after each session (strategy_sdk.store), and a
backtest keeps it in its SessionRunner and saves nothing. The core only defines it. Values must be plain JSON (text, numbers,
bools, None, lists and string-keyed objects) so the saved file is readable and a backtest can rebuild it; anything else is refused
when it is set, or at the end of the session (check) when it was put into a stored list or object in place. NaN and infinities are
refused too (JSON has no such value)."""

from __future__ import annotations

import copy
import json
import math
from collections.abc import Iterator, MutableMapping

from strategy_sdk.core.errors import StateInvalid


def _check(value: object, where: str) -> None:
    if isinstance(value, str) and not value.isascii():
        _utf8(value, where)
    if value is None or isinstance(value, bool | str):
        return
    if isinstance(value, int | float):
        if isinstance(value, float) and not math.isfinite(value):
            raise StateInvalid(f"{where}: {value!r} is not a JSON number")
        return
    if isinstance(value, list | tuple):
        for i, v in enumerate(value):
            _check(v, f"{where}[{i}]")
        return
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                raise StateInvalid(f"{where}: key {k!r} must be text")
            _utf8(k, where)
            _check(v, f"{where}.{k}")
        return
    raise StateInvalid(f"{where}: {type(value).__name__} is not plain JSON (text, numbers, bools, None, lists, objects)")


def _utf8(text: str, where: str) -> None:
    """Half a surrogate pair is text to Python and to json, but no file can hold it."""
    try:
        text.encode()
    except UnicodeEncodeError:
        raise StateInvalid(f"{where}: {text!r} cannot be saved as text (UTF-8)") from None


def _plain(key: str, value: object) -> object:
    """value as it will read back after a save: tuples become lists, nothing shared. StateInvalid naming the place of what is not plain JSON."""
    try:
        _utf8(key, "state")
        _check(value, f"state.{key}")
        return json.loads(json.dumps(value, allow_nan=False))
    except RecursionError:
        raise StateInvalid(f"state.{key}: a value that contains itself is not plain JSON") from None
    except ValueError as e:  # a whole number too long to write
        raise StateInvalid(f"state.{key}: {e}") from None


class StrategyState(MutableMapping):
    """ctx.state: a dict of plain JSON values, checked as they are set."""

    def __init__(self, values: dict | None = None) -> None:
        self._values: dict = {}
        for k, v in (values or {}).items():
            self[k] = v

    def __setitem__(self, key: str, value: object) -> None:
        if not isinstance(key, str):
            raise StateInvalid(f"state key {key!r} must be text")
        self._values[key] = _plain(key, value)

    def check(self) -> None:
        """StateInvalid naming the place of a value changed in place since it was set (state["a"].append(...)) that is not plain JSON: no
        __setitem__ saw it, and saving it would fail."""
        for key, value in self._values.items():
            _plain(key, value)

    def __getitem__(self, key: str) -> object:
        return self._values[key]

    def __delitem__(self, key: str) -> None:
        del self._values[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __repr__(self) -> str:
        return f"StrategyState({self._values!r})"

    def to_json(self) -> str:
        """Canonical JSON (keys sorted); a value changed in place since it was set is refused here (the store saves snapshot())."""
        try:  # a value changed in place after it was set (state["a"].append(...)) is checked here
            return json.dumps(self._values, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError, RecursionError) as e:
            raise StateInvalid(f"state is not plain JSON: {e}") from None

    @classmethod
    def from_json(cls, text: str) -> StrategyState:
        """The state saved by to_json (StateInvalid for anything else)."""
        try:
            values = json.loads(text)
        except json.JSONDecodeError as e:
            raise StateInvalid(f"saved state is not JSON: {e}") from None
        except RecursionError:
            raise StateInvalid("saved state is nested too deeply") from None
        if not isinstance(values, dict):
            raise StateInvalid("saved state must be a JSON object")
        return cls(values)

    def snapshot(self) -> dict:
        """A deep copy of the values (for a trail or a test)."""
        return copy.deepcopy(self._values)
