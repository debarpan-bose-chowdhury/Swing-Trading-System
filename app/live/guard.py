"""Runs the daily run in a process of its own, so a run whose process ends before the run did is never reported as done.

A strategy's code runs inside the daily run. Code that ends the process (os._exit(0), a crash of the interpreter, an exit handler)
can't be caught there: Task Scheduler saw exit 0, with no signal file, digest or message. So `python -m app.live.run` starts a second
Python (the work) and only waits for it. The work ends with FINISHED + its exit code, which it does only after the stage runner is
through; the parent takes FINISHED off again. Any other code means the work ended without finishing: the parent logs it, writes the
failed status, sends the digest and exits 1 (`--check` only says so). What was written stays, the day has no finished_<asOf>.json, and
the next run of the day does the rest.

The work never outlives the parent, or it would hold the run lock while the next try finds it busy: on Windows a job object ends it
with the parent, on Linux the kernel's parent-death signal does (elsewhere nothing: only a killed parent leaves it running).
"""

import ctypes
import logging
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from ctypes import wintypes
from typing import NoReturn

from app import stage
from app.cli import FAILED, OK, TABLE
from app.live.common import COMPONENT, Report, load_config, risk_dir

FINISHED = 100  # the work's exit code is this plus a code of app.cli.TABLE; no code Python or Windows ends a process with is in 100-103
WORK = (sys.executable, "-c", "from app.live import run; run.work()")
_KILL_ON_JOB_CLOSE, _EXTENDED_LIMITS, _PR_SET_PDEATHSIG = 0x2000, 9, 1

log = logging.getLogger(__name__)


def supervise(argv: Sequence[str] | None = None, work: Sequence[str] = WORK) -> int:
    """The exit code of `python -m app.live.run argv`, run by the command work (its arguments follow). A usage error or --help ends
    here, before a second process starts."""
    argv = list(sys.argv[1:] if argv is None else argv)
    args = stage.arguments(COMPONENT, "run", argv)
    began = time.time()
    code = _run([*work, *argv])
    if code - FINISHED in TABLE:
        return code - FINISHED
    ended = f"its process ended before the run did (exit code {code}), most likely by a strategy's code (os._exit or a crash)"
    if args.check:
        sys.stderr.write(f"run: check FAILED: {ended}\n")
        return FAILED
    report = Report("run", keep=("lastGoodAsOf",), error=f"the run did not finish: {ended}")
    report.lines.append(f"Written before it ended: {', '.join(_written(began)) or 'no signal file'}")
    report.lines.append("The last lines of the run's log say how far it got. The next run of the day does the rest")
    stage.report_failure(COMPONENT, "run", report)
    return FAILED


def finish(run: Callable[[], None]) -> NoReturn:
    """The work's side: run the stage, then exit with FINISHED + its code (see the module docstring)."""
    if sys.platform == "linux":
        ctypes.CDLL(None).prctl(_PR_SET_PDEATHSIG, signal.SIGKILL)
    try:
        run()
        code = OK
    except SystemExit as done:
        code = done.code or OK
    sys.exit(FINISHED + code)


def _run(command: list[str]) -> int:
    process = subprocess.Popen(command)
    job = _tie(process)  # noqa: F841 - Windows ends the work when this process, and so its handle, goes
    try:
        return process.wait()
    except KeyboardInterrupt:  # Ctrl-C reaches the work too: let it end first
        process.wait()
        raise


def _written(since: float) -> list[str]:
    """The signal files, and the day's finished mark, written since then, by their path in the risk folder."""
    risk = risk_dir(load_config("run"))
    files = [*risk.glob("**/signals/signals_????-??-??.json"), *risk.glob("signals/finished_*.json")]
    return sorted(p.relative_to(risk).as_posix() for p in files if p.stat().st_mtime >= since and not p.is_relative_to(risk / "backup"))


class _Limits(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION; only the flags are set."""

    _fields_ = [("times", ctypes.c_int64 * 2), ("flags", wintypes.DWORD), ("workingSet", ctypes.c_size_t * 2), ("active", wintypes.DWORD),
                ("affinity", ctypes.c_size_t), ("classes", wintypes.DWORD * 2), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]


def _tie(process: subprocess.Popen) -> int | None:
    """Windows: put process into a job that ends it when this process ends, however it ends; the job's handle, open until then. A
    job that can't be made is a warning: the run itself needs none."""
    if os.name != "nt":
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    limits = _Limits(flags=_KILL_ON_JOB_CLOSE)
    job = kernel32.CreateJobObjectW(None, None)
    if not (job and kernel32.SetInformationJobObject(job, _EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits))
            and kernel32.AssignProcessToJobObject(job, int(process._handle))):
        log.warning("the run's process is not tied to this one (Windows error %d): if this one is killed, end that one too", ctypes.get_last_error())
    return job
