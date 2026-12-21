"""The Windows Task Scheduler task that runs the daily update at least once a day (ADR 0004): `python -m marketdata schedule`.

One task, "MarketData Update", three triggers: daily at 20:30 IST (the start boundary carries +05:30, so a PC clock in UTC still runs
it at 20:30 IST) and again every 30 minutes until 23:30, at computer start-up and at log-on. The evening's repetition is the retry of
the first layer of "at least once" (architecture.md §8): a late NSE file, a list NSE serves for the day only (surveillance, market
caps: a run the next day can't fetch it) and a failed run each get six more tries that evening, whatever RestartOnFailure makes of the
exit code. A run on a current store
calls no source beyond the once-a-day holiday fetch, and IgnoreNew drops a repetition while a run is still going.

Settings: StartWhenAvailable (a start missed while the PC was off or asleep runs as soon as it can), WakeToRun, LogonType S4U (runs
whether or not the user is logged on, no password stored; registering it may need an elevated prompt), MultipleInstancesPolicy
IgnoreNew (a repetition, boot or log-on trigger during a run starts no second one), ExecutionTimeLimit PT4H, RestartOnFailure every
PT30M up to 6 times, and the battery rules off (a laptop on battery still runs it).

The action runs the marketdata environment's own Python, `<repo>\\marketdata\\.venv\\Scripts\\python.exe -m marketdata update --scheduled`,
in the repo root, never `uv run`: uv exits 1 or 2 on its own errors and may sync the environment at run time. --scheduled exits 0
when the run is behind (NSE's files not out yet, a backfill still to run) or busy (another run holds the store): neither is a failure
a restart can fix, and Microsoft's documentation of RestartOnFailure says only "if the task fails for any reason", so the task never
hands Task Scheduler a non-zero code for them. The catch-up comes from the next trigger (the evening's repetition, daily, boot, log-on) and StartWhenAvailable,
and each run fills every session since the newest stored one. A real failure (exit 1) is passed on.

schtasks /Create /XML needs the file in UTF-16 (with its byte order mark); install writes a temporary one and removes it. Off Windows
each command prints the XML or a "Windows only" message and returns 1. The runner (default: subprocess.run) is injectable: tests never
run schtasks.
"""

import os
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import date
from pathlib import Path, PurePath

from marketdata.errors import FAILED, OK

TASK_NAME = "MarketData Update"
NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"
COMMAND = ["-m", "marketdata", "update", "--scheduled"]
FIRST_DAY = date(2026, 1, 1)  # the daily trigger's start boundary: a past day, so the first 20:30 after install already runs
BOOT_DELAY, LOGON_DELAY = "PT5M", "PT2M"  # let the network come up before the run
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
RESTART = {"Interval": "PT30M", "Count": "6"}
REPEAT = {"Interval": "PT30M", "Duration": "PT3H", "StopAtDurationEnd": "false"}  # the daily trigger: 20:30 to 23:30 IST (a run under way finishes)
ADMIN_HINT = "registering a task that runs whether or not you are logged on may need an administrator prompt: open one and run it again"

Runner = Callable[[list[str]], subprocess.CompletedProcess]


def windows() -> bool:
    return sys.platform == "win32"


def run_schtasks(argv: list[str]) -> subprocess.CompletedProcess:
    """The default runner: schtasks itself (Windows only)."""
    return subprocess.run(argv, capture_output=True, text=True, check=False)


def python_cmd(repo: PurePath, *, on_windows: bool | None = None) -> list[str]:
    """The argv that starts Python in the marketdata environment: its venv's python (`uv sync --project marketdata` makes it),
    <repo>/marketdata/.venv/Scripts/python.exe on Windows, <repo>/marketdata/.venv/bin/python elsewhere."""
    venv = repo / "marketdata" / ".venv"
    return [str(venv / "Scripts" / "python.exe" if (windows() if on_windows is None else on_windows) else venv / "bin" / "python")]


def _sub(parent: ET.Element, tag: str, text: str | None = None, **attrs) -> ET.Element:
    el = ET.SubElement(parent, f"{{{NS}}}{tag}", attrs)
    if text is not None:
        el.text = text
    return el


def _quote(path: str) -> str:
    return f'"{path}"' if " " in path and not path.startswith('"') else path


def task_xml(python_cmd: list[str], repo: PurePath, at: str = "20:30", *, user: str | None = None, command: list[str] = COMMAND,
             repeat: dict[str, str] = REPEAT, about: str = "Market data daily update (python -m marketdata update)") -> str:
    """The task's XML (a str whose declaration says UTF-16, the encoding install writes it in). python_cmd: the argv that starts
    Python in the marketdata environment (python_cmd()); the task appends command (-m marketdata update --scheduled) and runs it in
    repo. at: HH:MM IST of the daily trigger, repeated as repeat says. user: the principal (DOMAIN\\user; None leaves it to
    schtasks, which registers the caller). command, repeat and about let another package's task (the portfolio's sync) share
    this layout."""
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at):
        raise ValueError(f"at must be HH:MM (24-hour, IST), got {at!r}")
    if not python_cmd:
        raise ValueError("python_cmd is empty")
    ET.register_namespace("", NS)
    task = ET.Element(f"{{{NS}}}Task", {"version": "1.2"})
    info = _sub(task, "RegistrationInfo")
    h, _, m = repeat["Duration"].removeprefix("PT").removesuffix("M").partition("H")  # PT3H or PT6H30M
    span = f"{h} hours" + (f" {m} minutes" if m and int(m) else "")
    what = f"at {at} IST and every {repeat['Interval'].removeprefix('PT').removesuffix('M')} minutes for {span}, at start-up and at log-on"
    _sub(info, "Description", f"{about}: {what}; each run catches up.")
    triggers = _sub(task, "Triggers")
    daily = _sub(triggers, "CalendarTrigger")
    repeat_, repeat = repeat, _sub(daily, "Repetition")  # first: the order Task Scheduler exports a CalendarTrigger in
    for key, value in repeat_.items():
        _sub(repeat, key, value)
    _sub(daily, "StartBoundary", f"{FIRST_DAY.isoformat()}T{at}:00+05:30")
    _sub(daily, "Enabled", "true")
    _sub(_sub(daily, "ScheduleByDay"), "DaysInterval", "1")
    boot = _sub(triggers, "BootTrigger")
    _sub(boot, "Enabled", "true")
    _sub(boot, "Delay", BOOT_DELAY)
    logon = _sub(triggers, "LogonTrigger")
    _sub(logon, "Enabled", "true")
    if user:
        _sub(logon, "UserId", user)
    _sub(logon, "Delay", LOGON_DELAY)
    principal = _sub(_sub(task, "Principals"), "Principal", id="Author")
    if user:
        _sub(principal, "UserId", user)
    _sub(principal, "LogonType", "S4U")
    _sub(principal, "RunLevel", "LeastPrivilege")
    settings = _sub(task, "Settings")
    for key, value in SETTINGS.items():
        _sub(settings, key, value)
    restart = _sub(settings, "RestartOnFailure")
    for key, value in RESTART.items():
        _sub(restart, key, value)
    exe = _sub(_sub(task, "Actions", Context="Author"), "Exec")
    _sub(exe, "Command", _quote(python_cmd[0]))
    _sub(exe, "Arguments", subprocess.list2cmdline([*python_cmd[1:], *command]))
    _sub(exe, "WorkingDirectory", str(repo))
    ET.indent(task)
    return '<?xml version="1.0" encoding="UTF-16"?>\n' + ET.tostring(task, encoding="unicode") + "\n"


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


def install(xml: str, runner: Runner | None = None, *, on_windows: bool | None = None, task: str = TASK_NAME) -> int:
    """schtasks /Create /TN <task> /XML <a UTF-16 copy of xml> /F (replaces a task of that name). 0 when created."""
    if not (windows() if on_windows is None else on_windows):
        return _off_windows("schedule --install", xml)
    runner = runner or run_schtasks
    fd, name = tempfile.mkstemp(suffix=".xml", prefix="marketdata-task-")
    path = Path(name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(xml.encode("utf-16"))  # little-endian with its byte order mark on Windows
        code = _report(runner(["schtasks", "/Create", "/TN", task, "/XML", str(path), "/F"]))
    finally:
        path.unlink(missing_ok=True)
    if code:
        print(f"The task was not created. If schtasks said access is denied: {ADMIN_HINT}.", file=sys.stderr)
    return code


def show(runner: Runner | None = None, *, on_windows: bool | None = None, xml: str | None = None, task: str = TASK_NAME) -> int:
    """schtasks /Query /TN <task> /V /FO LIST. Off Windows: prints xml (the task install would create) and returns 1."""
    if not (windows() if on_windows is None else on_windows):
        return _off_windows("schedule --show", xml)
    return _report((runner or run_schtasks)(["schtasks", "/Query", "/TN", task, "/V", "/FO", "LIST"]))


def remove(runner: Runner | None = None, *, on_windows: bool | None = None, task: str = TASK_NAME) -> int:
    """schtasks /Delete /TN <task> /F."""
    if not (windows() if on_windows is None else on_windows):
        return _off_windows("schedule --remove")
    return _report((runner or run_schtasks)(["schtasks", "/Delete", "/TN", task, "/F"]))
