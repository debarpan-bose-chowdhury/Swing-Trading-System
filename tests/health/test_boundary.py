"""The health layer's import rules (CONVENTIONS §7): health/ stands alone on the standard library (it asks the layers through their
commands, never by import); health/core imports only the standard library and itself."""

import sys
from pathlib import Path

from tests.marketdata.test_boundary import imported_modules

PKG = Path(__file__).resolve().parents[2] / "health"


def breaks(rel: str, source: str) -> set[str]:
    package = ".".join(["health", *Path(rel).parent.parts])
    names = {n for n in imported_modules(source, package) if n.split(".")[0] not in sys.stdlib_module_names}
    if rel.startswith("core/"):
        return {n for n in names if n != "health.core" and not n.startswith("health.core.")}
    return {n for n in names if n.split(".")[0] != "health"}


def test_health_imports_only_what_it_may():
    files = {p.relative_to(PKG).as_posix(): p for p in PKG.rglob("*.py") if ".venv" not in p.parts}
    assert {"cli.py", "core/model.py", "core/verdict.py", "adapters/process.py", "serve.py"} <= files.keys()
    assert {rel: bad for rel, p in files.items() if (bad := breaks(rel, p.read_text(encoding="utf-8")))} == {}


def test_checker_sees_bad_imports():
    assert breaks("core/x.py", "import json\nfrom health.core.model import Status\nfrom health import config\nimport risk.api") == {"health", "risk.api"}
    assert breaks("cli.py", "import marketdata.api\nimport app.cli\nfrom health.core import verdict\n") == {"marketdata.api", "app.cli"}
