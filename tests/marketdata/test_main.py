"""python -m marketdata itself: a package missing from the environment is one line naming the cure, exit 1."""

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WITHOUT_DUCKDB = "import runpy, sys; sys.modules['duckdb'] = None; sys.argv[1:] = ['check']; runpy.run_module('marketdata', run_name='__main__')"


def test_a_missing_package_is_one_line_naming_uv_sync():
    """Merge-report intent 9 (require_parquet_engine's message): an environment without duckdb (no uv sync after a lock change)
    printed the interpreter's ModuleNotFoundError traceback, and Task Scheduler kept none of it."""
    done = subprocess.run([sys.executable, "-c", WITHOUT_DUCKDB], cwd=REPO, capture_output=True, text=True, timeout=120, check=False)
    assert done.returncode == 1, done.stderr
    assert done.stderr.strip() == "error: duckdb is not installed in this Python environment; run: uv sync --project marketdata"
    assert "Traceback" not in done.stdout + done.stderr
