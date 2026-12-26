"""The news layer's import rules (CONVENTIONS §7): news/ stands alone, on the standard library and requests; news/core is pure; the
network is reached in news/adapters only. That only marketdata/services/ calls it, through news.api, is test_conventions.test_layers'."""

import sys
from pathlib import Path

from tests.marketdata.test_boundary import imported_modules

PKG = Path(__file__).resolve().parents[2] / "news"


def breaks(rel: str, source: str) -> set[str]:
    package = ".".join(["news", *Path(rel).parent.parts])
    names = {n for n in imported_modules(source, package) if n.split(".")[0] not in sys.stdlib_module_names}
    if rel.startswith("core/"):
        return {n for n in names if n != "news.core" and not n.startswith("news.core.")}
    return {n for n in names if n.split(".")[0] != "news" and not (n == "requests" and rel.startswith("adapters/"))}


def test_news_imports_only_what_it_may():
    files = {p.relative_to(PKG).as_posix(): p for p in PKG.rglob("*.py") if ".venv" not in p.parts}
    assert {"api.py", "core/judge.py", "adapters/web.py"} <= files.keys()
    assert {rel: bad for rel, p in files.items() if (bad := breaks(rel, p.read_text(encoding="utf-8")))} == {}


def test_checker_sees_bad_imports():
    assert breaks("core/x.py", "import re\nfrom news.core.models import Claim\nimport requests\nfrom news.adapters import web") == {"requests", "news.adapters"}
    assert breaks("api.py", "import requests\nimport marketdata.api\nfrom news.core import judge\n") == {"requests", "marketdata.api"}
    assert breaks("adapters/x.py", "import requests\nimport pandas\n") == {"pandas"}
