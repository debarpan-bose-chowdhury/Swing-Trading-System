"""Engines chosen by name (hpo/engines.py): every registered engine loads and is an Engine, an unknown name or a broken entry
is refused naming it, the CLI imports no engine until a study asks for one and of app only the stdlib-only app/cli.py, and the shell
quoting rule."""

import ast
import re
import subprocess
import sys
from pathlib import Path

import pytest

from hpo import engines

REPO = Path(__file__).resolve().parents[2]


def test_every_registered_engine_loads():
    assert engines.DEFAULT in engines.ENGINES
    for name in engines.ENGINES:
        assert isinstance(engines.load_engine(name), engines.Engine), name


def test_an_unknown_name_is_refused_naming_the_known_ones():
    known = re.escape(", ".join(sorted(engines.ENGINES)))
    with pytest.raises(engines.UnknownEngine, match=rf"unknown engine 'nope' \(known: {known}\)"):
        engines.load_engine("nope")


@pytest.mark.parametrize("entry", ["tests.hpo.nowhere:ENGINE", "tests.hpo.fakes:NOTHING"])
def test_a_broken_entry_is_refused_naming_it(monkeypatch, entry):
    monkeypatch.setitem(engines.ENGINES, "broken", entry)
    with pytest.raises(engines.UnknownEngine, match=f"engine broken: can't load {entry}"):
        engines.load_engine("broken")


def test_the_cli_imports_no_engine():
    """hpo/run.py loads an engine only when a study names it; of the repo's code it imports only app/cli.py, the stdlib-only exit codes."""
    probe = "import sys, hpo.run; print(sorted(m for m in sys.modules if m.split('.')[0] in ('app', 'backtest') or m.startswith('hpo.adapters')))"
    result = subprocess.run([sys.executable, "-c", probe], cwd=REPO, capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "['app', 'app.cli']", result.stdout


def test_the_cli_module_imports_only_the_standard_library():
    """app/cli.py, the one module of app that hpo/run.py imports (ADR hpo-0020), imports only the standard library, so the
    command line needs nothing an engine would have to install."""
    tree = ast.parse((REPO / "app/cli.py").read_text(encoding="utf-8"))
    imported = {alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
    imported |= {"." * node.level + (node.module or "") for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert imported
    assert {name for name in imported if name.split(".")[0] not in sys.stdlib_module_names} == set()


def test_shell_arg():
    assert engines.shell_arg("hpo/data/x/candidate.json") == "hpo/data/x/candidate.json"
    for odd in ("a b", "a&b", "a^b", "a|b", "100%", "a<b", "a>b", "(a)", "a;b", "a\tb"):
        assert engines.shell_arg(odd) == f'"{odd}"', odd
