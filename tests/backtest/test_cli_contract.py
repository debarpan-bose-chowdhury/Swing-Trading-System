"""Every backtest command's command line: --help exits 0; an unknown flag, or a command that needs a mode given none, exits
1 with its usage and writes nothing (argparse's own 2 means busy)."""

import shutil

import pytest

from app import cli
from tests.cli_run import REPO, main_modules, run, tree

COMMANDS = main_modules("backtest")


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A working directory with copies of app/config and backtest/config: a command that ran would write next to them."""
    for folder in ("app/config", "backtest/config"):
        shutil.copytree(REPO / folder, tmp_path / folder)
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_every_command_is_covered():
    assert {"backtest.run", "backtest.prep", "backtest.bhav", "backtest.universe", "backtest.xcheck", "backtest.bench"} <= set(COMMANDS)


@pytest.mark.parametrize("module", COMMANDS)
def test_help_exits_0(module, world):
    code, out, _ = run(module, "--help")
    assert code == cli.OK
    assert out.startswith("usage:")


@pytest.mark.parametrize("module", COMMANDS)
def test_an_unknown_flag_exits_1_and_writes_nothing(module, world):
    before = tree(world)
    code, _, err = run(module, "--bogus")
    assert code == cli.FAILED
    assert "usage:" in err
    assert tree(world) == before


@pytest.mark.parametrize("module", ["backtest.prep", "backtest.bhav"])
def test_no_mode_exits_1_and_writes_nothing(module, world):
    before = tree(world)
    code, _, err = run(module)
    assert code == cli.FAILED
    assert "usage:" in err and "one of the arguments" in err
    assert tree(world) == before
