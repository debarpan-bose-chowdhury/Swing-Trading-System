"""The command line's contract: --help 0, a usage error 1 with no writes, --check and check read only (no network), verify and
status exit codes, all against a temporary home."""

import json
import socket
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

import portfolio.adapters.angelone  # noqa: F401 - imported up front: its HTTP library opens a socket at import to probe IPv6, which is no network use
from portfolio import cli
from portfolio.core.events import Event
from portfolio.core.ports import RunRecord
from portfolio.store.sqlite import SqliteStore


@pytest.fixture
def env(tmp_path):
    flows = tmp_path / "flows.csv"
    flows.write_text("date,type,amount_inr,note\n2026-09-01,OPENING,1000,start\n", encoding="utf-8")
    over = tmp_path / "over.json"
    over.write_text(json.dumps({"cashFlowsFile": str(flows), "seedFile": str(tmp_path / "seed.csv")}), encoding="utf-8")
    return {"PORTFOLIO_CONFIG": str(over), "PORTFOLIO_HOME": str(tmp_path / "home")}


def files(tmp_path):
    return sorted(p.relative_to(tmp_path) for p in tmp_path.rglob("*"))


def test_help_is_0_and_a_bogus_flag_is_1_without_writes(tmp_path, env, capsys):
    before = files(tmp_path)
    assert cli.main(["--help"], env=env) == 0
    assert cli.main(["--bogus"], env=env) == 1
    assert cli.main([], env=env) == 1
    assert files(tmp_path) == before


def test_check_reads_only_without_network(tmp_path, env, capsys, monkeypatch):
    monkeypatch.setattr(socket, "socket", lambda *a, **k: pytest.fail("network used"))
    before = files(tmp_path)
    assert cli.main(["--check"], env=env) == 0 and cli.main(["check"], env=env) == 0
    assert "check ok" in capsys.readouterr().out
    assert files(tmp_path) == before


def test_check_before_the_first_sync_needs_the_opening_row(tmp_path, env, capsys):
    (tmp_path / "flows.csv").write_text("date,type,amount_inr,note\n", encoding="utf-8")
    assert cli.main(["check"], env=env) == 1
    assert "flows.csv: the OPENING row" in capsys.readouterr().err


def test_check_fails_naming_a_bad_input(tmp_path, env, capsys):
    (tmp_path / "flows.csv").write_text("date,type,amount_inr,note\n2026-09-01,OPENING,abc,start\n", encoding="utf-8")
    assert cli.main(["check"], env=env) == 1
    assert "flows.csv: row 2: amount_inr 'abc'" in capsys.readouterr().err


def seed_record(tmp_path):
    with SqliteStore.open(tmp_path / "home") as s:
        s.append([Event("live", "strategy", "2026-09-01", "CashFlow", "OPEN", {"type": "OPENING", "amount": 1000.0}, "MANUAL")],
                 RunRecord("s1", "sync", "t", "t", "ok", {"day": "2026-09-01", "reconciled": True}))


@pytest.mark.parametrize("damage", ["cut", "junk"])
def test_a_damaged_record_is_one_line_naming_the_file_and_the_backups(tmp_path, env, capsys, damage):
    """N14: a file cut short or overwritten was a sqlite3.DatabaseError traceback."""
    seed_record(tmp_path)
    path = tmp_path / "home" / "portfolio.sqlite"
    con = sqlite3.connect(path)
    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    con.close()
    path.write_bytes(path.read_bytes()[:-5000] if damage == "cut" else b"not a database" * 500)
    for argv in (["verify"], ["status"], ["status", "--json"], ["export"]):
        assert cli.main(argv, env=env) == 1
        out, err = capsys.readouterr()
        lines = [line for line in err.splitlines() if line.startswith("error: ")]
        assert out == "" and "Traceback" not in err and len(lines) == 1, (argv, err)
        if argv != ["export"]:  # it needs the market data store first
            assert f"{path} is damaged (" in lines[0] and str(tmp_path / "home" / "backups") in lines[0], (argv, err)


def test_a_locked_record_is_not_called_damaged(tmp_path):
    e = sqlite3.OperationalError("database is locked")
    e.sqlite_errorcode = sqlite3.SQLITE_BUSY
    assert cli._damaged(e, {"home": str(tmp_path)}) is None


def test_status_json_fields(tmp_path, env, capsys):
    assert cli.main(["status", "--json"], env=env) == 0
    assert json.loads(capsys.readouterr().out) == {"record": None}
    seed_record(tmp_path)
    assert cli.main(["status", "--json"], env=env) == 0
    out = json.loads(capsys.readouterr().out)
    assert set(out) == {"home", "verified", "verify", "lastSync", "cash", "strategy", "own", "estimatedSales", "liveStrategy"}
    assert out["liveStrategy"] is None
    assert (out["verified"], out["cash"], out["lastSync"]["status"]) == (True, 1000.0, "ok")


def test_verify_exit_1_on_tamper(tmp_path, env, capsys):
    import sqlite3

    seed_record(tmp_path)
    assert cli.main(["verify"], env=env) == 0
    con = sqlite3.connect(tmp_path / "home" / "portfolio.sqlite", isolation_level=None)
    con.execute("DROP TRIGGER events_no_update")
    con.execute("UPDATE events SET payload=replace(payload, '1000.0', '9000.0')")
    con.close()
    assert cli.main(["verify"], env=env) == 1
    assert "seq 1" in capsys.readouterr().err
    assert cli.main(["status"], env=env) == 1


def test_home_inside_the_repo_refused(env, capsys):
    from portfolio.store.sqlite import REPO

    assert cli.main(["check"], env={**env, "PORTFOLIO_HOME": str(REPO / "pf")}) == 1
    assert "outside the repository" in capsys.readouterr().err


class Broker:
    def __init__(self, *a, **k):
        pass

    def login(self):
        pass

    def logout(self):
        pass

    def tradebook(self):
        return []

    def positions(self):
        return []

    def holdings(self):
        return []

    def funds(self):
        return {}


class Market:
    def __init__(self, *a):
        pass

    def is_trading_day(self, day):
        return True

    def is_special_day(self, day):
        return False

    def stored_through(self):
        return None

    def next_trading_day(self, day):
        return (date.fromisoformat(day) + timedelta(days=1)).isoformat()

    def symbols(self):
        return frozenset()

    def actions(self, *a):
        return []

    def closes(self, *a):
        return {}

    def close_on(self, *a):
        return None

    def day_bar(self, *a):
        return None


class Store:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None


def fake_adapters(monkeypatch, secrets=True):
    from contextlib import nullcontext

    from portfolio.adapters import angelone
    from portfolio.adapters import marketdata as mdad

    monkeypatch.setattr(angelone, "AngelOne", Broker)
    monkeypatch.setattr(mdad, "StoreActions", Market)
    monkeypatch.setattr(mdad, "open_market", Store)
    monkeypatch.setattr(mdad, "reading", nullcontext)
    if secrets:
        from portfolio import credentials

        monkeypatch.setattr(credentials, "broker_secrets", lambda env=None: {})


def test_sync_through_the_cli_writes_a_log(tmp_path, env, capsys, monkeypatch):
    fake_adapters(monkeypatch)
    evening = datetime.now(cli.IST).replace(hour=17, minute=0)  # after the close: a sync in market hours is partial (sync's own tests)
    assert cli.main(["sync"], env=env, now=evening) == 0
    out = capsys.readouterr().out
    assert "portfolio sync: ok" in out
    logs = list((tmp_path / "home" / "logs").glob("portfolio_sync_*.log"))
    assert len(logs) == 1
    assert cli.main(["sync"], env=env, now=evening) == 0 and "nothing to do" in capsys.readouterr().out


def test_sync_busy_is_2(tmp_path, env, capsys, monkeypatch):
    from portfolio.files import exclusive_lock
    from portfolio.store.sqlite import LOCK

    fake_adapters(monkeypatch)
    with exclusive_lock(tmp_path / "home" / LOCK):
        assert cli.main(["sync"], env=env) == 2
    assert capsys.readouterr().err.startswith("busy:")


def test_missing_secrets_are_named_never_their_values(tmp_path, env, capsys, monkeypatch):
    from portfolio.credentials import broker_secrets

    with pytest.raises(ValueError) as err:
        broker_secrets({"ANGEL_API_KEY": "KEY-SECRET-VALUE", "ANGEL_MPIN": "<set me>", "MARKETDATA_CREDENTIALS": str(tmp_path / "none.env")})
    text = str(err.value)
    assert "ANGEL_MPIN" in text and "ANGEL_CLIENT_CODE" in text and "ANGEL_API_KEY" not in text and "KEY-SECRET-VALUE" not in text



def test_missing_secrets_error_names_only_the_variable_the_loader_reads(tmp_path):
    """The missing-secret error named PORTFOLIO_CREDENTIALS, a variable the loader never reads: only MARKETDATA_CREDENTIALS
    (else marketdata/credentials.env) picks the file, so the message named a setting that does nothing."""
    from portfolio.credentials import broker_secrets

    with pytest.raises(ValueError) as err:
        broker_secrets({"MARKETDATA_CREDENTIALS": str(tmp_path / "none.env")})
    text = str(err.value)
    assert "PORTFOLIO_CREDENTIALS" not in text
    assert "MARKETDATA_CREDENTIALS" in text and "marketdata/credentials.env" in text

EVENING = cli.datetime(2026, 12, 21, 16, 30, tzinfo=cli.IST)


def test_scheduled_sync_before_sync_after_does_nothing(tmp_path, env, capsys, monkeypatch):
    fake_adapters(monkeypatch)
    noon = cli.datetime(2026, 12, 21, 12, 0, tzinfo=cli.IST)
    assert cli.main(["sync", "--scheduled"], env=env, now=noon) == 0
    assert "before 15:45" in capsys.readouterr().out
    from portfolio.api import exists

    assert not exists(tmp_path / "home")


def test_scheduled_sync_busy_is_0_so_the_next_trigger_retries(tmp_path, env, capsys, monkeypatch):
    from portfolio.files import exclusive_lock
    from portfolio.store.sqlite import LOCK

    fake_adapters(monkeypatch)
    with exclusive_lock(tmp_path / "home" / LOCK):
        assert cli.main(["sync", "--scheduled"], env=env, now=EVENING) == 0
    assert capsys.readouterr().err.startswith("busy:")


def mails(monkeypatch, delivered=True):
    from portfolio.services import mailer

    sent = []
    monkeypatch.setattr(mailer, "send", lambda mail, subject, body, env: sent.append((subject, body)) or delivered)
    return sent


def test_a_sync_mails_its_digest_once_a_day(tmp_path, env, capsys, monkeypatch):
    fake_adapters(monkeypatch)
    sent = mails(monkeypatch)
    assert cli.main(["sync", "--scheduled"], env=env, now=EVENING) == 0
    assert cli.main(["sync", "--scheduled"], env=env, now=EVENING) == 0  # the day is synced: quiet, no second mail
    assert [s for s, _ in sent] == ["[Portfolio] sync OK 2026-12-21"]
    assert sent[0][1].startswith("Run date: 2026-12-21")


def broker_failing(monkeypatch, method, error):
    from portfolio.adapters import angelone

    class Failing(Broker):
        pass

    def fail(self):
        raise error

    setattr(Failing, method, fail)
    monkeypatch.setattr(angelone, "AngelOne", Failing)


def test_a_failure_repeated_by_the_retries_is_mailed_once(tmp_path, env, capsys, monkeypatch):
    from portfolio.adapters.angelone import LoginFailed

    fake_adapters(monkeypatch)
    broker_failing(monkeypatch, "login", LoginFailed("login refused after 3 attempts"))
    sent = mails(monkeypatch)
    for _ in range(3):
        assert cli.main(["sync", "--scheduled"], env=env, now=EVENING) == 1
    assert len(sent) == 1 and "FAILED" in sent[0][0] and "login refused" in sent[0][1]
    broker_failing(monkeypatch, "login", LoginFailed("a new error"))
    assert cli.main(["sync", "--scheduled"], env=env, now=EVENING) == 1
    assert len(sent) == 2 and "a new error" in sent[1][1]


def test_a_partial_day_is_mailed_once_and_an_unsent_mail_is_tried_again(tmp_path, env, capsys, monkeypatch):
    from portfolio.adapters.angelone import BrokerError

    fake_adapters(monkeypatch)
    broker_failing(monkeypatch, "positions", BrokerError("AG8001", "positions"))
    unsent = mails(monkeypatch, delivered=False)
    assert cli.main(["sync", "--scheduled"], env=env, now=EVENING) == 0
    sent = mails(monkeypatch)
    for _ in range(3):
        assert cli.main(["sync", "--scheduled"], env=env, now=EVENING) == 0
    assert len(unsent) == 1 and len(sent) == 1 and "PARTIAL" in sent[0][0]


def test_a_mail_state_that_does_not_read_never_fails_the_sync(tmp_path, env, capsys, monkeypatch):
    home = Path(env["PORTFOLIO_HOME"])
    home.mkdir(parents=True, exist_ok=True)
    (home / cli.MAIL_STATE).write_text("{not json", encoding="utf-8")
    fake_adapters(monkeypatch)
    assert cli.main(["sync", "--scheduled"], env=env, now=EVENING) == 0


def test_schedule_show_lays_out_the_at_least_once_task(env, capsys, monkeypatch):
    from portfolio.services import schedule

    seen = []
    monkeypatch.setattr(schedule, "show", lambda xml=None: seen.append(("show", xml)) or 0)
    assert cli.main(["schedule", "--show", "--at", "17:00"], env={**env, "USERNAME": "deba", "USERDOMAIN": "BEAST"}) == 0
    action, xml = seen[0]
    assert action == "show"
    for part in ("<Arguments>-m portfolio sync --scheduled</Arguments>", "T17:00:00", "<BootTrigger>", "<LogonTrigger>",
                 "<StartWhenAvailable>true</StartWhenAvailable>", "<UserId>BEAST\\deba</UserId>", "<Interval>PT30M</Interval>"):
        assert part in xml, part
    assert cli.main(["schedule"], env=env) == 1  # one of --install, --show, --remove is needed
    assert "<Duration>PT6H30M</Duration>" in xml  # from 17:00, retries until 23:30
    assert cli.main(["schedule", "--show", "--at", "23:15"], env=env) == 1 and "start it by 23:00" in capsys.readouterr().err


def test_the_task_runs_the_portfolio_environments_own_python(env):
    from portfolio.services import schedule

    xml = schedule.task_xml(schedule.python_cmd(cli.config.REPO, on_windows=True), cli.config.REPO, "16:30")
    assert "portfolio\\.venv\\Scripts\\python.exe" in xml.replace("/", "\\")


def test_secrets_come_from_market_datas_credentials_file_and_the_environment_wins(tmp_path):
    from portfolio.credentials import broker_secrets

    f = tmp_path / "credentials.env"
    f.write_text("# keys\nANGEL_API_KEY=file-key\nANGEL_CLIENT_CODE='C1'\nANGEL_MPIN=<set me>\nANGEL_TOTP_SECRET=T\nSMTP_USER=x\n", encoding="utf-8")
    got = broker_secrets({"MARKETDATA_CREDENTIALS": str(f), "ANGEL_MPIN": "1234", "ANGEL_TOTP_SECRET": "env-T"})
    assert got == {"ANGEL_API_KEY": "file-key", "ANGEL_CLIENT_CODE": "C1", "ANGEL_MPIN": "1234", "ANGEL_TOTP_SECRET": "env-T"}
    other = tmp_path / "mine.env"  # no variable of the portfolio's own picks a second file: the secrets live in one place
    other.write_text("ANGEL_API_KEY=k2\nANGEL_CLIENT_CODE=c2\nANGEL_MPIN=m2\nANGEL_TOTP_SECRET=t2\n", encoding="utf-8")
    assert broker_secrets({"PORTFOLIO_CREDENTIALS": str(other), "MARKETDATA_CREDENTIALS": str(f), "ANGEL_MPIN": "1"})["ANGEL_API_KEY"] == "file-key"


def test_a_file_the_settings_name_is_read_under_the_name_the_file_system_lists(tmp_path):
    """SonarCloud traces a settings path into the reader: it is rebuilt from the directory listing, one name at a time."""
    from portfolio.files import located

    (tmp_path / "a").mkdir()
    f = tmp_path / "a" / "x.json"
    f.write_text("{}", encoding="utf-8")
    assert located(tmp_path / "a" / ".." / "a" / "x.json") == f.resolve()
    if sys.platform != "win32":  # a link needs an administrator on Windows
        (tmp_path / "link").symlink_to(tmp_path / "a")
        assert located(tmp_path / "link" / "x.json") == f.resolve()
    with pytest.raises(FileNotFoundError):
        located(tmp_path / "a" / "missing.json")


def test_an_unexpected_sync_error_is_mailed_named_and_exits_1(tmp_path, env, capsys, monkeypatch):
    """An error the sync doesn't handle itself still reaches the owner: the digest mail names it, stderr names its type, and the
    command exits 1 (nothing is written as if the day had synced)."""
    import portfolio.api

    fake_adapters(monkeypatch)
    sent = mails(monkeypatch)

    def broken(now, log, report, force=False, env=None):
        raise RuntimeError("unexpected state")

    monkeypatch.setattr(portfolio.api, "run_sync", broken)
    assert cli.main(["sync"], env=env, now=EVENING) == 1
    err = capsys.readouterr().err
    assert "error: RuntimeError: unexpected state" in err
    assert len(sent) == 1 and "unexpected state" in sent[0][1]
