"""The Evaluator's import rules (Q11, 28 Dec 2026): evaluator/core imports only the standard library, numpy, pandas and
evaluator.core; nothing in evaluator imports another layer but portfolio.api, and that only in its one adapter; nothing in it
writes a file (the Engine and the backtest write what it works out)."""

import re
import sys
from pathlib import Path

from tests.portfolio.test_boundary import imported_modules, within

REPO = Path(__file__).resolve().parents[2]
PKG = REPO / "evaluator"
SKIP_DIRS = {".venv", "__pycache__", ".pytest_cache"}
LAYERS = ("app", "backtest", "hpo", "risk", "marketdata", "news", "health", "strategy_sdk", "portfolio")
WRITES = re.compile(r"\.write_text\(|\.write_bytes\(|open\([^)]*['\"][wa]|\.to_csv\(|\.to_json\(|\.mkdir\(|\.unlink\(")


def files(root: Path) -> list[Path]:
    return [p for p in root.rglob("*.py") if not SKIP_DIRS & set(p.relative_to(root).parts)]


def modules(path: Path) -> set[str]:
    package = ".".join(["evaluator", *path.relative_to(PKG).parent.parts])
    return imported_modules(path.read_text(encoding="utf-8"), package)


def test_core_imports_only_stdlib_numpy_pandas():
    found = files(PKG / "core")
    assert len(found) >= 5
    for path in found:
        bad = {n for n in modules(path)
               if n.split(".")[0] not in sys.stdlib_module_names and n.split(".")[0] not in ("numpy", "pandas") and not within(n, "evaluator.core")}
        assert not bad, f"{path.name} imports {sorted(bad)}"


def test_only_the_portfolio_adapter_asks_another_layer_and_only_its_api():
    for path in files(PKG):
        rel = path.relative_to(PKG).as_posix()
        for n in modules(path):
            if n.split(".")[0] in LAYERS:
                assert rel == "adapters/portfolio.py" and within(n, "portfolio.api"), f"evaluator/{rel} imports {n}"


def test_nothing_in_the_evaluator_writes_a_file():
    for path in files(PKG):
        assert not WRITES.search(path.read_text(encoding="utf-8")), f"evaluator/{path.relative_to(PKG)} writes"
