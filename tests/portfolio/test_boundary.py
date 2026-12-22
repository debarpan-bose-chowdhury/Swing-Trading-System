"""The import boundary: portfolio/core is pure (standard library and portfolio.core only); the rest of portfolio/ imports an
allowlist: the standard library, portfolio itself, pandas and requests (its own dependencies), and market data only through
marketdata.api, only in adapters/marketdata.py. Nothing from app/ (ADR 0011: the package is standalone). No new third-party
package slips in."""

import ast
import sys
from pathlib import Path

PKG = Path(__file__).resolve().parents[2] / "portfolio"
SKIP_DIRS = {".venv", "__pycache__", ".pytest_cache"}
THIRD_PARTY = ("pandas", "requests")
ALWAYS: tuple[str, ...] = ()
ONLY_IN = {"marketdata.api": "adapters/marketdata.py"}


def imported_modules(source: str, package: str) -> set[str]:
    """Absolute names a source file imports: `import a.b` gives a.b; `from a import b` gives a and a.b (b may be a module);
    relative imports are resolved against package."""
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                parts = package.split(".")[: len(package.split(".")) - node.level + 1]
                base = ".".join([*parts, node.module] if node.module else parts)
            else:
                base = node.module
            names.add(base)
            names.update(f"{base}.{alias.name}" for alias in node.names if alias.name != "*")
    return names


def package_files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*.py") if not SKIP_DIRS & set(p.relative_to(root).parts)]


def module_package(path: Path) -> str:
    return ".".join(["portfolio", *path.relative_to(PKG).parent.parts])


def within(name: str, module: str) -> bool:
    return name == module or name.startswith(module + ".")


def core_breaks(names: set[str]) -> set[str]:
    return {n for n in names if n.split(".")[0] not in sys.stdlib_module_names and n != "portfolio" and not within(n, "portfolio.core")}


def package_breaks(rel: str, names: set[str]) -> set[str]:
    """Imports of the file portfolio/<rel> outside the allowlist. A bare package name (`app`, `app.analyst`) is the parent of a
    `from … import` and is judged by the names it brings in."""
    allowed = ALWAYS + tuple(m for m, only in ONLY_IN.items() if only == rel)
    parents = {p for m in allowed for p in (".".join(m.split(".")[:i]) for i in range(1, len(m.split("."))))}
    bad = set()
    for n in names:
        top = n.split(".")[0]
        ok = (top in sys.stdlib_module_names or within(n, "portfolio") or top in THIRD_PARTY or n in parents
              or any(within(n, m) for m in allowed))
        if not ok:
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
    core = lambda src: core_breaks(imported_modules(src, "portfolio.core"))
    assert core("import os\nfrom . import lots\nfrom .lots import Lot\n") == set()
    assert core("import pandas\nfrom .. import adapters\nfrom app.cli import Busy\n") == {
        "pandas", "portfolio.adapters", "app.cli", "app.cli.Busy"}
    pkg = lambda rel, src: package_breaks(rel, imported_modules(src, "portfolio.services"))
    assert pkg("services/sync.py", "from portfolio.errors import Busy\nfrom portfolio import files\nimport pandas as pd\nimport requests\n") == set()
    assert pkg("services/sync.py", "from app.cli import Busy\nfrom app import fileio\n") == {"app.cli", "app.cli.Busy", "app", "app.fileio"}
    assert pkg("services/sync.py", "from app import analyst\nimport numpy\nimport marketdata.api\nimport backtest.run\n") == {
        "app", "app.analyst", "numpy", "marketdata.api", "backtest.run"}
    assert pkg("services/sync.py", "from app.analyst import costs\n") == {"app.analyst", "app.analyst.costs"}
    assert pkg("adapters/marketdata.py", "from marketdata.api import MarketData, Busy\n") == set()
    assert pkg("adapters/marketdata.py", "from marketdata.errors import Busy\nfrom marketdata.services import schedule\n") == {
        "marketdata.errors", "marketdata.errors.Busy", "marketdata.services", "marketdata.services.schedule"}
