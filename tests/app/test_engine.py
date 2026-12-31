"""The Engine's own pieces: ENGINE_HOME (app.core.home), what other layers may ask it (app.api), its command line (python -m app), its
scheduled tasks (app.adapters.schedule, schtasks never run), the paths it may write (app.files.safe_path) and the strategy process's
walls (the pipe's size cap, the low integrity level on Windows)."""

import contextlib
import io
import json
import os
import struct
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import date, datetime, time, timedelta
from pathlib import Path, PureWindowsPath
from unittest.mock import patch

import pytest

from app import __main__ as engine
from app import api, cli
from app.adapters import processes, schedule
from app.adapters.strategy_process import MAX_MESSAGE, receive, send
from app.core import home, window
from app.core.clock import IST, is_date
from app.files import safe_path
from tests.strategy_home import accept_sample, home_with_sample

pytestmark = pytest.mark.filterwarnings("ignore:.*found in sys.modules:RuntimeWarning")  # each stage is run again in this process
REPO = Path(__file__).resolve().parents[2]
NS = {"t": "http://schemas.microsoft.com/windows/2004/02/mit/task"}
WIN_REPO = PureWindowsPath(r"C:\Users\deba\OneDrive\Documents\GitHub\Swing-Trading-System")


def run(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = engine.main(list(argv))
        except SystemExit as done:
            code = done.code
    return code, out.getvalue(), err.getvalue()


# ENGINE_HOME


def test_engine_home_is_an_absolute_folder_outside_the_repository_and_onedrive(tmp_path):
    assert home.resolve_home({"ENGINE_HOME": str(tmp_path)}) == tmp_path.resolve()
    for env, message in (({}, "ENGINE_HOME is not set"), ({"ENGINE_HOME": "  "}, "ENGINE_HOME is not set"),
                         ({"ENGINE_HOME": "engine"}, "must be an absolute path"),
                         ({"ENGINE_HOME": str(tmp_path / "OneDrive - Personal" / "e")}, "outside OneDrive"),
                         ({"ENGINE_HOME": str(tmp_path / "e"), "OneDriveConsumer": str(tmp_path)}, "outside OneDrive"),
                         ({"ENGINE_HOME": str(REPO / "app" / "data")}, "outside the repository")):
        with pytest.raises(ValueError, match=message):
            home.resolve_home(env)
    with pytest.raises(ValueError, match="outside the repository"):
        home.resolve_home({"ENGINE_HOME": str(tmp_path / "repo" / "engine")}, repo=tmp_path / "repo")


def test_safe_path_allows_the_working_directory_and_engine_home_only(tmp_path, monkeypatch):
    repo, engine_home = tmp_path / "repo", tmp_path / "engine"
    repo.mkdir()
    monkeypatch.chdir(repo)
    monkeypatch.setenv("ENGINE_HOME", str(engine_home))
    assert safe_path("app/config/x.json") == repo.resolve() / "app/config/x.json"
    assert safe_path(engine_home / "signals" / "s.json") == engine_home.resolve() / "signals" / "s.json"
    for escape in (tmp_path / "elsewhere.json", "../elsewhere.json", engine_home / ".." / "x.json"):
        with pytest.raises(ValueError, match="escapes the working directory and ENGINE_HOME"):
            safe_path(escape)
    monkeypatch.setenv("ENGINE_HOME", "relative")  # load_config refuses it; here it allows nothing more
    with pytest.raises(ValueError):
        safe_path(engine_home / "x.json")


# app.api and python -m app status


def test_status_reads_the_status_file_and_says_so_when_there_is_none(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGINE_HOME", str(tmp_path))
    assert api.home() == tmp_path.resolve()
    assert api.status() == {}
    assert run("status") == (0, "no run has finished yet\n", "")
    block = {"run": {"status": "ok", "runDate": "2026-10-02", "finishedAt": "2026-10-02T21:50:00+05:30", "asOf": "2026-10-02", "nested": {"a": 1}}}
    (tmp_path / api.STATUS_FILE).write_text(json.dumps(block), encoding="utf-8")
    assert api.status() == block
    code, out, _ = run("status")
    assert (code, out) == (0, "run: ok on 2026-10-02 (finishedAt 2026-10-02T21:50:00+05:30, asOf 2026-10-02)\n")
    assert json.loads(run("status", "--json")[1]) == block
    (tmp_path / api.STATUS_FILE).write_text("[1]", encoding="utf-8")
    code, _, err = run("status")
    assert code == cli.FAILED and "must be one JSON object" in err
    (tmp_path / api.STATUS_FILE).write_text("{", encoding="utf-8")
    assert "cannot be read" in run("status")[2]


def test_status_without_engine_home_is_a_failure_naming_it(monkeypatch):
    monkeypatch.delenv("ENGINE_HOME", raising=False)
    code, _, err = run("status")
    assert code == cli.FAILED and "ENGINE_HOME is not set" in err


# python -m app


def test_no_command_or_an_unknown_one_is_a_usage_error_and_help_exits_0():
    for argv in ((), ("bogus",), ("--bogus",), ("serve",)):
        code, _, err = run(*argv)
        assert (code, "usage: python -m app" in err) == (cli.FAILED, True), argv
    code, out, _ = run("--help")
    assert code == cli.OK and "run, surveillance, evaluate, check, status, schedule or health" in " ".join(out.split())


@pytest.mark.parametrize("command", ["run", "surveillance", "evaluate", "check", "status", "schedule", "health"])
def test_every_command_has_help_and_refuses_an_unknown_flag(command):
    code, out, _ = run(command, "--help")
    assert code == cli.OK and out.startswith(f"usage: python -m app {command}")
    code, _, err = run(command, "--bogus")
    assert code == cli.FAILED and "usage:" in err


def test_a_stage_command_runs_that_stage_with_its_arguments():
    seen = []
    with patch.object(engine.runpy, "run_module", side_effect=lambda module, **kw: seen.append((module, sys.argv[:]))):
        assert engine.main(["evaluate", "--force"]) == cli.OK
    assert seen == [("app.services.evaluate", ["python -m app evaluate", "--force"])]
    with patch.object(engine.runpy, "run_module", side_effect=SystemExit(3)):
        assert engine.main(["run"]) == 3
    with patch.object(engine.runpy, "run_module", side_effect=SystemExit("text")):
        assert engine.main(["run"]) == cli.FAILED


def test_check_runs_every_stages_check_and_exits_with_the_worst():
    calls = []

    def stage(module, **kw):
        calls.append((module, sys.argv[1:]))
        raise SystemExit(1 if module == "app.services.surveillance" else 0)

    with patch.object(engine.runpy, "run_module", side_effect=stage):
        assert engine.main(["check"]) == cli.FAILED
    assert calls == [("app.services.run", ["--check"]), ("app.services.surveillance", ["--check"]), ("app.services.evaluate", ["--check"])]


def test_a_stage_already_imported_by_another_warns_of_nothing(recwarn):
    import app.services.surveillance  # noqa: F401 - as the run stage does

    assert engine.main(["surveillance", "--help"]) == cli.OK
    assert not [w for w in recwarn if "sys.modules" in str(w.message)]


def test_check_on_the_shipped_config(tmp_path, monkeypatch):
    engine_home, risk_home = tmp_path / "engine", tmp_path / "risk"
    engine_home.mkdir()
    strategies = home_with_sample(tmp_path)
    accept_sample(risk_home, strategies)
    for name, value in (("ENGINE_HOME", engine_home), ("RISK_HOME", risk_home), ("STRATEGY_HOME", strategies)):
        monkeypatch.setenv(name, str(value))
    monkeypatch.chdir(REPO)
    code, out, err = run("check")
    assert (code, err) == (cli.OK, "")
    assert ("surveillance: check ok" in out, "evaluate: check ok" in out) == (True, True)  # run's check runs in its own process
    assert list(engine_home.iterdir()) == []  # --check writes nothing, not even a log


def test_schedule_reaches_its_module():
    with patch.object(schedule, "install", return_value=0) as install, patch.object(schedule, "show", return_value=1) as show, \
            patch.object(schedule, "remove", return_value=0) as remove:  # fmt: skip
        assert (run("schedule", "--install")[0], run("schedule", "--show")[0], run("schedule", "--remove")[0]) == (0, 1, 0)
    install.assert_called_once_with(engine.REPO)
    show.assert_called_once_with(engine.REPO)
    remove.assert_called_once_with()
    assert run("schedule")[0] == cli.FAILED  # one of the three is required


def parsed(xml: str) -> ET.Element:
    return ET.fromstring(xml.encode("utf-16"))


def test_three_tasks_at_the_hand_made_ones_times():
    python = schedule.python_cmd(WIN_REPO, on_windows=True)
    assert python == [str(WIN_REPO / "app" / ".venv" / "Scripts" / "python.exe")]
    want = {"Engine Surveillance": ("surveillance", [("20:15", "PT2H", 5)]),
            "Engine Run": ("run", [("21:45", "PT10H15M", 4), ("21:45", "PT58H15M", 1)]),
            "Engine Evaluate": ("evaluate", [("22:30", "PT9H30M", 4), ("22:30", "PT57H30M", 1)])}
    assert [t.name for t in schedule.TASKS] == list(want)
    for task in schedule.TASKS:
        root = parsed(schedule.task_xml(task, python, WIN_REPO, user=r"BEAST\deba"))
        stage, triggers = want[task.name]
        got = [(t.find("t:StartBoundary", NS).text[11:16], t.find("t:Repetition/t:Duration", NS).text, len(t.find("t:ScheduleByWeek/t:DaysOfWeek", NS)))
               for t in root.find("t:Triggers", NS)]
        assert got == triggers, task.name
        for t in root.find("t:Triggers", NS):
            assert t.find("t:StartBoundary", NS).text.endswith("+05:30") and t.find("t:Repetition/t:Interval", NS).text == "PT1H"
        assert root.find("t:Actions/t:Exec/t:Arguments", NS).text == f"-m app {stage}"
        assert root.find("t:Actions/t:Exec/t:Command", NS).text == str(python[0])  # no space in this path: unquoted
        assert root.find("t:Actions/t:Exec/t:WorkingDirectory", NS).text == str(WIN_REPO)
        s = "t:Settings/t:"
        assert [root.find(s + k, NS).text for k in ("MultipleInstancesPolicy", "StartWhenAvailable", "WakeToRun", "ExecutionTimeLimit")] == [
            "IgnoreNew", "true", "true", "PT4H"]
        assert root.find(s + "RestartOnFailure", NS) is None  # a gate retries through the repeat; a failure is the owner's
        assert root.find("t:Principals/t:Principal/t:LogonType", NS).text == "S4U"
        assert root.find("t:Principals/t:Principal/t:UserId", NS).text == r"BEAST\deba"
    spaced = schedule.task_xml(schedule.TASKS[0], [r"C:\My Repo\app\.venv\Scripts\python.exe"], WIN_REPO)
    assert parsed(spaced).find("t:Actions/t:Exec/t:Command", NS).text == r'"C:\My Repo\app\.venv\Scripts\python.exe"'
    with pytest.raises(ValueError):
        schedule.task_xml(schedule.TASKS[0], [], WIN_REPO)


def test_the_last_repeat_of_run_and_evaluate_is_the_final_attempt_the_code_counts_on():
    """The tasks' repeats end where app.core.window.retry_end says, with gate.retryUntil 08:00, so the try an hour before the end is
    the one final_attempt makes a failed run of (a gate not met then is no signals for that day, mailed)."""
    retry_until = json.loads((REPO / "app/config/engine.json").read_text(encoding="utf-8"))["gate"]["retryUntil"]
    for task in schedule.TASKS[1:]:
        for t in task.triggers:
            weekday = {"Monday": 0, "Friday": 4}[t.days[0]]
            asof = date(2026, 10, 5) + timedelta(days=weekday)  # a Monday or the Friday of that week
            h, _, m = t.duration.removeprefix("PT").removesuffix("M").partition("H")
            start = datetime.combine(asof, time.fromisoformat(t.at), IST)
            assert start + timedelta(hours=int(h), minutes=int(m or 0)) == window.retry_end(asof, retry_until), (task.name, t)
            last = start + timedelta(hours=int(h))  # the last hourly repeat
            assert window.final_attempt(retry_until, last, asof) and not window.final_attempt(retry_until, last - timedelta(hours=1), asof)


def test_install_show_and_remove_call_schtasks_for_each_task(capsys):
    calls = []

    def runner(argv):
        calls.append(argv)
        if argv[1] == "/Create":
            assert Path(argv[5]).read_bytes()[:2] in (b"\xff\xfe", b"\xfe\xff")  # UTF-16 with its byte order mark
        return subprocess.CompletedProcess(argv, 0, "done", "")

    assert schedule.install(WIN_REPO, runner, on_windows=True) == 0
    assert [(c[1], c[3]) for c in calls] == [("/Create", t.name) for t in schedule.TASKS]
    assert not any(Path(c[5]).exists() for c in calls)  # the temporary XML files are gone
    calls.clear()
    assert schedule.show(WIN_REPO, runner, on_windows=True) == 0
    assert schedule.remove(runner, on_windows=True) == 0
    assert [c[1] for c in calls] == ["/Query"] * 3 + ["/Delete"] * 3
    denied = lambda argv: subprocess.CompletedProcess(argv, 1, "", "Access is denied.")
    assert schedule.install(WIN_REPO, denied, on_windows=True) == 1
    assert "administrator prompt" in capsys.readouterr().err


def test_off_windows_each_command_changes_nothing():
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert schedule.install(WIN_REPO, on_windows=False) == 1
        assert schedule.show(WIN_REPO, on_windows=False) == 1
        assert schedule.remove(on_windows=False) == 1
    assert out.getvalue().count("Windows only") == 3
    assert out.getvalue().count("<Task ") == 6  # install and show print the three tasks' XML


# the strategy process's walls


def test_the_run_reads_no_message_over_the_cap():
    stream = io.BytesIO()
    send(stream, b"x" * 10)
    stream.write(struct.pack("<Q", MAX_MESSAGE + 1))
    stream.seek(0)
    assert receive(stream, MAX_MESSAGE) == b"x" * 10
    with pytest.raises(ValueError, match="over the"):
        receive(stream, MAX_MESSAGE)
    assert receive(io.BytesIO(b"\x01"), MAX_MESSAGE) is None  # cut short


def test_the_job_caps_memory_and_no_writes_is_nothing_off_windows():
    assert processes.MEMORY_LIMIT >= 2 * 1024**3
    if os.name != "nt":
        processes.no_writes()  # nothing to do
        assert processes.tie(subprocess.Popen([sys.executable, "-c", ""])) is None


@pytest.mark.skipif(os.name != "nt", reason="the low integrity level is Windows' (run on Beast)")
def test_a_process_at_the_low_integrity_level_can_read_but_not_write_the_users_files(tmp_path):
    target = tmp_path / "record.txt"
    target.write_text("kept", encoding="utf-8")
    code = ("import sys; from app.adapters import processes; processes.no_writes()\n"
            "print(open(sys.argv[1], encoding='utf-8').read())\n"
            "try:\n    open(sys.argv[1], 'w').write('changed')\nexcept PermissionError:\n    print('refused')\n")
    out = subprocess.run([sys.executable, "-c", code, str(target)], capture_output=True, text=True, cwd=REPO, check=True).stdout
    assert out.split() == ["kept", "refused"]
    assert target.read_text(encoding="utf-8") == "kept"


class FakeDll:
    """A Windows DLL whose functions return what results gives (1 by default) and record their arguments."""

    def __init__(self, **results):
        self.results, self.calls = results, []

    def __getattr__(self, name):
        dll = self

        class Function:
            argtypes = restype = None

            def __call__(self, *args):
                dll.calls.append((name, args))
                return dll.results.get(name, 1)

        function = Function()
        object.__setattr__(self, name, function)
        return function


def windows_dlls(**results):
    """ctypes as on Windows: os.name nt, WinDLL giving the fakes, get_last_error 5 (access denied)."""
    dlls = {"kernel32": FakeDll(**results), "advapi32": FakeDll(**results)}
    stack = contextlib.ExitStack()
    stack.enter_context(patch.object(processes.os, "name", "nt"))
    stack.enter_context(patch.object(processes.ctypes, "WinDLL", side_effect=lambda name, **kw: dlls[name], create=True))
    stack.enter_context(patch.object(processes.ctypes, "get_last_error", return_value=5, create=True))
    return stack, dlls


def test_no_writes_lowers_the_token_to_low_integrity_and_fails_closed():
    stack, dlls = windows_dlls()
    with stack:
        processes.no_writes()
    (name, args), = [c for c in dlls["advapi32"].calls if c[0] == "SetTokenInformation"]
    assert args[1] == processes._TOKEN_INTEGRITY_LEVEL and args[3] > 0
    assert any(c[0] == "CloseHandle" for c in dlls["kernel32"].calls)
    assert [c[1][0] for c in dlls["advapi32"].calls if c[0] == "ConvertStringSidToSidW"] == ["S-1-16-4096"]
    for failing, message in (("OpenProcessToken", "cannot open this process's token"), ("ConvertStringSidToSidW", "cannot make the low"),
                             ("SetTokenInformation", "cannot lower this process")):
        stack, dlls = windows_dlls(**{failing: 0})
        with stack, pytest.raises(OSError, match=f"{message}.*Windows error 5"):
            processes.no_writes()


def test_the_job_caps_memory_on_windows_and_warns_when_it_cannot_be_made(caplog):
    child = subprocess.Popen([sys.executable, "-c", ""])
    child.wait()
    child._handle = 7  # what Windows' Popen keeps
    stack, dlls = windows_dlls(CreateJobObjectW=9)
    with stack:
        assert processes.tie(child) == 9
    (_, (job, kind, limits, size)), = [c for c in dlls["kernel32"].calls if c[0] == "SetInformationJobObject"]
    assert (job, kind) == (9, processes._EXTENDED_LIMITS)
    stack, dlls = windows_dlls(CreateJobObjectW=0)
    with stack:
        assert processes.tie(child) == 0
    assert "is not tied to this one (Windows error 5)" in caplog.text
    stack, dlls = windows_dlls()
    with stack:
        processes.end(9)
    assert dlls["kernel32"].calls == [("CloseHandle", (9,))]


def test_the_limits_set_the_job_memory_flag_and_its_cap():
    limits = processes._Limits(flags=processes._KILL_ON_JOB_CLOSE | processes._JOB_MEMORY)
    limits.memory[1] = processes.MEMORY_LIMIT
    assert limits.flags & 0x200 and limits.memory[1] == 4 * 1024**3


def test_a_strategy_process_that_cannot_drop_its_write_rights_runs_nothing():
    from app.adapters import strategy_process

    with patch.object(processes, "die_with_parent"), patch.object(processes, "no_writes", side_effect=OSError("cannot lower")), \
            patch.object(strategy_process.os, "_exit", side_effect=SystemExit) as exit_, patch.object(strategy_process.Pipe, "take") as take, \
            contextlib.redirect_stderr(io.StringIO()) as err:  # fmt: skip
        with pytest.raises(SystemExit):
            strategy_process.main()
    exit_.assert_called_once_with(1)
    take.assert_not_called()  # no task read, no strategy loaded
    assert "strategy process: cannot lower" in err.getvalue()


def test_a_stage_logs_to_the_console_only_until_engine_home_is_usable(monkeypatch, tmp_path):
    from app.services import stage

    monkeypatch.delenv("ENGINE_HOME", raising=False)
    assert stage.early_logs() is None
    monkeypatch.setenv("ENGINE_HOME", str(tmp_path))
    assert stage.early_logs() == tmp_path.resolve() / "logs"


def test_the_lock_reads_a_windows_process_through_its_handle():
    """app.fileio's Windows side (the run lock's holder): running, its start time, both refused or gone."""
    from app import fileio

    def on_windows(**results):
        dlls = {"kernel32": FakeDll(**results)}
        stack = contextlib.ExitStack()
        stack.enter_context(patch.object(fileio.os, "name", "nt"))
        stack.enter_context(patch("ctypes.WinDLL", side_effect=lambda name, **kw: dlls[name], create=True))
        stack.enter_context(patch("ctypes.get_last_error", return_value=fileio._WINDOWS_ACCESS_DENIED, create=True))
        return stack, dlls

    stack, dlls = on_windows(OpenProcess=3)
    with stack:
        assert isinstance(fileio._started(1234), float)
        assert fileio._running(1234) is False  # its exit code (0 here) is not STILL_ACTIVE: it ended
    assert [c[0] for c in dlls["kernel32"].calls].count("CloseHandle") == 2
    for results, started, running in (({"OpenProcess": 0}, None, True),  # access denied: someone else's, still running
                                      ({"OpenProcess": 3, "GetProcessTimes": 0, "GetExitCodeProcess": 0}, None, True)):
        stack, _ = on_windows(**results)
        with stack:
            assert (fileio._started(1234), fileio._running(1234)) == (started, running)
    stack, _ = on_windows()
    with stack:
        assert fileio._running(0) is False


def test_the_strategys_side_of_the_pipe_asks_the_run_and_raises_what_it_refuses():
    """app.adapters.strategy_process's Pipe and RemoteMarket, in this process: each read is one JSON ask and one pickled answer."""
    import pickle

    from app.adapters import strategy_process
    from strategy_sdk.api import LookaheadRefused

    source, sink = io.BytesIO(), io.BytesIO()
    answers = [{"value": v} for v in ("panel", "bars", "closes", {"Large": ["A"]}, {"A"}, "2008-01-01")]
    for a in [*answers, {"error": LookaheadRefused("2026-10-09 is after the session")}]:
        send(source, pickle.dumps(a))
    source.seek(0)
    market = strategy_process.RemoteMarket(strategy_process.Pipe(source, sink))
    got = [market.panel("close", ("A",), None, "2026-10-02"), market.bars("A", None, "2026-10-02"),
           market.index_closes("NIFTY 50", None, "2026-10-02"), market.universe("caps", {"k": 1}, "2026-10-02"), market.symbols(),
           market.first_day()]
    assert got == [a["value"] for a in answers]
    with pytest.raises(LookaheadRefused):
        market.bars("A", None, "2026-10-09")
    sink.seek(0)
    asks = []
    while (body := receive(sink)) is not None:
        asks.append(json.loads(body))
    assert [a["name"] for a in asks] == [*strategy_process.READS, "bars"]
    assert asks[0] == {"kind": "ask", "name": "panel", "args": ["close", ["A"], None, "2026-10-02"]}
    pipe = strategy_process.Pipe(io.BytesIO(), io.BytesIO())
    pipe.tell(kind="loaded", version="1.0.0", room=strategy_process.read_only({"a": 1}))
    pipe.sink.seek(0)
    assert json.loads(receive(pipe.sink)) == {"kind": "loaded", "version": "1.0.0", "room": {"a": 1}}
    with patch.object(strategy_process.os, "_exit", side_effect=SystemExit(1)), pytest.raises(SystemExit):
        pipe.take()  # the run is gone: the process ends
    with pytest.raises(TypeError, match="is not plain JSON"):
        strategy_process.plain(object())


def test_the_boot_time_without_a_boot_clock(monkeypatch):
    """Windows has no CLOCK_BOOTTIME: the boot is now less the tick count; elsewhere without it, unknown."""
    import time as time_module

    from app import fileio

    monkeypatch.delattr(time_module, "CLOCK_BOOTTIME", raising=False)
    monkeypatch.setattr(fileio.os, "name", "posix")
    assert fileio._boot_time() is None
    monkeypatch.setattr(fileio.os, "name", "nt")
    monkeypatch.setattr("ctypes.WinDLL", lambda name, **kw: FakeDll(GetTickCount64=60_000), raising=False)
    assert abs(fileio._boot_time() - (time_module.time() - 60)) < 5


def test_a_path_on_another_drive_is_refused_as_outside():
    with pytest.raises(ValueError, match="path escapes"):
        safe_path("Q:/x.json" if os.name == "nt" else "/x.json")


def test_only_a_day_with_its_dashes_is_a_date():
    assert is_date("2026-12-30") and not any(is_date(v) for v in ("20261230", "2026-W53-3", "2026-02-30", "", None))
