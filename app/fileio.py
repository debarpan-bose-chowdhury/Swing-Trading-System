"""File writes, JSON reads and run locks for app, backtest and marketdata. Ported from hpo/core (files.py and the lock in
store.py), with the same function names; hpo/core keeps its own copy (ADR hpo-0007) and tests/hpo/test_fileio_contract.py
runs the same cases against both.

A write goes to a per-process temp file in the same folder, is flushed to disk and then moved over the target, so a reader
sees the old file or the new one, never a part. On Windows a reader that still has the target open makes the move fail for a
moment, so a PermissionError is retried with a short, growing pause, then refused as "<path> is open in another program"; the
temp file is removed on any failure. read_json names the file in every error and refuses a key named twice in one object.

The run lock is a file that holds its owner's process id from the moment it exists (written to a temp file, then linked to
the lock's name, which fails if the lock exists), so a run killed while taking it leaves no empty lock. A lock whose process
is alive is never taken over, whatever its age or the clock says; one whose process is gone, that holds this process's id
without this process holding it, or that holds no process id and was written before the machine last started (an old-format
lock) is stale and is taken over. The before-boot test reads the wall clock, which a time sync can step forward, so it never
overrules a live process. A live process that started after the lock was last written (more than two seconds after) can't
have written it: its id was reused (a power cut, then a restart), so that lock is stale too, with a warning. The start time is
Windows' creation time, a stamp taken when the process started that a clock step since can't move; where it can't be read (not
Windows, no access) a live process stays busy. A take-over runs under a guard file made the same way (`<lock>.takeover`) and
removes the lock only if it still holds the text judged stale, so two runs meeting one stale lock can't both end up holding
it; it logs a warning naming the old holder.
Imports only the standard library and app.cli (for Busy, defined once there)."""

import json
import logging
import os
import random
import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path

from app.cli import Busy

_REPLACE_TRIES = 10
_REPLACE_FIRST_PAUSE = 0.05
_REPLACE_LONGEST_PAUSE = 0.4
_BOOT_SLACK_SECONDS = 60  # a lock this close to the start time is not called older than it (clock jitter)
_WINDOWS_ACCESS_DENIED = 5
_WINDOWS_STILL_ACTIVE = 259
_WINDOWS_QUERY_LIMITED_INFORMATION = 0x1000
_REUSE_SLACK_SECONDS = 2  # file and process times differ in resolution: a lock written this close to its holder's start is its own
_FILETIME_AT_EPOCH = 116444736000000000  # 1970-01-01 in 100 ns steps since 1601-01-01
_DIGITS = re.compile("[0-9]{1,10}")
_MAX_PID = 2**31 - 1
_HELD: set[Path] = set()
_GUARD = threading.Lock()  # makes taking and releasing atomic within this process, across threads
_log = logging.getLogger(__name__)


def write_bytes_atomic(path: Path, data: bytes) -> Path:
    """Write data to path atomically; the temp file is removed on any failure."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with open(temp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        replace(temp, path)
    except BaseException:
        with suppress(OSError):
            temp.unlink()
        raise
    return path


def write_text_atomic(path: Path, text: str, encoding: str = "utf-8") -> Path:
    """Write text to path as written (LF line ends stay LF), atomically."""
    return write_bytes_atomic(path, text.encode(encoding))


class DuplicateName(ValueError):
    """A JSON object names a key twice; args[0] is the key."""


def _unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    data = {}
    for name, value in pairs:
        if name in data:
            raise DuplicateName(name)
        data[name] = value
    return data


def loads_unique(text: str | bytes) -> object:
    """json.loads, raising DuplicateName for an object that names a key twice (at any depth)."""
    return json.loads(text, object_pairs_hook=_unique)


def read_json(path: Path) -> object:
    """The parsed JSON file. Every error is one line that names the file: missing, a folder, unreadable, invalid JSON or a key
    named twice (`<path>: <key>: named twice in one object`)."""
    path = Path(path)
    if path.is_dir():  # open() on a folder says "Permission denied" on Windows
        raise IsADirectoryError(f"{path}: a folder, not a file")
    try:
        text = path.read_bytes()
    except FileNotFoundError:
        raise FileNotFoundError(f"{path}: no such file") from None
    except OSError as error:
        raise OSError(f"{path}: can't be read ({error.strerror or error})") from None
    return _parsed(path, text)


def read_json_inside(path: str | Path, here: str | Path, repo: str | Path) -> object:
    """read_json for a file named on the command line: refused (a ValueError naming it) unless it resolves inside here (the
    working directory) or repo (the repository); its other errors are read_json's."""
    full = os.path.realpath(path)
    here, repo = os.path.realpath(here), os.path.realpath(repo)
    if not (full.startswith(here + os.sep) or full.startswith(repo + os.sep)):
        raise ValueError(f"{path}: outside the working directory and the repository")
    if os.path.isdir(full):  # open() on a folder says "Permission denied" on Windows
        raise IsADirectoryError(f"{path}: a folder, not a file")
    try:
        with open(full, "rb") as f:
            text = f.read()
    except FileNotFoundError:
        raise FileNotFoundError(f"{path}: no such file") from None
    except OSError as error:
        raise OSError(f"{path}: can't be read ({error.strerror or error})") from None
    return _parsed(Path(path), text)


def _parsed(path: Path, text: bytes) -> object:
    try:
        return loads_unique(text)
    except DuplicateName as error:
        raise ValueError(f"{path}: {error.args[0]}: named twice in one object") from None
    except json.JSONDecodeError as error:
        raise ValueError(f"{path}: invalid JSON: {error.msg} (line {error.lineno} column {error.colno})") from None
    except RecursionError:
        raise ValueError(f"{path}: invalid JSON: nested too deeply") from None
    except UnicodeDecodeError as error:
        raise ValueError(f"{path}: not UTF-8 text ({error.reason})") from None


def replace(source: Path, target: Path) -> None:
    """os.replace(source, target), a file or a folder, retrying a PermissionError (a sync client, indexer or antivirus that
    briefly holds it on Windows); then raises "<target> is open in another program"."""
    pause = _REPLACE_FIRST_PAUSE
    for attempt in range(1, _REPLACE_TRIES + 1):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == _REPLACE_TRIES:
                raise PermissionError(f"{target} is open in another program") from None
        time.sleep(pause)
        pause = min(pause * 2, _REPLACE_LONGEST_PAUSE)


@contextmanager
def exclusive_lock(path: Path, wait: float = 0.0, stale_after_hours: float | None = None) -> Iterator[None]:
    """Hold the lock file at path for the block; raises Busy when a running process holds it, or this process already does.
    With wait > 0 a busy lock is retried for up to wait seconds (not when this process holds it), and the last Busy is raised
    when the time runs out. stale_after_hours only words the Busy: a live lock older than that is named with its age, as a
    process that may be stuck (it is still not taken over)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    key = path.resolve()
    deadline = time.monotonic() + wait
    while True:
        with _GUARD:
            try:
                _acquire(path, key, stale_after_hours)
                break
            except Busy:
                left = deadline - time.monotonic()
                if left <= 0 or key in _HELD:
                    raise
        time.sleep(min(left, random.uniform(0.02, 0.1)))
    try:
        yield
    finally:
        with _GUARD:
            _HELD.discard(key)
            if _holder(path) == os.getpid():
                with suppress(PermissionError):
                    _remove(path)


def _acquire(path: Path, key: Path, stale_after_hours: float | None) -> None:
    for _ in range(3):
        try:
            created = _create_holding_own_pid(path)
        except PermissionError as error:
            raise Busy(f"busy: {path} can't be created ({error}); another run may be holding or removing it") from None
        if created:
            _HELD.add(key)
            _remove_dead_temps(path)
            return
        try:
            text = _read_text(path)
        except FileNotFoundError:
            continue
        except PermissionError as error:
            raise Busy(f"busy: {path} can't be read ({error}); another run may be holding it") from None
        holder = _pid(text)
        if holder is None:
            if not _before_boot(path):
                raise Busy(f"busy: {path} holds no process id; remove it if no run is going")
        elif (key in _HELD) if holder == os.getpid() else (_running(holder) and not _reused(holder, path)):
            raise Busy(f"busy: {path} is held by process {holder}{_age_note(path, stale_after_hours)}")
        _take_over(path, text)
    raise Busy(f"busy: {path} was taken by another run")


def _take_over(path: Path, text: str) -> None:
    """Remove the stale lock at path, read as text, if it still holds text: under the guard file, which holds this process's
    id, so no other run can take the lock between that check and the removal. A guard left behind is judged as a lock is (see
    _clear_guard); when it is stale it is removed instead and the caller tries again."""
    guard = path.with_name(path.name + ".takeover")
    try:
        created = _create_holding_own_pid(guard)
    except PermissionError as error:
        raise Busy(f"busy: {guard} can't be created ({error}); another run may be taking {path} over") from None
    if not created:
        _clear_guard(path, guard)
        return
    try:
        if _read_text(path) != text:
            return  # a newer run took the lock since it was judged stale: it keeps it
        path.unlink()
    except FileNotFoundError:
        return
    except PermissionError as error:
        raise Busy(f"busy: {path} can't be removed ({error}); another run may be holding it") from None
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


def _clear_guard(path: Path, guard: Path) -> None:
    """Remove a take-over guard that a crash or a killed run left: one whose process has ended or started after the guard was
    written (a reused id), or holding no process id and written before the last boot. A live one is another run's take-over,
    and one holding no process id written since the boot was left by an older version or by hand, so both are busy."""
    # shortcut: read, then delete. Two runs that find the same dead guard at the same moment can both clear it and both
    # take the lock over; it needs a crash inside a take-over and then two runs starting together. Recorded in
    # doc/hpo/architecture.md section 11.
    try:
        text = _read_text(guard)
    except FileNotFoundError:
        return  # the other run's take-over has ended: try again
    except PermissionError as error:
        raise Busy(f"busy: {guard} can't be read ({error}); another run may be taking {path} over") from None
    holder = _pid(text)
    if holder is None:
        if not _before_boot(guard):
            raise Busy(f"busy: {path} is being taken over by another run; remove {guard} if no run is going")
    # this process takes over only under _GUARD: a guard with its id is not its own
    elif holder != os.getpid() and _running(holder) and not _reused(holder, guard):
        raise Busy(f"busy: {path} is being taken over by process {holder}")
    try:
        _remove(guard)
    except PermissionError as error:
        raise Busy(f"busy: {guard} can't be removed ({error}); another run may be taking {path} over") from None
    _log.warning("removed take-over guard %s of process %s", guard, _holder_named(text))


def _read_text(path: Path) -> str:
    """The file's text; a file that isn't UTF-8 reads as holding no process id."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return ""


def _write_own_pid(fd: int) -> None:
    """Write this process's id to the file just created at fd, flushed to disk, and close it."""
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))
        f.flush()
        os.fsync(f.fileno())


def _create_holding_own_pid(path: Path) -> bool:
    """Create path holding this process's id in one step, so no crash or kill leaves it empty: the id is written to a
    temporary file next to it, which is then linked to path (renamed on Windows, where a rename never replaces a file).
    False when path exists. A kill before the link leaves only the temporary file (`.<name>.<pid>.<thread>.tmp`), which
    the next run to take the lock removes."""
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


def _remove_dead_temps(path: Path) -> None:
    """Remove the temp files that runs killed while taking the lock at path, or its take-over guard, left beside it: those
    named after a process that has ended. A live process's temp file is its attempt in progress and stays."""
    named = re.compile(re.escape(f".{path.name}") + r"(?:\.takeover)?\.([0-9]{1,10})\.[0-9]+\.tmp")
    for temp in path.parent.glob(f".{path.name}.*.tmp"):
        found = named.fullmatch(temp.name)
        if found and int(found[1]) != os.getpid() and not _running(int(found[1])):
            with suppress(OSError):
                temp.unlink()


def _holder_named(text: str) -> str:
    """The process id a lock holds, or its text as written when it holds none (an old-format lock)."""
    holder = _pid(text)
    return str(holder) if holder is not None else repr(text.strip())


def _age_note(path: Path, stale_after_hours: float | None) -> str:
    if stale_after_hours is None:
        return ""
    with suppress(OSError):
        hours = (time.time() - path.stat().st_mtime) / 3600
        if hours > stale_after_hours:
            return f", for {hours:.1f} hours (more than staleAfterHours {stale_after_hours}): check that process"
    return ""


def _holder(path: Path) -> int | None:
    try:
        return _pid(_read_text(path))
    except (FileNotFoundError, PermissionError):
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
    handle = kernel32.OpenProcess(_WINDOWS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return None  # gone, or not ours to query
    try:
        created, ended, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not kernel32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(ended), ctypes.byref(kernel), ctypes.byref(user)):
            return None
        return ((created.dwHighDateTime << 32 | created.dwLowDateTime) - _FILETIME_AT_EPOCH) / 10_000_000
    finally:
        kernel32.CloseHandle(handle)


def _running(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        return _running_windows(pid)
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _running_windows(pid: int) -> bool:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel32.OpenProcess(_WINDOWS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ctypes.get_last_error() == _WINDOWS_ACCESS_DENIED
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == _WINDOWS_STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)
