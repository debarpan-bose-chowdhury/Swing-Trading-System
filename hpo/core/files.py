"""Atomic writes (bytes, and text with LF line ends), and JSON reads that refuse a name given twice in one object. A write goes to a temp file in the same
folder, is flushed to disk and then moved over the target, so a reader sees the old file or the new one, never a part. On
Windows a reader that still has the target open makes the move fail for a moment, so a PermissionError is retried with a
short, growing pause before giving up. A JSON object that names a key twice would silently keep the last value, so
loads_unique refuses it."""

import json
import os
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

_REPLACE_TRIES = 10
_REPLACE_FIRST_PAUSE = 0.05
_REPLACE_LONGEST_PAUSE = 0.4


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
        _replace(temp, path)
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


def loads_unique(text: str | bytes) -> Any:
    """json.loads, raising DuplicateName for an object that names a key twice (at any depth)."""
    return json.loads(text, object_pairs_hook=_unique)


def _replace(temp: Path, path: Path) -> None:
    pause = _REPLACE_FIRST_PAUSE
    for attempt in range(1, _REPLACE_TRIES + 1):
        try:
            os.replace(temp, path)
            return
        except PermissionError as error:
            if attempt == _REPLACE_TRIES:
                raise PermissionError(f"{path} could not be replaced after {attempt} tries ({error})") from error
        time.sleep(pause)
        pause = min(pause * 2, _REPLACE_LONGEST_PAUSE)
