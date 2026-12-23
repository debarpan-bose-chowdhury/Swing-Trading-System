"""The Windows Task Scheduler task that runs the daily sync at least once a day (ADR 0010): `python -m portfolio schedule`. Its
own copy of market data's layout (marketdata/services/schedule.py, its ADR 0004): the portfolio imports nothing but
marketdata.api from marketdata (ADR 0011), so tests/portfolio/test_schedule.py checks this copy on its own.

One task, "Portfolio Sync": daily at `--at` IST (16:30 by default; the start boundary carries +05:30) and every 30 minutes until
23:30, once more at 23:58 (after MCX's and NCO's 23:55 close: the tradebook is gone at midnight), at computer start-up and at
log-on; StartWhenAvailable (a start missed while the PC was off runs when it can), WakeToRun,
LogonType S4U, IgnoreNew, ExecutionTimeLimit PT4H, RestartOnFailure every PT30M up to 6 times, battery rules off. The action runs
the portfolio environment's own Python, `<repo>\\portfolio\\.venv\\Scripts\\python.exe -m portfolio sync --scheduled`, in the repo
root, never `uv run`. --scheduled exits 0 when the run is busy, not ready or before syncAfter, so Task Scheduler only restarts a
real failure (exit 1).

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

from portfolio.errors import FAILED, OK

TASK_NAME = "Portfolio Sync"
NS = "http://schemas.microsoft.com/windows/2004/02/mit/task"
COMMAND = ["-m", "portfolio", "sync", "--scheduled"]
FIRST_DAY = date(2026, 1, 1)  # the daily trigger's start boundary: a past day, so the first start after install already runs
SYNC_UNTIL = 23 * 60 + 30  # the last half-hourly retry, 23:30 IST
LAST_CALL = "23:58"  # one more run after the latest session close (MCX, NCO 23:55); the day's tradebook is gone at midnight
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
ADMIN_HINT = "registering a task that runs whether or not you are logged on may need an administrator prompt: open one and run it again"

Runner = Callable[[list[str]], subprocess.CompletedProcess]


def windows() -> bool:
    return sys.platform == "win32"


def run_schtasks(argv: list[str]) -> subprocess.CompletedProcess:
    """The default runner: schtasks itself (Windows only)."""
    return subprocess.run(argv, capture_output=True, text=True, check=False)


def python_cmd(repo: PurePath, *, on_windows: bool | None = None) -> list[str]:
    """The argv that starts Python in the portfolio environment: its venv's python (`uv sync --project portfolio` makes it),
    <repo>/portfolio/.venv/Scripts/python.exe on Windows, <repo>/portfolio/.venv/bin/python elsewhere."""
    venv = repo / "portfolio" / ".venv"
    return [str(venv / "Scripts" / "python.exe" if (windows() if on_windows is None else on_windows) else venv / "bin" / "python")]


def _sub(parent: ET.Element, tag: str, text: str | None = None, **attrs) -> ET.Element:
    el = ET.SubElement(parent, f"{{{NS}}}{tag}", attrs)
    if text is not None:
        el.text = text
    return el


def _quote(path: str) -> str:
    return f'"{path}"' if " " in path and not path.startswith('"') else path


def repeat(at: str) -> dict[str, str]:
    """Every 30 minutes from `at` (HH:MM IST) until 23:30; ValueError when `at` leaves no half hour before then."""
    h, _, m = at.partition(":")
    if not (h.isdigit() and m.isdigit() and len(m) == 2 and int(h) < 24 and int(m) < 60):
        raise ValueError(f"--at must be HH:MM IST, got {at!r}")
    left = SYNC_UNTIL - (int(h) * 60 + int(m))
    if left < 30:
        raise ValueError(f"--at {at}: the task retries until 23:30 IST, so start it by 23:00")
    return {"Interval": "PT30M", "Duration": f"PT{left // 60}H{left % 60}M", "StopAtDurationEnd": "false"}


def task_xml(python_cmd: list[str], repo: PurePath, at: str = "16:30", *, user: str | None = None) -> str:
    """The task's XML (a str whose declaration says UTF-16, the encoding install writes it in). python_cmd: the argv that starts
    Python in the portfolio environment (python_cmd()); the task appends -m portfolio sync --scheduled and runs it in repo. at:
    HH:MM IST of the daily trigger, repeated every 30 minutes until 23:30 (and a second daily trigger at LAST_CALL). user: the
    principal (DOMAIN\\user; None leaves it to schtasks, which registers the caller)."""
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at):
        raise ValueError(f"at must be HH:MM (24-hour, IST), got {at!r}")
    if not python_cmd:
        raise ValueError("python_cmd is empty")
    ET.register_namespace("", NS)
    task = ET.Element(f"{{{NS}}}Task", {"version": "1.2"})
    info = _sub(task, "RegistrationInfo")
    every = repeat(at)
    h, _, m = every["Duration"].removeprefix("PT").removesuffix("M").partition("H")  # PT7H or PT6H30M
    span = f"{h} hours" + (f" {m} minutes" if m and int(m) else "")
    what = f"at {at} IST and every 30 minutes for {span}, at {LAST_CALL}, at start-up and at log-on"
    _sub(info, "Description", f"Portfolio daily sync with Angel One (python -m portfolio sync): {what}; each run catches up.")
    triggers = _sub(task, "Triggers")
    daily = _sub(triggers, "CalendarTrigger")
    repetition = _sub(daily, "Repetition")  # first: the order Task Scheduler exports a CalendarTrigger in
    for key, value in every.items():
        _sub(repetition, key, value)
    _sub(daily, "StartBoundary", f"{FIRST_DAY.isoformat()}T{at}:00+05:30")
    _sub(daily, "Enabled", "true")
    _sub(_sub(daily, "ScheduleByDay"), "DaysInterval", "1")
    last = _sub(triggers, "CalendarTrigger")  # after the commodity close, past the half-hourly retries
    _sub(last, "StartBoundary", f"{FIRST_DAY.isoformat()}T{LAST_CALL}:00+05:30")
    _sub(last, "Enabled", "true")
    _sub(_sub(last, "ScheduleByDay"), "DaysInterval", "1")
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
    _sub(exe, "Arguments", subprocess.list2cmdline([*python_cmd[1:], *COMMAND]))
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


def install(xml: str, runner: Runner | None = None, *, on_windows: bool | None = None) -> int:
    """schtasks /Create /TN "Portfolio Sync" /XML <a UTF-16 copy of xml> /F (replaces a task of that name). 0 when created."""
    if not (windows() if on_windows is None else on_windows):
        return _off_windows("schedule --install", xml)
    runner = runner or run_schtasks
    fd, name = tempfile.mkstemp(suffix=".xml", prefix="portfolio-task-")
    path = Path(name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(xml.encode("utf-16"))  # little-endian with its byte order mark on Windows
        code = _report(runner(["schtasks", "/Create", "/TN", TASK_NAME, "/XML", str(path), "/F"]))
    finally:
        path.unlink(missing_ok=True)
    if code:
        print(f"The task was not created. If schtasks said access is denied: {ADMIN_HINT}.", file=sys.stderr)
    return code


def show(runner: Runner | None = None, *, on_windows: bool | None = None, xml: str | None = None) -> int:
    """schtasks /Query /TN "Portfolio Sync" /V /FO LIST. Off Windows: prints xml (the task install would create) and returns 1."""
    if not (windows() if on_windows is None else on_windows):
        return _off_windows("schedule --show", xml)
    return _report((runner or run_schtasks)(["schtasks", "/Query", "/TN", TASK_NAME, "/V", "/FO", "LIST"]))


def remove(runner: Runner | None = None, *, on_windows: bool | None = None) -> int:
    """schtasks /Delete /TN <task> /F."""
    if not (windows() if on_windows is None else on_windows):
        return _off_windows("schedule --remove")
    return _report((runner or run_schtasks)(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"]))
