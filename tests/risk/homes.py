"""A risk home for the store and command tests: the schema example as account.json, with its two values files, in a folder
outside the repository."""

import json
from pathlib import Path

from tests.risk.factory import EXAMPLE

VALUES = {"values/live_rules.json": {"strategy": "live_rules", "params": {"stop_atr_mult": 2.0}},
          "values/simple.json": {"strategy": "simple", "params": {"lookback_days": 252}}}


def simple_values(lookback_days: int) -> dict:
    """simple.json's document with another lookback (an edit the owner makes)."""
    return {"strategy": "simple", "params": {"lookback_days": lookback_days}}


# The two strategies the example account names, at the versions its pins match, each taking the setting its values file holds.
STRATEGY = """from strategy_sdk import ExitPlan, Param, Ranked, RunPlan, Strategy, Targets, Universe


class {cls}(Strategy):
    name = "{name}"
    version = "{version}"
    params = {{"{param}": {spec}}}
    warmup_days = 20

    def schedule(self, ctx):
        return RunPlan(True, False, ctx.day)

    def universe(self, ctx):
        return Universe({{}}, source="test")

    def score(self, ctx, universe):
        raise AssertionError("never scored")

    def rank(self, ctx, scores, universe):
        return Ranked(())

    def exits(self, ctx):
        return ExitPlan()

    def weights(self, ctx, ranked, exits):
        return Targets(())
"""
CODE = {"live_rules": dict(cls="LiveRules", version="1.0.0", param="stop_atr_mult", spec="Param.float(0.5, 5.0, default=2.0)"),
        "simple": dict(cls="Simple", version="0.3.0", param="lookback_days", spec="Param.int(5, 400, default=252)")}


def make_home(root: Path, account: dict | None = None, bom: bool = False) -> Path:
    """root/home holding account.json (the example unless given) and the example's values files; bom writes a UTF-8 BOM first,
    as Windows Notepad may."""
    home = root / "home"
    (home / "values").mkdir(parents=True, exist_ok=True)
    text = json.dumps(EXAMPLE if account is None else account, indent=2)
    (home / "account.json").write_text(("\ufeff" if bom else "") + text, encoding="utf-8")
    for rel, doc in VALUES.items():
        (home / rel).write_text(json.dumps(doc), encoding="utf-8")
    return home


def make_strategies(root: Path, names: tuple[str, ...] = ("live_rules", "simple")) -> Path:
    """root/strategies, a STRATEGY_HOME with a folder per named strategy: the example's two load with their values files (risk
    accept fingerprints each and loads each entry as the daily run will); any other name is a placeholder file."""
    home = root / "strategies"
    for name in names:
        (home / name).mkdir(parents=True, exist_ok=True)
        code = STRATEGY.format(name=name, **CODE[name]) if name in CODE else f"# {name}\n"
        (home / name / "strategy.py").write_text(code, encoding="utf-8")
    return home


def edit_account(home: Path, **changes: object) -> None:
    """Rewrites home's account.json with top-level keys replaced."""
    doc = json.loads((home / "account.json").read_text(encoding="utf-8-sig"))
    doc.update(changes)
    (home / "account.json").write_text(json.dumps(doc, indent=2), encoding="utf-8")
