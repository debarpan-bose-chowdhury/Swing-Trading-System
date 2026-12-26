"""A STRATEGY_HOME for tests: strategies live outside the repository, so a test that loads one copies examples/momentum_rotation
into a temp folder and points STRATEGY_HOME at it (the suites' conftest files do this for every test)."""

import os
import shutil
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SAMPLE = REPO / "examples" / "momentum_rotation"


def home_with_sample(root: Path) -> Path:
    """A STRATEGY_HOME holding a fresh copy of the sample and no strategy memory: under root, or under SAMPLE_COPY_HOME when set (a
    folder that outlives the run, for a coverage report of the sample's copy, shared by every test: the memory a daily run left
    there, _state, goes too, so no test starts from another's)."""
    home = Path(os.environ.get("SAMPLE_COPY_HOME", root)) / "strategies"
    shutil.rmtree(home / "momentum_rotation", ignore_errors=True)
    shutil.rmtree(home / "_state", ignore_errors=True)
    shutil.copytree(SAMPLE, home / "momentum_rotation", ignore=shutil.ignore_patterns("__pycache__"))
    return home


def accept_sample(risk_home: Path, strategy_home: Path) -> None:
    """RISK_HOME at risk_home with the repo's default account (momentum_rotation live on regime_weekly, on paper with
    vol_adjusted_monthly), its two settings files and the sample's code fingerprint in strategy_home, accepted as `python -m risk
    accept` would."""
    import json
    from datetime import datetime

    from app.shared.clock import IST
    from risk.home import code_entries
    from risk.store.sqlite import RiskStore
    from strategy_sdk import api as sdk

    text = (REPO / "backtest" / "config" / "accounts" / "default.json").read_text(encoding="utf-8")
    doc = json.loads(text)
    (risk_home / "values").mkdir(parents=True, exist_ok=True)
    (risk_home / "account.json").write_text(text, encoding="utf-8")
    values = {}
    for ref in [doc["live"], *doc["paper"]]:
        body = (SAMPLE / "settings" / Path(ref["values"]).name).read_text(encoding="utf-8")
        (risk_home / ref["values"]).write_text(body, encoding="utf-8")
        values[ref["values"]] = body
    prints = code_entries({"momentum_rotation": sdk.fingerprint("momentum_rotation", strategy_home)})
    with RiskStore.open(risk_home, readonly=False) as store:
        last = store.accepted()
        store.accept(text, values | prints, datetime.now(IST), expected_version=None if last is None else last.version_no)
