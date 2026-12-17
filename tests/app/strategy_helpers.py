"""Shared helpers for the strategy tests: the live risk and analyst configs, and those configs with backtest overlays'
overrides applied and validated by the app."""

import copy
import json
from pathlib import Path

from app.analyst import common as analyst_common
from app.risk import common as risk_common

OVERLAYS = Path(__file__).resolve().parents[2] / "backtest" / "config"


def deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def live_configs() -> tuple[dict, dict]:
    return risk_common.load_config("run"), analyst_common.load_config()


def overlaid(*names: str) -> tuple[dict, dict]:
    """(risk, analyst): the live configs with the overlays' overrides deep-merged in order, then validated by the app."""
    risk, analyst = live_configs()
    for name in names:
        over = json.loads((OVERLAYS / name).read_text(encoding="utf-8"))["overrides"]
        risk, analyst = deep_merge(risk, over.get("risk", {})), deep_merge(analyst, over.get("analyst", {}))
    analyst_common.validate(analyst)
    risk_common.validate(risk, "run")
    return risk, analyst
