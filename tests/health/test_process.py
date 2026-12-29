"""A layer's own health command run as a process: its own environment's python, the flags asked, the time limit, and a real run."""

import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path

from health.adapters.process import CURRENT, OWN, ProcessProbe, venv_python
from tests.health.fakes import spec


def test_each_layer_runs_from_its_own_environment():
    assert venv_python(Path("C:/repo"), "risk", windows=True) == Path("C:/repo/risk/.venv/Scripts/python.exe")
    assert venv_python(Path("/repo"), "risk", windows=False) == Path("/repo/risk/.venv/bin/python")
    assert ProcessProbe(Path("/repo"), CURRENT).python(spec()) == Path(sys.executable)


def test_a_missing_environment_says_how_to_make_it(tmp_path):
    got = ProcessProbe(tmp_path, OWN, windows=False).ask(spec("risk"), "beast", False)
    assert got.error == f"no environment at {tmp_path / 'risk' / '.venv'}: run uv sync --project risk"


def test_the_command_the_flags_and_the_time_limit(tmp_path):
    seen = []

    def runner(cmd, **kw):
        seen.append((cmd, kw["cwd"], kw["timeout"]))
        return subprocess.CompletedProcess(cmd, 0, '{"x": 1}', "warn\n\nlast line\n")

    probe = ProcessProbe(tmp_path, CURRENT, runner=runner)
    got = probe.ask(spec("news"), "beast", False)
    assert (got.stdout, got.returncode, got.stderr_tail, got.error) == ('{"x": 1}', 0, "last line", "")
    probe.ask(spec("news"), "ci", True)
    assert [s[0][1:] for s in seen] == [["-m", "news", "health", "--json"], ["-m", "news", "health", "--json", "--ci", "--dry-run"]]
    assert [(s[1], s[2]) for s in seen] == [(tmp_path, 60.0), (tmp_path, 600.0)]


def test_a_time_out_or_a_start_failure_is_an_error(tmp_path):
    def slow(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])

    def broken(cmd, **kw):
        raise PermissionError(13, "denied")

    assert ProcessProbe(tmp_path, CURRENT, runner=slow).ask(spec(), "beast", False).error == "no answer within 60 s"
    assert "could not start" in ProcessProbe(tmp_path, CURRENT, runner=broken).ask(spec(), "beast", False).error


def test_a_real_layer_answers_through_its_own_command(tmp_path):
    """End to end with a stand-in layer package: the probe starts a real python in the repo folder and reads its stdout."""
    pkg = tmp_path / "standin"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "__main__.py").write_text("import sys, json\nprint(json.dumps({'argv': sys.argv[1:]}))\nsys.exit(3)\n")
    got = ProcessProbe(tmp_path, CURRENT).ask(spec("standin"), "ci", True)
    assert got.returncode == 3 and '"argv": ["health", "--json", "--ci", "--dry-run"]' in got.stdout


def test_a_child_that_shares_the_output_does_not_stretch_the_limit(tmp_path):
    """S1-HL-018: the layer starts a 60-second child on its own output, then hangs."""
    pkg = tmp_path / "standin"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("")
    (pkg / "__main__.py").write_text("import subprocess, sys, time\nsubprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\ntime.sleep(60)\n")
    begun = time.monotonic()
    got = ProcessProbe(tmp_path, CURRENT).ask(replace(spec("standin"), timeout_s=3.0), "beast", False)
    assert got.error == "no answer within 3 s" and time.monotonic() - begun < 30


def test_an_unknown_interpreter_is_refused():
    try:
        ProcessProbe(Path("."), "root")
    except ValueError as e:
        assert "one of own, current" in str(e)
    else:
        raise AssertionError("not refused")
