"""The Engine's Windows Task Scheduler tasks: `python -m app schedule --install|--show|--remove`. The layout is the portfolio's and
market data's (portfolio/services/schedule.py, marketdata/services/schedule.py); the Engine imports neither, so
tests/app/test_schedule.py checks this copy on its own.

Three tasks, at the times the hand-made ones had (README, Task Scheduler triggers), all in IST (the start boundaries carry +05:30):

- "Engine Surveillance": Mon-Fri 20:15, every 60 minutes for 2 hours.
- "Engine Run": Mon-Thu 21:45, every 60 minutes for 10 h 15 min (to 08:00 the next day); Fri 21:45 for 58 h 15 min (to Mon 08:00).
- "Engine Evaluate": Mon-Thu 22:30 for 9 h 30 min; Fri 22:30 for 57 h 30 min.

The Engine wakes every weekday; each strategy's own schedule decides whether it trades that day (the Strategy SDK), never the
Engine. Settings: IgnoreNew (a repeat never starts a second run), StartWhenAvailable, WakeToRun, LogonType S4U, ExecutionTimeLimit
PT4H, battery rules off; no restart on failure (a gate not met exits 3 and the next repeat retries; a failure is for the owner). The
action runs the Engine's own environment, `<repo>\\app\\.venv\\Scripts\\python.exe -m app <stage>`, in the repo root, never `uv run`.

schtasks /Create /XML needs the file in UTF-16 (with its byte order mark); install writes a temporary one and removes it. Off Windows
each command prints the XML or a "Windows only" message and returns 1. The runner (default: subprocess.run) is injectable: tests never
run schtasks."""

import os
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path, PurePath

from app.cli import FAILED, OK

NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"
FIRST_DAY = date(2026, 1, 5)  # a past Monday: the first trigger after install already runs
MON_THU, FRI, MON_FRI = ("Monday", "Tuesday", "Wednesday", "Thursday"), ("Friday",), ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday")


@dataclass(frozen=True)
class Trigger:
    days: tuple[str, ...]
    at: str  # HH:MM IST
    duration: str  # how long the hourly repeat lasts, ISO 8601


@dataclass(frozen=True)
class Task:
    name: str
    stage: str  # python -m app <stage>
    triggers: tuple[Trigger, ...]


TASKS = (
    Task("Engine Surveillance", "surveillance", (Trigger(MON_FRI, "20:15", "PT2H"),)),
    Task("Engine Run", "run", (Trigger(MON_THU, "21:45", "PT10H15M"), Trigger(FRI, "21:45", "PT58H15M"))),
    Task("Engine Evaluate", "evaluate", (Trigger(MON_THU, "22:30", "PT9H30M"), Trigger(FRI, "22:30", "PT57H30M"))),
)
SETTINGS = {
    "MultipleInstancesPolicy": "IgnoreNew",
    "DisallowStartIfOnBatteries": "false",
    "StopIfGoingOnBatteries": "false",
    "AllowHardTerminate": "true",
    "StartWhenAvailable": "true",
    "RunOnlyIfNetworkAvailable": "false",
    "AllowStartOnDemand": "true",
    "Enabled": "true",
    "Hidden": "false",
    "RunOnlyIfIdle": "false",
    "WakeToRun": "true",
    "ExecutionTimeLimit": "PT4H",
    "Priority": "7",
}
ADMIN_HINT = "registering a task that runs whether or not you are logged on may need an administrator prompt: open one and run it again"

Runner = Callable[[list[str]], subprocess.CompletedProcess]


def windows() -> bool:
    return sys.platform == "win32"


def run_schtasks(argv: list[str]) -> subprocess.CompletedProcess:
    """The default runner: schtasks itself (Windows only)."""
    return subprocess.run(argv, capture_output=True, text=True, check=False)


def python_cmd(repo: PurePath, *, on_windows: bool | None = None) -> list[str]:
    """The argv that starts Python in the Engine's environment (`uv sync --project app` makes it): <repo>/app/.venv/Scripts/python.exe
    on Windows, <repo>/app/.venv/bin/python elsewhere."""
    venv = repo / "app" / ".venv"
    return [str(venv / "Scripts" / "python.exe" if (windows() if on_windows is None else on_windows) else venv / "bin" / "python")]


def _sub(parent: ET.Element, tag: str, text: str | None = None, **attrs) -> ET.Element:
    el = ET.SubElement(parent, f"{{{NS}}}{tag}", attrs)
    if text is not None:
        el.text = text
    return el


def _quote(path: str) -> str:
    return f'"{path}"' if " " in path and not path.startswith('"') else path


def task_xml(task: Task, python_cmd: list[str], repo: PurePath, *, user: str | None = None) -> str:
    """One task's XML (a str whose declaration says UTF-16, the encoding install writes it in). python_cmd: the argv that starts the
    Engine's Python (python_cmd()); the task appends -m app <stage> and runs it in repo. user: the principal (DOMAIN\\user; None
    leaves it to schtasks, which registers the caller)."""
    if not python_cmd:
        raise ValueError("python_cmd is empty")
    ET.register_namespace("", NS)
    root = ET.Element(f"{{{NS}}}Task", {"version": "1.2"})
    when = "; ".join(f"{'/'.join(d[:3] for d in t.days)} {t.at} IST, hourly for {t.duration.removeprefix('PT').lower()}" for t in task.triggers)
    _sub(_sub(root, "RegistrationInfo"), "Description", f"The Engine's {task.stage} (python -m app {task.stage}): {when}.")
    triggers = _sub(root, "Triggers")
    for t in task.triggers:
        cal = _sub(triggers, "CalendarTrigger")
        repetition = _sub(cal, "Repetition")  # first: the order Task Scheduler exports a CalendarTrigger in
        _sub(repetition, "Interval", "PT1H")
        _sub(repetition, "Duration", t.duration)
        _sub(repetition, "StopAtDurationEnd", "false")
        _sub(cal, "StartBoundary", f"{FIRST_DAY.isoformat()}T{t.at}:00+05:30")
        _sub(cal, "Enabled", "true")
        week = _sub(cal, "ScheduleByWeek")
        _sub(week, "WeeksInterval", "1")
        days = _sub(week, "DaysOfWeek")
        for d in t.days:
            _sub(days, d)
    principal = _sub(_sub(root, "Principals"), "Principal", id="Author")
    if user:
        _sub(principal, "UserId", user)
    _sub(principal, "LogonType", "S4U")
    _sub(principal, "RunLevel", "LeastPrivilege")
    settings = _sub(root, "Settings")
    for key, value in SETTINGS.items():
        _sub(settings, key, value)
    exe = _sub(_sub(root, "Actions", Context="Author"), "Exec")
    _sub(exe, "Command", _quote(python_cmd[0]))
    _sub(exe, "Arguments", subprocess.list2cmdline([*python_cmd[1:], "-m", "app", task.stage]))
    _sub(exe, "WorkingDirectory", str(repo))
    ET.indent(root)
    return '<?xml version="1.0" encoding="UTF-16"?>\n' + ET.tostring(root, encoding="unicode") + "\n"


def _report(done: subprocess.CompletedProcess) -> int:
    if done.stdout:
        print(done.stdout.rstrip())
    if done.returncode != 0:
        print((done.stderr or "").rstrip() or f"schtasks exited {done.returncode}", file=sys.stderr)
        return FAILED
    return OK


def _off_windows(what: str, xml: str | None = None) -> int:
    if xml is not None:
        print(xml)
    print(f"Windows only: {what} uses Windows Task Scheduler (schtasks); nothing was changed on this host.")
    return FAILED


def install(repo: PurePath, runner: Runner | None = None, *, on_windows: bool | None = None) -> int:
    """schtasks /Create /TN <task> /XML <a UTF-16 copy of its xml> /F for each task (replaces a task of that name); 0 when all three
    are created. Stops at the first that fails."""
    on = windows() if on_windows is None else on_windows
    xmls = [(t.name, task_xml(t, python_cmd(repo, on_windows=on), repo)) for t in TASKS]
    if not on:
        return _off_windows("schedule --install", "\n".join(x for _, x in xmls))
    runner = runner or run_schtasks
    for name, xml in xmls:
        fd, tmp = tempfile.mkstemp(suffix=".xml", prefix="engine-task-")
        path = Path(tmp)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(xml.encode("utf-16"))  # little-endian with its byte order mark on Windows
            code = _report(runner(["schtasks", "/Create", "/TN", name, "/XML", str(path), "/F"]))
        finally:
            path.unlink(missing_ok=True)
        if code:
            print(f"{name} was not created. If schtasks said access is denied: {ADMIN_HINT}.", file=sys.stderr)
            return code
    return OK


def show(repo: PurePath, runner: Runner | None = None, *, on_windows: bool | None = None) -> int:
    """schtasks /Query /TN <task> /V /FO LIST for each task. Off Windows: prints the XML install would create and returns 1."""
    on = windows() if on_windows is None else on_windows
    if not on:
        return _off_windows("schedule --show", "\n".join(task_xml(t, python_cmd(repo, on_windows=False), repo) for t in TASKS))
    runner = runner or run_schtasks
    return max(_report(runner(["schtasks", "/Query", "/TN", t.name, "/V", "/FO", "LIST"])) for t in TASKS)


def remove(runner: Runner | None = None, *, on_windows: bool | None = None) -> int:
    """schtasks /Delete /TN <task> /F for each task; 1 when any was not there or not removed."""
    if not (windows() if on_windows is None else on_windows):
        return _off_windows("schedule --remove")
    runner = runner or run_schtasks
    return max(_report(runner(["schtasks", "/Delete", "/TN", t.name, "/F"])) for t in TASKS)
