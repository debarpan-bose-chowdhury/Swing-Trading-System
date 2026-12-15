"""Every app command's command line (CLAUDE.md, exit codes): --help exits 0; an unknown or mistyped flag exits 1 with its usage,
writing nothing and opening no socket; and CLAUDE.md's exit table is app/cli.py's."""

import re
import shutil
import socket

import pytest

from app import cli
from tests.cli_run import REPO, main_modules, run, tree

COMMANDS = main_modules("app", skip=("app.__main__",))  # app.__main__ is the HTTPS /health service: it takes no command line


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A working directory with a copy of app/config: a command that ran would find its config there and write next to it."""
    shutil.copytree(REPO / "app/config", tmp_path / "app/config")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def test_every_stage_and_probe_is_covered():
    assert {"app.market.updator", "app.metadata.notifier", "app.analyst.signals", "app.risk.run", "app.analyst.probe", "app.risk.probe"} <= set(COMMANDS)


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


@pytest.mark.parametrize(("module", "flag"), [("app.market.updator", "--chek"), ("app.market.migrator", "--chek"), ("app.metadata.notifier", "--check=yes")])
def test_a_mistyped_check_runs_nothing(module, flag, world, monkeypatch):
    """A mistyped --check used to run the live stage (network, lock, writes); now it is a usage error before any socket exists."""
    made = []
    real = socket.socket.__init__

    def init(sock, *args, **kwargs):
        made.append(args)
        real(sock, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "__init__", init)
    before = tree(world)
    code, _, err = run(module, flag)
    assert (code, made) == (cli.FAILED, [])
    assert "usage:" in err
    assert tree(world) == before


def test_risk_probe_check_alone_is_a_usage_error(world):
    """app.risk.probe needs --check-nse: --check alone exits 1 (it used to exit argparse's 2, which means busy)."""
    code, _, err = run("app.risk.probe", "--check")
    assert code == cli.FAILED
    assert "--check-nse" in err


def test_exit_table_matches_claude_md():
    """CLAUDE.md's exit table holds exactly app/cli.py's codes, each with the meaning written beside its constant."""
    section = (REPO / "CLAUDE.md").read_text(encoding="utf-8").split("\n## Exit codes\n", 1)[1].split("\n## ", 1)[0]
    table = {int(code): meaning for code, meaning in re.findall(r"^\| (\d) \| ([^|]+?) \|", section, re.MULTILINE)}
    source = (REPO / "app/cli.py").read_text(encoding="utf-8")
    constants = {name: (int(code), meaning) for name, code, meaning in re.findall(r"^([A-Z]+) = (\d)  # (.+)$", source, re.MULTILINE)}
    assert {name: getattr(cli, name) for name in constants} == {"OK": 0, "FAILED": 1, "BUSY": 2, "GATE": 3}
    assert table == dict(constants.values())
