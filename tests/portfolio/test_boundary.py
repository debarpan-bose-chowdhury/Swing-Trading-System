"""The import boundary: portfolio/core is pure (standard library only); the rest of portfolio/ reaches the repo through named adapters."""

import ast
import sys
from pathlib import Path

PKG = Path(__file__).resolve().parents[2] / "portfolio"
SKIP_DIRS = {".venv", "__pycache__", ".pytest_cache"}
# repo modules a portfolio file may import, by file (relative to portfolio/); every other file gets only ALWAYS
ALWAYS = {"app.cli", "app.fileio"}
ONLY_IN = {"app.analyst.costs": "adapters/app_costs.py", "marketdata": "adapters/marketdata.py"}


def imported_modules(source: str, package: str) -> set[str]:
    """Absolute names of every module a source file imports (relative imports resolved against package)."""
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")[: len(package.split(".")) - node.level + 1]
                names.add(".".join([*base, node.module] if node.module else base))
            else:
                names.add(node.module)
    return names


def package_files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*.py") if not SKIP_DIRS & set(p.relative_to(root).parts)]


def module_package(path: Path) -> str:
    return ".".join(["portfolio", *path.relative_to(PKG).parent.parts])


def core_breaks(names: set[str]) -> set[str]:
    return {n for n in names if n.split(".")[0] not in sys.stdlib_module_names and n != "portfolio" and not n.startswith("portfolio.")}


def package_breaks(rel: str, names: set[str]) -> set[str]:
    """Imports of the file portfolio/<rel> outside the rules: no backtest or hpo; app only app.cli and app.fileio (plus the cost model
    in its adapter); marketdata only in its adapter."""
    bad = set()
    for n in names:
        top = n.split(".")[0]
        costs = rel == ONLY_IN["app.analyst.costs"] and n in {"app.analyst", "app.analyst.costs"}  # `from app.analyst import costs`
        if (top in {"backtest", "hpo"} or (top == "app" and n != "app" and n not in ALWAYS and not costs)
                or (top == "marketdata" and rel != ONLY_IN["marketdata"])):
            bad.add(n)
    return bad


def test_core_imports_only_stdlib():
    files = package_files(PKG / "core")
    assert files, "portfolio/core has no modules"
    for path in files:
        bad = core_breaks(imported_modules(path.read_text(encoding="utf-8"), module_package(path)))
        assert not bad, f"{path.name} imports {sorted(bad)}"


def test_package_imports_allowed():
    for path in package_files(PKG):
        rel = path.relative_to(PKG).as_posix()
        bad = package_breaks(rel, imported_modules(path.read_text(encoding="utf-8"), module_package(path)))
        assert not bad, f"{rel} imports {sorted(bad)}"


def test_checker_sees_bad_imports():
    assert core_breaks({"os", "pandas", "portfolio.core.lots", "app.cli"}) == {"pandas", "app.cli"}
    assert package_breaks("services/sync.py", {"app.cli", "app.shared.market", "marketdata.api", "backtest.run"}) == {
        "app.shared.market", "marketdata.api", "backtest.run"}
    assert package_breaks("adapters/app_costs.py", {"app.analyst", "app.analyst.costs"}) == set()
    assert package_breaks("services/sync.py", {"app.analyst"}) == {"app.analyst"}
    assert package_breaks("adapters/marketdata.py", {"marketdata.api", "app.fileio"}) == set()
