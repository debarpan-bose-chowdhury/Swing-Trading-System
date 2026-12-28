"""python -m hpo health: its report meets the health contract (health.core.model.parse), and the dry run searches the fixed sample
space with the HPO core's own sampler and store."""

import json
import subprocess
from unittest.mock import patch

import pytest

from health.core.model import Status, parse
from hpo import health
from tests.cli_run import run


@pytest.mark.parametrize(("argv", "dry"), [(["--ci"], False), (["--ci", "--dry-run"], True)])
def test_the_ci_report_meets_the_contract(argv, dry):
    code, out, _ = run("hpo.__main__", "health", "--json", *argv)
    report = parse(out, "hpo", "ci", dry)
    assert report.status is Status.OK and code == 0 and report.paths == ()
    assert [(c.name, c.tier) for c in report.checks] == [("studies", "ready"), *([("sample search", "works")] if dry else [])]


def test_the_beast_report_checks_each_study_and_reads_the_ledger():
    seen = []
    doc = health.report({}, False, False, study_check=lambda study, timeout: seen.append((study, timeout)) or (0, "ok"))
    report = parse(json.dumps(doc), "hpo", "beast", False)
    assert [(c.name, c.tier) for c in report.checks] == [("studies", "ready"), ("study checks", "ready"), ("try ledger", "intact")]
    assert report.status is Status.OK and seen == [(p.stem, 50 / len(seen)) for p in sorted(health.STUDIES.glob("*.json"))]


@pytest.mark.parametrize(("codes", "level"), [([0], "ok"), ([3], "unknown"), ([1], "failed"), ([3, 1], "failed"), ([2], "failed")])
def test_the_study_checks_combine(tmp_path, codes, level):
    studies = [tmp_path / f"s{n}.json" for n in range(len(codes))]
    answers = iter(codes)
    got = health._study_checks(studies, lambda study, timeout: (next(answers), "line one\nlast line"))
    assert got["status"] == level
    if level != "ok":
        assert "exited" in got["detail"] and got["detail"].endswith("last line")


def test_a_study_check_that_hangs_or_says_nothing(tmp_path):
    got = health._study_checks([tmp_path / "s.json"], lambda s, t: (_ for _ in ()).throw(subprocess.TimeoutExpired("hpo", 50)))
    assert got["status"] == "failed" and got["detail"].startswith("s: TimeoutExpired")
    assert health._study_checks([tmp_path / "s.json"], lambda s, t: (1, ""))["detail"] == "s exited 1: no message"


def test_the_study_check_runs_in_its_own_process():
    done = subprocess.CompletedProcess([], 0, stdout="span ...\n", stderr="")
    with patch.object(health.subprocess, "run", return_value=done) as ran:
        assert health._hpo_check("s", 25.0) == (0, "span ...\n")
    argv, kw = ran.call_args
    assert argv[0][1:] == ["-m", "hpo.run", "--check", "s"] and (kw["cwd"], kw["timeout"]) == (health.REPO, 25.0)


def test_no_study_or_a_broken_one(tmp_path, monkeypatch):
    assert health._studies([])["status"] == "degraded"
    with patch("hpo.core.study.load_study", side_effect=ValueError("space: empty")):
        got = health._studies(sorted(health.STUDIES.glob("*.json")))
    assert (got["status"], got["detail"]) == ("failed", "ValueError: space: empty")


def test_a_ledger_that_does_not_read(tmp_path, monkeypatch):
    bad = tmp_path / "tries.json"
    bad.write_text("{", encoding="utf-8")
    monkeypatch.setattr(health, "LEDGER", bad)
    got = health._ledger()
    assert got["status"] == "failed" and got["detail"].startswith("tries.json: ")


def test_a_dry_run_that_fails_or_finds_wrong():
    with patch.object(health, "_sample_search", side_effect=OSError("no space")):
        assert health._works()["detail"] == "OSError: no space"
    records = [{"params": {"x": 3}, "status": "ok", "value": -121.0}, {"params": {"x": 3}, "status": "failed", "value": None}]
    with patch.object(health, "_sample_search", return_value=records):
        got = health._works()
    assert got["status"] == "failed" and "1 of 16 tries finished, 1 distinct, best x=3" in got["detail"]
    with patch.object(health, "_sample_search", return_value=[]):
        assert "best x=None" in health._works()["detail"]


def test_the_command_line():
    code, out, _ = run("hpo.__main__", "health", "--ci")
    assert code == 0 and out.startswith("hpo health: ok ready studies:")
    assert run("hpo.__main__")[0] == 1 and run("hpo.__main__", "--help")[0] == 0
    doc = {"checks": [health._check("a", "ready", "ok", "x  y"), health._check("b", "ready", "degraded", "?")]}
    assert health.lines(doc) == ["hpo health: ok ready a: x y", "hpo health: degraded ready b: ?"] and health.exit_code(doc) == 0
