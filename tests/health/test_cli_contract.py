"""The command line's contract (CONVENTIONS §2), run as `python -m health` runs it: --help 0; an unknown flag 1 with its usage;
check and --check ask no layer and use no network."""

import socket

import pytest

from health import errors
from tests.cli_run import main_modules, run


def test_the_command_is_covered():
    assert main_modules("health") == ["health.__main__"]


def test_help_exits_0():
    code, out, _ = run("health.__main__", "--help")
    assert code == errors.OK and out.startswith("usage:") and "--dry-run" in out and "serve" in out


def test_a_usage_error_exits_1():
    for argv in (["--bogus"], ["serve", "--bogus"], ["--interpreter", "root"]):
        code, _, err = run("health.__main__", *argv)
        assert code == errors.FAILED and "usage:" in err, argv


def test_check_reads_the_config_only(monkeypatch):
    monkeypatch.setattr(socket, "socket", lambda *a, **k: pytest.fail("network used"))
    for argv in (["check"], ["--check"]):
        code, out, _ = run("health.__main__", *argv)
        assert code == errors.OK and out.startswith("check ok: 9 layers (marketdata, news, portfolio, risk, strategy_sdk, evaluator, engine, backtest, hpo)")
