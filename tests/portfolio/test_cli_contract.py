"""The command line's contract: --help 0, a usage error 1 with no writes, --check and check read only (no network), verify and
status exit codes, all against a temporary home."""

import json
import socket

import pytest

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


def test_check_fails_naming_a_bad_input(tmp_path, env, capsys):
    (tmp_path / "flows.csv").write_text("date,type,amount_inr,note\n2026-09-01,OPENING,abc,start\n", encoding="utf-8")
    assert cli.main(["check"], env=env) == 1
    assert "flows.csv: row 2: amount_inr 'abc'" in capsys.readouterr().err


def seed_record(tmp_path):
    with SqliteStore.open(tmp_path / "home") as s:
        s.append([Event("live", "strategy", "2026-09-01", "CashFlow", "OPEN", {"type": "OPENING", "amount": 1000.0}, "MANUAL")],
                 RunRecord("s1", "sync", "t", "t", "ok", {"day": "2026-09-01", "reconciled": True}))


def test_status_json_fields(tmp_path, env, capsys):
    assert cli.main(["status", "--json"], env=env) == 0
    assert json.loads(capsys.readouterr().out) == {"record": None}
    seed_record(tmp_path)
    assert cli.main(["status", "--json"], env=env) == 0
    out = json.loads(capsys.readouterr().out)
    assert set(out) == {"home", "verified", "verify", "lastSync", "cash", "strategy", "own", "estimatedSales"}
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
        monkeypatch.setattr(mdad, "broker_secrets", lambda env=None: {})


def test_sync_through_the_cli_writes_a_log(tmp_path, env, capsys, monkeypatch):
    fake_adapters(monkeypatch)
    assert cli.main(["sync"], env=env) == 0
    out = capsys.readouterr().out
    assert "portfolio sync: ok" in out
    logs = list((tmp_path / "home" / "logs").glob("portfolio_sync_*.log"))
    assert len(logs) == 1
    assert cli.main(["sync"], env=env) == 0 and "nothing to do" in capsys.readouterr().out


def test_sync_busy_is_2(tmp_path, env, capsys, monkeypatch):
    from app.fileio import exclusive_lock
    from portfolio.store.sqlite import LOCK

    fake_adapters(monkeypatch)
    with exclusive_lock(tmp_path / "home" / LOCK):
        assert cli.main(["sync"], env=env) == 2
    assert capsys.readouterr().err.startswith("busy:")


def test_missing_secrets_are_named_never_their_values(tmp_path, env, capsys, monkeypatch):
    from portfolio.adapters.marketdata import broker_secrets

    with pytest.raises(ValueError) as err:
        broker_secrets({"ANGEL_API_KEY": "KEY-SECRET-VALUE", "ANGEL_MPIN": "<set me>", "MARKETDATA_CREDENTIALS": str(tmp_path / "none.env")})
    text = str(err.value)
    assert "ANGEL_MPIN" in text and "ANGEL_CLIENT_CODE" in text and "ANGEL_API_KEY" not in text and "KEY-SECRET-VALUE" not in text
