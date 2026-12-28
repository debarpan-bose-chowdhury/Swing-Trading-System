"""The HPO command line: --help exits 0, and an unknown flag exits 1 with the usage, writing nothing."""

import pytest

from hpo import errors as cli
from tests.cli_run import main_modules, run, tree

COMMANDS = main_modules("hpo")


def test_the_cli_is_covered():
    assert COMMANDS == ["hpo.__main__", "hpo.run"]  # python -m hpo health, and the studies' command line


@pytest.mark.parametrize("module", COMMANDS)
def test_help_exits_0(module, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code, out, _ = run(module, "--help")
    assert code == cli.OK
    assert out.startswith("usage:")


@pytest.mark.parametrize("module", COMMANDS)
def test_an_unknown_flag_exits_1_and_writes_nothing(module, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code, _, err = run(module, "--bogus")
    assert code == cli.FAILED
    prog = "python -m hpo" if module == "hpo.__main__" else "python -m hpo.run"
    assert err.startswith(f"usage: {prog}")
    assert f"{prog}: error: " in err and err.endswith("\n")
    assert tree(tmp_path) == {}
