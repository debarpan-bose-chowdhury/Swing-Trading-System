"""A process that never outlives the one that started it: on Windows a job object ends it with its parent, on Linux the kernel's
parent-death signal does (elsewhere nothing: only a killed parent leaves it running). Standard library only."""

import ctypes
import logging
import os
import signal
import subprocess
import sys
from ctypes import wintypes

_KILL_ON_JOB_CLOSE, _EXTENDED_LIMITS, _PR_SET_PDEATHSIG = 0x2000, 9, 1

log = logging.getLogger(__name__)


def die_with_parent() -> None:
    """The child's side, called first thing: Linux ends this process when its parent goes."""
    if sys.platform == "linux":
        ctypes.CDLL(None).prctl(_PR_SET_PDEATHSIG, signal.SIGKILL)


def end(job: int | None) -> None:
    """Windows: end every process in the job of tie(). Nothing for None."""
    if job:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        kernel32.CloseHandle(job)


class _Limits(ctypes.Structure):
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION; only the flags are set."""

    _fields_ = [("times", ctypes.c_int64 * 2), ("flags", wintypes.DWORD), ("workingSet", ctypes.c_size_t * 2), ("active", wintypes.DWORD),
                ("affinity", ctypes.c_size_t), ("classes", wintypes.DWORD * 2), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]


def tie(process: subprocess.Popen) -> int | None:
    """Windows: put process into a job that ends it when this process ends, however it ends, and every process it starts
    from then on; the job's handle, open until then or until end(). None elsewhere, and (with a warning) when no job can be made."""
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
        log.warning("process %d is not tied to this one (Windows error %d): if this one is killed, end that one too", process.pid, ctypes.get_last_error())
    return job
