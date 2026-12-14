"""The run log: update and backfill append to <home>/logs/marketdata.log (Task Scheduler discards a scheduled run's stdout and stderr),
with the start, the summary, the real exit code (and, with --scheduled, that Task Scheduler was told 0) and the traceback of anything
uncaught. No secret reaches it, and a refused command creates no home just to log."""

import logging

import pytest

from marketdata import cli
from tests.marketdata.fakes import LAST
from tests.marketdata.test_cli import FAKE_SECRET, env_for, result, run


def log_text(home) -> str:
    return (home / "logs" / "marketdata.log").read_text(encoding="utf-8")


def test_a_scheduled_update_logs_its_summary_and_real_exit_code(tmp_path, capsys, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(cli, "run_update", lambda cfg, now, *, env: result("behind", 3))
    env = env_for(home, tmp_path, credentials=f"ANGEL_MPIN={FAKE_SECRET}\nANGEL_API_KEY=fake-key-0000\nSMTP_PASSWORD=fake-smtp-0000\n")
    code, out = run(["update", "--scheduled"], env, capsys)
    assert code == 0 and "BEHIND" in out
    text = log_text(home)
    assert "update --scheduled: started" in text
    assert "Market data update BEHIND" in text
    assert "exit 3 (behind), reported to Task Scheduler as 0" in text
    assert not any(secret in text for secret in (FAKE_SECRET, "fake-key-0000", "fake-smtp-0000"))

    run(["update"], env, capsys)  # appended; without --scheduled the code is passed on as it is
    text = log_text(home)
    assert text.count("Market data update BEHIND") == 2 and text.rstrip().endswith("exit 3 (behind)")


def test_a_backfill_and_its_failure_are_logged(tmp_path, capsys, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(cli, "run_backfill", lambda cfg, start, end, *, now, env: result("failed", 1))
    assert run(["backfill"], env_for(home, tmp_path), capsys)[0] == 1
    text = log_text(home)
    assert "backfill: started" in text and "Market data update FAILED" in text and "exit 1 (failed)" in text


def test_a_refused_or_failing_update_is_logged(tmp_path, capsys, monkeypatch):
    home = tmp_path / "home"
    env = env_for(home, tmp_path)
    monkeypatch.setattr(cli, "run_update", lambda *a, **kw: (_ for _ in ()).throw(OSError("disk full")))
    assert run(["update", "--scheduled"], env, capsys)[0] == 1
    assert "disk full" in log_text(home) and "exit 1" in log_text(home)


def test_an_uncaught_exception_is_logged_with_its_traceback_and_raised(tmp_path, capsys, monkeypatch):
    home = tmp_path / "home"

    def broken(*a, **kw):
        raise RuntimeError("the store's file is a cloud-only placeholder")

    monkeypatch.setattr(cli, "run_update", broken)
    with pytest.raises(RuntimeError, match="placeholder"):
        cli.main(["update", "--scheduled"], env=env_for(home, tmp_path))
    text = log_text(home)
    assert "Traceback (most recent call last)" in text and "RuntimeError: the store's file is a cloud-only placeholder" in text


def test_the_log_handler_is_removed_after_the_command(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(cli, "run_update", lambda cfg, now, *, env: result("ok", 0))
    before = list(logging.getLogger("marketdata").handlers)
    run(["update"], env_for(tmp_path / "home", tmp_path), capsys)
    assert logging.getLogger("marketdata").handlers == before


def test_refused_and_read_only_commands_create_no_home(tmp_path, capsys):
    home = tmp_path / "home"
    env = env_for(home, tmp_path)
    for argv in (["nonsense"], ["backfill", "--from", "2026-02-30"], ["check"], ["status"], ["status", "--json"], ["clear-refusal", "nobody"]):
        run(argv, env, capsys, now=LAST)
    assert not home.exists()
