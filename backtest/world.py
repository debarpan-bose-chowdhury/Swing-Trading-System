"""Everything a run needs, built once from the app configs, the backtest config and the stored data.

The app's config files are read as the base and edited in memory by backtest.json "overrides"; nothing is written back.
"""

import copy
import hashlib
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from app.analyst import common as analyst_common
from app.risk import common as risk_common
from backtest import config, prep, surv_proxy
from backtest.dividends import Dividends
from backtest.pit import PitData
from backtest.targets import Targets


def deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        out[k] = deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else copy.deepcopy(v)
    return out


def app_configs(cfg: dict) -> tuple[dict, dict]:
    """(risk config, analyst config): the live files with the backtest overrides applied and validated.

    The risk config's costs are the Analyst's cost model (risk validate reads them from analyst.json on disk), so they are set
    from the analyst config with overrides.analyst applied; overrides.risk.costs would be overwritten and is refused."""
    config.refuse_removed(cfg)  # e.g. a stale capital.composition: the analyst composition is the only one now
    if "costs" in cfg["overrides"]["risk"]:
        raise ValueError("overrides.risk.costs has no effect (the risk config reads the Analyst's costs): set overrides.analyst.costs")
    analyst = deep_merge(analyst_common.load_config(), cfg["overrides"]["analyst"])
    analyst_common.validate(analyst)
    risk = deep_merge(risk_common.load_config("run"), cfg["overrides"]["risk"])
    risk_common.validate(risk, "run")
    risk["costs"] = copy.deepcopy(analyst["costs"])
    return risk, analyst


def code_sha() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def config_hash(cfg: dict, risk: dict, analyst: dict) -> str:
    """Hash of everything that decides a result (paths excluded: they say where, not what)."""
    blob = json.dumps({"backtest": cfg, "risk": {k: v for k, v in risk.items() if k != "paths"},
                       "analyst": {k: v for k, v in analyst.items() if k != "paths"}}, sort_keys=True, default=str)
    return hashlib.sha256(blob.encode()).hexdigest()[:16]


@dataclass
class World:
    cfg: dict
    risk: dict
    analyst: dict
    data: PitData
    targets: Targets
    dividends: Dividends
    surveillance: object

    @classmethod
    def build(cls, cfg: dict) -> "World":
        risk, analyst = app_configs(cfg)
        data = prep.load_pit(cfg)
        return cls(cfg, risk, analyst, data, Targets(data, analyst), Dividends.load(Path(cfg["paths"]["data"]) / "dividends.csv"),
                   surv_proxy.surveillance_for(data, cfg))

    def first_known_regime(self) -> str:
        """First rebalance date whose active regime is known (the earliest day anything can be selected)."""
        h = self.targets.history
        return str(h[h.active_regime != "Unknown"].date.iloc[0])


def apply_set(cfg: dict, items: list[str]) -> dict:
    """--set risk.<path>=value / analyst.<path>=value: an in-memory edit of the live app configs, added to cfg["overrides"].

    The value is read as JSON (numbers, true/false, null, lists, objects), otherwise kept as text. Returns a new backtest config.
    """
    out = copy.deepcopy(cfg)
    for item in items:
        key, _, raw = item.partition("=")
        target, _, path = key.partition(".")
        if not raw or target not in ("risk", "analyst") or not path:
            raise ValueError(f"--set expects risk.<path>=value or analyst.<path>=value, got {item!r}")
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            value = raw
        node = out["overrides"][target]
        *parents, leaf = path.split(".")
        for k in parents:
            node = node.setdefault(k, {})
        node[leaf] = value
    return out


def apply_overlay(cfg: dict, path: str | list[str] | None) -> dict:
    """--overlay FILE: deep-merge a partial backtest.json (usually just {"overrides": {...}}) over cfg. Returns a new config.

    A list of files is merged in order, so a later file wins a key both set."""
    for p in [path] if isinstance(path, str) else path or []:
        cfg = deep_merge(cfg, json.loads(Path(p).read_text(encoding="utf-8")))
    return cfg
