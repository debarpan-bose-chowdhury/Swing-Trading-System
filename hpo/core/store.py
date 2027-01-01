"""The trial store, a study's one source of truth: trials.jsonl holds one line per event (a try asked, a try finished), each
appended and synced, a batch's asked lines in one append; returns/<number>.parquet holds a finished try's daily post-tax
returns, written atomically (hpo.core.files); conditions.json holds the in-sample span and caps the tries are scored under,
written atomically. records() folds the events into one record per try. exclusive_lock
is the run lock: a file that holds the owner's process id from the moment it exists (linked from a temp file, so a run
killed while taking it leaves no empty lock); a lock whose process is gone, that holds this process's id without this process
holding it, or whose live process started after the lock was last written (more than two seconds after: a reused id after a
restart, read from Windows' creation time, which a clock step can't move; where that can't be read a live process stays busy),
is taken over, under a guard file made the same way (`<lock>.takeover`) and only if it still holds the text judged stale, with
a warning naming the old holder. Given a wait, it retries a busy lock until the wait runs out, except one this process already
holds."""

import io
import json
import logging
import math
import os
import random
import re
import threading
import time
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from hpo.core.files import write_bytes_atomic, write_text_atomic
from hpo.core.ports import TrialResult

STATUSES = ("ok", "failed", "infeasible")
_FINISH_KEYS = ("status", "value", "metrics", "trades", "tryKey", "lookbackSessions", "manifest", "error", "at")
_WINDOWS_ACCESS_DENIED = 5
_WINDOWS_STILL_ACTIVE = 259
_WINDOWS_QUERY_LIMITED_INFORMATION = 0x1000
_BOOT_SLACK_SECONDS = 60  # a lock this close to the start time is not called older than it (clock jitter)
_REUSE_SLACK_SECONDS = 2  # file and process times differ in resolution: a lock written this close to its holder's start is its own
_FILETIME_AT_EPOCH = 116444736000000000  # 1970-01-01 in 100 ns steps since 1601-01-01
_DIGITS = re.compile("[0-9]{1,10}")
_MAX_PID = 2**31 - 1
_HELD: set[Path] = set()
_GUARD = threading.Lock()  # makes taking and releasing atomic within this process, across threads
_log = logging.getLogger(__name__)


class Busy(RuntimeError):
    """The lock is held by a running process (or holds no readable process id)."""


@contextmanager
def exclusive_lock(path: Path, wait: float = 0.0) -> Iterator[None]:
    """Hold the lock file at path for the block; raises Busy when another running process holds it, or this process
    already does. With wait > 0 a busy lock is retried for up to wait seconds (not when this process holds it), and the
    last Busy is raised when the time runs out."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    key = path.resolve()
    deadline = time.monotonic() + wait
    while True:
        with _GUARD:
            try:
                _acquire(path, key)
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


def _acquire(path: Path, key: Path) -> None:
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
            raise Busy(f"busy: {path} is held by process {holder}")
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
    _log.warning("took over stale lock %s of process %s", path, _pid(text))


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
    written (a reused id), or holding no process id and written before the last boot. A live one is another run's take-over, and
    one holding no process id written since the boot was left by an older version or by hand, so both are busy."""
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
    _log.warning("removed take-over guard %s of process %s", guard, holder)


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


class TrialStore:
    """The tries of one study, kept in folder."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self._log = self.folder / "trials.jsonl"
        self._returns = self.folder / "returns"
        self._conditions = self.folder / "conditions.json"

    def lock(self) -> AbstractContextManager[None]:
        return exclusive_lock(self.folder / ".lock")

    def asked_batch(self, entries: list[tuple[int, dict]], *, batch: int, plateau: bool = False, want: int | None = None) -> None:
        """Log the start of a batch's tries, given as (number, params), in one append and one sync. Each line also carries
        want, the points the batch asked the sampler for, and size, how many it got, so a batch that came back short (the
        space is used up) can be told from one a crash cut off. Refuses the whole batch, writing nothing, when a number has
        already finished or appears twice; an empty batch writes nothing."""
        numbers = [number for number, _ in entries]
        repeated = sorted({number for number in numbers if numbers.count(number) > 1})
        if repeated:
            raise ValueError(f"asked twice in one batch: {', '.join(map(str, repeated))}")
        done = sorted(set(numbers) & self._finished_numbers())
        if done:
            raise ValueError(f"already finished: {', '.join(map(str, done))}; a finished try is not asked again")
        if not entries:
            return
        fields = {"batch": batch, "plateau": plateau, "status": "asked", "want": want, "size": len(entries)}
        self._append_line("".join(_encode(_event("asked", number, params=params, **fields)) for number, params in entries))

    def finished(self, number: int, status: str, value: float, result: TrialResult | None, error: str | None) -> None:
        """Log the end of a try. value and metric values that aren't finite are stored as None."""
        if status not in STATUSES:
            raise ValueError(f"try {number}: status {status!r} is not one of {STATUSES}")
        if status == "ok" and result is None:
            raise ValueError(f"try {number}: an ok try needs its result")
        fields = {"status": status, "value": _finite(value), "error": error}
        if result is not None:
            fields |= {
                "metrics": {key: _finite(metric) for key, metric in result.metrics.items()},
                "trades": int(result.trades),
                "tryKey": result.try_key,
                "lookbackSessions": int(result.lookback_sessions),
                "manifest": result.manifest,
            }
        line = _encode(_event("finished", number, **fields))
        if result is not None:
            self._write_returns(number, result.returns)
        self._append_line(line)

    def conditions(self) -> dict | None:
        """The conditions the study's tries are scored under, as recorded (None before any were)."""
        try:
            return json.loads(self._conditions.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None

    def set_conditions(self, conditions: dict) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        write_text_atomic(self._conditions, json.dumps(conditions, indent=2, sort_keys=True, allow_nan=False) + "\n")

    def records(self) -> list[dict]:
        """One record per try number in number order, carrying its latest event's status."""
        tries: dict[int, dict] = {}
        for event in self._events():
            number = event["number"]
            if event["event"] == "asked":
                tries[number] = {key: value for key, value in event.items() if key != "event"}
            else:
                record = tries.setdefault(number, {key: value for key, value in event.items() if key != "event"})
                record.update({key: event[key] for key in _FINISH_KEYS})
        return [tries[number] for number in sorted(tries)]

    def returns(self, number: int) -> pd.Series:
        """The try's daily post-tax returns, named by its number."""
        return pd.read_parquet(self._returns / f"{number}.parquet")["returns"].rename(number)

    def returns_matrix(self, numbers: list[int]) -> pd.DataFrame:
        """Dates x tries on the dates every try has, columns named by try number in the order given."""
        if not numbers:
            return pd.DataFrame()
        return pd.concat([self.returns(number) for number in numbers], axis=1, join="inner").sort_index()

    def _finished_numbers(self) -> set[int]:
        latest = {event["number"]: event["event"] for event in self._events()}
        return {number for number, event in latest.items() if event == "finished"}

    def _write_returns(self, number: int, returns: pd.Series) -> None:
        buffer = io.BytesIO()
        returns.rename("returns").to_frame().to_parquet(buffer)
        write_bytes_atomic(self._returns / f"{number}.parquet", buffer.getvalue())

    def _append_line(self, line: str) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        self._mend_tail()
        with open(self._log, "a", encoding="utf-8", newline="\n") as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())

    def _mend_tail(self) -> None:
        """Before an append: end a whole last line with its newline, or cut a torn one off, so the new line stands alone."""
        if not self._log.exists():
            return
        with open(self._log, "rb+") as f:
            end = f.seek(0, os.SEEK_END)
            if end == 0:
                return
            f.seek(end - 1)
            if f.read(1) == b"\n":
                return
            cut = _line_start(f, end)
            f.seek(cut)
            try:
                json.loads(f.read())
            except ValueError:
                f.truncate(cut)
            else:
                f.write(b"\n")
            f.flush()
            os.fsync(f.fileno())

    def _events(self) -> Iterator[dict]:
        try:
            text = self._log.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        lines = text.split("\n")
        for index, line in enumerate(lines):
            if not line.strip():
                continue
            try:
                yield json.loads(line)
            except ValueError:
                if index == len(lines) - 1:
                    return
                raise ValueError(f"{self._log} line {index + 1}: not JSON") from None


def _line_start(f, end: int, chunk: int = 65536) -> int:
    """The offset just past the last newline before end, or 0."""
    pos = end
    while pos > 0:
        start = max(0, pos - chunk)
        f.seek(start)
        found = f.read(pos - start).rfind(b"\n")
        if found >= 0:
            return start + found + 1
        pos = start
    return 0


def _event(kind: str, number: int, **fields) -> dict:
    event = {
        "event": kind,
        "number": number,
        "batch": None,
        "params": None,
        "plateau": False,
        "status": None,
        "value": None,
        "metrics": None,
        "trades": None,
        "tryKey": None,
        "lookbackSessions": None,
        "manifest": None,
        "error": None,
    }
    return event | fields | {"at": datetime.now(UTC).isoformat(timespec="seconds")}


def _encode(event: dict) -> str:
    return json.dumps(event, allow_nan=False, separators=(",", ":")) + "\n"


def _finite(value: float | None) -> float | None:
    if value is None:
        return None
    value = float(value)
    return value if math.isfinite(value) else None
