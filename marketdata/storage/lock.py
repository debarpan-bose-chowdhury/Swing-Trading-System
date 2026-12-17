"""The writer lock: one writer at a time across processes, by a lock file made with O_CREAT | O_EXCL (no fcntl: Beast is Windows).

The file holds the writer's PID, host and start time as JSON. A lock left behind is reclaimed when its PID is dead on this host, or
when the file is older than stale_after_hours (the only test for a lock written by another host); a long holder calls refresh() to
reset that age. Reclaiming happens under a second O_EXCL file, writer.lock.reclaim, holding its owner's token (only the owner
removes it; one left by a crash is reclaimed after 60 s), so two writers that both judge a lock stale can't both take it over.
The lock file is flushed and fsynced when made, and an unreadable one (a power cut between create and write leaves it empty) is
stale once older than those same 60 s: the evening's retries after a crash take it over instead of all reporting busy. What the
file holds is only ever logged or raised as its checked fields (an int PID, a host name of name characters, a parsed time), so a
forged lock file can't forge log lines.
Never os.kill(pid, 0) on Windows: there it calls TerminateProcess and kills the process; Windows asks OpenProcess and
GetExitCodeProcess instead.
"""

import json
import logging
import os
import re
import secrets
import socket
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from marketdata.errors import Busy

LOCK_NAME = "writer.lock"
GUARD_SUFFIX = ".reclaim"
GUARD_STALE_SECONDS = 60  # a reclaim guard older than this was left by a crash mid-reclaim
STILL_ACTIVE = 259
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
ERROR_ACCESS_DENIED = 5
_HOST = re.compile(r"[A-Za-z0-9._-]+")  # what describe() lets through of a lock file's host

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


def describe(held: dict | None, missing: str = "unreadable lock file") -> str:
    """The lock file's content for a log line or message, its fields checked: a PID only when an int, a host only in name
    characters (at most 64), a start time only when it parses. Nothing else of the file, and no CR or LF, gets through."""
    if held is None:
        return missing
    pid = held.get("pid")
    host = held.get("host")
    try:
        started = datetime.fromisoformat(held["started"]).isoformat() if isinstance(held.get("started"), str) else "?"
    except ValueError:
        started = "?"
    return ", ".join((
        f"PID {pid}" if isinstance(pid, int) and not isinstance(pid, bool) else "PID ?",
        f"host {host[:64]}" if isinstance(host, str) and _HOST.fullmatch(host[:64]) else "host ?",
        f"started {started}",
    ))


class WriterLock:
    """Context manager holding home/writer.lock; raises Busy when another live writer holds it. pause is a test hook, called inside the
    reclaim guard before the stale lock is re-read and removed."""

    def __init__(
        self,
        home: Path,
        stale_after_hours: float,
        *,
        alive: Callable[[int], bool] | None = None,
        clock: Callable[[], float] | None = None,
        pause: Callable[[], None] | None = None,
    ):
        self.path = Path(home) / LOCK_NAME
        self.guard = self.path.with_name(LOCK_NAME + GUARD_SUFFIX)
        self.stale_after_hours = stale_after_hours
        self._alive = alive
        self._clock = clock
        self._pause = pause
        self._mine: dict | None = None

    def __enter__(self) -> "WriterLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        mine = {"pid": os.getpid(), "host": socket.gethostname(), "started": datetime.now(UTC).astimezone().isoformat(timespec="seconds")}
        try:
            self._create(mine)
        except FileExistsError:
            held = self._read()
            if self._stale(held) is None:
                raise Busy(f"another writer holds {self.path}: {describe(held)}") from None
            self._reclaim(held, mine)
        self._mine = mine
        return self

    def __exit__(self, *exc) -> None:
        if self.held():  # not one another writer reclaimed from us after stale_after_hours
            self.path.unlink(missing_ok=True)
        self._mine = None

    def held(self) -> bool:
        """Whether this lock is taken and the lock file still holds it (no other writer reclaimed it)."""
        return self._mine is not None and self._read() == self._mine

    def refresh(self) -> None:
        """Check the lock file still holds this lock (Busy if another writer reclaimed it) and reset its age to now."""
        held = self._read()
        if self._mine is None or held != self._mine:
            raise Busy(f"the writer lock {self.path} was reclaimed by another writer: {describe(held, 'gone or unreadable')}")
        os.utime(self.path)

    def _create(self, mine: dict) -> None:
        fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(mine, f)
            f.flush()
            os.fsync(f.fileno())  # a power cut must not leave an empty lock behind

    def _reclaim(self, held: dict | None, mine: dict) -> None:
        """Take over the stale lock held, under the reclaim guard: re-read it, remove it and create ours, or raise Busy."""
        with self._guarded():
            if self._pause is not None:
                self._pause()
            now = self._read()
            why = self._stale(now)
            if now != held or why is None:  # a racing writer took it over first, or it came alive
                raise Busy(f"another writer holds {self.path}: {describe(now)}")
            pid = held.get("pid") if held else None
            holder = int(pid) if isinstance(pid, int) and not isinstance(pid, bool) else "unknown"
            # Only the path, a fixed reason and an int go into the log: nothing read from the file as text (log injection)
            log.warning("Reclaiming the writer lock %s (%s; held by PID %s)", self.path, why, holder)
            self.path.unlink(missing_ok=True)
            try:
                self._create(mine)
            except FileExistsError:  # a fresh writer created it between our unlink and create
                raise Busy(f"another writer holds {self.path}") from None

    @contextmanager
    def _guarded(self) -> Iterator[None]:
        """Hold the reclaim guard, a file holding our owner token: only its owner removes it. A guard older than
        GUARD_STALE_SECONDS is removed if it still holds the token it had when judged stale; after removing one, a guard found again
        means another reclaimer got in first (Busy)."""
        token = f"{os.getpid()}-{secrets.token_hex(8)}"
        removed = False
        for _ in range(3):
            try:
                fd = os.open(self.guard, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if removed:
                    raise Busy(f"another writer is reclaiming {self.path}") from None
                owner = self._guard_owner()
                try:
                    age = (self._clock or time.time)() - self.guard.stat().st_mtime
                except FileNotFoundError:
                    continue  # the other reclaimer just finished: try again
                if age <= GUARD_STALE_SECONDS or owner is None or self._guard_owner() != owner:  # fresh, or replaced while we looked
                    raise Busy(f"another writer is reclaiming {self.path}") from None
                log.warning("Removing the reclaim guard %s left %.0f s ago", self.guard, age)
                self.guard.unlink(missing_ok=True)
                removed = True
                continue
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(token)
            break
        else:
            raise Busy(f"another writer is reclaiming {self.path}")
        try:
            yield
        finally:
            if self._guard_owner() == token:  # never another reclaimer's guard
                self.guard.unlink(missing_ok=True)

    def _guard_owner(self) -> str | None:
        """The token in the reclaim guard, None when it is gone or unreadable."""
        try:
            return self.guard.read_text(encoding="utf-8")
        except OSError:
            return None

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
        if held is None:  # empty or cut short: a writer killed between create and write, unless it is writing right now
            return f"unreadable and older than {GUARD_STALE_SECONDS} s" if age > GUARD_STALE_SECONDS else None
        if held.get("host") != socket.gethostname() or not isinstance(held.get("pid"), int):
            return None  # another host's PID: only age reclaims
        if not (self._alive or pid_alive)(held["pid"]):
            return "its process is not running"
        return None
