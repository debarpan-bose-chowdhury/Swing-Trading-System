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
    assert {"app.analyst.signals", "app.live.run", "app.live.surveillance", "app.report.evaluate", "app.analyst.probe", "app.risk.probe",
            "app.risk.run"} <= set(COMMANDS)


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


@pytest.mark.parametrize(("module", "flag"), [("app.live.run", "--chek"), ("app.risk.run", "--chek"), ("app.live.surveillance", "--chek"),
                                                ("app.analyst.signals", "--check=yes")])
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
    """CLAUDE.md's exit table, all three columns, is app/cli.py's: one row per constant, with TABLE's meaning and operator action
    (TABLE is the one source of the wording; doc/CONVENTIONS.md links to CLAUDE.md)."""
    section = (REPO / "CLAUDE.md").read_text(encoding="utf-8").split("\n## Exit codes\n", 1)[1].split("\n## ", 1)[0]
    rows = re.findall(r"^\| (\d) \| ([^|]+?) \| ([^|]+?) \|$", section, re.MULTILINE)
    assert (cli.OK, cli.FAILED, cli.BUSY, cli.GATE) == (0, 1, 2, 3)
    assert set(cli.TABLE) == {cli.OK, cli.FAILED, cli.BUSY, cli.GATE}
    assert {int(code): (meaning, action) for code, meaning, action in rows} == cli.TABLE
    assert len(rows) == len(cli.TABLE)
