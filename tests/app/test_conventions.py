"""Conventions checked from the source text alone (doc/CONVENTIONS.md §11): the docs' claims about the shipped files and
commands, and one doc root. Reads files and parses Python with ast; imports nothing from the packages, so it runs in the
root suite and covers app, backtest and hpo."""

import ast
import json
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
# The docs that describe the repo as it is, with the analyst and risk TDDs, whose claims about the shipped files must hold too.
# ADRs and doc/backtest/history.md are records as written.
DOCS = ["CLAUDE.md", "README.md", "doc/LOCAL_SETUP.md", "doc/CONVENTIONS.md", "doc/backtest/guide.md", "doc/backtest/architecture.md",
        "doc/hpo/guide.md", "doc/hpo/architecture.md", "doc/Stock_Analyst_TDD.md", "doc/Risk_Manager_TDD.md"]
FUTURE = {"app.fileio": "added by the fileio work (P1-1); CONVENTIONS §3 names it ahead"}
FILE_SUFFIXES = {"json", "csv", "md", "py", "html", "parquet", "txt", "toml", "log", "lock", "pem", "yml"}


def _module(name: str) -> Path | None:
    path = REPO.joinpath(*name.split("."))
    for f in (path.with_suffix(".py"), path / "__init__.py"):
        if f.is_file():
            return f
    return None


def _defines(source: Path, names: list[str]) -> bool:
    """Does the module define names[0] at top level (and, for a class, the method names[1])?"""
    body = ast.parse(source.read_text(encoding="utf-8")).body
    top = {n.name: n for n in body if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef)}
    for n in body:
        for target in n.targets if isinstance(n, ast.Assign) else [n.target] if isinstance(n, ast.AnnAssign) else []:
            if isinstance(target, ast.Name):
                top[target.id] = n
    node = top.get(names[0])
    if node is None or len(names) == 1:
        return node is not None
    return isinstance(node, ast.ClassDef) and len(names) == 2 and any(getattr(m, "name", None) == names[1] for m in node.body)


def _resolves(dotted: str) -> bool:
    """A dotted name in the docs is a module of the repo, or a name one defines."""
    parts = dotted.split(".")
    for i in range(len(parts), 0, -1):
        source = _module(".".join(parts[:i]))
        if source is not None:
            return i == len(parts) or _defines(source, parts[i:])
    return False


def _claims(doc: str, n: int, line: str) -> list[str]:
    where = f"{doc}:{n}"
    found = []
    if re.search(r'(?<!")\bships (with|as)\b', line):
        found.append(f'{where}: a "ships with" value; link the file instead')
    if re.search(r"\b\d+ (\w+ )?tests? pass|\b\d+ passed\b", line):
        found.append(f"{where}: a test count")
    if '"placeholders": true' in line and "refuse" not in line:
        found.append(f"{where}: placeholders named other than as the refusal it causes")
    if "nse_calendar.json" in line and re.search(r"\bempty\b", line):
        found.append(f"{where}: calls the calendar empty")
    if "unittest discover" in line:
        found.append(f"{where}: unittest discover (collects every suite into one environment)")
    for m in re.finditer(r"python -m ([A-Za-z_][\w.]*\w)", line):
        if _module(m.group(1)) is None and _module(m.group(1) + ".__main__") is None:
            found.append(f"{where}: python -m {m.group(1)}: no such module")
    for m in re.finditer(r"--project (\w+)", line):
        if not (REPO / m.group(1) / "pyproject.toml").is_file():
            found.append(f"{where}: --project {m.group(1)}: no such project")
    for m in re.finditer(r"uv run (?:--project \S+ )?pytest([^`|#\n]*)", line):
        args = m.group(1).split()
        if not any(a.startswith("tests/") for a in args):
            found.append(f"{where}: a pytest command that names no test path")
        found += [f"{where}: {a}: no such path" for i, a in enumerate(args)  # tests/<component> is a placeholder
                  if (a.startswith("tests/") or (i and args[i - 1] == "-c")) and "<" not in a and not (REPO / a.split("::")[0]).exists()]
    for m in re.finditer(r"`((?:app|backtest|hpo)(?:\.[A-Za-z_]\w*)+)", line):
        name = m.group(1)
        if name.rsplit(".", 1)[1] not in FILE_SUFFIXES and name not in FUTURE and not _resolves(name):
            found.append(f"{where}: `{name}` is not a module or a name defined in one")
    return found


def test_doc_claims():
    """The docs say nothing false about the shipped files (no "ships with" values, no test counts, the placeholders flag only
    as a refusal, the calendar not empty) and every command and code name they give exists (D-15, SE-3)."""
    for name in ("analyst.json", "risk.json"):
        assert isinstance(json.loads((REPO / "app/config" / name).read_text(encoding="utf-8"))["placeholders"], bool), name
    assert json.loads((REPO / "app/config/nse_calendar.json").read_text(encoding="utf-8"))["holidays"]
    problems = []
    for doc in DOCS:
        for n, line in enumerate((REPO / doc).read_text(encoding="utf-8").splitlines(), 1):
            problems += _claims(doc, n, line)
    assert problems == []


def test_doc_claims_catch_what_they_check():
    """Each rule of test_doc_claims fires on a line that breaks it."""
    bad = ['`analyst.json` ships with `"placeholders": true`', "verified; 635 tests pass", "`nse_calendar.json` ships empty",
           "python -m unittest discover -s tests", "python -m app.market.nosuch", "uv run --project nosuch python -m backtest.run",
           "`uv run pytest -m slow`", "`uv run --project backtest pytest -c backtest/nosuch.toml tests/backtest`",
           "`backtest.run.prepare`", "`app.market.tradingcal.Calendar.nosuch`"]
    assert [len(_claims("x", 1, line)) > 0 for line in bad] == [True] * len(bad)
    good = ["`backtest.run.validate`", "`app.market.tradingcal.Calendar.scheduled`", "`backtest.json`", "`app.cli`",
            '"ships with" values', "uv run --project hpo pytest -c hpo/pyproject.toml tests/hpo"]
    assert [_claims("x", 1, line) for line in good] == [[]] * len(good)


def test_one_doc_root():
    """Docs live under doc/; the only Markdown outside it is README.md and CLAUDE.md (SE-22, A-12)."""
    assert not (REPO / "docs").exists()
    outside = sorted(str(p.relative_to(REPO)) for p in REPO.rglob("*.md")
                     if not any(part.startswith(".") or part == "data" for part in p.relative_to(REPO).parts)
                     and p.relative_to(REPO).parts[0] != "doc")
    assert outside == ["CLAUDE.md", "README.md"]
