"""The core import boundary: hpo/core (every module, sub-packages included) imports only the standard library, numpy,
pandas, optuna and hpo.core itself, and imports nothing by name at run time (importlib.import_module, __import__)."""

import ast
import sys
from pathlib import Path

CORE = Path(__file__).resolve().parents[2] / "hpo" / "core"
ALLOWED = {"numpy", "pandas", "optuna", "hpo"}
DYNAMIC = {"import_module", "__import__"}


def _imports(path: Path, core: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    package = ["hpo", *path.parent.relative_to(core.parent).parts]
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level > len(package):
                found.append("<relative import above hpo>")
            elif node.level:
                found.append(".".join(package[: len(package) + 1 - node.level] + ([node.module] if node.module else [])))
            else:
                found.append(node.module)
        elif isinstance(node, ast.Call):
            func = node.func
            name = func.attr if isinstance(func, ast.Attribute) else func.id if isinstance(func, ast.Name) else None
            if name in DYNAMIC:
                found.append(f"<{name} call>")
    return found


def _allowed(module: str) -> bool:
    top = module.split(".")[0]
    if top == "hpo":
        return module == "hpo.core" or module.startswith("hpo.core.")
    return top in sys.stdlib_module_names or top in ALLOWED


def _violations(core: Path) -> list[str]:
    files = sorted(core.rglob("*.py"))
    assert files, f"no modules under {core}"
    return [f"{path.relative_to(core).as_posix()}: {module}" for path in files for module in _imports(path, core) if not _allowed(module)]


def test_core_imports_nothing_from_repo():
    bad = _violations(CORE)
    assert not bad, f"hpo/core imports outside its boundary: {bad}"


def test_the_check_sees_nested_modules_and_dynamic_imports(tmp_path):
    core = tmp_path / "hpo" / "core"
    (core / "inner").mkdir(parents=True)
    (core / "ok.py").write_text("import json\nfrom . import files\n", encoding="utf-8")
    (core / "inner" / "deep.py").write_text("from backtest import run\nfrom .. import files\nfrom ... import engines\n", encoding="utf-8")
    (core / "loader.py").write_text("import importlib\nimportlib.import_module('app')\n__import__('backtest')\n", encoding="utf-8")
    (core / "too_far.py").write_text("from ... import x\n", encoding="utf-8")
    assert _violations(core) == ["inner/deep.py: backtest", "inner/deep.py: hpo", "loader.py: <import_module call>",
                                 "loader.py: <__import__ call>", "too_far.py: <relative import above hpo>"]
