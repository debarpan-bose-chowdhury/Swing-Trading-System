"""python -m risk health: its report meets the health contract (health.core.model.parse) before and after accept, in CI, and with
a dry run; each failure the daily run would stop on is failed."""

import io
import json
import sqlite3
import sys
from pathlib import Path

import pytest

from health.core.model import Status, parse
from risk import cli, health
from tests.risk.homes import make_home, make_strategies
from tests.risk.test_store import tamper


@pytest.fixture
def env(tmp_path):
    return {"RISK_HOME": str(make_home(tmp_path)), "STRATEGY_HOME": str(make_strategies(tmp_path))}


def report(capsys, env, *argv, mode="beast", dry=False):
    code = cli.main(["health", "--json", *argv], env=env)
    return code, parse(capsys.readouterr().out, "risk", mode, dry)


def by_name(r):
    return {c.name: c for c in r.checks}


def test_ci_reads_the_sample_and_the_dry_run_reviews_it(capsys):
    code, r = report(capsys, {}, "--ci", "--dry-run", mode="ci", dry=True)
    assert code == 0 and r.status is Status.OK and r.paths == ()
    assert by_name(r)["sample review"].detail == "AAA APPROVED 500; BBB TRIMMED 1000"


def test_before_accept_the_daily_run_would_stop(capsys, env):
    code, r = report(capsys, env)
    checks = by_name(r)
    assert code == 1 and checks["accepted account"].status is Status.FAILED and "nothing accepted yet" in checks["accepted account"].detail
    assert checks["record verifies"].status is Status.DEGRADED and r.paths == (env["RISK_HOME"],)


def test_after_accept_all_is_ok_and_a_broken_record_fails(capsys, env, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO("yes\n"))
    assert cli.main(["accept"], env=env) == 0
    capsys.readouterr()
    code, r = report(capsys, env)
    assert (code, r.status) == (0, Status.OK) and set(by_name(r)) == {"risk home", "accepted account", "trading state", "strategy code", "record verifies"}
    tamper(Path(env["RISK_HOME"]), "UPDATE accepted SET account_text = account_text || ' '")  # a hand edit the hash chain catches
    code, r = report(capsys, env)
    assert code == 1 and by_name(r)["record verifies"].status is Status.FAILED


def test_changed_code_fails_and_no_strategy_home_is_could_not_tell(capsys, env, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "stdin", io.StringIO("yes\n"))
    assert cli.main(["accept"], env=env) == 0
    capsys.readouterr()
    code, r = report(capsys, {"RISK_HOME": env["RISK_HOME"]})
    assert code == 3 and by_name(r)["strategy code"].status is Status.UNKNOWN
    strategy = tmp_path / "strategies" / "simple" / "strategy.py"
    strategy.write_text(strategy.read_text() + "\n# edited\n")
    code, r = report(capsys, env)
    assert code == 1 and by_name(r)["strategy code"].status is Status.FAILED


def test_halted_is_degraded_and_no_home_fails(capsys, env, monkeypatch):
    doc = json.loads((Path(env["RISK_HOME"]) / "account.json").read_text())
    doc["tradingState"] = "halted"
    (Path(env["RISK_HOME"]) / "account.json").write_text(json.dumps(doc))
    monkeypatch.setattr(sys, "stdin", io.StringIO("yes\n"))
    assert cli.main(["accept"], env=env) == 0
    capsys.readouterr()
    code, r = report(capsys, env)
    assert code == 0 and by_name(r)["trading state"].status is Status.DEGRADED
    code, r = report(capsys, {})
    assert code == 1 and "RISK_HOME is not set" in r.checks[0].detail


def test_a_broken_sample_or_wrong_verdict_fails(tmp_path, monkeypatch, capsys):
    doc = json.loads(health.SAMPLE.read_text())
    doc["expect"][1]["status"] = "APPROVED"
    monkeypatch.setattr(health, "SAMPLE", tmp_path / "s.json")
    health.SAMPLE.write_text(json.dumps(doc))
    assert health._works()["status"] == "failed"
    health.SAMPLE.write_text("{")
    assert health._works()["status"] == "failed"
    assert health.checks({}, True, False)[0][0]["status"] == "failed"
    assert cli.main(["health", "--ci"], env={}) == 1 and capsys.readouterr().out.startswith("risk health: failed ready sample account")


def test_an_unreadable_record_is_could_not_tell(env, monkeypatch):
    monkeypatch.setattr(health.RiskStore, "exists", staticmethod(lambda home: True))
    monkeypatch.setattr(health.RiskStore, "open", staticmethod(lambda home: (_ for _ in ()).throw(sqlite3.OperationalError("locked"))))
    assert health._record(Path(env["RISK_HOME"]))["status"] == "unknown"
    assert health._NoCharges().sell(1.0) == 0.0
