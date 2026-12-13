"""Search space for a study: integer, float and choice settings with hard limits and a step grid, linear constraints across
settings, narrowing (never widening) a strategy's limits, subsets of settings (constraints that reach untuned settings are
folded onto their fixed values), one-step neighbours, and the plain-data form the Tunable port returns."""

import math
import numbers
from dataclasses import dataclass, replace

_TOL = 1e-9
_DECIMALS = 12


class SpaceError(ValueError):
    """A setting, constraint, narrowing or subset that the search space refuses."""


def _is_int(value) -> bool:
    return isinstance(value, numbers.Integral) and not isinstance(value, bool)


def _is_real(value) -> bool:
    return isinstance(value, numbers.Real) and not isinstance(value, bool) and math.isfinite(value)


def _on_grid(value: float, low: float, step: float) -> bool:
    steps = (value - low) / step
    return abs(steps - round(steps)) < _TOL


def _slack(bound: float) -> float:
    return _TOL * max(1.0, abs(bound))


@dataclass(frozen=True)
class IntParam:
    """A whole-number setting from low to high inclusive, on the grid low, low + step, ..."""

    name: str
    low: int
    high: int
    step: int = 1

    def __post_init__(self):
        if not (_is_int(self.low) and _is_int(self.high) and _is_int(self.step)):
            raise SpaceError(f"{self.name}: low, high and step must be whole numbers")
        if self.step < 1 or self.low > self.high:
            raise SpaceError(f"{self.name}: needs step >= 1 and low <= high (got {self.low}..{self.high} step {self.step})")
        if (self.high - self.low) % self.step:
            raise SpaceError(f"{self.name}: high {self.high} is not on the step grid from {self.low} by {self.step}")

    def contains(self, value) -> bool:
        return _is_int(value) and self.low <= value <= self.high and (value - self.low) % self.step == 0

    def neighbours(self, value) -> list:
        return [v for v in (int(value) + self.step, int(value) - self.step) if self.contains(v)]

    def narrowed(self, low, high) -> "IntParam":
        for bound in (low, high):
            if not _is_int(bound):
                raise SpaceError(f"{self.name}: limits must be whole numbers (got {bound!r})")
            if not self.low <= bound <= self.high:
                raise SpaceError(f"{self.name}: {bound} is outside the strategy's limits {self.low}..{self.high}")
            if (bound - self.low) % self.step:
                raise SpaceError(f"{self.name}: {bound} is not on the step grid from {self.low} by {self.step}")
        if low > high:
            raise SpaceError(f"{self.name}: low {low} is above high {high}")
        return replace(self, low=int(low), high=int(high))


@dataclass(frozen=True)
class FloatParam:
    """A real-valued setting from low to high inclusive, on the grid low, low + step, ... when step is set; log scale only
    without a step."""

    name: str
    low: float
    high: float
    step: float | None = None
    log: bool = False

    def __post_init__(self):
        if not (_is_real(self.low) and _is_real(self.high)) or self.low > self.high:
            raise SpaceError(f"{self.name}: needs finite low <= high (got {self.low!r}..{self.high!r})")
        if self.step is not None:
            if not _is_real(self.step) or self.step <= 0:
                raise SpaceError(f"{self.name}: step must be a positive number (got {self.step!r})")
            if self.log:
                raise SpaceError(f"{self.name}: a log-scale setting can't have a step")
            if not _on_grid(self.high, self.low, self.step):
                raise SpaceError(f"{self.name}: high {self.high} is not on the step grid from {self.low} by {self.step}")
        if self.log and self.low <= 0:
            raise SpaceError(f"{self.name}: a log-scale setting needs low > 0")

    def contains(self, value) -> bool:
        if not _is_real(value):
            return False
        if not self.low - _slack(self.low) <= value <= self.high + _slack(self.high):
            return False
        return self.step is None or _on_grid(value, self.low, self.step)

    def neighbours(self, value) -> list:
        if self.step is not None:
            moves = (round(value + self.step, _DECIMALS), round(value - self.step, _DECIMALS))
            return [v for v in moves if self.contains(v)]
        delta = 0.1 * (self.high - self.low)
        moves = (min(self.high, round(value + delta, _DECIMALS)), max(self.low, round(value - delta, _DECIMALS)))
        found = []
        for v in moves:
            if abs(v - value) > _slack(value) and v not in found and self.contains(v):
                found.append(v)
        return found

    def narrowed(self, low, high) -> "FloatParam":
        for bound in (low, high):
            if not _is_real(bound):
                raise SpaceError(f"{self.name}: limits must be numbers (got {bound!r})")
            if not self.low - _slack(self.low) <= bound <= self.high + _slack(self.high):
                raise SpaceError(f"{self.name}: {bound} is outside the strategy's limits {self.low}..{self.high}")
            if self.step is not None and not _on_grid(bound, self.low, self.step):
                raise SpaceError(f"{self.name}: {bound} is not on the step grid from {self.low} by {self.step}")
        low, high = round(float(low), _DECIMALS), round(float(high), _DECIMALS)
        if low > high:
            raise SpaceError(f"{self.name}: low {low} is above high {high}")
        return replace(self, low=max(low, self.low), high=min(high, self.high))


@dataclass(frozen=True)
class Choice:
    """A setting that takes one of a fixed tuple of values; neighbours are the adjacent values in tuple order."""

    name: str
    choices: tuple

    def __post_init__(self):
        object.__setattr__(self, "choices", tuple(self.choices))
        if not self.choices:
            raise SpaceError(f"{self.name}: needs at least one choice")
        if any(c in self.choices[:i] for i, c in enumerate(self.choices)):
            raise SpaceError(f"{self.name}: choices repeat a value")

    def contains(self, value) -> bool:
        return value in self.choices

    def neighbours(self, value) -> list:
        i = self.choices.index(value)
        return [self.choices[j] for j in (i + 1, i - 1) if 0 <= j < len(self.choices)]


@dataclass(frozen=True)
class LinearConstraint:
    """low <= sum(coefficient * setting) <= high over numeric settings; either bound may be None, not both."""

    terms: dict[str, float]
    low: float | None
    high: float | None

    def __post_init__(self):
        if not self.terms:
            raise SpaceError("a constraint needs at least one term")
        if not all(_is_real(c) for c in self.terms.values()):
            raise SpaceError(f"constraint {self.terms}: coefficients must be numbers")
        if self.low is None and self.high is None:
            raise SpaceError(f"constraint {self.terms}: needs a low or a high bound")
        if self.low is not None and self.high is not None and self.low > self.high:
            raise SpaceError(f"constraint {self.terms}: low {self.low} is above high {self.high}")

    def holds(self, values: dict) -> bool:
        total = sum(c * values[name] for name, c in self.terms.items())
        if self.low is not None and total < self.low - _slack(self.low):
            return False
        return self.high is None or total <= self.high + _slack(self.high)


def _fold(c: LinearConstraint, untuned: list[str], fixed: dict) -> LinearConstraint:
    missing = [name for name in untuned if name not in fixed]
    if missing:
        raise SpaceError(f"constraint over {', '.join(c.terms)}: no fixed value for untuned {', '.join(missing)}")
    bad = [name for name in untuned if not _is_real(fixed[name])]
    if bad:
        raise SpaceError(f"constraint over {', '.join(c.terms)}: fixed value of {', '.join(bad)} is not a number")
    offset = sum(c.terms[name] * fixed[name] for name in untuned)
    terms = {name: coef for name, coef in c.terms.items() if name not in untuned}
    return LinearConstraint(terms, None if c.low is None else c.low - offset, None if c.high is None else c.high - offset)


Param = IntParam | FloatParam | Choice


@dataclass(frozen=True)
class SearchSpace:
    """The settings a study tunes, in order, and the constraints across them."""

    params: tuple
    constraints: tuple

    def __post_init__(self):
        object.__setattr__(self, "params", tuple(self.params))
        object.__setattr__(self, "constraints", tuple(self.constraints))
        by_name = {}
        for p in self.params:
            if not isinstance(p, IntParam | FloatParam | Choice):
                raise SpaceError(f"not a setting: {p!r}")
            if p.name in by_name:
                raise SpaceError(f"{p.name}: setting named twice")
            by_name[p.name] = p
        for c in self.constraints:
            if not isinstance(c, LinearConstraint):
                raise SpaceError(f"not a constraint: {c!r}")
            for name in c.terms:
                if name not in by_name:
                    raise SpaceError(f"constraint {c.terms}: unknown setting {name}")
                if isinstance(by_name[name], Choice):
                    raise SpaceError(f"constraint {c.terms}: {name} is a choice, not a number")

    def names(self) -> list[str]:
        return [p.name for p in self.params]

    def contains(self, values: dict) -> bool:
        if set(values) != set(self.names()):
            return False
        if not all(p.contains(values[p.name]) for p in self.params):
            return False
        return all(c.holds(values) for c in self.constraints)

    def narrow(self, overrides: dict[str, dict]) -> "SearchSpace":
        unknown = [name for name in overrides if name not in self.names()]
        if unknown:
            raise SpaceError(f"can't narrow unknown settings: {', '.join(unknown)}")
        params = []
        for p in self.params:
            override = overrides.get(p.name) or {}
            extra = set(override) - {"low", "high"}
            if extra:
                raise SpaceError(f"{p.name}: only low and high can be narrowed (got {', '.join(sorted(extra))})")
            if override and isinstance(p, Choice):
                raise SpaceError(f"{p.name}: a choice has no low or high to narrow")
            params.append(p.narrowed(override.get("low", p.low), override.get("high", p.high)) if override else p)
        return SearchSpace(tuple(params), self.constraints)

    def subset(self, names: list[str], fixed: dict | None = None) -> "SearchSpace":
        """The named settings, in the order given. A constraint over named settings only is kept; one over unnamed settings
        only is dropped; one that mixes them has each unnamed term folded into its bounds using that setting's value in
        `fixed`, so the study can't step outside the strategy's limits. A mixed constraint with an unnamed setting missing
        from `fixed` raises SpaceError."""
        by_name = {p.name: p for p in self.params}
        unknown = [name for name in names if name not in by_name]
        if unknown:
            raise SpaceError(f"unknown settings: {', '.join(unknown)}")
        if len(set(names)) != len(names):
            raise SpaceError(f"settings named twice: {names}")
        tuned, fixed = set(names), fixed or {}
        kept = []
        for c in self.constraints:
            untuned = [name for name in c.terms if name not in tuned]
            if not untuned:
                kept.append(c)
            elif len(untuned) < len(c.terms):
                kept.append(_fold(c, untuned, fixed))
        return SearchSpace(tuple(by_name[name] for name in names), tuple(kept))

    def neighbours(self, values: dict) -> list[dict]:
        if not self.contains(values):
            raise SpaceError(f"neighbours of a point outside the space: {values}")
        found = []
        for p in self.params:
            for value in p.neighbours(values[p.name]):
                candidate = {**values, p.name: value}
                if self.contains(candidate):
                    found.append(candidate)
        return found


_ITEM_KEYS = {"int": {"low", "high", "step"}, "float": {"low", "high", "step", "log"}, "choice": {"choices"}}
_CONSTRAINT_KEYS = {"terms", "low", "high"}


def _param_from_plain(item: dict) -> Param:
    name, kind = item.get("name"), item.get("kind")
    if kind not in _ITEM_KEYS:
        raise SpaceError(f"{name}: unknown kind {kind!r} (int, float or choice)")
    given = {k: v for k, v in item.items() if k not in ("name", "kind") and v is not None}
    stray = set(given) - _ITEM_KEYS[kind]
    if stray:
        raise SpaceError(f"{name}: {kind} setting doesn't take {', '.join(sorted(stray))}")
    if kind == "choice":
        if "choices" not in given:
            raise SpaceError(f"{name}: a choice needs choices")
        return Choice(name, tuple(given["choices"]))
    if "low" not in given or "high" not in given:
        raise SpaceError(f"{name}: needs low and high")
    return (IntParam if kind == "int" else FloatParam)(name, **given)


def _constraint_from_plain(item: dict) -> LinearConstraint:
    stray = set(item) - _CONSTRAINT_KEYS
    if stray:
        raise SpaceError(f"constraint {item.get('terms')}: unknown keys {', '.join(sorted(stray))}")
    terms = item.get("terms") or {}
    if not all(_is_real(c) for c in terms.values()):
        raise SpaceError(f"constraint {terms}: coefficients must be numbers")
    return LinearConstraint({name: float(c) for name, c in terms.items()}, item.get("low"), item.get("high"))


def space_from_plain(items: list[dict], constraints: list[dict]) -> SearchSpace:
    """Build a SearchSpace from the plain data a Tunable returns: settings {"name", "kind", "low", "high", "step", "choices",
    "log"} (missing or None optional keys take the defaults) and constraints {"terms", "low", "high"}."""
    known = {"name", "kind"} | set().union(*_ITEM_KEYS.values())
    for item in items:
        stray = set(item) - known
        if stray:
            raise SpaceError(f"{item.get('name')}: unknown keys {', '.join(sorted(stray))}")
    return SearchSpace(tuple(_param_from_plain(i) for i in items), tuple(_constraint_from_plain(c) for c in constraints))
