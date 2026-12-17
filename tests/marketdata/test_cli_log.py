"""The run log: update and backfill append to <home>/logs/marketdata.log (Task Scheduler discards a scheduled run's stdout and stderr),
with the start, the summary, the real exit code (and, with --scheduled, that Task Scheduler was told 0) and the traceback of anything
uncaught. No secret reaches it, and a refused command creates no home just to log."""

import logging
import pathlib

import pytest

from marketdata import cli
from marketdata.services import update
from marketdata.services.run import busy
from tests.marketdata.fakes import LAST, Market, ist, sources
from tests.marketdata.test_cli import FAKE_SECRET, build, env_for, result, run


def log_text(home) -> str:
    return (home / "logs" / "marketdata.log").read_text(encoding="utf-8")


def logged(status: str, code: int):
    """A fake run that logs its summary as the services do (the CLI no longer logs it a second time)."""
    r = result(status, code)
    logging.getLogger("marketdata.update").info("%s", r.summary)
    return r


def test_a_scheduled_update_logs_its_summary_and_real_exit_code(tmp_path, capsys, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setattr(cli, "run_update", lambda cfg, now, *, env: logged("behind", 3))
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
    monkeypatch.setattr(cli, "run_backfill", lambda cfg, start, end, *, now, env: logged("failed", 1))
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


def test_one_summary_per_run_and_a_busy_run_is_logged(tmp_path, capsys, monkeypatch):
    """The real update logs its summary; the CLI adds only the exit line (and the summary of a busy run, which the update doesn't log)."""
    home = tmp_path / "home"
    build(home, "2026-12-11")
    src = sources(Market(ist(LAST)))
    monkeypatch.setattr(cli, "run_update", lambda cfg, now, *, env: update.run_update(cfg, now, src, env=env))
    assert run(["update", "--scheduled"], env_for(home, tmp_path), capsys)[0] == 0
    assert log_text(home).count("Market data update OK") == 1
    monkeypatch.setattr(cli, "run_update", lambda cfg, now, *, env: busy("held by PID 7"))
    assert run(["update", "--scheduled"], env_for(home, tmp_path), capsys)[0] == 0
    text = log_text(home)
    assert text.count("another writer holds the store (held by PID 7)") == 1 and "exit 2 (busy), reported to Task Scheduler as 0" in text


def test_a_config_that_fails_to_load_is_logged(tmp_path, capsys, monkeypatch):
    """A config.json with a typo fails before the store's home is known: logged at MARKETDATA_HOME (else the default), exit 1."""
    home = tmp_path / "home"
    env = env_for(home, tmp_path, credentials=f"ANGEL_MPIN={FAKE_SECRET}\n")
    pathlib.Path(env["MARKETDATA_CONFIG"]).write_text('{"historyStart": "2026-05-04",}', encoding="utf-8")
    monkeypatch.setattr(cli, "run_update", lambda *a, **kw: pytest.fail("ran without a config"))
    code, out = run(["update", "--scheduled"], env, capsys)
    assert code == 1 and "error:" in out
    text = log_text(home)
    assert "update --scheduled: started" in text and "exit 1 (config)" in text and "JSONDecodeError" in text and "Traceback" in text
    assert FAKE_SECRET not in text
    code, _ = run(["backfill"], env, capsys)
    assert code == 1 and log_text(home).count("exit 1 (config)") == 2


def test_a_credentials_file_that_cannot_be_read_is_logged(tmp_path, capsys, monkeypatch):
    home = tmp_path / "home"
    env = env_for(home, tmp_path, credentials=f"ANGEL_MPIN={FAKE_SECRET}\n")
    creds = pathlib.Path(env["MARKETDATA_CREDENTIALS"])
    real = pathlib.Path.read_text

    def read_text(self, *a, **kw):
        if self == creds:
            raise PermissionError(13, "Access is denied", str(self))  # a OneDrive placeholder or an ACL under S4U
        return real(self, *a, **kw)

    monkeypatch.setattr(pathlib.Path, "read_text", read_text)
    code, out = run(["update", "--scheduled"], env, capsys)
    assert code == 1 and "Access is denied" in out
    text = log_text(home)
    assert "exit 1 (config)" in text and "PermissionError" in text and FAKE_SECRET not in text
    monkeypatch.undo()

    creds.write_bytes(f"ANGEL_MPIN={FAKE_SECRET}\n".encode() + b"\xff\xfe bad\n")  # not UTF-8
    code, out = run(["backfill"], env, capsys)
    assert code == 1 and "UnicodeDecodeError" in log_text(home) and FAKE_SECRET not in log_text(home) + out


def test_check_and_status_log_no_config_failure(tmp_path, capsys):
    home = tmp_path / "home"
    env = env_for(home, tmp_path)
    pathlib.Path(env["MARKETDATA_CONFIG"]).write_text("{", encoding="utf-8")
    for argv in (["check"], ["status"]):
        assert run(argv, env, capsys)[0] == 1
    assert not home.exists()


def test_a_log_that_cannot_be_opened_warns_once_and_the_run_still_runs(tmp_path, capsys, monkeypatch):
    home = tmp_path / "home"
    (home / "logs" / "marketdata.log").mkdir(parents=True)  # a folder where the file should be: open fails
    ran = []
    monkeypatch.setattr(cli, "run_update", lambda cfg, now, *, env: ran.append(1) or logged("ok", 0))
    code = cli.main(["update", "--scheduled"], env=env_for(home, tmp_path), now=ist(LAST))
    err = capsys.readouterr().err
    assert code == 0 and ran == [1]
    assert err.count("warning:") == 1 and "run log" in err and "running without it" in err
