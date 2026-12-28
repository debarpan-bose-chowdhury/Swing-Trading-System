"""python -m strategy_sdk health: its report meets the health contract (health.core.model.parse) on Beast and in CI, the dry run
runs the template for one session, and each failure is named."""

import json
from datetime import date

import pytest

from health.core.model import Status, parse
from strategy_sdk import cli, health


def run(capsys, env, *argv):
    code = cli.main(["health", "--json", *argv], env=env)
    return code, capsys.readouterr().out


@pytest.mark.parametrize(("argv", "mode", "dry"), [(["--ci"], "ci", False), (["--ci", "--dry-run"], "ci", True)])
def test_ci_needs_no_home(capsys, argv, mode, dry):
    code, out = run(capsys, {}, *argv)
    report = parse(out, "strategy_sdk", mode, dry)
    assert (code, report.status, report.paths) == (0, Status.OK, ())
    assert [c.name for c in report.checks] == ["template loads", *(["sample session"] if dry else [])]


def test_beast_names_the_home_and_each_strategy(capsys, tmp_path):
    env = {"STRATEGY_HOME": str(tmp_path)}
    code, out = run(capsys, env)
    report = parse(out, "strategy_sdk", "beast", False)
    assert code == 0 and report.status is Status.DEGRADED and report.paths == (str(tmp_path.resolve()),)
    assert cli.main(["new", "starter"], env=env) == 0
    capsys.readouterr()
    code, out = run(capsys, env, "--dry-run")
    report = parse(out, "strategy_sdk", "beast", True)
    assert code == 0 and report.status is Status.OK and report.checks[1].detail == "starter 0.1.0"


def test_a_strategy_that_does_not_load_fails(capsys, tmp_path):
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "strategy.py").write_text("raise RuntimeError('x')\n")
    code, out = run(capsys, {"STRATEGY_HOME": str(tmp_path)})
    report = parse(out, "strategy_sdk", "beast", False)
    assert code == 1 and report.checks[1].status is Status.FAILED and report.checks[1].detail.startswith("1 of 1 do not load: broken")


def test_no_home_fails(capsys):
    code, out = run(capsys, {})
    report = parse(out, "strategy_sdk", "beast", False)
    assert code == 1 and "STRATEGY_HOME is not set" in report.checks[0].detail


def test_a_dry_run_that_buys_nothing_fails(monkeypatch):
    monkeypatch.setattr(health, "SAMPLE_DAY", "2026-01-10")  # a Saturday: no session, no buys
    assert health._works()["status"] == "failed"
    monkeypatch.setattr(health.api, "run_session", lambda *a: (_ for _ in ()).throw(ValueError("boom")))
    assert health._works()["detail"] == "ValueError: boom"
    monkeypatch.setattr(health, "_write_template", lambda home: (_ for _ in ()).throw(OSError("disk")))
    assert health._template_loads()["status"] == "failed"


def test_the_sample_calendar_and_lines():
    cal = health.WeekdayCalendar()
    assert cal.is_trading_day("2026-01-09") and not cal.is_trading_day("2026-01-10")
    assert cal.sessions_between("2026-01-08", "2026-01-12") == ["2026-01-09", "2026-01-12"]
    assert cal.live_rebalance_date(date(2026, 1, 6)) == date(2026, 1, 9) and cal.execution_date(date(2026, 1, 9)) == date(2026, 1, 12)
    assert cal.scheduled("2026-01-02", "monthly") and not cal.scheduled("2026-01-09", "monthly")
    assert cal.sessions_between(None, "1990-01-02")[0] == "1990-01-01"
    assert health.SampleMarket().first_day() == "2025-01-01"
    doc = health.report({}, True, False)
    assert health.lines(doc) == ["strategy_sdk health: ok ready template loads: health_sample 0.1.0 loads with its ten sections"]
    assert json.dumps(doc) and health.exit_code(doc) == 0


def test_the_command_prints_lines_without_json(capsys):
    assert cli.main(["health", "--ci"], env={}) == 0
    assert capsys.readouterr().out.startswith("strategy_sdk health: ok ready template loads")


def test_the_dry_run_world_for_another_layer():
    """strategy_sdk.api.dry_run_world: the fixed day, calendar, market and template text another layer's dry run uses."""
    from strategy_sdk import api

    day, calendar, market, text = api.dry_run_world("health_sample")
    assert day == health.SAMPLE_DAY and calendar.is_trading_day(day) and sorted(market.symbols()) == ["AAA", "BBB", "CCC"]
    assert "class HealthSample(" in text and 'name = "health_sample"' in text
