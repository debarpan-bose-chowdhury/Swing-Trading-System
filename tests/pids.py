"""Process ids for lock tests: one whose process has ended."""

import subprocess
import sys


def dead_pid() -> int:
    """The id of a process that has already exited (a child that printed its own id)."""
    return int(subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True, check=True).stdout)
