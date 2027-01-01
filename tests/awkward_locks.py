"""Files a lock must get past, checked by each layer on its own copy of the lock (tests/hpo/test_fileio_contract.py holds the full set)."""

import os
from pathlib import Path

import pytest

from tests.pids import dead_pid


def check_awkward_lock_files(locks, busy: type[Exception], tmp_path: Path, monkeypatch) -> None:
    """A lock that is no text holds no process id; a take-over guard Windows won't remove yet is tried again, and busy in the end."""
    path, guard, real, refused = tmp_path / ".lock", tmp_path / ".lock.takeover", Path.unlink, []
    path.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(busy, match="holds no process id"), locks.exclusive_lock(path):
        pass

    def denied(times):
        def unlink(self, missing_ok=False):
            if self == guard and len(refused) < times:
                refused.append(self)
                raise PermissionError(13, "used by another process")
            real(self, missing_ok=missing_ok)

        refused.clear()
        for p in (path, guard):
            p.write_text(str(dead_pid()), encoding="utf-8")
        monkeypatch.setattr(Path, "unlink", unlink)

    monkeypatch.setattr(locks.time, "sleep", lambda seconds: None)
    denied(1000)
    with pytest.raises(busy, match=r"\.takeover can't be removed .*taking .*over"), locks.exclusive_lock(path):
        pass
    assert path.exists() and guard.exists()
    denied(3)
    with locks.exclusive_lock(path):
        assert path.read_text(encoding="utf-8") == str(os.getpid())
    assert len(refused) == 3 and list(tmp_path.iterdir()) == []
