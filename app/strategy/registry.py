"""Strategy registry: maps a strategy name to the factory that builds it from the run's config."""

from collections.abc import Callable

from app.strategy.base import Strategy

STRATEGIES: dict[str, Callable[[dict], Strategy]] = {}


def strategy_for(cfg: dict) -> Strategy:
    """Build the strategy named by cfg["strategy"]["name"]; an unknown name raises ValueError listing the known ones."""
    name = cfg["strategy"]["name"]
    if name not in STRATEGIES:
        raise ValueError(f"unknown strategy {name!r}; known: {', '.join(sorted(STRATEGIES)) or '(none)'}")
    return STRATEGIES[name](cfg)
