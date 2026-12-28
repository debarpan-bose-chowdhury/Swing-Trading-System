"""The Engine's import boundary (the other layers' rule): app/core is pure (standard library and app.core only); app/adapters never
import app/services (services use adapters, not the other way); every other layer is reached through its api only (marketdata.api,
portfolio.api, risk.api, strategy_sdk.api, evaluator.api), never its core, store, adapters or errors; no layer above the Engine (backtest, hpo) and no
news; no third-party package but pandas and numpy."""

import sys
from pathlib import Path

from tests.portfolio.test_boundary import imported_modules, within

PKG = Path(__file__).resolve().parents[2] / "app"
SKIP_DIRS = {".venv", "__pycache__", ".pytest_cache", "data", "config"}
LAYERS = ("marketdata", "portfolio", "risk", "strategy_sdk", "evaluator")
THIRD_PARTY = ("pandas", "numpy")


def files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*.py") if not SKIP_DIRS & set(p.relative_to(PKG).parts)]


def package_of(path: Path) -> str:
    return ".".join(["app", *path.relative_to(PKG).parent.parts])


def core_breaks(names: set[str]) -> set[str]:
    return {n for n in names if n.split(".")[0] not in sys.stdlib_module_names and n != "app" and not within(n, "app.core")}


def breaks(rel: str, names: set[str]) -> set[str]:
    """Imports of app/<rel> outside the rules. A bare layer name (`from risk import api`) is the parent of what it brings in."""
    bad = set()
    for n in names:
        top = n.split(".")[0]
        ok = (top in sys.stdlib_module_names or top in THIRD_PARTY or (top == "app" and not (rel.startswith("adapters/") and within(n, "app.services")))
              or (top in LAYERS and (n == top or within(n, f"{top}.api"))))
        if not ok:
            bad.add(n)
    return bad


def test_core_imports_only_stdlib():
    found = files(PKG / "core")
    assert found, "app/core has no modules"
    for path in found:
        bad = core_breaks(imported_modules(path.read_text(encoding="utf-8"), package_of(path)))
        assert not bad, f"{path.name} imports {sorted(bad)}"


def test_the_engine_asks_other_layers_through_their_api_only():
    for path in files(PKG):
        rel = path.relative_to(PKG).as_posix()
        bad = breaks(rel, imported_modules(path.read_text(encoding="utf-8"), package_of(path)))
        assert not bad, f"{rel} imports {sorted(bad)}"


def test_checker_sees_bad_imports():
    core = lambda src: core_breaks(imported_modules(src, "app.core"))
    assert core("import os\nfrom . import clock\nfrom app.core.home import VARIABLE\n") == set()
    assert core("import pandas\nfrom app.services import run\nfrom app import cli\n") == {"pandas", "app.services", "app.services.run", "app.cli"}
    one = lambda rel, src: breaks(rel, imported_modules(src, "app." + rel.split("/")[0]))
    assert one("services/run.py", "from risk.api import Review\nfrom portfolio import api\nimport pandas as pd\nfrom app.adapters import market\n") == set()
    assert one("services/run.py", "from risk.core.manager import Review\nimport backtest.run\nimport news.api\nimport duckdb\n") == {
        "risk.core.manager", "risk.core.manager.Review", "backtest.run", "news.api", "duckdb"}
    assert one("adapters/market.py", "from app.services import common\nfrom marketdata.errors import Busy\n") == {
        "app.services", "app.services.common", "marketdata.errors", "marketdata.errors.Busy"}
    assert one("services/x.py", "from strategy_sdk.core.types import Order\nfrom portfolio.store import replay\n") == {
        "strategy_sdk.core.types", "strategy_sdk.core.types.Order", "portfolio.store", "portfolio.store.replay"}
