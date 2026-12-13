"""Atomic text writes: the text goes to a temp file in the same folder, is flushed to disk and then moved over the target,
so a reader sees the old file or the new one, never a part. On Windows a reader that still has the target open makes the
move fail for a moment, so a PermissionError is retried with a short, growing pause before giving up."""

import os
import time
from contextlib import suppress
from pathlib import Path

_REPLACE_TRIES = 10
_REPLACE_FIRST_PAUSE = 0.05
_REPLACE_LONGEST_PAUSE = 0.4


def write_text_atomic(path: Path, text: str, encoding: str = "utf-8") -> Path:
    """Write text to path with LF line ends, atomically; the temp file is removed on any failure."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    try:
        with open(temp, "w", encoding=encoding, newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        _replace(temp, path)
    except BaseException:
        with suppress(OSError):
            temp.unlink()
        raise
    return path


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
