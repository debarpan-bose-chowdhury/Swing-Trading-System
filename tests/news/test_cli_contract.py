"""The command line's contract (CONVENTIONS §2), run as `python -m news` runs it: --help 0; an unknown flag 1 with its usage; check
and --check use no network; verify exits 0 confirmed, 3 not, 1 on a claim that is none."""

import socket

import pytest

from news import api, errors
from news.api import Item, Verdict
from tests.cli_run import main_modules, run

COMMANDS = main_modules("news")
ASK = ("verify", "vedl", "2026-04-30", "2.67", "--name", "Vedanta Limited")


def test_the_command_is_covered():
    assert COMMANDS == ["news.__main__"]


@pytest.mark.parametrize("module", COMMANDS)
def test_help_exits_0(module):
    code, out, _ = run(module, "--help")
    assert code == errors.OK and out.startswith("usage:") and "verify" in out and "check" in out


@pytest.mark.parametrize("module", COMMANDS)
def test_a_usage_error_exits_1(module):
    for argv in (["--bogus"], ["verify", "--bogus"], ["verify", "VEDL"], []):
        code, _, err = run(module, *argv)
        assert code == errors.FAILED and "usage:" in err, argv


@pytest.mark.parametrize("module", COMMANDS)
def test_check_uses_no_network(module, monkeypatch):
    monkeypatch.setattr(socket, "socket", lambda *a, **k: pytest.fail("network used"))
    for argv in (["check"], ["--check"], ["--check", *ASK]):
        assert run(module, *argv)[:2] == (errors.OK, "check ok: sources nse, google\n")


@pytest.mark.parametrize("module", COMMANDS)
def test_verify_exits_0_confirmed_3_not_and_1_on_a_bad_claim(module, monkeypatch):
    said = (Item("2026-04-30", "Vedanta demerger", "Mint"),)
    monkeypatch.setattr(api, "verify", lambda claim: Verdict("demerger", 0.75, said) if claim.symbol == "VEDL" else Verdict(None, 0.0))
    code, out, _ = run(module, *ASK)
    assert code == errors.OK and "demerger (0.75)" in out and "2026-04-30 Mint: Vedanta demerger" in out
    assert run(module, "verify", "AAA", "2026-04-30", "2")[0] == errors.GATE
    assert run(module, "verify", "VEDL", "2026-4-30", "2")[0] == errors.FAILED
