"""The trial store, a study's one source of truth: trials.jsonl holds one line per event (a try asked, a try finished), each
appended and synced; returns/<number>.parquet holds a finished try's daily post-tax returns, written to a temp name and
moved into place. records() folds the events into one record per try. exclusive_lock is the run lock: a file created
exclusively that holds the owner's process id; a lock whose process is gone is taken over."""

import json
import math
import os
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from hpo.core.ports import TrialResult

STATUSES = ("ok", "failed", "infeasible")
_FINISH_KEYS = ("status", "value", "metrics", "trades", "tryKey", "lookbackSessions", "manifest", "error", "at")
_WINDOWS_ACCESS_DENIED = 5
_WINDOWS_STILL_ACTIVE = 259
_WINDOWS_QUERY_LIMITED_INFORMATION = 0x1000


class Busy(RuntimeError):
    """The lock is held by a running process (or holds no readable process id)."""


@contextmanager
def exclusive_lock(path: Path) -> Iterator[None]:
    """Hold the lock file at path for the block; raises Busy when another running process holds it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    _acquire(path)
    try:
        yield
    finally:
        if _holder(path) == os.getpid():
            path.unlink(missing_ok=True)


def _acquire(path: Path) -> None:
    for _ in range(3):
        try:
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                text = path.read_text(encoding="utf-8").strip()
            except FileNotFoundError:
                continue
            holder = int(text) if text.isdigit() else None
            if holder is None:
                raise Busy(f"busy: {path} holds no process id; remove it if no run is going") from None
            if _running(holder):
                raise Busy(f"busy: {path} is held by process {holder}") from None
            path.unlink(missing_ok=True)
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
            f.flush()
            os.fsync(f.fileno())
        return
    raise Busy(f"busy: {path} was taken by another run")


def _holder(path: Path) -> int | None:
    try:
        text = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    return int(text) if text.isdigit() else None


def _running(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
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

    def lock(self) -> AbstractContextManager[None]:
        return exclusive_lock(self.folder / ".lock")

    def asked(self, number: int, batch: int, params: dict, *, plateau: bool = False) -> None:
        self._append(_event("asked", number, batch=batch, params=params, plateau=plateau, status="asked"))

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

    def _write_returns(self, number: int, returns: pd.Series) -> None:
        self._returns.mkdir(parents=True, exist_ok=True)
        temp = self._returns / f"{number}.parquet.{os.getpid()}.tmp"
        with open(temp, "wb") as f:
            returns.rename("returns").to_frame().to_parquet(f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, self._returns / f"{number}.parquet")

    def _append(self, event: dict) -> None:
        self._append_line(_encode(event))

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
            data = f.read()
            if not data or data.endswith(b"\n"):
                return
            cut = data.rfind(b"\n") + 1
            try:
                json.loads(data[cut:])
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
