"""The core import boundary: hpo/core imports only the standard library, numpy, pandas, optuna and hpo.core itself."""

import ast
import sys
from pathlib import Path

CORE = Path(__file__).resolve().parents[2] / "hpo" / "core"
ALLOWED = {"numpy", "pandas", "optuna", "hpo"}


def _imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level > 2:
                found.append("<relative import above hpo>")
            elif node.level:
                package = ["hpo", "core"][: 3 - node.level]
                found.append(".".join(package + ([node.module] if node.module else [])))
            else:
                found.append(node.module)
    return found


def _allowed(module: str) -> bool:
    top = module.split(".")[0]
    if top == "hpo":
        return module == "hpo.core" or module.startswith("hpo.core.")
    return top in sys.stdlib_module_names or top in ALLOWED


def test_core_imports_nothing_from_repo():
    files = sorted(CORE.glob("*.py"))
    assert files, f"no modules under {CORE}"
    bad = [f"{path.name}: {module}" for path in files for module in _imports(path) if not _allowed(module)]
    assert not bad, f"hpo/core imports outside its boundary: {bad}"
