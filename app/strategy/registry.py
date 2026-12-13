"""Strategy registry: maps a strategy name to its class and to the factory that builds it from the run's config."""

from collections.abc import Callable

from app.strategy.base import Strategy
from app.strategy.live_rules import LiveRules
from app.strategy.simple import Simple

CLASSES: dict[str, type] = {"live_rules": LiveRules, "simple": Simple}


def _builder(cls: type) -> Callable[[dict], Strategy]:
    def build(cfg: dict) -> Strategy:
        s = cfg["strategy"]
        return cls(cfg["risk"], cfg["analyst"], s.get("restartAfter"), s.get("singlePath", True))

    return build


STRATEGIES: dict[str, Callable[[dict], Strategy]] = {name: _builder(cls) for name, cls in CLASSES.items()}


def _unknown(name: str) -> ValueError:
    return ValueError(f"unknown strategy {name!r}; known: {', '.join(sorted(STRATEGIES)) or '(none)'}")


def strategy_class(name: str) -> type:
    """The class registered under name (its tunables() and apply_params()); an unknown name raises strategy_for's ValueError."""
    if name not in CLASSES:
        raise _unknown(name)
    return CLASSES[name]


def strategy_for(cfg: dict) -> Strategy:
    """Build the strategy named by cfg["strategy"]["name"]; an unknown name raises ValueError listing the known ones."""
    name = cfg["strategy"]["name"]
    if name not in STRATEGIES:
        raise _unknown(name)
    return STRATEGIES[name](cfg)
