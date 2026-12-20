"""The writer lock: one writer at a time across processes, by a lock file made with O_CREAT | O_EXCL (no fcntl: Beast is Windows).

It follows the repo's lock contract (CONVENTIONS §3), as app/fileio.py and hpo/core/store.py do; marketdata keeps its own copy
because it imports nothing from app (ADR marketdata-0005), and tests/hpo/test_fileio_contract.py runs the same cases against all
three. The file holds its owner's process id, flushed and fsynced when made. A lock written before the machine last started is
stale whatever it holds: no process that held it then still runs, so a live process id there is a reused one (a power cut during
an update, then a restart; on Windows ids are reused freely). Since the start, a lock whose process is alive is never taken over,
whatever its age; given staleAfterHours, a live lock older than that is named with its age in the Busy, as a run that may be stuck
(Task Scheduler's time limit ends a stuck scheduled run, and its lock is then stale). A lock whose process has ended, or that
holds this process's id without this process holding it, is stale. A lock holding no process id written since the start is busy
until removed by hand: a run may be writing it right now. Stale locks are taken over, with a warning naming the old holder; a lock
this process holds never is. The before-boot test reads the wall clock (with a minute of slack), so a forward time sync after the
start can make a running writer's lock read as older than the start (a known limit, CONVENTIONS §3); the writer then finds at
its next write (refresh) that the lock is no longer its own and stops with Busy.
A take-over runs under a guard file created exclusively (`<lock>.takeover`) that holds the taker's process id, and removes the
lock only if it still holds the text judged stale, so two runs meeting one stale lock can't both end up holding it. A guard left
behind is judged as a lock is: one written before the start, or whose process has ended, is removed with a warning; since the
start a live one, or one holding no process id, is busy.
What the lock file holds is only ever logged or raised as a checked int (a process id of at most ten digits), so a forged lock file
can't forge log lines. Never os.kill(pid, 0) on Windows: there it calls TerminateProcess and kills the process; Windows asks
OpenProcess and GetExitCodeProcess instead.
"""

import logging
import os
import random
import re
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from marketdata.errors import Busy

LOCK_NAME = "writer.lock"
GUARD_SUFFIX = ".takeover"
STILL_ACTIVE = 259
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
ERROR_ACCESS_DENIED = 5
_BOOT_SLACK_SECONDS = 60  # a lock this close to the start time is not called older than it (clock jitter)
_DIGITS = re.compile("[0-9]{1,10}")
_MAX_PID = 2**31 - 1
_NO_PID = "unknown (the file held no process id)"
_HELD: set[Path] = set()
_GUARD = threading.Lock()  # makes taking and releasing atomic within this process, across threads

_log = logging.getLogger(__name__)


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
            return True  # can't tell: a lock that may be live is never taken over
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def pid_alive(pid: int, *, platform: str | None = None, kill: Callable | None = None, probe: Callable[[int], bool] | None = None) -> bool:
    """True while pid runs on this machine. platform defaults to sys.platform; kill (POSIX) and probe (Windows) are for tests."""
    if (platform or sys.platform) == "win32":
        return (probe or _windows_alive)(pid)
    try:
        (kill or os.kill)(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # it exists under another user
    except OSError:
        return True  # can't tell: a lock that may be live is never taken over
    return True


@contextmanager
def exclusive_lock(path: Path, wait: float = 0.0, stale_after_hours: float | None = None, *, alive: Callable[[int], bool] | None = None) -> Iterator[None]:
    """Hold the lock file at path for the block; raises Busy when a running process holds it, or this process already does.
    With wait > 0 a busy lock is retried for up to wait seconds (not when this process holds it), and the last Busy is raised
    when the time runs out. stale_after_hours only words the Busy: a live lock older than that is named with its age (it is
    still not taken over). alive (a process id check) is for tests; None asks the operating system."""
    path = Path(path)
    _take(path, wait, stale_after_hours, alive)
    try:
        yield
    finally:
        _release(path)


class WriterLock:
    """Context manager holding home/writer.lock by exclusive_lock's rules; raises Busy when another live writer holds it. A long
    holder (the store's hold(), verify) calls refresh() to check the lock is still its own and to reset its age, so the age a Busy
    names is the time since the holder's last write."""

    def __init__(self, home: Path, stale_after_hours: float, *, alive: Callable[[int], bool] | None = None):
        self.path = Path(home) / LOCK_NAME
        self.stale_after_hours = stale_after_hours
        self._alive = alive
        self._taken = False

    def __enter__(self) -> "WriterLock":
        _take(self.path, 0.0, self.stale_after_hours, self._alive)
        self._taken = True
        return self

    def __exit__(self, *exc: object) -> None:
        if self._taken:
            self._taken = False
            _release(self.path)

    def held(self) -> bool:
        """Whether this lock is taken and the lock file still holds this process's id (nobody removed or replaced it)."""
        return self._taken and _holder(self.path) == os.getpid()

    def refresh(self) -> None:
        """Check the lock file still holds this lock (Busy if it was removed or another run took it over) and reset its age."""
        if not self.held():
            raise Busy(self._gone())
        try:
            os.utime(self.path)
        except FileNotFoundError:  # removed between held() and the touch
            raise Busy(self._gone()) from None

    def _gone(self) -> str:
        return f"the writer lock {self.path} is no longer this run's: it was removed, or another run took it over"


def _take(path: Path, wait: float, stale_after_hours: float | None, alive: Callable[[int], bool] | None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    key = path.resolve()
    deadline = time.monotonic() + wait
    while True:
        with _GUARD:
            try:
                _acquire(path, key, stale_after_hours, alive)
                return
            except Busy:
                left = deadline - time.monotonic()
                if left <= 0 or key in _HELD:
                    raise
        time.sleep(min(left, random.uniform(0.02, 0.1)))


def _release(path: Path) -> None:
    with _GUARD:
        _HELD.discard(path.resolve())
        if _holder(path) == os.getpid():  # never a lock another run took over
            with suppress(FileNotFoundError, PermissionError):
                path.unlink()


def _acquire(path: Path, key: Path, stale_after_hours: float | None, alive: Callable[[int], bool] | None) -> None:
    for _ in range(3):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            pass
        except PermissionError as error:
            raise Busy(f"{path} can't be created ({error}); another run may be holding or removing it") from None
        else:
            _HELD.add(key)
            try:
                _write_own_pid(fd)
            except BaseException:
                _HELD.discard(key)
                with suppress(OSError):
                    path.unlink()  # ours, created just above: never leave an empty lock behind
                raise
            return
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            continue
        except PermissionError as error:
            raise Busy(f"{path} can't be read ({error}); another run may be holding it") from None
        except UnicodeDecodeError:
            text = ""  # not text at all: it holds no process id
        holder = _pid(text)
        if holder == os.getpid() and key in _HELD:
            raise Busy(f"{path} is held by process {holder}{_age_note(path, stale_after_hours)}")
        if not _before_boot(path):  # written before the machine started: stale whatever it holds
            if holder is None:
                raise Busy(f"{path} holds no process id; remove it if no run is going")
            if holder != os.getpid() and _live(holder, alive):
                raise Busy(f"{path} is held by process {holder}{_age_note(path, stale_after_hours)}")
        _take_over(path, text, alive)
    raise Busy(f"{path} was taken by another run")


def _take_over(path: Path, text: str, alive: Callable[[int], bool] | None) -> None:
    """Remove the stale lock at path, read as text, if it still holds text: under the guard file, which holds this process's
    id, so no other run can take the lock between that check and the removal. A guard left behind is judged as a lock is (see
    _clear_guard); when it is stale it is removed instead and the caller tries again."""
    guard = path.with_name(path.name + GUARD_SUFFIX)
    try:
        fd = os.open(guard, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        _clear_guard(path, guard, alive)
        return
    except PermissionError as error:
        raise Busy(f"{guard} can't be created ({error}); another run may be taking {path} over") from None
    try:
        _write_own_pid(fd)
        if _read_text(path) != text:
            return  # a newer run took the lock since it was judged stale: it keeps it
        path.unlink()
    except FileNotFoundError:
        return
    except PermissionError as error:
        raise Busy(f"{path} can't be removed ({error}); another run may be holding it") from None
    finally:
        guard.unlink(missing_ok=True)
    _log.warning("took over stale lock %s of process %s", path, _holder_named(text))


def _clear_guard(path: Path, guard: Path, alive: Callable[[int], bool] | None) -> None:
    """Remove a take-over guard that a crash or a killed run left: one written before the last start, whatever it holds, or one
    whose process has ended. Since the start a live one is another run's take-over, and one holding no process id may be one
    being written, so both are busy."""
    # shortcut (as in app.fileio): read, then delete. Two runs that find the same dead guard at the same moment can both clear
    # it and both take the lock over; it needs a crash inside a take-over and then two runs starting together.
    try:
        text = _read_text(guard)
    except FileNotFoundError:
        return  # the other run's take-over has ended: try again
    except PermissionError as error:
        raise Busy(f"{guard} can't be read ({error}); another run may be taking {path} over") from None
    holder = _pid(text)
    if not _before_boot(guard):  # written before the machine started: stale whatever it holds
        if holder is None:
            raise Busy(f"{path} is being taken over by another run; remove {guard} if no run is going")
        if holder != os.getpid() and _live(holder, alive):  # this process takes over only under _GUARD: a guard with its id is not its own
            raise Busy(f"{path} is being taken over by process {holder}")
    guard.unlink(missing_ok=True)
    _log.warning("removed take-over guard %s of process %s", guard, _holder_named(text))


def _write_own_pid(fd: int) -> None:
    """Write this process's id to the file just created at fd, flushed and fsynced (a power cut must not leave it empty), and
    close it."""
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))
        f.flush()
        os.fsync(f.fileno())


def _read_text(path: Path) -> str:
    """The file's text; a file that isn't UTF-8 reads as holding no process id."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return ""


def _holder_named(text: str) -> str:
    """The process id a lock holds, or a fixed phrase when it holds none: never the file's text (log injection)."""
    holder = _pid(text)
    return str(holder) if holder is not None else _NO_PID


def _age_note(path: Path, stale_after_hours: float | None) -> str:
    if stale_after_hours is None:
        return ""
    with suppress(OSError):
        hours = (time.time() - path.stat().st_mtime) / 3600
        if hours > stale_after_hours:
            return f", for {hours:.1f} hours (more than staleAfterHours {stale_after_hours:g}): check that process"
    return ""


def _holder(path: Path) -> int | None:
    try:
        return _pid(_read_text(path))
    except OSError:
        return None


def _pid(text: str) -> int | None:
    text = text.strip()
    if not _DIGITS.fullmatch(text):
        return None
    pid = int(text)
    return pid if pid <= _MAX_PID else None


def _before_boot(path: Path) -> bool:
    boot = _boot_time()
    if boot is None:
        return False
    try:
        return path.stat().st_mtime < boot - _BOOT_SLACK_SECONDS
    except OSError:
        return False


def _boot_time() -> float | None:
    """When the machine last started, as a time.time() value; None where the standard library can't tell."""
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetTickCount64.restype = ctypes.c_ulonglong
        return time.time() - kernel32.GetTickCount64() / 1000
    return None


def _live(pid: int, alive: Callable[[int], bool] | None) -> bool:
    """Whether the process holding a lock runs: alive (a test's check) when given, else _running."""
    return alive(pid) if alive is not None else _running(pid)


def _running(pid: int) -> bool:
    return pid > 0 and pid_alive(pid)
