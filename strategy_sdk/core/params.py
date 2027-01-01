"""Typed strategy settings (design S3, 6.5): each setting a strategy declares is a Param with a kind, a default and, for numbers, a
range and a step. The same declaration checks a settings file, builds the frozen Settings a strategy reads as self.p, and is the
search space HPO tunes (settings_space). Standard library only.

A value is checked strictly: an int setting refuses a float or a bool, a float setting takes an int (stored as a float) but refuses a
bool, NaN or an infinity, a choice refuses anything not listed, and a number must lie in [low, high] on the grid low + k * step."""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from strategy_sdk.core.errors import SettingsInvalid

KINDS = ("int", "float", "choice", "bool")
GRID_TOLERANCE = 1e-9  # a float on its grid may differ from low + k * step by this share of max(1, |low|, |high|) (binary fractions)
SCALARS = (str, int, float, bool)  # what a choice may offer (plain JSON scalars)


def _is_int(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_number(v: object) -> bool:
    return (isinstance(v, int | float)) and not isinstance(v, bool) and math.isfinite(v)


@dataclass(frozen=True)
class Param:
    """One declared setting. Build it with Param.int, Param.float, Param.choice or Param.bool, never directly."""

    kind: str
    default: object
    low: float | None = None
    high: float | None = None
    step: float | None = None
    options: tuple = ()
    doc: str = ""

    @classmethod
    def int(cls, low: int, high: int, *, default: int, step: int = 1, doc: str = "") -> Param:
        """A whole-number setting in [low, high] on the grid low + k * step."""
        return cls("int", default, low, high, step, (), doc)

    @classmethod
    def float(cls, low: float, high: float, *, default: float, step: float | None = None, doc: str = "") -> Param:
        """A number in [low, high]; with a step, on the grid low + k * step."""
        return cls("float", default, low, high, step, (), doc)

    @classmethod
    def choice(cls, options: tuple | list, *, default: object, doc: str = "") -> Param:
        """One of the listed values (text, numbers or bools; listed once each)."""
        return cls("choice", default, None, None, None, tuple(options), doc)

    @classmethod
    def bool(cls, *, default: bool, doc: str = "") -> Param:
        """True or False."""
        return cls("bool", default, None, None, None, (), doc)

    def __post_init__(self) -> None:
        problem = self._definition_problem()
        if problem:
            raise SettingsInvalid(f"Param({self.kind}): {problem}")
        try:
            object.__setattr__(self, "default", self.check("default", self.default))  # stored as a given value would be
        except SettingsInvalid as e:
            raise SettingsInvalid(f"Param({self.kind}): {e}") from None

    def _definition_problem(self) -> str | None:
        if self.kind not in KINDS:
            return f"kind must be one of {', '.join(KINDS)}"
        if self.kind == "int" and not (_is_int(self.low) and _is_int(self.high) and _is_int(self.step)):
            return "low, high and step must be whole numbers"
        if self.kind == "float" and (not (_is_number(self.low) and _is_number(self.high))
                                     or (self.step is not None and not _is_number(self.step))):
            return "low, high and step must be finite numbers"
        if self.kind in ("int", "float"):
            if self.low > self.high:
                return f"low {self.low} is above high {self.high}"
            if self.step is not None and self.step <= 0:
                return f"step must be above 0 (got {self.step})"
        if self.kind == "choice":
            if not self.options:
                return "a choice needs at least one option"
            if not all(isinstance(o, SCALARS) for o in self.options):
                return f"options must be text, numbers or bools (got {list(self.options)})"
            if len(set(map(repr, self.options))) != len(self.options):
                return f"options repeat: {list(self.options)}"
        return None

    def check(self, name: str, value: object) -> object:
        """The value as stored (an int float setting becomes a float); SettingsInvalid naming the setting otherwise."""
        if self.kind == "bool":
            if not isinstance(value, bool):
                raise SettingsInvalid(f"{name}: must be true or false (got {value!r})")
            return value
        if self.kind == "choice":
            if not any(type(value) is type(o) and value == o for o in self.options):
                raise SettingsInvalid(f"{name}: must be one of {list(self.options)} (got {value!r})")
            return value
        if self.kind == "int" and not _is_int(value):
            raise SettingsInvalid(f"{name}: must be a whole number (got {value!r})")
        if self.kind == "float":
            if not _is_number(value):
                raise SettingsInvalid(f"{name}: must be a finite number (got {value!r})")
            value = float(value)
        hair = GRID_TOLERANCE * max(1.0, abs(self.low), abs(self.high)) if self.kind == "float" and self.step is not None else 0
        if not self.low - hair <= value <= self.high + hair:
            raise SettingsInvalid(f"{name}: {value!r} is outside {self.low}..{self.high}")
        if self.step is not None:
            k = round((value - self.low) / self.step)
            on_grid = self.low + k * self.step
            if (self.kind == "int" and (value - self.low) % self.step) or abs(value - on_grid) > hair:
                raise SettingsInvalid(f"{name}: {value!r} is off the grid {self.low} + k x {self.step}")
            if self.kind == "float":
                value = round(on_grid, 12)  # one stored value per grid point, so settings hashes stay stable
        return value

    def grid(self) -> tuple | None:
        """Every allowed value, in order, when the setting has a finite grid (int, stepped float, choice, bool); None otherwise."""
        if self.kind == "bool":
            return (False, True)
        if self.kind == "choice":
            return self.options
        if self.step is None:
            return None
        n = int(math.floor((self.high - self.low) / self.step + GRID_TOLERANCE))
        values = [self.low + k * self.step for k in range(n + 1)]
        return tuple(int(v) for v in values) if self.kind == "int" else tuple(round(v, 12) for v in values)


class Settings(Mapping):
    """A strategy's settings for one run, read-only: self.p.top_n or self.p["top_n"]. Built only by Settings.build."""

    __slots__ = ("_values",)

    def __init__(self, values: Mapping[str, object]) -> None:
        object.__setattr__(self, "_values", MappingProxyType(dict(values)))

    @classmethod
    def build(cls, params: Mapping[str, Param], given: Mapping[str, object] | None, where: str) -> Settings:
        """Every declared setting: the given value (checked) or its default. SettingsInvalid naming `where` and the setting for an
        unknown key or a bad value; every unknown key is named at once."""
        given = dict(given or {})
        unknown = sorted(set(given) - set(params))
        if unknown:
            raise SettingsInvalid(f"{where}: unknown settings {', '.join(unknown)} (declared: {', '.join(sorted(params)) or 'none'})")
        values = {}
        for name, param in params.items():
            try:
                values[name] = param.check(name, given[name]) if name in given else param.default
            except SettingsInvalid as e:
                raise SettingsInvalid(f"{where}: {e}") from None
        return cls(values)

    def __getattr__(self, name: str) -> object:
        if name.startswith("_"):  # never look up _values through itself (copy and pickle probe before it is set)
            raise AttributeError(name)
        try:
            return self._values[name]
        except KeyError:
            raise AttributeError(f"no setting {name!r}") from None

    def __setattr__(self, name: str, value: object) -> None:
        raise AttributeError("settings are read-only")

    def __delattr__(self, name: str) -> None:
        raise AttributeError("settings are read-only")

    def __reduce__(self) -> tuple:
        return (Settings, (dict(self._values),))  # HPO's worker processes receive settings by pickle

    def __getitem__(self, name: str) -> object:
        return self._values[name]

    def __iter__(self) -> Iterator[str]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._values)

    def __repr__(self) -> str:
        return f"Settings({dict(self._values)!r})"

    def as_dict(self) -> dict:
        """A plain copy, for a settings file or a trail."""
        return dict(self._values)
