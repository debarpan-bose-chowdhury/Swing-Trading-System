"""Safe paths, the app's CSV and JSON writers, the tolerant state-file readers and the stages' run lock, over app.fileio (the one
atomic writer, read_json and exclusive_lock)."""

import json
import os
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any

import pandas as pd

from app import fileio
from app.core.home import VARIABLE


def safe_path(path: str | Path) -> Path:
    """Resolve path and require it to stay inside the working directory (the repository, /app in the container) or ENGINE_HOME (the
    Engine's own folder, app.core.home; only an absolute value counts: load_config refuses any other)."""
    base = os.path.realpath(os.getcwd())
    full = os.path.realpath(os.path.join(base, path))
    home = os.environ.get(VARIABLE, "")
    roots = [base, *([os.path.realpath(home)] if os.path.isabs(home) else [])]
    if not any(Path(full).is_relative_to(root) for root in roots):  # another drive too, where commonpath raises
        raise ValueError(f"path escapes the working directory and {VARIABLE}: {path}")
    return Path(full)


def write_csv(df: pd.DataFrame, path: Path, **kw) -> None:
    """Write df as CSV, without the index, atomically (app.fileio), to a path safe_path allows."""
    fileio.write_text_atomic(safe_path(path), df.to_csv(index=False, **kw))


def write_json(path: Path, obj) -> None:
    """Write obj as indented JSON, atomically (app.fileio), to a path safe_path allows."""
    fileio.write_text_atomic(safe_path(path), json.dumps(obj, indent=2))


def read_table(path: Path, cols: list[str]) -> pd.DataFrame:
    """A state CSV as text columns in `cols` order (a missing column is empty text); an empty frame of them when the file is missing."""
    if not path.exists():
        return pd.DataFrame(columns=cols, dtype=str)
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    return df.reindex(columns=cols, fill_value="")


def read_json_or_none(path: Path) -> Any:
    """The parsed file, None when it is missing or unreadable. Only for state files that may be either; configs and every other
    input use app.fileio.read_json."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def run_lock(cfg: dict, folder: str) -> AbstractContextManager[None]:
    """The run lock of the stages that write cfg["paths"][folder] (app.fileio.exclusive_lock): `<folder>/.lock`. Only the folder
    is resolved: Windows gives a file another run is creating or deleting right then as `\\\\?\\C:\\...`, which safe_path refused."""
    return fileio.exclusive_lock(safe_path(cfg["paths"][folder]) / ".lock", stale_after_hours=cfg["lock"]["staleAfterHours"])
