"""python -m backtest health: its report meets the health contract (health.core.model.parse), and the dry run of the template
over the fixed sample buys the two fastest risers."""

import json
import subprocess
from unittest.mock import patch

import pytest

from backtest import health
from health.core.model import Status, parse
from tests.cli_run import run


@pytest.mark.parametrize(("argv", "dry"), [(["--ci"], False), (["--ci", "--dry-run"], True)])
def test_the_ci_report_meets_the_contract(argv, dry):
    code, out, _ = run("backtest.__main__", "health", "--json", *argv)
    report = parse(out, "backtest", "ci", dry)
    assert report.status is Status.OK and code == 0 and report.paths == ()
    assert [(c.name, c.tier) for c in report.checks] == [("config", "ready"), *([("sample run", "works")] if dry else [])]


def test_the_beast_report_runs_the_run_check():
    doc = health.report({}, False, False, run_check=lambda: (0, "run: check ok\n  holdout from 2024-12-11"))
    report = parse(json.dumps(doc), "backtest", "beast", False)
    assert [c.name for c in report.checks] == ["config", "run check"] and report.status is Status.OK
    assert doc["checks"][1]["detail"] == "python -m backtest.run --check passed: holdout from 2024-12-11"


@pytest.mark.parametrize(("answer", "level", "detail"), [
    ((0, "run: check ok"), "ok", "python -m backtest.run --check passed"),
    ((1, "run: check FAILED: HomeRefused('STRATEGY_HOME is not set')"), "failed", "exited 1: run: check FAILED: HomeRefused('STRATEGY_HOME is not set')"),
    ((3, "run: check: no market data store"), "unknown", "exited 3: run: check: no market data store"),
    ((1, ""), "failed", "exited 1: no message"),
])
def test_the_run_check_levels(answer, level, detail):
    got = health._run_check(lambda: answer)
    assert got["status"] == level and got["detail"].endswith(detail)


def test_a_run_check_that_hangs():
    got = health._run_check(lambda: (_ for _ in ()).throw(subprocess.TimeoutExpired("backtest", 50)))
    assert got["status"] == "failed" and got["detail"].startswith("TimeoutExpired")


def test_the_run_check_runs_in_its_own_process():
    done = subprocess.CompletedProcess([], 0, stdout="run: check ok\n", stderr="")
    with patch.object(health.subprocess, "run", return_value=done) as ran:
        assert health._backtest_check() == (0, "run: check ok\n")
    argv, kw = ran.call_args
    assert argv[0][1:] == ["-m", "backtest.run", "--check"] and (kw["cwd"], kw["timeout"]) == (health.REPO, 50)


def test_a_broken_config_or_overlay_fails_ready():
    with patch("backtest.config.validate", side_effect=ValueError("window.start: not a date")):
        got = health._config()
    assert (got["status"], got["detail"]) == ("failed", "ValueError: window.start: not a date")
    with patch("backtest.config.apply_overlay", side_effect=ValueError("fill.model: unknown")):
        got = health._config()
    assert got["detail"] == "ValueError: backtest/config/compare/pit_0.json: fill.model: unknown"


def test_the_sample_is_fixed():
    series, index, days = health.sample()
    assert (len(days), days[0], sorted(series)) == (health.SAMPLE_DAYS, "2025-01-01", list(health.SAMPLE_TICKERS))
    assert (series["DDD"].Close.iloc[10], index.Close.iloc[10]) == (108.0, 10050.0)


def test_a_dry_run_that_fails_or_buys_wrong():
    with patch.object(health, "_sample_run", side_effect=OSError("no space")):
        assert health._works()["detail"] == "OSError: no space"
    import pandas as pd

    result = type("R", (), {"fills": pd.DataFrame({"side": ["BUY"], "ticker": ["AAA"]}), "nav": pd.DataFrame({"nav": [1.0]})})()
    with patch.object(health, "_sample_run", return_value=result):
        got = health._works()
    assert got["status"] == "failed" and "bought AAA (expected CCC, DDD)" in got["detail"]


def test_the_command_line():
    code, out, _ = run("backtest.__main__", "health", "--ci")
    assert code == 0 and out.startswith("backtest health: ok ready config:")
    assert run("backtest.__main__")[0] == 1 and run("backtest.__main__", "--help")[0] == 0
    doc = {"checks": [health._check("a", "ready", "ok", "x  y"), health._check("b", "ready", "unknown", "?")]}
    assert health.lines(doc) == ["backtest health: ok ready a: x y", "backtest health: unknown ready b: ?"] and health.exit_code(doc) == 3
