"""python -m portfolio health: its report meets the health contract (health.core.model.parse); the newest good sync is judged
against the newest trading day whose window has closed; the record verifies; the dry run books the sample."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from health.core.model import Status, parse
from portfolio import cli, health
from portfolio.api import open_portfolio
from portfolio.core.ports import RunRecord

IST = timezone(timedelta(hours=5, minutes=30))
SECRETS = {"ANGEL_API_KEY": "k1", "ANGEL_CLIENT_CODE": "c1", "ANGEL_MPIN": "1234", "ANGEL_TOTP_SECRET": "JBSWY3DPEHPK3PXP"}
WEEKDAYS = lambda day: datetime.fromisoformat(day).weekday() < 5  # noqa: E731 - the test calendar


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=IST)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("MARKETDATA_CREDENTIALS", str(tmp_path / "none.env"))
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "cash_flows.csv").write_text("date,type,amount_inr,note\n2026-01-01,OPENING,100000,\n", encoding="utf-8")
    return {"PORTFOLIO_HOME": str(tmp_path / "home"), "MARKETDATA_CREDENTIALS": str(tmp_path / "none.env"), **SECRETS}


def synced(env, *runs):
    with open_portfolio("live", Path(env["PORTFOLIO_HOME"]), readonly=False) as p:
        for i, (day, status) in enumerate(runs):
            p.store.append([], RunRecord(f"s{i}", "sync", "t", "t", status, {"day": day}))


def checks(env, now, **kw):
    doc = health.report(env, False, False, at(now), windows=False, trading_day=WEEKDAYS, **kw)
    return doc, {c["name"]: c for c in doc["checks"]}


def test_ci_and_the_dry_run(capsys):
    code = cli.main(["health", "--json", "--ci", "--dry-run"], env={})
    r = parse(capsys.readouterr().out, "portfolio", "ci", True)
    assert code == 0 and r.status is Status.OK and [c.name for c in r.checks] == ["config", "sample fills"]
    assert r.checks[1].detail == "a buy and a sell leave cash Rs 100,097.00"


def test_before_the_first_sync_a_missing_opening_row_is_named(env):
    (Path(env["PORTFOLIO_HOME"]) / "cash_flows.csv").unlink()
    doc, c = checks(env, "2026-01-07 10:00")
    assert c["inputs"]["status"] == "failed" and "OPENING" in c["inputs"]["detail"] and health.exit_code(doc) == 1


def test_no_record_fails(env):
    doc, c = checks(env, "2026-01-07 10:00")
    assert c["record"]["status"] == "failed" and health.exit_code(doc) == 1 and doc["paths"] == [env["PORTFOLIO_HOME"]]


@pytest.mark.parametrize(("now", "runs", "status", "words"), [
    ("2026-01-07 10:00", [("2026-01-06", "ok")], "ok", "the newest good sync is 2026-01-06"),  # Wednesday morning: Tuesday's window closed
    ("2026-01-07 10:00", [("2026-01-05", "ok"), ("2026-01-06", "failed")], "failed",
     "no good sync for 2026-01-06: the newest is 2026-01-05; the newest run (2026-01-06) failed"),
    ("2026-01-07 17:00", [("2026-01-06", "ok")], "degraded", "today's sync is not done yet"),  # inside today's window
    ("2026-01-07 17:00", [("2026-01-07", "partial")], "ok", "2026-01-07"),
    ("2026-01-07 23:59", [("2026-01-06", "ok")], "failed", "no good sync for 2026-01-07"),  # today's window closed
    ("2026-01-10 12:00", [("2026-01-09", "ok")], "ok", "2026-01-09"),  # Saturday: Friday's sync is the newest needed
])
def test_the_newest_good_sync_against_the_closed_window(env, now, runs, status, words):
    synced(env, *runs)
    _, c = checks(env, now)
    assert c["last sync"]["status"] == status and words in c["last sync"]["detail"]
    assert c["record verifies"]["status"] == "ok" and c["inputs"]["status"] == "ok"


def test_no_calendar_is_could_not_tell(env, monkeypatch):
    synced(env, ("2026-01-06", "ok"))
    monkeypatch.setattr(health, "_store_calendar", lambda: (_ for _ in ()).throw(OSError("no store")))
    doc = health.report(env, False, False, at("2026-01-07 10:00"), windows=False)
    assert {c["name"]: c for c in doc["checks"]}["last sync"]["status"] == "unknown" and health.exit_code(doc) == 3
    with pytest.raises(ValueError, match="no trading day"):
        health._expected_day(at("2026-01-07 10:00"), lambda d: False, "16:30")


def test_unset_secrets_are_degraded_and_a_bad_config_fails(env, tmp_path):
    bare = {k: v for k, v in env.items() if not k.startswith("ANGEL_")}
    _, c = checks(bare, "2026-01-07 10:00")
    assert c["inputs"]["status"] == "degraded" and "sync will fail until they are set" in c["inputs"]["detail"]
    bad = {**env, "PORTFOLIO_CONFIG": str(tmp_path / "missing.json")}
    doc, c = checks(bad, "2026-01-07 10:00")
    assert c["inputs"]["status"] == "failed" and doc["paths"] == []
    assert health.report(bad, True, False)["checks"][0]["status"] == "failed"


def test_an_unreadable_record_is_could_not_tell(env, monkeypatch):
    synced(env, ("2026-01-06", "ok"))
    monkeypatch.setattr("portfolio.api.open_portfolio", lambda *a, **k: (_ for _ in ()).throw(OSError("locked")))
    _, c = checks(env, "2026-01-07 10:00")
    assert c["record"]["status"] == "unknown"


def test_the_scheduled_task_on_windows(monkeypatch):
    from portfolio.services import schedule

    calls = []
    monkeypatch.setattr(schedule, "run_schtasks", lambda argv: calls.append(argv) or type("D", (), {"returncode": len(calls) - 1})())
    assert health._task(True)[0]["status"] == "ok" and health._task(True)[0]["status"] == "degraded"
    assert calls[0][:4] == ["schtasks", "/Query", "/TN", "Portfolio Sync"] and health._task(False) == []


def test_a_wrong_sample_fails(tmp_path, monkeypatch, capsys):
    doc = json.loads(health.SAMPLE.read_text())
    doc["expect"]["cashInr"] = 1.0
    monkeypatch.setattr(health, "SAMPLE", tmp_path / "s.json")
    health.SAMPLE.write_text(json.dumps(doc))
    assert health._works()["status"] == "failed"
    health.SAMPLE.write_text("{")
    assert health._works()["detail"].startswith("s.json: JSONDecodeError")
    assert cli.main(["health", "--ci"], env={}) == 0 and capsys.readouterr().out.startswith("portfolio health: ok ready config")
