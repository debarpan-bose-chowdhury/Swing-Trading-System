"""The writer lock: one writer at a time across processes, by a lock file made with O_CREAT | O_EXCL (no fcntl: Beast is Windows).

The file holds the writer's PID, host and start time as JSON. A lock left behind is reclaimed when its PID is dead on this host, or
when the file is older than stale_after_hours (the only test for a lock written by another host). Never os.kill(pid, 0) on Windows:
there it calls TerminateProcess and kills the process; Windows asks OpenProcess and GetExitCodeProcess instead.
"""

import json
import logging
import os
import socket
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from marketdata.errors import Busy

LOCK_NAME = "writer.lock"
STILL_ACTIVE = 259
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
ERROR_ACCESS_DENIED = 5

log = logging.getLogger("marketdata.storage")


def _windows_alive(pid: int) -> bool:
    """True while pid is a running process (Windows only)."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ctypes.get_last_error() == ERROR_ACCESS_DENIED  # it exists but isn't ours to query; no such process otherwise
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True  # can't tell: leave it to the age rule
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def pid_alive(pid: int, *, platform: str | None = None, kill: Callable | None = None, probe: Callable[[int], bool] | None = None) -> bool:
    """True while pid runs on this host. platform defaults to sys.platform; kill (POSIX) and probe (Windows) are for tests."""
    if (platform or sys.platform) == "win32":
        return (probe or _windows_alive)(pid)
    try:
        (kill or os.kill)(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # it exists under another user
    except OSError:
        return True  # can't tell: leave it to the age rule
    return True


class WriterLock:
    """Context manager holding home/writer.lock; raises Busy when another live writer holds it."""

    def __init__(self, home: Path, stale_after_hours: float, *, alive: Callable[[int], bool] | None = None, clock: Callable[[], float] | None = None):
        self.path = Path(home) / LOCK_NAME
        self.stale_after_hours = stale_after_hours
        self._alive = alive
        self._clock = clock
        self._mine: dict | None = None

    def __enter__(self) -> "WriterLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        mine = {"pid": os.getpid(), "host": socket.gethostname(), "started": datetime.now(UTC).astimezone().isoformat(timespec="seconds")}
        for attempt in range(2):
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                held = self._read()
                why = self._stale(held) if attempt == 0 else None
                if why is None:
                    raise Busy(f"another writer holds {self.path}: {held or 'unreadable lock file'}") from None
                if self._read() == held:  # still the lock we judged stale, not one a racing writer just made
                    log.warning("Reclaiming the writer lock %s (%s): %s", self.path, why, held or "unreadable")
                    self.path.unlink(missing_ok=True)
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(mine, f)
            self._mine = mine
            return self
        raise Busy(f"another writer holds {self.path}")  # pragma: no cover - the second attempt either creates or raises above

    def __exit__(self, *exc) -> None:
        if self._mine is not None and self._read() == self._mine:  # not one another writer reclaimed from us after stale_after_hours
            self.path.unlink(missing_ok=True)
        self._mine = None

    def _read(self) -> dict | None:
        try:
            held = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return held if isinstance(held, dict) else None

    def _stale(self, held: dict | None) -> str | None:
        """Why the lock on file may be taken over, or None when it may not."""
        try:
            age = (self._clock or time.time)() - self.path.stat().st_mtime
        except FileNotFoundError:
            return "gone"
        if age > self.stale_after_hours * 3600:
            return f"older than {self.stale_after_hours} h"
        if held is None or held.get("host") != socket.gethostname() or not isinstance(held.get("pid"), int):
            return None  # unreadable, or another host's PID: only age reclaims
        if not (self._alive or pid_alive)(held["pid"]):
            return f"PID {held['pid']} is not running"
        return None
