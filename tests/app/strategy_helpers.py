"""Shared helpers for the strategy tests: live_rules' configs (its default values file built with analyst.json and the cap buckets,
app.strategy.configs), and those configs with backtest overlays' overrides applied and validated by the app."""

import json
from pathlib import Path

from app.strategy import configs
from app.strategy.configs import deep_merge
from app.strategy.live_rules import LiveRules

OVERLAYS = Path(__file__).resolve().parents[2] / "backtest" / "config"
OLD_OVERLAYS = Path(__file__).resolve().parent / "fixtures" / "old_overlays"  # the old simple overlays, for the old strategy's tests until the cleanup
__all__ = ["OLD_OVERLAYS", "OVERLAYS", "accept_live", "deep_merge", "live_configs", "overlaid"]


def live_configs() -> tuple[dict, dict]:
    """(risk, analyst) of live_rules on its default values."""
    return configs.build(configs.default_values(LiveRules))


def overlaid(*names: str) -> tuple[dict, dict]:
    """(risk, analyst): live_rules' configs with the overlays' overrides deep-merged in order, then validated by the app."""
    over: dict = {"risk": {}, "analyst": {}}
    for name in names:
        doc = json.loads((OLD_OVERLAYS / name).read_text(encoding="utf-8"))["overrides"]
        over = {part: deep_merge(over[part], doc.get(part, {})) for part in over}
    return configs.build(configs.default_values(LiveRules), over)


def accept_live(home: Path, values: dict | None = None) -> dict:
    """RISK_HOME at home with the backtest's default account's limits, live_rules live (the old Friday analyst stage's strategy,
    until the cleanup removes both) and no paper entry, and its values file (values, or live_rules' default values), accepted as
    `python -m risk accept` would. The values it accepted."""
    from datetime import datetime

    from app.shared.clock import IST
    from risk.store.sqlite import RiskStore

    doc = json.loads((OVERLAYS / "accounts" / "default.json").read_text(encoding="utf-8")) | {"paper": [], "live": {
        "strategy": "live_rules", "pin": "1.0.x", "values": "values/live_rules.json", "since": None}}
    values = configs.default_values(LiveRules) if values is None else values
    (home / "values").mkdir(parents=True, exist_ok=True)
    text, body = json.dumps(doc, indent=2), json.dumps(values, indent=2)
    (home / "account.json").write_text(text, encoding="utf-8")
    (home / doc["live"]["values"]).write_text(body, encoding="utf-8")
    with RiskStore.open(home, readonly=False) as store:
        last = store.accepted()
        store.accept(text, {doc["live"]["values"]: body}, datetime.now(IST), expected_version=None if last is None else last.version_no)
    return values
