"""python -m app health: the Engine's report meets the health contract (health.core.model.parse); its freshness follows the Engine's own
scheduled task, its signal check the run's own finished_<asOf>.json; the dry run is one session in the Engine's own strategy process."""

import hashlib
import json
import subprocess
from datetime import datetime
from unittest.mock import patch

import pytest

from app import health
from health.core.model import Status, parse
from tests.cli_run import run

IST = health.IST
WEEKDAYS = lambda day: datetime.fromisoformat(day).weekday() < 5  # noqa: E731 - the tests' calendar
OK_CHECK = lambda: (0, "")  # noqa: E731 - every stage's --check passes


def at(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=IST)


def beast(tmp_path, monkeypatch, **seams):
    monkeypatch.setenv("ENGINE_HOME", str(tmp_path))
    seams = {"windows": False, "trading_day": WEEKDAYS, "stage_check": OK_CHECK} | seams
    return health.report({"ENGINE_HOME": str(tmp_path)}, False, False, at("2026-12-29T09:00:00"), **seams)


def by_name(doc: dict) -> dict:
    return {c["name"]: c for c in doc["checks"]}


def status_file(tmp_path, **stages) -> None:
    (tmp_path / health.api.STATUS_FILE).write_text(json.dumps(stages), encoding="utf-8")


@pytest.mark.parametrize(("argv", "dry"), [(["--ci"], False), (["--ci", "--dry-run"], True)])
def test_the_ci_report_meets_the_contract(argv, dry):
    code, out, _ = run("app.__main__", "health", "--json", *argv)
    report = parse(out, "engine", "ci", dry)
    assert report.status is Status.OK and code == 0 and report.paths == ()
    assert [(c.name, c.tier) for c in report.checks] == [("config", "ready"), *([("sample session", "works")] if dry else [])]


def test_the_people_lines_and_a_failed_config():
    code, out, _ = run("app.__main__", "health", "--ci")
    assert code == 0 and out.startswith("engine health: ok ready config:")
    with patch("app.services.common.load_config", side_effect=ValueError("engine.json: broken")):
        doc = health.report({}, True, False)
    assert by_name(doc)["config"]["detail"] == "ValueError: engine.json: broken" and health.exit_code(doc) == 1


def test_the_beast_report_meets_the_contract(tmp_path, monkeypatch):
    status_file(tmp_path, **{stage: {"status": "ok", "asOf": "2026-12-28", "runDate": "2026-12-28"} for stage in health.STAGES})
    doc = beast(tmp_path, monkeypatch)
    report = parse(json.dumps(doc), "engine", "beast", False)
    assert report.status is Status.DEGRADED and report.paths == (str(tmp_path),)  # no finished day yet: degraded
    assert [c.name for c in report.checks] == ["engine home", "stage checks", "last surveillance", "last run", "last evaluate",
                                               "live signal file"]
    assert health.exit_code(doc) == 0


def test_no_engine_home_fails_and_checks_nothing_in_it():
    doc = health.report({}, False, False, at("2026-12-29T09:00:00"), windows=False, stage_check=OK_CHECK)
    assert [c["name"] for c in doc["checks"]] == ["engine home", "stage checks"] and doc["paths"] == []
    assert "ENGINE_HOME is not set" in doc["checks"][0]["detail"] and health.exit_code(doc) == 1


def test_a_stage_check_that_fails_or_crashes(tmp_path, monkeypatch):
    got = by_name(beast(tmp_path, monkeypatch, stage_check=lambda: (1, "run: check ok\nevaluate: check FAILED: no costs\n")))
    assert got["stage checks"]["detail"] == "python -m app check exited 1: evaluate: check FAILED: no costs"
    got = by_name(beast(tmp_path, monkeypatch, stage_check=lambda: (3, "")))
    assert got["stage checks"]["detail"].endswith("exited 3: no message")
    got = by_name(beast(tmp_path, monkeypatch, stage_check=lambda: (_ for _ in ()).throw(subprocess.TimeoutExpired("app", 50))))
    assert got["stage checks"]["status"] == "failed" and got["stage checks"]["detail"].startswith("TimeoutExpired")


def test_the_stage_check_runs_python_m_app_check_in_its_own_process():
    done = subprocess.CompletedProcess([], 1, stdout="run: check ok\n", stderr="evaluate: FAILED\n")
    with patch.object(health.subprocess, "run", return_value=done) as ran:
        assert health._every_stage_check() == (1, "run: check ok\nevaluate: FAILED\n")
    argv, kw = ran.call_args
    assert argv[0][1:] == ["-m", "app", "check"] and (kw["cwd"], kw["timeout"], kw["capture_output"]) == (health.REPO, 50, True)


def test_the_scheduled_tasks_on_windows(tmp_path, monkeypatch):
    answers = {"Engine Surveillance": 0, "Engine Run": 1, "Engine Evaluate": 0}
    with patch("app.adapters.schedule.run_schtasks", side_effect=lambda argv: subprocess.CompletedProcess(argv, answers[argv[-1]])):
        got = by_name(beast(tmp_path, monkeypatch, windows=True))["scheduled tasks"]
        assert got["status"] == "degraded" and got["detail"].startswith("not installed: Engine Run")
        answers["Engine Run"] = 0
        assert by_name(beast(tmp_path, monkeypatch, windows=True))["scheduled tasks"]["status"] == "ok"


@pytest.mark.parametrize(("block", "level", "detail"), [
    (None, "failed", "no run has finished yet (expected one for 2026-12-28)"),
    ({"status": "ok", "asOf": "2026-12-28"}, "ok", "run for 2026-12-28: ok"),
    ({"status": "partial", "asOf": "2026-12-28"}, "degraded", "run for 2026-12-28: partial"),
    ({"status": "failed", "asOf": "2026-12-28"}, "failed", "run for 2026-12-28: failed"),
    ({"status": "ok", "asOf": "2026-12-24"}, "failed", "the newest run is for 2026-12-24 (ok); expected 2026-12-28"),
    ({"status": "ok", "runDate": "2026-12-28"}, "ok", "run for 2026-12-28: ok"),
])
def test_the_last_run_against_its_window(tmp_path, monkeypatch, block, level, detail):
    status_file(tmp_path, **({"run": block} if block else {}))
    got = by_name(beast(tmp_path, monkeypatch))["last run"]
    assert (got["status"], got["detail"]) == (level, detail)


def test_a_status_file_or_calendar_that_does_not_read(tmp_path, monkeypatch):
    (tmp_path / health.api.STATUS_FILE).write_text("[", encoding="utf-8")
    got = by_name(beast(tmp_path, monkeypatch))["last runs"]
    assert got["status"] == "failed" and "cannot be read" in got["detail"]
    status_file(tmp_path)
    monkeypatch.setenv("MARKETDATA_HOME", str(tmp_path / "none"))  # no store there: the calendar does not read
    got = by_name(beast(tmp_path, monkeypatch, trading_day=None))["last runs"]
    assert got["status"] == "unknown" and got["detail"].startswith("the market data calendar did not read")
    got = by_name(beast(tmp_path, monkeypatch, trading_day=lambda day: False))["last run"]
    assert (got["status"], got["detail"]) == ("ok", "no run window has closed in the last 30 days")


def test_the_store_calendar_answers_trading_days():
    class Cal:
        def is_trading_day(self, day):
            return day == "2026-12-28"

    with patch("app.adapters.market.open_market", return_value=object()), patch("app.adapters.market.calendar", return_value=Cal()):
        is_trading = health._store_calendar()
    assert (is_trading("2026-12-28"), is_trading("2026-12-25")) == (True, False)


@pytest.mark.parametrize(("stage", "now", "expected"), [
    ("run", "2026-12-28T07:59:00", "2026-12-24"),  # Friday's window ends Monday 08:00; Thursday's ended Friday 08:00
    ("run", "2026-12-28T08:00:00", "2026-12-25"),
    ("evaluate", "2026-12-29T07:00:00", "2026-12-25"),
    ("evaluate", "2026-12-29T08:00:00", "2026-12-28"),
    ("surveillance", "2026-12-28T22:14:00", "2026-12-25"),  # 20:15 for two hours, the same evening
    ("surveillance", "2026-12-28T22:15:00", "2026-12-28"),
])
def test_the_expected_day_follows_the_engines_own_schedule(stage, now, expected):
    assert health._expected_day(stage, at(now), WEEKDAYS) == expected


def test_a_holiday_is_no_expected_day():
    assert health._expected_day("run", at("2026-12-28T08:00:00"), lambda day: WEEKDAYS(day) and day != "2026-12-25") == "2026-12-24"


def test_durations():
    assert [health._duration(t).total_seconds() / 60 for t in ("PT2H", "PT10H15M", "PT45M")] == [120, 615, 45]
    with pytest.raises(ValueError, match="not a duration"):
        health._duration("P1D")


def test_the_live_signal_file(tmp_path, monkeypatch):
    signals = tmp_path / "signals"
    signals.mkdir()
    assert by_name(beast(tmp_path, monkeypatch))["live signal file"]["status"] == "degraded"
    live = signals / "signals_2026-12-28.json"
    live.write_text('{"orders": []}', encoding="utf-8")
    mark = signals / "finished_2026-12-28.json"
    mark.write_text(json.dumps({"asOf": "2026-12-28", "liveSha256": hashlib.sha256(live.read_bytes()).hexdigest()}), encoding="utf-8")
    (signals / "finished_2026-12-24.json").write_text("{}", encoding="utf-8")  # an older day is not read
    got = by_name(beast(tmp_path, monkeypatch))["live signal file"]
    assert (got["status"], got["data"]) == ("ok", {"asOf": "2026-12-28"})
    live.write_text('{"orders": ["BUY"]}', encoding="utf-8")
    got = by_name(beast(tmp_path, monkeypatch))["live signal file"]
    assert got["status"] == "failed" and "changed after the run wrote it" in got["detail"]
    mark.write_text("{", encoding="utf-8")
    assert by_name(beast(tmp_path, monkeypatch))["live signal file"]["detail"].startswith("finished_2026-12-28.json: JSONDecodeError")


def test_a_dry_run_that_fails_or_buys_wrong():
    with patch("app.adapters.session.StrategyProcess", side_effect=OSError("no process")):
        got = health._works()
    assert (got["status"], got["detail"]) == ("failed", "OSError: no process")

    class OneBuy:
        def __init__(self, *args):
            pass

        def session(self, day, market, limit_s):
            return type("D", (), {"orders": [type("O", (), {"ticker": "AAA", "side": "BUY"})()]})(), {}

    with patch("app.adapters.session.StrategyProcess", OneBuy):
        got = health._works()
    assert got["status"] == "failed" and "buys AAA (expected 2)" in got["detail"]


def test_lines_and_exit_codes():
    doc = {"checks": [health._check("a", "ready", "ok", "x  y\nz"), health._check("b", "fresh", "unknown", "?")]}
    assert health.lines(doc) == ["engine health: ok ready a: x y z", "engine health: unknown fresh b: ?"]
    assert health.exit_code(doc) == 3 and len(health._check("c", "ready", "ok", "w" * 400)["detail"]) == 300
