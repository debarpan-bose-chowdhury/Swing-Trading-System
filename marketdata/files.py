"""File writes and JSON reads for the market data module: its copy of app/fileio.py's writer and reader (CONVENTIONS §3).

marketdata imports nothing from app/ (ADR marketdata-0005), so it keeps its own copy, as hpo/core does, and
tests/hpo/test_fileio_contract.py runs the same write cases against all three. Every file marketdata writes outside the DuckDB
store goes through here.

A write goes to a per-process temp file in the same folder, is flushed to disk and then moved over the target, so a reader sees
the old file or the new one, never a part. On Windows a reader that still has the target open makes the move fail for a moment,
so a PermissionError is retried with a short, growing pause, then refused as "<path> is open in another program"; the temp file
is removed on any failure. read_json names the file in every error and refuses a key named twice in one object. Imports only the
standard library.
"""

import json
import os
import time
from contextlib import suppress
from pathlib import Path

_REPLACE_TRIES = 10
_REPLACE_FIRST_PAUSE = 0.05
_REPLACE_LONGEST_PAUSE = 0.4


def write_bytes_atomic(path: Path, data: bytes) -> Path:
    """Write data to path atomically, making its folder; the temp file is removed on any failure."""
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


def replace(source: Path, target: Path) -> None:
    """os.replace(source, target), retrying a PermissionError (a sync client, indexer or antivirus that briefly holds it on
    Windows); then raises "<target> is open in another program"."""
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
