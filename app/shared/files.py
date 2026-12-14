"""Safe paths, atomic writes and small file readers."""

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


def newest_dated(folder: str | Path, prefix: str, on_or_before: str | None = None) -> tuple[str, Path] | None:
    """(date, path) of the newest `{prefix}_{YYYY-MM-DD}.csv` in folder dated on or before the date (any date when None)."""
    files = sorted((f.stem.rsplit("_", 1)[1], f) for f in Path(folder).glob(f"{prefix}_*.csv"))
    files = [x for x in files if on_or_before is None or x[0] <= on_or_before]
    return files[-1] if files else None


def read_symbols(path: Path) -> list[str]:
    """Sorted unique non-empty Symbol column of a bucket file."""
    return sorted(set(pd.read_csv(path, dtype=str, keep_default_na=False)["Symbol"]) - {""})
