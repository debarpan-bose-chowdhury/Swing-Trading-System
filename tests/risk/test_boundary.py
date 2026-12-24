"""The risk manager's own import rules (CONVENTIONS §7, design §4); that risk/ imports nothing from app, backtest or hpo, and the
portfolio and market data only through their public surfaces, is test_conventions.test_layers'. Here: risk/core is pure (the
standard library and risk.core only); the portfolio record and the market data store are read only in risk/adapters/, each in its
own adapter (the portfolio adapter also uses the portfolio core's NAV and index rule and its view rule, so each rule has one
implementation); pandas only in the market data adapter; the Strategy SDK (fingerprints for the code lock) only in its adapter; no
strategy (the SDK and the sample) imports risk."""

import sys
from pathlib import Path

from tests.portfolio.test_boundary import imported_modules, within

REPO = Path(__file__).resolve().parents[2]
PKG = REPO / "risk"
SKIP_DIRS = {".venv", "__pycache__", ".pytest_cache"}
ONLY_IN = {"portfolio.api": "adapters/portfolio.py", "portfolio.core.valuation": "adapters/portfolio.py", "portfolio.core.view": "adapters/portfolio.py",
           "marketdata.api": "adapters/marketdata.py", "pandas": "adapters/marketdata.py",
           "strategy_sdk.api": "adapters/strategies.py", "strategy_sdk.core.errors": "adapters/strategies.py"}
KEPT = {m.split(".")[0] for m in ONLY_IN}  # packages risk/ may import only where ONLY_IN says


def package_files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*.py") if not SKIP_DIRS & set(p.relative_to(root).parts)]


def module_package(path: Path, root: Path, name: str) -> str:
    return ".".join([name, *path.relative_to(root).parent.parts])


def core_breaks(names: set[str]) -> set[str]:
    return {n for n in names if n.split(".")[0] not in sys.stdlib_module_names and n != "risk" and not within(n, "risk.core")}


def package_breaks(rel: str, names: set[str]) -> set[str]:
    """Imports of risk/<rel> of the portfolio, the market data store or pandas that ONLY_IN does not allow in that one file. A
    bare parent package (`portfolio`, `marketdata`) is the parent of a `from … import` and is judged by the names it brings in."""
    allowed = tuple(m for m, only in ONLY_IN.items() if only == rel)
    parents = {p for m in allowed for p in (".".join(m.split(".")[:i]) for i in range(1, len(m.split("."))))}
    return {n for n in names if n.split(".")[0] in KEPT and not (n in parents or any(within(n, m) for m in allowed))}


def strategy_breaks(names: set[str]) -> set[str]:
    return {n for n in names if within(n, "risk")}


def test_core_imports_only_stdlib():
    files = package_files(PKG / "core")
    assert files, "risk/core has no modules"
    for path in files:
        bad = core_breaks(imported_modules(path.read_text(encoding="utf-8"), module_package(path, PKG, "risk")))
        assert not bad, f"{path.name} imports {sorted(bad)}"


def test_package_imports_allowed():
    files = package_files(PKG)
    assert {"adapters/portfolio.py", "adapters/marketdata.py", "api.py"} <= {p.relative_to(PKG).as_posix() for p in files}
    for path in files:
        rel = path.relative_to(PKG).as_posix()
        bad = package_breaks(rel, imported_modules(path.read_text(encoding="utf-8"), module_package(path, PKG, "risk")))
        assert not bad, f"risk/{rel} imports {sorted(bad)}"


def test_no_strategy_imports_risk():
    """A strategy asks the risk manager nothing: the SDK hands it the limits (Deba: "Every signal is protected by risk manager"),
    so neither the SDK nor the sample strategy imports risk."""
    for root, name in ((REPO / "strategy_sdk", "strategy_sdk"), (REPO / "examples" / "momentum_rotation", "momentum_rotation")):
        files = [f for f in package_files(root) if ".venv" not in f.parts]
        assert files, f"{name} has no modules"
        for path in files:
            bad = strategy_breaks(imported_modules(path.read_text(encoding="utf-8"), module_package(path, root, name)))
            assert not bad, f"{name}/{path.relative_to(root).as_posix()} imports {sorted(bad)}"


def test_checker_sees_bad_imports():
    core = lambda src: core_breaks(imported_modules(src, "risk.core"))
    assert core("import math\nfrom . import checks\nfrom risk.core.ports import Facts\n") == set()
    assert core("import pandas\nfrom .. import adapters\nfrom risk.errors import Refused\nimport portfolio.api\n") == {
        "pandas", "risk.adapters", "risk.errors", "risk.errors.Refused", "portfolio.api"}
    pkg = lambda rel, src: package_breaks(rel, imported_modules(src, "risk"))
    assert pkg("api.py", "from risk.adapters import portfolio\nfrom risk.core.manager import review\nimport json\n") == set()
    assert pkg("api.py", "from portfolio.api import open_portfolio\nimport marketdata.api\nimport pandas\n") == {
        "portfolio.api", "portfolio.api.open_portfolio", "marketdata.api", "pandas"}
    assert pkg("adapters/portfolio.py", "from portfolio.api import open_portfolio\nfrom portfolio.core.valuation import nav_row\n") == set()
    assert pkg("adapters/portfolio.py", "from portfolio.store.sqlite import SqliteStore\nimport marketdata.api\n") == {
        "portfolio.store.sqlite", "portfolio.store.sqlite.SqliteStore", "marketdata.api"}
    assert pkg("adapters/marketdata.py", "from marketdata.api import MarketData\nimport pandas as pd\n") == set()
    assert pkg("adapters/marketdata.py", "from marketdata.core.calendar import Calendar\nfrom portfolio.api import charges\n") == {
        "marketdata.core.calendar", "marketdata.core.calendar.Calendar", "portfolio.api", "portfolio.api.charges"}
    assert strategy_breaks(imported_modules("from risk.api import review\nimport risk\n", "strategy_sdk")) == {"risk.api", "risk.api.review", "risk"}
    assert strategy_breaks(imported_modules("from strategy_sdk import Strategy\nimport riskless\n", "strategy_sdk")) == set()
