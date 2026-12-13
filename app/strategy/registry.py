"""Strategy registry: maps a strategy name to the factory that builds it from the run's config."""

from collections.abc import Callable

from app.strategy.base import Strategy
from app.strategy.live_rules import LiveRules


def _live_rules(cfg: dict) -> LiveRules:
    s = cfg["strategy"]
    return LiveRules(cfg["risk"], cfg["analyst"], s.get("restartAfter"), s.get("singlePath", True))


STRATEGIES: dict[str, Callable[[dict], Strategy]] = {"live_rules": _live_rules}


def strategy_for(cfg: dict) -> Strategy:
    """Build the strategy named by cfg["strategy"]["name"]; an unknown name raises ValueError listing the known ones."""
    name = cfg["strategy"]["name"]
    if name not in STRATEGIES:
        raise ValueError(f"unknown strategy {name!r}; known: {', '.join(sorted(STRATEGIES)) or '(none)'}")
    return STRATEGIES[name](cfg)
