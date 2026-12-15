"""Safe paths, atomic writes and a JSON reader."""

import json
import os
import time
from pathlib import Path

import pandas as pd

REPLACE_ATTEMPTS = 6


def safe_path(path: str | Path) -> Path:
    """Resolve path and require it to stay inside the working directory (/app in the container)."""
    base = os.path.realpath(os.getcwd())
    full = os.path.realpath(os.path.join(base, path))
    if os.path.commonpath([full, base]) != base:
        raise ValueError(f"path escapes the working directory: {path}")
    return Path(full)


def atomic(path: Path, write) -> None:
    """Write via write(tmp_path), then atomically rename over path."""
    path = safe_path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    write(tmp)
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            # Windows: a sync client (OneDrive), indexer or antivirus can briefly hold the destination open.
            if attempt == REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(0.1 * 2**attempt)


def write_csv(df: pd.DataFrame, path: Path, **kw) -> None:
    atomic(path, lambda tmp: df.to_csv(tmp, index=False, **kw))


def read_json(path: Path):
    """The parsed file, None when it is missing or unreadable."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
