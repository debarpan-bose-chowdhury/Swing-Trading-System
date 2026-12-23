"""Plain-data tunable settings of a strategy: a setting's hard limits and the config paths it writes, linear constraints between
settings, and the helpers that write and read those paths in a risk or analyst config.

A path is dotted: "*" matches every key at that level, a number indexes a list ("stops.clampPct.LargeCap.0"). A setting writes
only the strategy's own values (owned: inside its class's STRATEGY_KEYS, app/strategy/values.py), never an account limit, which
is account.json's. The target names stay "risk" and "analyst", the two parts of a values file. Nothing here imports the HPO
engine; as_plain gives the plain shape it reads.
"""

from dataclasses import dataclass
from typing import Any, Literal

TOLERANCE = 1e-9  # limits and constraints
GRID_TOLERANCE = 1e-6  # steps from low, for floats


@dataclass(frozen=True)
class TunableParam:
    """One tunable setting: its name (key), the config it writes (risk or analyst), the paths it writes there (all move together),
    and its hard limits: low to high inclusive on the grid low, low + step, ..."""

    key: str
    target: Literal["risk", "analyst"]
    paths: tuple[str, ...]
    kind: Literal["int", "float"]
    low: float
    high: float
    step: float

    def __post_init__(self):
        if self.target not in ("risk", "analyst") or self.kind not in ("int", "float") or not self.paths:
            raise ValueError(f"{self.key}: target risk or analyst, kind int or float, at least one path")
        if not (self.step > 0 and self.low < self.high):
            raise ValueError(f"{self.key}: needs step > 0 and low < high")

    def contains(self, value) -> bool:
        """Inside the limits and on the step grid (an int setting takes only whole numbers)."""
        if isinstance(value, bool) or not isinstance(value, (int, float)) or (self.kind == "int" and not isinstance(value, int)):
            return False
        if not self.low - TOLERANCE <= value <= self.high + TOLERANCE:
            return False
        steps = (value - self.low) / self.step
        return abs(steps - round(steps)) < GRID_TOLERANCE


@dataclass(frozen=True)
class LinearConstraint:
    """low <= sum(coefficient * setting) <= high over named settings; None leaves that side open."""

    terms: dict[str, float]
    low: float | None
    high: float | None

    def total(self, values: dict) -> float:
        return sum(c * values[name] for name, c in self.terms.items())

    def holds(self, values: dict) -> bool:
        total = self.total(values)
        return (self.low is None or total >= self.low - TOLERANCE) and (self.high is None or total <= self.high + TOLERANCE)

    def __str__(self) -> str:
        expr = " ".join(f"{'-' if c < 0 else '+'} {'' if abs(c) == 1 else f'{abs(c):g} * '}{name}" for name, c in self.terms.items())
        expr = expr.removeprefix("+ ") if expr.startswith("+") else "-" + expr.removeprefix("- ")
        return f"{'' if self.low is None else f'{self.low:g} <= '}{expr}{'' if self.high is None else f' <= {self.high:g}'}"


def _matches(node, segs: list[str], done: tuple = ()):
    """Yield (parent, key, concrete path) for every place a split path matches; KeyError when it matches nothing."""
    head, rest = segs[0], segs[1:]
    if isinstance(node, dict):
        keys = list(node) if head == "*" else [head]
        if head != "*" and head not in node:
            raise KeyError(".".join((*done, head)))
    elif isinstance(node, list):
        keys = list(range(len(node))) if head == "*" else [int(head)] if head.isdigit() and int(head) < len(node) else None
        if keys is None:
            raise KeyError(".".join((*done, head)))
    else:
        raise KeyError(".".join((*done, head)))
    if not keys:
        raise KeyError(".".join((*done, head)))
    for k in keys:
        if rest:
            yield from _matches(node[k], rest, (*done, str(k)))
        else:
            yield node, k, ".".join((*done, str(k)))


def resolve(cfg: dict, paths) -> list[tuple[object, object, str]]:
    """Every (parent, key, concrete path) the paths match in cfg; KeyError naming the first path part that matches nothing."""
    return [m for path in paths for m in _matches(cfg, path.split("."))]


def write_paths(cfg: dict, paths, value) -> None:
    """Set every place the paths match to value, in place. Every path must match first: on a KeyError nothing is written."""
    for parent, key, _ in resolve(cfg, paths):
        parent[key] = value


def read_value(cfg: dict, paths) -> Any:
    """The one value every place the paths match holds; ValueError when they disagree, KeyError when a path matches nothing."""
    found = {where: parent[key] for parent, key, where in resolve(cfg, paths)}
    values = list(found.values())
    if any(v != values[0] for v in values[1:]):
        raise ValueError(f"{', '.join(paths)} disagree: " + ", ".join(f"{where}={v!r}" for where, v in found.items()))
    return values[0]


def owned(target: str, path: str, strategy_keys) -> bool:
    """True when the dotted path of config target lies inside one of strategy_keys' (config, dotted path) subtrees, matched
    literally: a "*" where a key's path names a key matches nothing, so a path that may reach outside the subtree is not owned."""
    segs = path.split(".")
    for part, key in strategy_keys:
        head = key.split(".")
        if part == target and segs[:len(head)] == head and len(segs) >= len(head):
            return True
    return False


def unowned(params, strategy_keys) -> list[str]:
    """"<key> -> <target>.<path>" for every path of params that is not a strategy value (owned): an account limit (name caps,
    heat, cash buffer, minimum orders, drawdown) is account.json's, and a tunable setting never writes it."""
    return [f"{p.key} -> {p.target}.{path}" for p in params for path in p.paths if not owned(p.target, path, strategy_keys)]


def as_plain(params, constraints) -> tuple[list[dict], list[dict]]:
    """The settings and constraints as plain data: {name, kind, low, high, step} (floats also log False) and {terms, low, high}."""
    items = [{"name": p.key, "kind": p.kind, "low": p.low, "high": p.high, "step": p.step} | ({"log": False} if p.kind == "float" else {})
             for p in params]
    return items, [{"terms": dict(c.terms), "low": c.low, "high": c.high} for c in constraints]
