"""A process that never outlives the one that started it: on Windows a job object ends it with its parent, on Linux the kernel's
parent-death signal does (elsewhere nothing: only a killed parent leaves it running). On Windows the job also caps the memory of the
process and all it starts (MEMORY_LIMIT), and the process can drop its own write rights (no_writes: a low integrity level, so it can
write no file of the run's, the record's or the risk manager's; it can still read them). Standard library only."""

import ctypes
import logging
import os
import signal
import subprocess
import sys
from ctypes import wintypes

_KILL_ON_JOB_CLOSE, _JOB_MEMORY, _EXTENDED_LIMITS, _PR_SET_PDEATHSIG = 0x2000, 0x200, 9, 1
# shortcut: Windows only (the job object); the container caps memory with its own limits, upgrade if strategies run elsewhere unbounded
MEMORY_LIMIT = 4 * 1024**3  # bytes a strategy's process and all it starts may commit: a day's panels are a few hundred MB
_LOW_INTEGRITY = "S-1-16-4096"  # the low mandatory level: no write to a file of the medium level, which every file of the user has
_TOKEN_QUERY, _TOKEN_ADJUST_DEFAULT, _TOKEN_INTEGRITY_LEVEL, _SE_GROUP_INTEGRITY = 0x8, 0x80, 25, 0x20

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
    """JOBOBJECT_EXTENDED_LIMIT_INFORMATION; only the flags and the job's memory limit (memory[1], JobMemoryLimit) are set."""

    _fields_ = [("times", ctypes.c_int64 * 2), ("flags", wintypes.DWORD), ("workingSet", ctypes.c_size_t * 2), ("active", wintypes.DWORD),
                ("affinity", ctypes.c_size_t), ("classes", wintypes.DWORD * 2), ("io", ctypes.c_uint64 * 6), ("memory", ctypes.c_size_t * 4)]


def tie(process: subprocess.Popen) -> int | None:
    """Windows: put process into a job that ends it when this process ends, however it ends, and every process it starts
    from then on, and that refuses them more than MEMORY_LIMIT in all; the job's handle, open until then or until end(). None
    elsewhere, and (with a warning) when no job can be made."""
    if os.name != "nt":
        return None
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    limits = _Limits(flags=_KILL_ON_JOB_CLOSE | _JOB_MEMORY)
    limits.memory[1] = MEMORY_LIMIT
    job = kernel32.CreateJobObjectW(None, None)
    if not (job and kernel32.SetInformationJobObject(job, _EXTENDED_LIMITS, ctypes.byref(limits), ctypes.sizeof(limits))
            and kernel32.AssignProcessToJobObject(job, int(process._handle))):
        log.warning("process %d is not tied to this one (Windows error %d): if this one is killed, end that one too", process.pid, ctypes.get_last_error())
    return job


class _SidAndAttributes(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


def no_writes() -> None:
    """The child's side, before it runs code it was not written with: Windows lowers this process's own integrity level to low, which
    no process can raise again, so it can no longer write any file or folder of the user (the run's, the record's, the risk manager's,
    the signals'); OSError naming the Windows error when that fails (the caller refuses to go on). Nothing elsewhere."""
    if os.name != "nt":
        return
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32.OpenProcessToken.argtypes = (wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE))
    advapi32.ConvertStringSidToSidW.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p))
    advapi32.GetLengthSid.argtypes = (ctypes.c_void_p,)
    advapi32.SetTokenInformation.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.LocalFree.argtypes = (ctypes.c_void_p,)
    token, sid = wintypes.HANDLE(), ctypes.c_void_p()
    if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), _TOKEN_QUERY | _TOKEN_ADJUST_DEFAULT, ctypes.byref(token)):
        raise OSError(f"cannot open this process's token (Windows error {ctypes.get_last_error()})")
    try:
        if not advapi32.ConvertStringSidToSidW(_LOW_INTEGRITY, ctypes.byref(sid)):
            raise OSError(f"cannot make the low integrity level's SID (Windows error {ctypes.get_last_error()})")
        label = _SidAndAttributes(sid.value, _SE_GROUP_INTEGRITY)  # TOKEN_MANDATORY_LABEL is this one field
        size = ctypes.sizeof(label) + advapi32.GetLengthSid(sid)
        if not advapi32.SetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, ctypes.byref(label), size):
            raise OSError(f"cannot lower this process to the low integrity level (Windows error {ctypes.get_last_error()})")
    finally:
        if sid.value:
            kernel32.LocalFree(sid)
        kernel32.CloseHandle(token)
