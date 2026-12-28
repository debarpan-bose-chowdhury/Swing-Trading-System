"""Conventions checked from the source text alone (doc/CONVENTIONS.md): the docs' claims about the shipped files and commands,
one doc root, every write going through app/fileio.py (or marketdata's copy), the import layers, no literal exit codes, a reason
on every suppression and the network guard in every suite. Reads files and parses Python with ast; imports nothing from the
packages, so it runs in the root suite and covers app, backtest, hpo and marketdata."""

import ast
import contextlib
import io
import json
import re
import sys
import tokenize
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
# The docs that describe the repo as it is, whose claims about the shipped files must hold too.
# ADRs and doc/backtest/history.md are records as written.
DOCS = ["CLAUDE.md", "README.md", "doc/LOCAL_SETUP.md", "doc/CONVENTIONS.md", "doc/app/guide.md", "doc/app/architecture.md",
        "doc/backtest/guide.md", "doc/backtest/architecture.md",
        "doc/hpo/guide.md", "doc/hpo/architecture.md", "doc/marketdata/guide.md", "doc/marketdata/architecture.md", "doc/portfolio/guide.md",
        "doc/portfolio/architecture.md", "doc/risk/guide.md", "doc/risk/architecture.md", "doc/strategy_sdk/guide.md",
        "doc/news/guide.md", "doc/news/architecture.md", "doc/health/guide.md", "doc/health/architecture.md",
        "doc/strategy_sdk/architecture.md", "doc/strategy_sdk/tutorial.md", "doc/strategy_sdk/examples.md",
        "doc/evaluator/guide.md", "doc/evaluator/architecture.md"]
# Files allowed to write directly (CONVENTIONS §3), each with its reason.
RAW_WRITERS = {
    "app/fileio.py": "the one writer: temp file, fsync, os.replace, and the lock file",
    "marketdata/files.py": "marketdata's copy of the writer (standalone, ADR marketdata-0005; the contract test keeps it equal)",
    "portfolio/files.py": "the portfolio's copy of the writer (standalone, ADR portfolio-0011; the contract test keeps it equal)",
    "backtest/files.py": "the backtest's copy of the writer (it imports nothing of the Engine; the contract test keeps it equal)",
    "strategy_sdk/files.py": "the SDK's copy of the writer (standalone, ADR strategy_sdk-0004; the contract test keeps it equal)",
    "marketdata/storage/lock.py": "marketdata's copy of the run lock: the lock file is renamed into place on Windows (the contract test keeps it equal)",
}
WRITE_MODES = re.compile(r"[wax+]")
FILE_SUFFIXES = {"json", "csv", "md", "py", "html", "parquet", "txt", "toml", "log", "lock", "pem", "yml", "sqlite"}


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
    for m in re.finditer(r"`((?:app|backtest|evaluator|hpo|portfolio|risk|strategy_sdk)(?:\.[A-Za-z_]\w*)+)", line):
        name = m.group(1)
        if name.rsplit(".", 1)[1] not in FILE_SUFFIXES and not _resolves(name):
            found.append(f"{where}: `{name}` is not a module or a name defined in one")
    return found


def test_doc_claims():
    """The docs say nothing false about the shipped files (no "ships with" values, no test counts, the placeholders flag only
    as a refusal, the calendar not empty) and every command and code name they give exists (D-15, SE-3). The calendar is the
    market data store's now, not a shipped file."""
    assert isinstance(json.loads((REPO / "app/config/engine.json").read_text(encoding="utf-8"))["placeholders"], bool)  # its one place
    problems = []
    for doc in DOCS:
        for n, line in enumerate((REPO / doc).read_text(encoding="utf-8").splitlines(), 1):
            problems += _claims(doc, n, line)
    assert problems == []


def test_doc_claims_catch_what_they_check():
    """Each rule of test_doc_claims fires on a line that breaks it."""
    bad = ['`live.json` ships with `"placeholders": true`', "verified; 635 tests pass", "`nse_calendar.json` ships empty",
           "python -m unittest discover -s tests", "python -m app.nosuch", "uv run --project nosuch python -m backtest.run",
           "`uv run pytest -m slow`", "`uv run --project backtest pytest -c backtest/nosuch.toml tests/backtest`",
           "`backtest.run.prepare`", "`app.services.stage.Component.nosuch`"]
    assert [len(_claims("x", 1, line)) > 0 for line in bad] == [True] * len(bad)
    good = ["`backtest.run.validate`", "`app.fileio.read_json`", "`backtest.json`", "`app.cli`",
            '"ships with" values', "uv run --project hpo pytest -c hpo/pyproject.toml tests/hpo"]
    assert [_claims("x", 1, line) for line in good] == [[]] * len(good)


def test_one_doc_root():
    """Docs live under doc/; there is no second root such as docs/, and the only Markdown outside doc/ is README.md and CLAUDE.md
    (SE-22, A-12)."""
    assert not [p for p in (REPO / "docs").rglob("*") if p.is_file()]
    outside = sorted(str(p.relative_to(REPO)) for p in REPO.rglob("*.md")
                     if not any(part.startswith(".") or part == "data" for part in p.relative_to(REPO).parts)
                     and p.relative_to(REPO).parts[0] != "doc")
    assert outside == ["CLAUDE.md", "README.md"]


def _raw_writes(path: str, source: str) -> list[str]:
    """The direct writes in source: os.replace/os.rename/shutil.move, .write_text/.write_bytes, .to_csv/.to_parquet given a
    path, and open/.open in a write mode."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute | ast.Name)):
            continue
        func = node.func
        name = func.attr if isinstance(func, ast.Attribute) else func.id
        owner = func.value.id if isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name) else None
        at = 0 if isinstance(func, ast.Attribute) else 1  # Path.open(mode), open(file, mode)
        mode = node.args[at] if name == "open" and len(node.args) > at else next((k.value for k in node.keywords if k.arg == "mode"), None)
        if ((owner, name) in {("os", "replace"), ("os", "rename"), ("shutil", "move")} or name in {"write_text", "write_bytes"}
                or (name in {"to_csv", "to_parquet"} and (node.args or any(k.arg in {"path", "path_or_buf"} for k in node.keywords)))
                or (name == "open" and isinstance(mode, ast.Constant) and isinstance(mode.value, str) and WRITE_MODES.search(mode.value))):
            found.append(f"{path}:{node.lineno}: {name}")
    return found


def test_raw_writes():
    """app/, backtest/, marketdata/ and portfolio/ write only through app/fileio.py or its copies, marketdata/files.py and
    portfolio/files.py (atomic, retried, named in errors), apart from RAW_WRITERS (CONVENTIONS §3)."""
    found = []
    for top in ("app", "backtest", "marketdata", "portfolio", "risk", "strategy_sdk"):  # risk writes only its SQLite file, through sqlite3
        for f in sorted((REPO / top).rglob("*.py")):
            path = f.relative_to(REPO).as_posix()
            if path not in RAW_WRITERS and ".venv" not in f.parts:
                found += _raw_writes(path, f.read_text(encoding="utf-8"))
    assert found == []


def test_raw_writes_catch_what_they_check():
    """Each pattern of test_raw_writes fires, and reads and in-memory serialisation do not."""
    bad = ["os.replace(a, b)", "os.rename(a, b)", "shutil.move(a, b)", "p.write_text('x')", "p.write_bytes(b'')", "df.to_csv(p)",
           "df.to_parquet(path=p)", "open(p, 'w')", "open(p, mode='ab')", "p.open('r+')", "df.to_csv(path_or_buf=p)"]
    assert [len(_raw_writes("x", line)) for line in bad] == [1] * len(bad)
    good = ["open(p)", "open(p, 'rb')", "p.open(newline='')", "df.to_csv(index=False)", "df.to_parquet(index=False)", "replace(a, b)",
            "opener.open(url, timeout=30)", "fileio.write_text_atomic(p, 'x')"]
    assert [_raw_writes("x", line) for line in good] == [[]] * len(good)


def test_fileio_imports_only_the_standard_library_and_the_cli():
    """app/fileio.py needs no installed package (CONVENTIONS §7): the stdlib, and app.cli for Busy (itself stdlib only)."""
    tree = ast.parse((REPO / "app/fileio.py").read_text(encoding="utf-8"))
    names = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    names |= {"." * n.level + (n.module or "") for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert {n for n in names if n.split(".")[0] not in sys.stdlib_module_names} == {"app.cli"}


def test_read_json_is_defined_once():
    """One name, one contract (CONVENTIONS §3): read_json is app/fileio.py's strict reader; the tolerant one for state files is
    read_json_or_none, so a new config read can't pick up the tolerant one by its name. marketdata/files.py is marketdata's copy
    of the same strict reader (standalone, ADR marketdata-0005), and portfolio/files.py the portfolio's (ADR portfolio-0011)."""
    defined = [path for path, source in _sources("app", "backtest", "hpo", "marketdata", "portfolio") if re.search(r"^def read_json\(", source, re.M)]
    assert defined == ["app/fileio.py", "backtest/files.py", "marketdata/files.py", "portfolio/files.py"]


def test_the_portfolios_copy_keeps_apps_exit_codes():
    """portfolio/errors.py is the standalone portfolio's copy of app/cli.py's exit codes (ADR portfolio-0011): the same codes.
    The charge formula has one home, portfolio/core/charges.py, which the daily run and the backtest both use."""
    from app import cli
    from portfolio import errors

    assert (errors.OK, errors.FAILED, errors.BUSY, errors.GATE) == (cli.OK, cli.FAILED, cli.BUSY, cli.GATE)
    assert [errors.exit_code(e("x")) for e in (errors.Busy, errors.Gate, errors.Refused, ValueError)] == [2, 3, 1, 1]


@pytest.mark.parametrize("copy", ["backtest.errors", "hpo.errors"])
def test_the_backtests_and_hpos_copies_keep_apps_exit_codes(copy):
    """backtest/errors.py and hpo/errors.py are their copies of the Engine's app/cli.py (they import nothing of the Engine): the same
    codes, exceptions, parser and table."""
    import importlib

    from app import cli

    errors = importlib.import_module(copy)
    assert (errors.OK, errors.FAILED, errors.BUSY, errors.GATE, errors.TABLE) == (cli.OK, cli.FAILED, cli.BUSY, cli.GATE, cli.TABLE)
    assert [errors.exit_code(e("x")) for e in (errors.Busy, errors.Gate, errors.Refused, ValueError)] == [2, 3, 1, 1]


def test_the_risk_managers_copy_keeps_apps_exit_codes():
    """risk/errors.py is the standalone risk manager's copy of app/cli.py's exit codes it uses (0 and 1: it takes no lock and
    waits on nothing) and parser (standalone like the portfolio, ADR portfolio-0011): the same codes, and the parser's usage error
    is 1 and --help 0."""
    from app import cli
    from risk import errors

    assert (errors.OK, errors.FAILED) == (cli.OK, cli.FAILED)
    for argv, code in ((["--bogus"], errors.FAILED), (["--help"], errors.OK)):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), pytest.raises(SystemExit) as done:
            errors.parser("risk").parse_args(argv)
        assert done.value.code == code


def test_the_news_layers_copy_keeps_apps_exit_codes():
    """news/errors.py is the standalone news layer's copy of the exit codes it uses (0, 1 and 3) and parser (ADR news-0002)."""
    from app import cli
    from news import errors

    assert (errors.OK, errors.FAILED, errors.GATE) == (cli.OK, cli.FAILED, cli.GATE)
    for argv, code in ((["--bogus"], errors.FAILED), (["--help"], errors.OK)):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), pytest.raises(SystemExit) as done:
            errors.parser("news").parse_args(argv)
        assert done.value.code == code


def test_the_health_layers_copy_keeps_apps_exit_codes():
    """health/errors.py is the standalone health layer's copy of the exit codes it uses (0, 1 and 3) and parser (ADR health-0001)."""
    from app import cli
    from health import errors

    assert (errors.OK, errors.FAILED, errors.GATE) == (cli.OK, cli.FAILED, cli.GATE)
    for argv, code in ((["--bogus"], errors.FAILED), (["--help"], errors.OK)):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), pytest.raises(SystemExit) as done:
            errors.parser("health").parse_args(argv)
        assert done.value.code == code


def _sources(*tops: str) -> list[tuple[str, str]]:
    """(repo-relative path, text) of every Python file under the top folders, hidden folders such as a .venv left out."""
    return [(f.relative_to(REPO).as_posix(), f.read_text(encoding="utf-8")) for top in tops for f in sorted((REPO / top).rglob("*.py"))
            if not any(part.startswith(".") for part in f.relative_to(REPO).parts)]


def _imports(source: str) -> set[str]:
    """The absolute names a module imports: `import a.b` gives a.b; `from a import b` gives a and a.b. Relative imports stay
    inside their package and are left out."""
    names = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and not node.level:
            names |= {node.module} | {f"{node.module}.{a.name}" for a in node.names}
    return names


def _within(name: str, modules: tuple[str, ...]) -> bool:
    """Whether name is one of the modules or a name inside one (`from app.cli import Busy` gives app.cli.Busy)."""
    return any(name == m or name.startswith(m + ".") for m in modules) or name == "app"


def _layer_breaks(path: str, source: str) -> list[str]:
    """The imports of path that break CONVENTIONS §7 (hpo/core has its own test, tests/hpo/test_boundary.py)."""
    copied = {m.group(1) for f in REPO.glob("Dockerfile*") for m in re.finditer(r"^COPY (\w+) ", f.read_text(encoding="utf-8"), re.M)}
    top = path.split("/")[0]
    names = _imports(source)
    if path == "app/cli.py":
        bad = {n for n in names if n.split(".")[0] not in sys.stdlib_module_names}
    elif top == "app":  # app imports none of the others, unless the Dockerfiles copy that package
        bad = {n for n in names if n.split(".")[0] in {"backtest", "hpo", "marketdata", "portfolio", "risk"} - copied}
    elif top == "backtest":  # the risk manager through its pure core only (risk.adapters and risk.api read the live record and store)
        bad = {n for n in names if n.split(".")[0] == "hpo" or (n.split(".")[0] == "risk" and n != "risk" and not _within(n, ("risk.core",)))}
    elif top == "marketdata":  # at most app.cli and app.fileio
        bad = {n for n in names if n.split(".")[0] in {"backtest", "hpo"} or (n.split(".")[0] == "app" and not _within(n, ("app.cli", "app.fileio")))}
    elif top in ("portfolio", "risk", "strategy_sdk"):  # standalone (ADR portfolio-0011): nothing from app, backtest or hpo (the SDK not risk);
        # marketdata only through marketdata.api
        bad = {n for n in names if n.split(".")[0] in {"app", "backtest", "hpo"} | ({"risk"} if top == "strategy_sdk" else set())
               or (n.split(".")[0] == "marketdata" and n != "marketdata" and not _within(n, ("marketdata.api",)))}
    else:
        bad = set()
    if top in ("backtest", "hpo"):  # the Engine is above them: nothing from app/ (the figures they shared are the Evaluator's)
        bad |= {n for n in names if n.split(".")[0] == "app"}
    if top == "evaluator":  # standalone: its own code and portfolio.api (the lot facts) only (tests/evaluator/test_boundary.py)
        bad = {n for n in names if n.split(".")[0] in {"app", "backtest", "hpo", "marketdata", "news", "risk", "strategy_sdk"}
               or (n.split(".")[0] == "portfolio" and not _within(n, ("portfolio.api",)))}
    else:  # the others ask the Evaluator through its API only
        bad |= {n for n in names if n.split(".")[0] == "evaluator" and n != "evaluator" and not _within(n, ("evaluator.api",))}
    if top in ("app", "backtest", "hpo", "risk"):  # the Strategy SDK through its package, its API and its pure core only
        bad |= {n for n in names if n.split(".")[0] == "strategy_sdk" and n != "strategy_sdk"
                and not _within(n, ("strategy_sdk.api", "strategy_sdk.core"))}
    if top in ("app", "backtest", "hpo", "risk", "strategy_sdk"):  # the portfolio through its public API, adapters, simulator and pure core only
        bad |= {n for n in names if n.split(".")[0] == "portfolio" and n != "portfolio"
                and not _within(n, ("portfolio.api", "portfolio.adapters", "portfolio.sim", "portfolio.core"))}
    if top == "news":  # standalone (ADR news-0002)
        bad = {n for n in names if n.split(".")[0] in {"app", "backtest", "hpo", "marketdata", "portfolio", "risk", "strategy_sdk"}}
    else:  # only market data's services ask the news, through its API
        asks = path.startswith("marketdata/services/")
        bad |= {n for n in names if n.split(".")[0] == "news" and not (asks and (n == "news" or _within(n, ("news.api",))))}
    if top == "health":  # standalone and standard library only: it asks each layer's own health command in that layer's process
        bad = {n for n in names if n.split(".")[0] not in sys.stdlib_module_names | {"health"}}
    else:  # no layer imports the health layer: it asks them, never the other way
        bad |= {n for n in names if n.split(".")[0] == "health"}
    return [f"{path}: imports {n}" for n in sorted(bad)]


def test_layers():
    """Imports go one way: the Engine (app/) calls the layers, never the other way (backtest and hpo import nothing of app/);
    every layer asks the Evaluator through evaluator.api, and the Evaluator asks the portfolio through portfolio.api only;
    hpo -> backtest; backtest reaches the risk manager through risk.core only; app/cli.py is stdlib
    only; marketdata/ uses at most app.cli and app.fileio;
    portfolio/ nothing from app, backtest or hpo and marketdata only through marketdata.api (its own rules are in
    tests/portfolio/test_boundary.py); the
    others reach the portfolio through portfolio.api, its adapters, its simulator and its pure core, never its store, services or
    config."""
    assert [b for path, source in _sources("app", "backtest", "evaluator", "health", "hpo", "marketdata", "news", "portfolio", "risk", "strategy_sdk")
            for b in _layer_breaks(path, source)] == []


def test_layers_catch_what_they_check():
    """Each layer rule fires on an import that breaks it, and a permitted import passes."""
    bad = [("app/x.py", "from backtest import run"), ("app/x.py", "import hpo.core"), ("backtest/x.py", "from hpo.core import files"),
           ("app/cli.py", "import pandas"), ("marketdata/x.py", "from app.adapters import market"), ("marketdata/x.py", "import backtest"),
           ("portfolio/x.py", "from app.adapters import market"), ("portfolio/x.py", "import backtest.run"),
           ("portfolio/x.py", "from app.analyst import costs"),
           ("portfolio/x.py", "from app import cli, fileio"), ("portfolio/x.py", "from app.cli import Busy"), ("marketdata/x.py", "from app import shared"),
           ("portfolio/x.py", "from marketdata.errors import Busy"), ("portfolio/x.py", "from marketdata.services import schedule"),
           ("app/x.py", "from portfolio.store import replay"), ("app/x.py", "from portfolio import config"),
           ("backtest/x.py", "import portfolio.services.sync"), ("risk/x.py", "from app.cli import Busy"), ("risk/x.py", "import backtest"),
           ("risk/x.py", "from hpo.core import files"), ("risk/x.py", "from portfolio.store.sqlite import SqliteStore"),
           ("risk/x.py", "from marketdata.storage import lock"), ("backtest/x.py", "from risk import api"),
           ("backtest/x.py", "import risk.adapters.portfolio"), ("backtest/x.py", "from app import cli"),
           ("hpo/x.py", "from app import cli"), ("backtest/x.py", "from app.adapters import market"), ("news/x.py", "from marketdata.api import MarketData"),
           ("app/x.py", "import news.api"), ("marketdata/read/x.py", "from news.api import verify"),
           ("marketdata/services/x.py", "from news.core.judge import judge"), ("health/x.py", "import app"),
           ("health/x.py", "from risk.api import status"), ("app/x.py", "from health.core.model import parse"), ("news/x.py", "import health"),
           ("backtest/x.py", "from app.report import evaluator"), ("hpo/x.py", "from evaluator.core import overfitting"),
           ("evaluator/x.py", "from backtest import run"), ("evaluator/x.py", "from portfolio.core import lots"), ("app/x.py", "import evaluator.config")]
    assert [len(_layer_breaks(path, line)) > 0 for path, line in bad] == [True] * len(bad)
    good = [("app/x.py", "from app.adapters import market"), ("backtest/x.py", "from evaluator import api"), ("hpo/x.py", "import backtest.run"),
            ("evaluator/x.py", "from portfolio.api import fifo_pieces"), ("hpo/x.py", "from evaluator.api import GateResult"),
            ("app/cli.py", "import argparse"), ("marketdata/x.py", "from app import cli, fileio"), ("app/x.py", "from . import common"),
            ("portfolio/x.py", "from portfolio.errors import Busy"), ("portfolio/x.py", "from marketdata.api import Busy, MarketData"),
            ("marketdata/x.py", "from app.fileio import write_text_atomic"),
            ("app/x.py", "from portfolio.api import Event, open_portfolio"), ("backtest/x.py", "from portfolio.core.lots import Lot"),
            ("risk/x.py", "from risk.errors import Refused"), ("risk/x.py", "from portfolio.api import open_portfolio"),
            ("backtest/x.py", "from risk.core.manager import review"), ("marketdata/services/x.py", "from news.api import Claim, verify"),
            ("health/x.py", "from health.core.model import parse"), ("health/x.py", "import subprocess"), ("app/x.py", "from app import health")]
    assert [_layer_breaks(path, line) for path, line in good] == [[]] * len(good)


def _literal_exits(path: str, source: str) -> list[str]:
    """sys.exit(<int>) and SystemExit(<int>): a code written as a number instead of an app.cli constant or main()'s result."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and node.args and isinstance(node.args[0], ast.Constant) and type(node.args[0].value) is int):
            continue
        func = node.func
        if ((isinstance(func, ast.Attribute) and func.attr == "exit" and isinstance(func.value, ast.Name) and func.value.id == "sys")
                or (isinstance(func, ast.Name) and func.id == "SystemExit")):
            found.append(f"{path}:{node.lineno}")
    return found


def test_no_literal_exit():
    """Exit codes come from app/cli.py (CONVENTIONS §1): no sys.exit(<int>) or SystemExit(<int>) anywhere else."""
    assert [e for path, source in _sources("app", "backtest", "health", "hpo", "marketdata", "news", "portfolio", "risk") if path != "app/cli.py"
            for e in _literal_exits(path, source)] == []


def test_no_literal_exit_catches_what_it_checks():
    bad = ["sys.exit(3)", "raise SystemExit(1)", "sys.exit(0)"]
    assert [len(_literal_exits("x", line)) for line in bad] == [1] * len(bad)
    good = ["sys.exit(main())", "raise SystemExit(main())", "sys.exit(cli.GATE)", "exit_code(e)", "sys.exit('a message')"]
    assert [_literal_exits("x", line) for line in good] == [[]] * len(good)


NOQA = re.compile(r"#\s*noqa\b(?P<codes>:\s*[A-Z]+\d+(?:\s*,\s*[A-Z]+\d+)*)?(?P<rest>.*)")


def _suppressions_without_reason(path: str, source: str) -> list[str]:
    """`# noqa` comments that name no code, or no reason after the codes (CONVENTIONS §16)."""
    found = []
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        m = NOQA.search(token.string) if token.type == tokenize.COMMENT else None
        if m and not (m.group("codes") and m.group("rest").strip(" -:()")):
            found.append(f"{path}:{token.start[0]}: {token.string.strip()}")
    return found


def test_exceptions_have_reasons():
    """Every suppression gives its reason at the site: a `# noqa: <CODE> <reason>` comment, or a reason in an allowlist here."""
    assert [s for path, source in _sources("app", "backtest", "health", "hpo", "marketdata", "portfolio", "risk", "tests")
            for s in _suppressions_without_reason(path, source)] == []
    assert all(isinstance(reason, str) and reason.strip() for reason in RAW_WRITERS.values())


def test_exceptions_have_reasons_catch_what_they_check():
    bad = ["import x  # noqa", "import x  # noqa: F401", "import x  # noqa: F401, E402 -", "x = 1  # noqa:E501 ()"]
    assert [len(_suppressions_without_reason("x", line + "\n")) for line in bad] == [1] * len(bad)
    good = ["import x  # noqa: F401 - imported to see that it is installed", "f = 1  # noqa: E731 (a named lambda)", "s = '# noqa'"]
    assert [_suppressions_without_reason("x", line + "\n") for line in good] == [[]] * len(good)


def test_suites_use_netguard():
    """Every test suite's conftest.py imports the autouse block_network fixture (CONVENTIONS §10), so no test reaches the network."""
    suites = sorted(p for p in (REPO / "tests").iterdir() if p.is_dir() and any(p.rglob("test_*.py")))
    assert [s.name for s in suites] == ["app", "backtest", "evaluator", "examples", "health", "hpo", "marketdata", "news", "portfolio", "risk", "strategy_sdk"]
    for suite in suites:
        conftest = suite / "conftest.py"
        assert conftest.is_file(), suite
        assert "tests.netguard.block_network" in _imports(conftest.read_text(encoding="utf-8")), conftest


def test_every_image_with_marketdata_finds_the_store_at_the_market_images_path():
    """Final review M-7: the images that read the store set no MARKETDATA_HOME, so without -e their readers looked in ~/.marketdata of a
    user created with --no-create-home."""
    home = re.compile(r"^\s*(?:ENV\s+)?MARKETDATA_HOME=(\S+)", re.M)
    images = {f.name: f.read_text(encoding="utf-8") for f in REPO.glob("Dockerfile*") if re.search(r"^COPY marketdata ", f.read_text(encoding="utf-8"), re.M)}
    assert {"Dockerfile.market", "Dockerfile.live", "Dockerfile.portfolio"} <= set(images)
    assert {name: home.findall(text) for name, text in images.items()} == {name: ["/data/marketdata"] for name in images}


def test_every_image_with_the_portfolio_finds_the_record_at_one_path():
    """The portfolio image syncs the record and the live image reads it: both at /data/portfolio (mounted from the host's home),
    never in the home of a user created with --no-create-home."""
    home = re.compile(r"^\s*(?:ENV\s+)?PORTFOLIO_HOME=(\S+)", re.M)
    images = {f.name: f.read_text(encoding="utf-8") for f in REPO.glob("Dockerfile*") if re.search(r"^COPY portfolio ", f.read_text(encoding="utf-8"), re.M)}
    assert {"Dockerfile.live", "Dockerfile.portfolio"} <= set(images)
    assert {name: home.findall(text) for name, text in images.items()} == {name: ["/data/portfolio"] for name in images}


def test_the_live_image_holds_the_strategy_sdk_and_finds_the_strategies():
    """The daily run loads the account's strategies through the Strategy SDK from STRATEGY_HOME: the image copies strategy_sdk and
    points STRATEGY_HOME at the mounted folder (the strategies themselves are never in the image)."""
    text = (REPO / "Dockerfile.live").read_text(encoding="utf-8")
    assert re.search(r"^COPY strategy_sdk ", text, re.M)
    assert re.findall(r"^\s*(?:ENV\s+)?STRATEGY_HOME=(\S+)", text, re.M) == ["/data/strategies"]
    assert not re.search(r"^COPY (examples|backtest|hpo) ", text, re.M)


OLD_RECORD = ("ledger/fills.csv", "ledger/book.csv", "trading_journal.csv", "seed.done", "shadow/fills.csv", "shadow/cash.csv")


def _second_books(path: str, source: str) -> list[str]:
    """Code that reads or writes the files of the record the portfolio replaced (one record: portfolio/, design §10)."""
    return [f"{path}: names {name}" for name in OLD_RECORD if name in source]


def test_one_record():
    """The portfolio is the one record of fills, lots, cash and the journal: the old ledger and journal modules are gone, and no
    code outside portfolio/ names their files."""
    assert not (REPO / "app/analyst").exists()
    assert [b for path, source in _sources("app", "backtest", "hpo", "marketdata") for b in _second_books(path, source)] == []


def test_one_record_catches_what_it_checks():
    assert _second_books("app/x.py", 'open(root / "ledger/fills.csv")') == ["app/x.py: names ledger/fills.csv"]
    assert _second_books("app/x.py", "from portfolio.api import open_portfolio") == []
