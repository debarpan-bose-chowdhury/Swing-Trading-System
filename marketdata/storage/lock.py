"""The writer lock: one writer at a time across processes, by a lock file that exists or not (no fcntl: Beast is Windows).

It follows the repo's lock contract (CONVENTIONS §3), as app/fileio.py and hpo/core/store.py do; marketdata keeps its own copy
because it imports nothing from app (ADR marketdata-0005), and tests/hpo/test_fileio_contract.py runs the same cases against all
three. The file holds its owner's process id from the moment it exists: the id is written and fsynced to a temporary file beside
it, which is then linked to the lock's name (renamed on Windows); both fail when the lock exists, as O_EXCL does. So a run killed
while taking the lock can't leave an empty one that blocks every write until a restart (QA, 23 Dec 2026); a kill at that moment
leaves at most a `.writer.lock.<pid>.<thread>.tmp` (or `.writer.lock.takeover.<pid>.<thread>.tmp`), which the next run to take the
lock removes; a disk that can't link refuses with PermissionError, read as Busy. A lock whose process is alive is never taken over, whatever its age or
the clock says; given staleAfterHours, a live lock older than that is named with its age in the Busy, as a run that may be stuck
(Task Scheduler's time limit ends a stuck scheduled run, and its lock is then stale). A lock whose process has ended, that holds
this process's id without this process holding it, or that holds no process id and was written before the machine last started (a
lock an older version left) is stale and is taken over, with a warning naming the old holder. A lock holding no process id written
since the start is busy until removed by hand: an older version or a person left it, and it can't be told from a live one. The
before-boot test reads the wall clock, which a time sync can step forward, so it never overrules a live process. A live process
that started after the lock was last written (more than two seconds after, for timestamp resolution) can't have written it: its id
was reused (a power cut during an update, then a restart; on Windows ids are reused freely), so that lock is stale too, with a
warning. The start time is Windows' creation time (GetProcessTimes), a stamp taken when the process started, so a clock step since
can't move it; where it can't be read (not Windows, no access, the process is gone) a live process stays busy. A holder's own lock
is never newer than its start, and refresh() never moves it back. A take-over runs under a guard file created exclusively
(`<lock>.takeover`) that holds the taker's process id, and removes the lock only if it still holds the text judged stale, so two
runs meeting one stale lock can't both end up holding it. A guard left behind is judged as a lock is: one whose process has ended
or whose process id was reused, or holding no process id and written before the start, is removed with a warning; a live one, or
one holding no process id written since the start, is busy. What the lock file holds is only ever logged or raised as a checked
int (a process id of at most ten digits), so a forged lock file can't forge log lines. Never os.kill(pid, 0) on Windows: there it
calls TerminateProcess and kills the process; Windows asks OpenProcess and GetExitCodeProcess instead.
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
_REUSE_SLACK_SECONDS = 2  # file and process times differ in resolution: a lock written this close to its holder's start is its own
_FILETIME_AT_EPOCH = 116444736000000000  # 1970-01-01 in 100 ns steps since 1601-01-01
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
            touched = max(time.time(), self.path.stat().st_mtime)  # never back: a clock stepped back must not date it before this run
            os.utime(self.path, (touched, touched))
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
            with suppress(PermissionError):
                _remove(path)


def _acquire(path: Path, key: Path, stale_after_hours: float | None, alive: Callable[[int], bool] | None) -> None:
    for _ in range(3):
        try:
            created = _create_holding_own_pid(path)
        except PermissionError as error:
            raise Busy(f"{path} can't be created ({error}); another run may be holding or removing it") from None
        if created:
            _HELD.add(key)
            _remove_dead_temps(path, alive)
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
        if holder is None:
            if not _before_boot(path):
                raise Busy(f"{path} holds no process id; remove it if no run is going")
        elif (key in _HELD) if holder == os.getpid() else (_live(holder, alive) and not _reused(holder, path)):
            raise Busy(f"{path} is held by process {holder}{_age_note(path, stale_after_hours)}")
        _take_over(path, text, alive)
    raise Busy(f"{path} was taken by another run")


def _take_over(path: Path, text: str, alive: Callable[[int], bool] | None) -> None:
    """Remove the stale lock at path, read as text, if it still holds text: under the guard file, which holds this process's
    id, so no other run can take the lock between that check and the removal. A guard left behind is judged as a lock is (see
    _clear_guard); when it is stale it is removed instead and the caller tries again."""
    guard = path.with_name(path.name + GUARD_SUFFIX)
    try:
        created = _create_holding_own_pid(guard)
    except PermissionError as error:
        raise Busy(f"{guard} can't be created ({error}); another run may be taking {path} over") from None
    if not created:
        _clear_guard(path, guard, alive)
        return
    try:
        if _read_text(path) != text:
            return  # a newer run took the lock since it was judged stale: it keeps it
        path.unlink()
    except FileNotFoundError:
        return
    except PermissionError as error:
        raise Busy(f"{path} can't be removed ({error}); another run may be holding it") from None
    finally:
        with suppress(PermissionError):
            _remove(guard)
    _log.warning("took over stale lock %s of process %s", path, _holder_named(text))


def _remove(path: Path) -> None:
    """Remove path, if it is there. Windows refuses while another run reads it, so it is tried for a second (PermissionError then)."""
    for left in range(50, -1, -1):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            if not left:
                raise
            time.sleep(0.02)


def _clear_guard(path: Path, guard: Path, alive: Callable[[int], bool] | None) -> None:
    """Remove a take-over guard that a crash or a killed run left: one whose process has ended or started after the guard was
    written (a reused id), or holding no process id and written before the last start. A live one is another run's take-over,
    and one holding no process id written since the start may be one being written, so both are busy."""
    # shortcut (as in app.fileio): read, then delete. Two runs that find the same dead guard at the same moment can both clear
    # it and both take the lock over; it needs a crash inside a take-over and then two runs starting together.
    try:
        text = _read_text(guard)
    except FileNotFoundError:
        return  # the other run's take-over has ended: try again
    except PermissionError as error:
        raise Busy(f"{guard} can't be read ({error}); another run may be taking {path} over") from None
    holder = _pid(text)
    if holder is None:
        if not _before_boot(guard):
            raise Busy(f"{path} is being taken over by another run; remove {guard} if no run is going")
    # this process takes over only under _GUARD: a guard with its id is not its own
    elif holder != os.getpid() and _live(holder, alive) and not _reused(holder, guard):
        raise Busy(f"{path} is being taken over by process {holder}")
    try:
        _remove(guard)
    except PermissionError as error:
        raise Busy(f"{guard} can't be removed ({error}); another run may be taking {path} over") from None
    _log.warning("removed take-over guard %s of process %s", guard, _holder_named(text))


def _create_holding_own_pid(path: Path) -> bool:
    """Create path holding this process's id in one step, so no crash or kill leaves it empty: the id is written to a
    temporary file next to it, which is then linked to path (renamed on Windows, where a rename never replaces a file).
    False when path exists. A kill before the link leaves only the temporary file (`.<name>.<pid>.<thread>.tmp`), which the
    next run to take the lock removes; on any other failure it is removed. As app.fileio's (the repo's lock contract)."""
    temp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        _write_own_pid(os.open(temp, os.O_CREAT | os.O_TRUNC | os.O_WRONLY))
        if os.name == "nt":
            os.rename(temp, path)
        else:
            os.link(temp, path)
    except FileExistsError:
        return False
    finally:
        with suppress(OSError):  # already gone after a rename
            temp.unlink()
    return True


def _remove_dead_temps(path: Path, alive: Callable[[int], bool] | None) -> None:
    """Remove the temp files that runs killed while taking the lock at path, or its take-over guard, left beside it: those
    named after a process that has ended. A live process's temp file is its attempt in progress and stays."""
    named = re.compile(re.escape(f".{path.name}") + r"(?:\.takeover)?\.([0-9]{1,10})\.[0-9]+\.tmp")
    for temp in path.parent.glob(f".{path.name}.*.tmp"):
        found = named.fullmatch(temp.name)
        if found and int(found[1]) != os.getpid() and not _live(int(found[1]), alive):
            with suppress(OSError):
                temp.unlink()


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


def _reused(pid: int, path: Path) -> bool:
    """Whether the live process pid started after path was last written: it can't have written it, so its id was reused. False
    when either time can't be read: a live process is then busy."""
    started = _started(pid)
    if started is None:
        return False
    try:
        if started <= path.stat().st_mtime + _REUSE_SLACK_SECONDS:
            return False
    except OSError:
        return False
    _log.warning("process %s started after %s was last written: its process id was reused", pid, path)
    return True


def _started(pid: int) -> float | None:
    """When process pid started, as a time.time() value, from the stamp Windows took then (GetProcessTimes), which a clock step
    since doesn't move; None where it can't be read. Elsewhere None: Linux keeps a start in ticks since the boot, and the boot
    time it is read against moves with every clock step, so a running holder's lock could read as older than it."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE, *(ctypes.POINTER(wintypes.FILETIME),) * 4)
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None  # gone, or not ours to query
    try:
        created, ended, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(ended), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        return ((created.dwHighDateTime << 32 | created.dwLowDateTime) - _FILETIME_AT_EPOCH) / 10_000_000
    finally:
        kernel32.CloseHandle(handle)


def _live(pid: int, alive: Callable[[int], bool] | None) -> bool:
    """Whether the process holding a lock runs: alive (a test's check) when given, else _running."""
    return alive(pid) if alive is not None else _running(pid)


def _running(pid: int) -> bool:
    return pid > 0 and pid_alive(pid)
