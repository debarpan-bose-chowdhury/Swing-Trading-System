"""python -m marketdata health: its report meets the health contract (health.core.model.parse); the store's own verdict maps to the
health levels (today's session waiting for the evening update is ok); the dry run takes the sample through a fresh store."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pytest

from health.core.model import Status as Level
from health.core.model import parse
from marketdata import cli, config, health
from marketdata.errors import Busy
from marketdata.read import report
from marketdata.read.status import Status
from marketdata.services import schedule

IST = timezone(timedelta(hours=5, minutes=30))
SECRETS = {"ANGEL_API_KEY": "k1", "ANGEL_CLIENT_CODE": "c1", "ANGEL_MPIN": "1234", "ANGEL_TOTP_SECRET": "JBSWY3DPEHPK3PXP"}


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=IST)


def status(**kw) -> Status:
    base = dict(newest_stored={"bars": "2026-01-06"}, newest_final="2026-01-06", behind=[], gaps=[], sources={}, chosen=True,
                last_run={"run_id": 7, "status": "ok", "finished": "t"})
    return Status(**{**base, **kw})


@pytest.fixture
def cfg():
    return config.load_config(env={})


def fresh(monkeypatch, cfg, now, found):
    monkeypatch.setattr(report, "health", lambda c, e, n: found if not isinstance(found, Exception) else (_ for _ in ()).throw(found))
    return health._fresh(cfg, {}, at(now))


def test_ci_and_the_dry_run(capsys):
    code = cli.main(["health", "--json", "--ci", "--dry-run"], env={})
    r = parse(capsys.readouterr().out, "marketdata", "ci", True)
    assert code == 0 and r.status is Level.OK and [c.name for c in r.checks] == ["config", "sample store"]
    assert r.checks[1].detail == "a fresh store took 20 bars and 1 split, newest 2024-01-12"


def test_beast_without_a_store_fails_and_names_the_home(capsys, tmp_path, monkeypatch):
    monkeypatch.setattr(schedule, "windows", lambda: False)  # whatever tasks this PC has
    code = cli.main(["health", "--json"], env={"MARKETDATA_HOME": str(tmp_path), "MARKETDATA_CREDENTIALS": str(tmp_path / "x.env"), **SECRETS})
    r = parse(capsys.readouterr().out, "marketdata", "beast", False)
    assert code == 1 and r.paths == (str(tmp_path),) and {c.name: c.status for c in r.checks} == {"credentials": Level.OK, "store fresh": Level.FAILED}


@pytest.mark.parametrize(("now", "found", "level", "words"), [
    ("2026-01-07 10:00", status(), "ok", "ok: stock bars stored through 2026-01-06"),
    ("2026-01-07 21:00", status(newest_final="2026-01-07", stale=["2026-01-07"], behind=["stale: bars stored through 2026-01-06, ..."]), "ok",
     "today's session 2026-01-07 waits for the evening update"),
    ("2026-01-07 23:45", status(newest_final="2026-01-07", stale=["2026-01-07"], behind=["stale: bars stored through 2026-01-06, ..."]),
     "degraded", "Stale data"),
    ("2026-01-08 10:00", status(stale=["2026-01-07"], behind=["stale: bars stored through 2026-01-06, ..."]), "degraded", "Stale data"),
    ("2026-01-07 10:00", status(last_run={"run_id": 8, "status": "failed", "error": "boom"}), "failed", "the last run (run 8) failed: boom"),
    ("2026-01-07 10:00", status(wrong_entries=["AAA split 2026-01-05"]), "failed", "Wrong entry"),
])
def test_the_stores_verdict_as_a_health_level(monkeypatch, cfg, now, found, level, words):
    got = fresh(monkeypatch, cfg, now, report.Health(Path("/md"), cfg, found))
    assert got["status"] == level and words in got["detail"] and got["tier"] == "fresh"


def test_no_store_busy_or_a_refused_home(monkeypatch, cfg):
    assert fresh(monkeypatch, cfg, "2026-01-07 10:00", report.Health(Path("/md"), cfg, None, "gone"))["status"] == "failed"
    assert fresh(monkeypatch, cfg, "2026-01-07 10:00", Busy("held"))["status"] == "unknown"
    assert fresh(monkeypatch, cfg, "2026-01-07 10:00", ValueError("inside the repo"))["detail"] == "inside the repo"
    assert fresh(monkeypatch, cfg, "2026-01-07 10:00", duckdb.IOException("the end of the file"))["status"] == "failed"  # S1-MD-069


def test_unset_credentials_are_degraded_and_a_bad_config_fails(capsys, tmp_path):
    doc = health.report(config.load_config(env={}), {}, False, False, at("2026-01-07 10:00"), windows=False)
    assert doc["checks"][0]["status"] == "degraded"
    code = cli.main(["health", "--json", "--ci"], env={"MARKETDATA_CONFIG": str(tmp_path / "none.json")})
    out, err = capsys.readouterr()
    assert code == 1 and parse(out, "marketdata", "ci", False).checks[0].status is Level.FAILED and err.startswith("error:")


def test_the_scheduled_task_on_windows(monkeypatch):
    from marketdata.services import schedule

    calls = []
    monkeypatch.setattr(schedule, "run_schtasks", lambda argv: calls.append(argv) or type("D", (), {"returncode": len(calls) - 1})())
    assert health._task(True)[0]["status"] == "ok" and health._task(True)[0]["status"] == "degraded"
    assert calls[0][:4] == ["schtasks", "/Query", "/TN", "MarketData Update"] and health._task(False) == []


def test_a_store_that_fails_fails_the_dry_run(capsys):
    def broken(home, read_only):
        raise OSError("disk full")

    assert health._works(broken)["detail"] == "OSError: disk full"
    assert cli.main(["health", "--ci"], env={}) == 0 and capsys.readouterr().out.startswith("marketdata health: ok ready config")
