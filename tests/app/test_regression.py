"""tests.regression, the whole-system regression command: its suites match CI's, its coverage settings, and the per-package
figures it holds to the floor. The suites themselves are not run here (that is the command's own job)."""

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from tests import regression

REPO = Path(__file__).resolve().parents[2]


def test_the_suites_are_cis_test_matrix():
    build = (REPO / ".github/workflows/build.yml").read_text(encoding="utf-8")
    assert [s.name for s in regression.SUITES] == re.findall(r"- suite: (\S+)", build)
    for s in regression.SUITES:
        assert " ".join(s.tests) in build, s.name


def test_each_suite_runs_in_its_project_with_coverage_into_one_data_set(tmp_path):
    rc = regression.rcfile(tmp_path, tmp_path / "sample")
    text = rc.read_text(encoding="utf-8")
    assert "branch = true" in text and "parallel = true" in text and (tmp_path / ".coverage").as_posix() in text
    assert all(f"\n    {p}\n" in text for p in regression.PACKAGES)
    assert "examples/momentum_rotation/" in text and (tmp_path / "sample/strategies/momentum_rotation").as_posix() in text
    cmd = regression.command(regression.SUITES[1], rc)
    assert cmd[:6] == ["uv", "run", "--frozen", "--no-sync", "--project", "portfolio"]
    assert cmd[7:9] == ["-c", "portfolio/pyproject.toml"] and "--cov" in cmd and f"--cov-config={rc}" in cmd and "--cov-append" in cmd
    assert regression.command(regression.SUITES[0], rc)[4:9] == ["--project", "app", "pytest", "-c", "app/pyproject.toml"]  # the Engine's own env


def test_files_count_for_their_package_and_the_sample_copy_for_examples(tmp_path):
    sample = tmp_path / "sample"
    copy = sample / "strategies" / "momentum_rotation" / "strategy.py"
    report = {"files": {
        "app/services/run.py": {"summary": {"covered_lines": 90, "num_statements": 100, "covered_branches": 8, "num_branches": 10}},
        str(REPO / "app" / "cli.py"): {"summary": {"covered_lines": 10, "num_statements": 10}},
        "examples/momentum_rotation/book.py": {"summary": {"covered_lines": 19, "num_statements": 20}},
        str(copy): {"summary": {"covered_lines": 1, "num_statements": 1}},
        "/elsewhere/x.py": {"summary": {"covered_lines": 0, "num_statements": 50}},
    }}
    got = regression.per_package(report, sample)
    assert (got["app"]["covered"], got["app"]["total"], got["app"]["files"], got["app"]["percent"]) == (108, 120, 2, 90.0)
    assert (got["examples"]["files"], got["examples"]["percent"]) == (2, pytest.approx(95.2))
    assert got["hpo"]["percent"] is None  # nothing measured: never counted as passing


def test_a_suite_over_the_limit_fails_and_no_coverage_still_gives_a_summary(tmp_path, monkeypatch):
    monkeypatch.setattr(regression, "SUITE_LIMIT", 0.5)
    monkeypatch.setattr(regression, "command", lambda suite, rc: [sys.executable, "-c", "import time; time.sleep(60)"])
    monkeypatch.setattr(regression, "SUITES", regression.SUITES[:1])

    def none(rc, work, env):
        raise subprocess.CalledProcessError(1, "coverage")

    monkeypatch.setattr(regression, "coverage", none)
    assert regression.main(["--out", str(tmp_path)]) == 1
    got = json.loads(next(tmp_path.glob("regression_*.json")).read_text(encoding="utf-8"))
    assert got["failedSuites"] == ["app"] and "still running" in got["suites"][0]["result"] and len(got["belowFloor"]) == len(regression.PACKAGES)
