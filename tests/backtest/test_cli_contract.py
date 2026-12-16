"""Every backtest command's command line: --help exits 0; an unknown flag, or a command that needs a mode given none, exits
1 with its usage and writes nothing (argparse's own 2 means busy)."""

import logging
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
    assert {"backtest.run", "backtest.checks", "backtest.parity", "backtest.surv_proxy", "backtest.xcheck", "backtest.bench"} <= set(COMMANDS)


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


@pytest.mark.parametrize("module", ["backtest.checks", "backtest.surv_proxy"])
def test_no_mode_exits_1_and_writes_nothing(module, world):
    before = tree(world)
    code, _, err = run(module)
    assert code == cli.FAILED
    assert "usage:" in err and "one of the arguments" in err
    assert tree(world) == before


def _errors(caplog) -> list[tuple[str, object]]:
    return [(r.getMessage(), r.exc_info) for r in caplog.records if r.levelno >= logging.ERROR]


def test_checks_scan_without_a_store_exits_3_in_one_line(world, caplog):
    """D-10 (it was `prep --scan` without a point-in-time universe): run as `python -m`, a missing upstream input is one line and
    exit 3, not a traceback and exit 1. The conftest points MARKETDATA_HOME at an empty folder."""
    code, _, _ = run("backtest.checks", "--scan")
    assert code == cli.GATE
    [(message, exc_info)] = _errors(caplog)
    assert message.startswith("no market data store at ") and message.endswith(": run python -m marketdata backfill first")
    assert exc_info is None
