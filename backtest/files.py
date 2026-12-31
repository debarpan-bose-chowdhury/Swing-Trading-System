"""The backtest's file writes and JSON reads: its own copy of the Engine's (app/fileio.py and app/files.py), as every
standalone layer keeps one (tests/hpo/test_fileio_contract.py runs the same cases against each). A write goes to a temp file in the
same folder, is flushed and moved over the target, so a reader sees the old file or the new one; on Windows a reader holding the target
makes the move fail for a moment, so it is retried, then refused as "<path> is open in another program". read_json names the file in
every error and refuses a key named twice in one object. Imports only the standard library and pandas."""

import json
import os
import time
from contextlib import suppress
from pathlib import Path

import pandas as pd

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


def safe_path(path: str | Path) -> Path:
    """Resolve path and require it to stay inside the working directory."""
    base = os.path.realpath(os.getcwd())
    full = os.path.realpath(os.path.join(base, path))
    if not Path(full).is_relative_to(base):  # another drive too, where commonpath raises
        raise ValueError(f"path escapes the working directory: {path}")
    return Path(full)


def write_csv(df: pd.DataFrame, path: Path, **kw) -> None:
    """Write df as CSV, without the index, atomically, to a path inside the working directory."""
    write_text_atomic(safe_path(path), df.to_csv(index=False, **kw))
