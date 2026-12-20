"""The trial store, a study's one source of truth: trials.jsonl holds one line per event (a try asked, a try finished), each
appended and synced, a batch's asked lines in one append; returns/<number>.parquet holds a finished try's daily post-tax
returns, written atomically (hpo.core.files); conditions.json holds the in-sample span and caps the tries are scored under,
written atomically. records() folds the events into one record per try. exclusive_lock
is the run lock: a file created exclusively that holds the owner's process id. A lock written before the machine last started
is stale whatever it holds (no process that held it then still runs: a live id there is a reused one); since the start, a lock
whose process is gone, or that holds this process's id without this process holding it, is stale, and a live one or one
holding no process id is busy. A stale lock is taken over, under a guard file created exclusively (`<lock>.takeover`) and only
if it still holds the text judged stale, with a warning naming the old holder; a lock this process holds never is. The
before-boot test reads the wall clock (a minute of slack), so a forward time sync after the start can make a running
holder's lock read as older than it (a known limit, CONVENTIONS section 3). Given a wait, it retries a busy lock until the
wait runs out, except one this process already holds."""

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
_BOOT_SLACK_SECONDS = 60  # a lock this close to the start time is not called older than it (clock jitter)
_WINDOWS_ACCESS_DENIED = 5
_WINDOWS_STILL_ACTIVE = 259
_WINDOWS_QUERY_LIMITED_INFORMATION = 0x1000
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
                with suppress(FileNotFoundError, PermissionError):
                    path.unlink()


def _acquire(path: Path, key: Path) -> None:
    for _ in range(3):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            pass
        except PermissionError as error:
            raise Busy(f"busy: {path} can't be created ({error}); another run may be holding or removing it") from None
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
            raise Busy(f"busy: {path} can't be read ({error}); another run may be holding it") from None
        holder = _pid(text)
        if holder == os.getpid() and key in _HELD:
            raise Busy(f"busy: {path} is held by process {holder}")
        if not _before_boot(path):  # written before the machine started: stale whatever it holds
            if holder is None:
                raise Busy(f"busy: {path} holds no process id; remove it if no run is going")
            if holder != os.getpid() and _running(holder):
                raise Busy(f"busy: {path} is held by process {holder}")
        _take_over(path, text)
    raise Busy(f"busy: {path} was taken by another run")


def _take_over(path: Path, text: str) -> None:
    """Remove the stale lock at path, read as text, if it still holds text: under the guard file, which holds this process's
    id, so no other run can take the lock between that check and the removal. A guard left behind is judged as a lock is (see
    _clear_guard); when it is stale it is removed instead and the caller tries again."""
    guard = path.with_name(path.name + ".takeover")
    try:
        fd = os.open(guard, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        _clear_guard(path, guard)
        return
    except PermissionError as error:
        raise Busy(f"busy: {guard} can't be created ({error}); another run may be taking {path} over") from None
    try:
        _write_own_pid(fd)
        if path.read_text(encoding="utf-8") != text:
            return  # a newer run took the lock since it was judged stale: it keeps it
        path.unlink()
    except FileNotFoundError:
        return
    except PermissionError as error:
        raise Busy(f"busy: {path} can't be removed ({error}); another run may be holding it") from None
    finally:
        guard.unlink(missing_ok=True)
    _log.warning("took over stale lock %s of process %s", path, _holder_named(text))


def _clear_guard(path: Path, guard: Path) -> None:
    """Remove a take-over guard that a crash or a killed run left: one written before the last boot, whatever it holds, or one
    whose process has ended. Since the boot a live one is another run's take-over, and one holding no process id may be one
    being written, so both are busy."""
    # shortcut: read, then delete. Two runs that find the same dead guard at the same moment can both clear it and both
    # take the lock over; it needs a crash inside a take-over and then two runs starting together. Recorded in
    # doc/hpo/architecture.md section 11.
    try:
        text = guard.read_text(encoding="utf-8")
    except FileNotFoundError:
        return  # the other run's take-over has ended: try again
    except PermissionError as error:
        raise Busy(f"busy: {guard} can't be read ({error}); another run may be taking {path} over") from None
    holder = _pid(text)
    if not _before_boot(guard):  # written before the machine started: stale whatever it holds
        if holder is None:
            raise Busy(f"busy: {path} is being taken over by another run; remove {guard} if no run is going")
        if holder != os.getpid() and _running(holder):  # this process takes over only under _GUARD: a guard with its id is not its own
            raise Busy(f"busy: {path} is being taken over by process {holder}")
    guard.unlink(missing_ok=True)
    _log.warning("removed take-over guard %s of process %s", guard, _holder_named(text))


def _write_own_pid(fd: int) -> None:
    """Write this process's id to the file just created at fd, flushed to disk, and close it."""
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))
        f.flush()
        os.fsync(f.fileno())


def _holder_named(text: str) -> str:
    """The process id a lock holds, or a fixed phrase when it holds none: never the file's text."""
    holder = _pid(text)
    return str(holder) if holder is not None else "unknown (the file held no process id)"


def _holder(path: Path) -> int | None:
    try:
        return _pid(path.read_text(encoding="utf-8"))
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
