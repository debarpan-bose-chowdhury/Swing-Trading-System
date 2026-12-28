"""python -m news health: its report meets the health contract (health.core.model.parse), and the dry run judges the sample."""

import json

import pytest

from health.core.model import Status, parse
from news import health
from tests.cli_run import run


@pytest.mark.parametrize(("argv", "mode", "dry"), [([], "beast", False), (["--ci"], "ci", False), (["--dry-run"], "beast", True),
                                                   (["--ci", "--dry-run"], "ci", True)])
def test_the_report_meets_the_contract(argv, mode, dry):
    code, out, _ = run("news.__main__", "health", "--json", *argv)
    report = parse(out, "news", mode, dry)
    assert report.status is Status.OK and code == 0 and report.paths == ()
    assert [c.tier for c in report.checks] == ["ready", *(["works"] if dry else [])]


def test_a_wrong_sample_verdict_fails_the_works_check(tmp_path, monkeypatch):
    doc = json.loads(health.SAMPLE.read_text(encoding="utf-8"))
    doc["expect"]["kind"] = "split"
    monkeypatch.setattr(health, "SAMPLE", tmp_path / "s.json")
    health.SAMPLE.write_text(json.dumps(doc), encoding="utf-8")
    works = health.checks(True)[-1]
    assert works["status"] == "failed" and "expected split" in works["detail"]
    health.SAMPLE.write_text("{", encoding="utf-8")
    assert health.checks(True)[-1]["detail"].startswith("s.json: JSONDecodeError")
    assert health.exit_code({"checks": [works]}) == 1


def test_a_missing_source_fails_and_the_lines_name_each_check(monkeypatch):
    monkeypatch.setattr(health.api, "SOURCES", {"nse": None})
    doc = health.report(False, False)
    assert doc["checks"][0]["status"] == "failed" and health.exit_code(doc) == 1
    code, out, _ = run("news.__main__", "health")
    assert out.startswith("news health: failed ready sources")
