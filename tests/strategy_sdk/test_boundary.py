"""The SDK's import rules (design 6.2): strategy_sdk/core imports only the standard library, numpy, pandas and strategy_sdk.core;
nothing in strategy_sdk imports app, backtest, hpo or risk; marketdata.api and portfolio.api only in their one adapter each."""

import sys
from pathlib import Path

from tests.portfolio.test_boundary import imported_modules, within

REPO = Path(__file__).resolve().parents[2]
PKG = REPO / "strategy_sdk"
SKIP_DIRS = {".venv", "__pycache__", ".pytest_cache"}
NEVER = ("app", "backtest", "hpo", "risk")
ONLY_IN = {"marketdata.api": "adapters/marketdata.py", "portfolio.api": "adapters/portfolio.py"}


def files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*.py") if not SKIP_DIRS & set(p.relative_to(root).parts)]


def modules(path: Path) -> set[str]:
    package = ".".join(["strategy_sdk", *path.relative_to(PKG).parent.parts])
    return imported_modules(path.read_text(encoding="utf-8"), package)


def test_core_imports_only_stdlib_numpy_pandas():
    found = files(PKG / "core")
    assert found
    for path in found:
        bad = {n for n in modules(path)
               if n.split(".")[0] not in sys.stdlib_module_names and n.split(".")[0] not in ("numpy", "pandas")
               and not within(n, "strategy_sdk.core")}
        assert not bad, f"{path.name} imports {sorted(bad)}"


def test_package_never_imports_app_backtest_hpo_risk():
    for path in files(PKG):
        bad = {n for n in modules(path) if n.split(".")[0] in NEVER}
        assert not bad, f"{path.relative_to(PKG)} imports {sorted(bad)}"


def test_marketdata_and_portfolio_only_in_their_adapter():
    for path in files(PKG):
        rel = path.relative_to(PKG).as_posix()
        for n in modules(path):
            root = n.split(".")[0]
            if root in ("marketdata", "portfolio"):
                allowed = [m for m, only in ONLY_IN.items() if only == rel]
                assert any(within(n, m) or m.startswith(n) for m in allowed), f"strategy_sdk/{rel} imports {n}"
