"""The command line's contract (CONVENTIONS §2), run as `python -m risk` runs it: --help 0; an unknown flag 1 with its usage and
no writes; check and --check read only (no network, no writes)."""

import socket

import pytest

from risk import errors
from tests.cli_run import main_modules, run, tree
from tests.risk.homes import make_home

COMMANDS = main_modules("risk")


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = make_home(tmp_path)
    monkeypatch.setenv("RISK_HOME", str(home))
    return tmp_path


def test_the_command_is_covered():
    assert COMMANDS == ["risk.__main__"]


@pytest.mark.parametrize("module", COMMANDS)
def test_help_exits_0(module, world):
    code, out, _ = run(module, "--help")
    assert code == errors.OK
    assert out.startswith("usage:")
    for command in ("accept", "status", "verify", "check", "show-limits"):
        assert command in out, command


@pytest.mark.parametrize("module", COMMANDS)
def test_an_unknown_flag_exits_1_and_writes_nothing(module, world):
    before = tree(world)
    code, _, err = run(module, "--bogus")
    assert code == errors.FAILED
    assert "usage:" in err
    code, _, err = run(module, "accept", "--bogus")
    assert code == errors.FAILED and "usage:" in err
    assert tree(world) == before


@pytest.mark.parametrize("module", COMMANDS)
def test_check_reads_only_without_network(module, world, monkeypatch):
    monkeypatch.setattr(socket, "socket", lambda *a, **k: pytest.fail("network used"))
    before = tree(world)
    for argv in (["check"], ["--check"], ["--check", "status"]):
        code, out, err = run(module, *argv)
        assert code == errors.OK, err
        assert "check ok" in out
    assert tree(world) == before


@pytest.mark.parametrize("module", COMMANDS)
def test_status_and_show_limits_write_nothing(module, world):
    before = tree(world)
    assert run(module, "status")[0] == errors.OK
    assert run(module, "show-limits")[0] == errors.FAILED  # nothing accepted yet
    assert tree(world) == before
