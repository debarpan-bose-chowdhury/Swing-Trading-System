"""Every backtest command's command line: --help exits 0; an unknown flag, or a command that needs a mode given none, exits
1 with its usage and writes nothing (argparse's own 2 means busy)."""

import logging
import shutil

import pandas as pd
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


class _StoredPrices:
    """Stored prices with an index, so `prep --scan` gets past them to the point-in-time universe."""

    series = {"X": None}
    index = pd.DataFrame({"Date": ["2024-01-01"]})


def _errors(caplog) -> list[tuple[str, object]]:
    return [(r.getMessage(), r.exc_info) for r in caplog.records if r.levelno >= logging.ERROR]


def test_prep_scan_without_a_pit_universe_exits_3_in_one_line(world, monkeypatch, caplog):
    """D-10: run as `python -m`, the MissingInput that pituniverse raises (backtest.prep's class, not __main__'s) was not caught:
    a traceback and exit 1."""
    monkeypatch.setattr("backtest.pit.PitData.load", lambda *args: _StoredPrices())
    code, _, _ = run("backtest.prep", "--scan")
    assert code == cli.GATE
    assert _errors(caplog) == [("no point-in-time universe: run `python -m backtest.universe --build-pit` first", None)]


@pytest.mark.parametrize("text", [None, ""], ids=["missing", "empty"])
def test_prep_benchmark_unreadable_exits_1_naming_the_file(world, caplog, text):
    """D-10: a missing or empty --benchmark file was a pandas or OS traceback."""
    if text is not None:
        (world / "tri.csv").write_text(text)
    code, _, _ = run("backtest.prep", "--benchmark", "tri.csv")
    assert code == cli.FAILED
    [(message, exc_info)] = _errors(caplog)
    assert message.startswith("tri.csv: ") and exc_info is None
