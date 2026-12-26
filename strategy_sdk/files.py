"""File writes for the SDK: its copy of app/fileio.py's atomic writer (CONVENTIONS §3). The SDK imports nothing from the rest of
the repository (it is standalone, ADR 0004), so it keeps its own copy, as marketdata/files.py, portfolio/files.py and hpo/core do,
and tests/hpo/test_fileio_contract.py runs the same write cases against every copy.

A write goes to a per-process temp file in the same folder, is flushed to disk and then moved over the target, so a reader sees
the old file or the new one, never a part. On Windows a reader that still has the target open (an indexer, antivirus or an
editor) makes the move fail for a moment, so a PermissionError is retried with a short, growing pause, then refused as
"<path> is open in another program"; the temp file is removed on any failure. Imports only the standard library."""

import os
import time
from contextlib import suppress
from pathlib import Path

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
    """os.replace(source, target), retrying a PermissionError; then raises "<target> is open in another program"."""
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
