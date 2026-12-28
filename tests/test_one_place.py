"""Every setting has one place (risk plan Task 10; Deba: "Duplicate config should be removed").

The sources: each app/config/*.json, the portfolio's cost model (portfolio/config/costs.json), backtest/config/backtest.json,
market data's live cap buckets (marketdata/config.json liveBuckets), the Evaluator's settings (evaluator/config.json: the figures'
conventions, the tax schedule, the pass rule and the overfitting limits) and the account.json schema (risk.core.account). A setting's key
path (dotted, a list is one setting) may appear in one source only: a path in two sources, or one inside the other (stops and
stops.atrPeriod), fails. A strategy's settings are its own params, in its settings files in STRATEGY_HOME (strategy_sdk), never in
these files. app/config/risk.json, which held strategy settings and plumbing copied into live.json, is gone, and no code names it."""

import json
import re
from itertools import combinations
from pathlib import Path

import pytest

from risk.core import account as account_schema

REPO = Path(__file__).resolve().parents[1]

# Key paths that may sit in two sources, each with the reason both files must hold it. Empty: every setting has one place.
ALLOWED: dict[str, str] = {}


def leaves(node, prefix: str = "") -> set[str]:
    """The dotted key paths of every leaf of a JSON object (a list or a value is a leaf; "_note" and "_comment" text are not settings, and an empty
    object sets nothing: backtest.json's costs {} and strategy.params {} are where an overlay may change the cost model or a
    setting, not a second copy of them)."""
    if not isinstance(node, dict):
        return {prefix} if prefix else set()
    out: set[str] = set()
    for key, value in node.items():
        if key not in ("_note", "_comment"):
            out |= leaves(value, f"{prefix}.{key}" if prefix else key)
    return out


def account_paths() -> set[str]:
    """account.json's key paths: a full account (the backtest's default, cushion rule) and the steps rule's drawdown keys."""
    doc = json.loads((REPO / "backtest/config/accounts/default.json").read_text(encoding="utf-8"))
    assert set(doc) == set(account_schema.TOP_KEYS), "the default account must hold every top-level key of the schema"
    return leaves(doc) | {f"drawdown.{k}" for k in (*account_schema.STEPS_KEYS, "restartFrom")}


def sources() -> dict[str, set[str]]:
    found = {path.relative_to(REPO).as_posix(): leaves(json.loads(path.read_text(encoding="utf-8")))
             for path in sorted((REPO / "app/config").glob("*.json"))}
    found["portfolio/config/costs.json"] = leaves(json.loads((REPO / "portfolio/config/costs.json").read_text(encoding="utf-8")))
    found["backtest/config/backtest.json"] = leaves(json.loads((REPO / "backtest/config/backtest.json").read_text(encoding="utf-8")))
    market = json.loads((REPO / "marketdata/config.json").read_text(encoding="utf-8"))
    found["marketdata/config.json liveBuckets"] = leaves({"liveBuckets": market["liveBuckets"]})  # the live cap buckets, moved from app/config
    found["evaluator/config.json"] = leaves(json.loads((REPO / "evaluator/config.json").read_text(encoding="utf-8")))
    found["account.json (risk.core.account)"] = account_paths()
    return found


def overlap(a: str, b: str) -> bool:
    return a == b or a.startswith(b + ".") or b.startswith(a + ".")


def test_the_sources_are_read() -> None:
    found = sources()
    assert {"portfolio/config/costs.json", "app/config/engine.json", "marketdata/config.json liveBuckets", "evaluator/config.json"} <= set(found)
    assert not (REPO / "app/config/live.json").exists()  # folded into engine.json, its evaluator and tax into evaluator/config.json
    assert all(found.values()), "a source without one setting is not being read"


def test_no_setting_in_two_places() -> None:
    clashes = [f"{p} ({a}) / {q} ({b})" for (a, pa), (b, pb) in combinations(sources().items(), 2)
               for p in sorted(pa) for q in sorted(pb) if overlap(p, q) and not (p == q and p in ALLOWED)]
    assert clashes == [], "a setting set in two places:\n" + "\n".join(clashes)


def test_every_allowance_is_still_needed() -> None:
    found = sources()
    for name in ALLOWED:
        assert sum(name in paths for paths in found.values()) >= 2, f"{name} is in ALLOWED but no longer in two sources"


def test_risk_json_is_gone() -> None:
    assert not (REPO / "app/config/risk.json").exists()
    named = [f.relative_to(REPO).as_posix() for folder in ("app", "backtest", "hpo", "risk", "portfolio", "marketdata")
             for f in (REPO / folder).rglob("*.py") if ".venv" not in f.parts and re.search(r"config/risk\.json", f.read_text(encoding="utf-8"))]
    assert named == []


@pytest.mark.parametrize(("a", "b", "clash"), [("stops", "stops.atrPeriod", True), ("tax.rates", "tax.deferral", False),
                                               ("paths.logs", "paths.logs", True), ("lock", "locked", False)])
def test_overlap(a: str, b: str, clash: bool) -> None:
    assert overlap(a, b) is clash and overlap(b, a) is clash
