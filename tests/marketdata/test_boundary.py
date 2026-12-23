"""The import boundary: marketdata stands alone, and its core is pure."""

import ast
import sys
import unittest
from pathlib import Path

PKG = Path(__file__).resolve().parents[2] / "marketdata"
SKIP_DIRS = {".venv", "__pycache__", ".pytest_cache"}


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
    """Dotted package a file under marketdata/ belongs to, e.g. marketdata.core."""
    return ".".join(["marketdata", *path.relative_to(PKG).parent.parts])


def core_allowed(name: str) -> bool:
    top = name.split(".")[0]
    return top in sys.stdlib_module_names or top in {"pandas", "numpy"} or name == "marketdata.core" or name.startswith("marketdata.core.")


class Boundary(unittest.TestCase):
    def test_core_imports_nothing_from_repo(self):
        files = package_files(PKG / "core")
        self.assertTrue(files, "marketdata/core has no modules")
        for path in files:
            bad = {n for n in imported_modules(path.read_text(encoding="utf-8"), module_package(path)) if not core_allowed(n)}
            self.assertFalse(bad, f"{path.name} imports {sorted(bad)}")

    def test_package_imports_nothing_from_app(self):
        files = package_files(PKG)
        self.assertTrue(files)
        for path in files:
            names = imported_modules(path.read_text(encoding="utf-8"), module_package(path))
            bad = {n for n in names if n.split(".")[0] in {"app", "backtest", "hpo"}}
            self.assertFalse(bad, f"{path} imports {sorted(bad)}")

    def test_checker_sees_bad_imports(self):
        src = "import os\nfrom app.shared import runs\ndef f():\n    import requests\nfrom . import models\nfrom ..errors import Busy\n"
        names = imported_modules(src, "marketdata.core")
        self.assertEqual(names, {"os", "app.shared", "requests", "marketdata.core", "marketdata.errors"})
        self.assertEqual({n for n in names if not core_allowed(n)}, {"app.shared", "requests", "marketdata.errors"})
