"""The verdict: each layer's answer read against the contract, the machine's free disk, the worst status and its exit code."""

import pytest

from health.core.model import Status
from health.core.ports import Answer
from health.core.verdict import DiskLimits, exit_code, machine_checks, read_answer, run
from tests.health.fakes import Disk, Probe, answer, check, report, spec

LIMITS = DiskLimits(20, 5)


def test_exit_codes_follow_the_repo_table():
    assert [exit_code(s) for s in Status] == [0, 0, 3, 1]


def test_a_layer_that_could_not_be_run_is_could_not_tell():
    got = read_answer(spec(), Answer(error="no answer within 60 s"), "beast", False)
    assert got.status is Status.UNKNOWN and got.checks[0].detail == "no answer within 60 s"


def test_a_layer_without_a_health_command_yet_is_could_not_tell():
    got = read_answer(spec(), Answer("", 1, "python -m marketdata: error: argument command: invalid choice: 'health' (choose from ...)"), "beast", False)
    assert got.status is Status.UNKNOWN and "has no health command yet" in got.checks[0].detail
    package = Answer("", 1, "No module named backtest.__main__; 'backtest' is a package and cannot be directly executed")
    assert read_answer(spec("backtest"), package, "beast", False).status is Status.UNKNOWN


def test_a_report_that_breaks_the_contract_is_failed_and_says_why():
    got = read_answer(spec(), Answer("Traceback ...", 1, "ValueError: boom"), "beast", False)
    assert got.status is Status.FAILED
    assert got.checks[0].detail.startswith("no valid health report (exit 1): not JSON") and got.checks[0].detail.endswith("stderr: ValueError: boom")


def test_an_exit_code_that_disagrees_with_the_checks_adds_a_failed_check():
    got = read_answer(spec(), answer(report(), code=3), "beast", False)
    assert got.status is Status.FAILED and got.checks[-1].detail == "exited 3, but its checks say ok (exit 0)"
    assert read_answer(spec(), answer(report(checks=[check(status="degraded")])), "beast", False).status is Status.DEGRADED


def test_disk_limits_and_each_drive_once():
    disk = Disk({"/repo": ("C:", 50), "/md": ("C:", 50), "/risk": ("D:", 19.9), "/pf": ("E:", 4.9)})
    got = machine_checks(["/repo", "/md", "/risk", "/pf", "/gone", "/md"], disk, LIMITS)
    assert [(c.name, c.status) for c in got] == [("disk C:", Status.OK), ("disk D:", Status.DEGRADED), ("disk E:", Status.FAILED)]
    assert got[0].detail.endswith("for /repo, /md") and got[1].data == {"freeGb": 19.9} and all(c.tier == "machine" for c in got)


def test_run_asks_every_layer_and_measures_their_drives():
    probe = Probe({"marketdata": answer(report(paths=["/md"])), "risk": answer(report("risk", checks=[check(status="degraded")]))})
    got = run([spec(), spec("risk")], probe, Disk({"/repo": ("C:", 50), "/md": ("D:", 3)}), LIMITS, "beast", False, "/repo")
    assert probe.asked == [("marketdata", "beast", False), ("risk", "beast", False)]
    assert [c.name for c in got.machine] == ["disk C:", "disk D:"]
    assert (got.status, got.exit_code) == (Status.FAILED, 1)
    lines = got.lines()
    assert lines[0] == "health (beast): failed, exit 1: 2 layers (1 ok, 1 degraded)"
    assert "  risk        degraded" in lines and "  machine     failed" in lines
    assert any(line.strip().startswith("failed   machine disk D:") for line in lines)
    assert got.to_dict()["exitCode"] == 1 and got.to_dict()["layers"][1]["layer"] == "risk"


def test_ci_mode_runs_no_machine_check():
    probe = Probe({"news": answer(report("news", "ci", [check(), check("sample run", "works")]))})
    got = run([spec("news")], probe, Disk({}), LIMITS, "ci", True, "/repo")
    assert got.machine == () and (got.status, got.exit_code) == (Status.OK, 0)
    assert probe.asked == [("news", "ci", True)] and got.lines() == ["health (ci): ok, exit 0: 1 layers (1 ok)", "  news  ok"]


@pytest.mark.parametrize(("statuses", "code"), [(["ok"], 0), (["degraded"], 0), (["unknown", "degraded"], 3), (["unknown", "failed"], 1)])
def test_the_worst_layer_decides_the_exit_code(statuses, code):
    answers = {f"l{i}": answer(report(f"l{i}", checks=[check(status=s)])) for i, s in enumerate(statuses)}
    got = run([spec(n) for n in answers], Probe(answers), Disk({}), LIMITS, "beast", False, "/repo")
    assert got.exit_code == code
