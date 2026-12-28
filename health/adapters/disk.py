"""The free space of the drive a folder sits on (the machine tier), from the standard library's disk_usage and stat."""

import os
import shutil
from pathlib import Path

from health.core.ports import Volume


class LocalDisk:
    """Folders on this machine."""

    def volume(self, path: str) -> Volume | None:
        """The folder's drive: keyed by its device number, named by its drive letter (Windows) or mount point; None when missing."""
        p = Path(path)
        if not p.is_dir():
            return None
        p = p.resolve()
        return Volume(str(os.stat(p).st_dev), p.drive or str(_mount(p)), shutil.disk_usage(p).free)


def _mount(p: Path) -> Path:
    """The mount point above p: the highest parent on p's device."""
    dev = os.stat(p).st_dev
    while p.parent != p and os.stat(p.parent).st_dev == dev:
        p = p.parent
    return p
