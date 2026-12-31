"""The read API's argument checks and the decorator that runs each of its calls in one store session."""

import functools
from collections.abc import Callable
from typing import Any

PIT_RULES = ("sizes", "rankWindow", "rankMinObs", "excludePattern", "scopeTop")


def reads(method: Callable) -> Callable:
    """Run a MarketData method in one session of the store (Shared.session): one connection, one snapshot a call."""

    @functools.wraps(method)
    def call(self: Any, *args: object, **kwargs: object) -> object:
        with self._shared.session():
            return method(self, *args, **kwargs)

    return call


def earlier(a: str | None, b: str | None) -> str | None:
    return min(d for d in (a, b) if d is not None) if a is not None or b is not None else None


def mode(adjust: str) -> str:
    if adjust not in ("raw", "splits", "total"):
        raise ValueError(f"adjust must be raw, splits or total, got {adjust!r}")
    return adjust


def pit_rules(rules: dict) -> dict:
    unknown = sorted(set(rules) - set(PIT_RULES))
    missing = [k for k in PIT_RULES[:3] if k not in rules]
    if unknown or missing:
        raise ValueError(f"pit rules need {list(PIT_RULES[:3])} (optional {list(PIT_RULES[3:])}): missing {missing}, unknown {unknown}")
    if rules["rankWindow"] < 1:
        raise ValueError(f"pit rules: rankWindow must be a window of 1 session or more, got {rules['rankWindow']}")
    if not 1 <= rules["rankMinObs"] <= rules["rankWindow"]:  # more days than the window holds: every group would be empty
        raise ValueError(f"pit rules: rankMinObs must be from 1 to rankWindow ({rules['rankWindow']}), got {rules['rankMinObs']}")
    return rules
