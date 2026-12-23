"""The writer lock as the store uses it (WriterLock over <home>/writer.lock), and what marketdata adds to the repo's lock contract:
a live holder is never taken over, only checked fields are logged, the file is fsynced, and Windows never sees os.kill. The
contract's own cases (take-over, guard, before-boot, age wording) run against this module in tests/hpo/test_fileio_contract.py."""

import json
import logging
import os
import time
from pathlib import Path

import pytest

from marketdata.errors import Busy
from marketdata.storage import lock as lock_mod
from marketdata.storage.lock import LOCK_NAME, WriterLock, pid_alive

OLD_FORMAT = {"pid": 424242, "host": "BEAST", "started": "2026-12-14T20:30:00+05:30"}  # what versions before 20 Dec 2026 wrote


def plant(home, text: str, age_hours: float = 0.0):
    """A lock file left by another run, its mtime age_hours in the past."""
    path = home / LOCK_NAME
    path.write_text(text, encoding="utf-8")
    then = time.time() - age_hours * 3600
    os.utime(path, (then, then))
    return path


def test_one_writer_at_a_time_and_the_lock_holds_the_process_id(tmp_path):
    with WriterLock(tmp_path, stale_after_hours=6):
        assert (tmp_path / LOCK_NAME).read_text(encoding="utf-8") == str(os.getpid())
        with pytest.raises(Busy, match=f"is held by process {os.getpid()}"):
            with WriterLock(tmp_path, stale_after_hours=6):
                pass
    assert not (tmp_path / LOCK_NAME).exists()


def test_a_live_writer_is_never_taken_over_and_an_old_one_is_named_with_its_age(tmp_path, monkeypatch):
    """Before 20 Dec 2026 a lock older than staleAfterHours was taken over even from a live writer; now it is busy and the
    message names the age, as a run that may be stuck."""
    monkeypatch.setattr(lock_mod, "_boot_time", lambda: time.time() - 30 * 86400)
    monkeypatch.setattr(lock_mod, "_started", lambda pid: time.time() - 30 * 86400)  # started before its lock was written
    plant(tmp_path, "424242", age_hours=7)
    with pytest.raises(Busy, match=r"held by process 424242, for 7.0 hours \(more than staleAfterHours 6\): check that process$"):
        with WriterLock(tmp_path, stale_after_hours=6.0, alive=lambda pid: True):
            pass
    assert (tmp_path / LOCK_NAME).read_text(encoding="utf-8") == "424242"
    plant(tmp_path, "424242", age_hours=1)
    with pytest.raises(Busy, match="held by process 424242$"):  # younger than staleAfterHours: no age
        with WriterLock(tmp_path, stale_after_hours=6, alive=lambda pid: True):
            pass


def test_a_dead_writers_lock_is_taken_over_whatever_its_age(tmp_path, caplog):
    plant(tmp_path, "424242")
    with caplog.at_level(logging.WARNING, logger=lock_mod.__name__):
        with WriterLock(tmp_path, stale_after_hours=6, alive=lambda pid: False):
            assert (tmp_path / LOCK_NAME).read_text(encoding="utf-8") == str(os.getpid())
    assert [r.getMessage() for r in caplog.records] == [f"took over stale lock {tmp_path / LOCK_NAME} of process 424242"]
    assert list(tmp_path.iterdir()) == []


def test_an_old_format_lock_is_busy_until_the_machine_restarts(tmp_path, monkeypatch, caplog):
    """A JSON lock from an older version holds no process id by the contract: busy while it may be a run writing since the
    machine started, taken over once it was written before that, and logged with a fixed phrase, never its text."""
    path = plant(tmp_path, json.dumps(OLD_FORMAT), age_hours=2)
    monkeypatch.setattr(lock_mod, "_boot_time", lambda: time.time() - 3 * 3600)
    with pytest.raises(Busy, match="holds no process id; remove it if no run is going$"):
        with WriterLock(tmp_path, stale_after_hours=6):
            pass
    monkeypatch.setattr(lock_mod, "_boot_time", lambda: time.time() - 3600)
    with caplog.at_level(logging.WARNING, logger=lock_mod.__name__), WriterLock(tmp_path, stale_after_hours=6):
        pass
    assert [r.getMessage() for r in caplog.records] == [f"took over stale lock {path} of process unknown (the file held no process id)"]


def test_lock_file_content_is_never_logged_or_raised_as_text(tmp_path, monkeypatch, caplog):
    forged = "pc\n2026-12-14 WARNING forged line\r\n" + json.dumps({"pid": 1, "x": "\n"})
    plant(tmp_path, forged, age_hours=2)
    monkeypatch.setattr(lock_mod, "_boot_time", lambda: time.time() - 3 * 3600)
    with pytest.raises(Busy) as busy:
        with WriterLock(tmp_path, stale_after_hours=6):
            pass
    assert "forged" not in str(busy.value) and "\n" not in str(busy.value)
    monkeypatch.setattr(lock_mod, "_boot_time", lambda: time.time() - 3600)
    with caplog.at_level(logging.WARNING, logger=lock_mod.__name__), WriterLock(tmp_path, stale_after_hours=6):
        pass
    assert caplog.records and "forged" not in caplog.text and "\r" not in caplog.text and caplog.text.count("\n") == 1


def test_a_lock_file_that_is_not_text_holds_no_process_id(tmp_path):
    (tmp_path / LOCK_NAME).write_bytes(b"\xff\xfe\x00")
    with pytest.raises(Busy, match="holds no process id"):
        with WriterLock(tmp_path, stale_after_hours=6):
            pass


def test_exit_leaves_a_lock_that_is_no_longer_ours(tmp_path):
    with WriterLock(tmp_path, stale_after_hours=6) as lock:
        plant(tmp_path, "424242")  # removed by hand and taken by another run
        assert not lock.held()
    assert (tmp_path / LOCK_NAME).read_text(encoding="utf-8") == "424242"


def test_lock_released_on_exception(tmp_path):
    with pytest.raises(RuntimeError):
        with WriterLock(tmp_path, stale_after_hours=6):
            raise RuntimeError("boom")
    assert not (tmp_path / LOCK_NAME).exists()


def test_refresh_checks_ownership_and_resets_age(tmp_path):
    with WriterLock(tmp_path, stale_after_hours=6) as lock:
        then = time.time() - 3600
        os.utime(lock.path, (then, then))
        lock.refresh()
        assert time.time() - lock.path.stat().st_mtime < 60
        plant(tmp_path, "424242")
        with pytest.raises(Busy, match="no longer this run's"):
            lock.refresh()


def test_refresh_never_dates_the_lock_back_so_a_writers_own_lock_never_reads_as_a_reused_id(tmp_path, monkeypatch):
    """Another run calls a live process that started after its lock was written a reused id; with the clock stepped back an
    hour, a plain touch would date the writer's lock before the writer's own start."""
    started = time.time() - 1
    monkeypatch.setattr(lock_mod, "_started", lambda pid: started)
    with WriterLock(tmp_path, stale_after_hours=6) as lock:
        written = lock.path.stat().st_mtime
        monkeypatch.setattr(lock_mod.time, "time", lambda: started - 3600)
        lock.refresh()
        assert lock.path.stat().st_mtime == written and not lock_mod._reused(os.getpid(), lock.path)
        monkeypatch.setattr(lock_mod.time, "time", lambda: written + 60)
        lock.refresh()
        assert lock.path.stat().st_mtime == written + 60


def test_refresh_is_busy_when_the_lock_goes_between_the_check_and_the_touch(tmp_path, monkeypatch):
    """A lock removed after held() said yes is no longer this run's: Busy, not an OSError counted as a failed step."""
    with WriterLock(tmp_path, stale_after_hours=6) as lock:
        real = os.utime

        def removed_first(path, *a, **kw):
            os.remove(path)
            return real(path, *a, **kw)

        monkeypatch.setattr(lock_mod.os, "utime", removed_first)
        with pytest.raises(Busy, match="no longer this run's"):
            lock.refresh()


def test_lock_file_is_fsynced_when_made(tmp_path, monkeypatch):
    synced = []
    real = os.fsync
    monkeypatch.setattr(lock_mod.os, "fsync", lambda fd: synced.append(fd) or real(fd))
    with WriterLock(tmp_path, stale_after_hours=6):
        assert synced  # a power cut right after must not leave an empty lock


def test_a_run_killed_while_taking_the_lock_leaves_no_empty_lock(tmp_path, monkeypatch):
    """QA (23 Dec 2026): a run killed between creating the lock and writing its id left an empty lock that blocked every write
    until a restart. The id is written to a temporary file that is then linked to the lock's name, so the lock never exists
    empty: here the run is interrupted at the link, and neither a lock nor the temporary file is left."""
    seen = []

    def killed(source, target):
        seen.append(Path(source).read_text(encoding="utf-8"))
        raise KeyboardInterrupt  # a kill: BaseException, as Task Scheduler's stop or a closed console would end it

    monkeypatch.setattr(lock_mod.os, "link", killed)
    with pytest.raises(KeyboardInterrupt), WriterLock(tmp_path, stale_after_hours=6):
        pass
    assert seen == [str(os.getpid())] and list(tmp_path.iterdir()) == []
    monkeypatch.undo()
    with WriterLock(tmp_path, stale_after_hours=6):  # the next run takes it at once
        assert sorted(p.name for p in tmp_path.iterdir()) == [LOCK_NAME]


@pytest.mark.parametrize("error", [OSError(18, "Invalid cross-device link"), NotImplementedError("no links"), PermissionError(1, "denied")])
def test_where_the_file_system_cant_link_the_lock_is_made_the_old_way(tmp_path, monkeypatch, error):
    def no_link(source, target):
        raise error

    monkeypatch.setattr(lock_mod.os, "link", no_link)
    with WriterLock(tmp_path, stale_after_hours=6):
        assert (tmp_path / LOCK_NAME).read_text(encoding="utf-8") == str(os.getpid())
        assert sorted(p.name for p in tmp_path.iterdir()) == [LOCK_NAME]
        with pytest.raises(Busy), WriterLock(tmp_path, stale_after_hours=6):
            pass
    assert list(tmp_path.iterdir()) == []


def test_a_lock_being_removed_is_busy_and_a_failed_write_leaves_no_file(tmp_path, monkeypatch):
    """On Windows a link to a lock that exists but is being removed, or held open, is refused with PermissionError: that is
    Busy. A write that fails (a full disk) leaves no temporary file behind."""
    plant(tmp_path, str(os.getpid() + 1))
    monkeypatch.setattr(lock_mod.os, "link", lambda source, target: (_ for _ in ()).throw(PermissionError(5, "Access is denied")))
    with pytest.raises(Busy, match="can't be created"), WriterLock(tmp_path, stale_after_hours=6):
        pass
    assert sorted(p.name for p in tmp_path.iterdir()) == [LOCK_NAME]
    monkeypatch.undo()
    (tmp_path / LOCK_NAME).unlink()
    monkeypatch.setattr(lock_mod.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    with pytest.raises(OSError, match="No space"), WriterLock(tmp_path, stale_after_hours=6):
        pass
    assert list(tmp_path.iterdir()) == []


def test_pid_alive_posix_branch():
    def gone(pid, sig):
        raise ProcessLookupError

    def denied(pid, sig):
        raise PermissionError

    def unknown(pid, sig):
        raise OSError("can't tell")

    assert pid_alive(1, platform="linux", kill=gone) is False
    assert pid_alive(1, platform="linux", kill=denied) is True
    assert pid_alive(1, platform="linux", kill=unknown) is True  # a lock that may be live is never taken over
    assert pid_alive(1, platform="linux", kill=lambda pid, sig: None) is True
    assert pid_alive(os.getpid()) is True


def test_pid_alive_never_calls_os_kill_on_windows(monkeypatch):
    def kill(pid, sig):
        raise AssertionError("os.kill on Windows terminates the process")

    monkeypatch.setattr(os, "kill", kill)
    probed = []
    assert pid_alive(77, platform="win32", probe=lambda pid: probed.append(pid) or True) is True
    assert pid_alive(78, platform="win32", probe=lambda pid: probed.append(pid) or False) is False
    monkeypatch.setattr(lock_mod, "_windows_alive", lambda pid: probed.append(pid) or True)
    assert pid_alive(79, platform="win32") is True  # the default probe on Windows is the OpenProcess one
    assert probed == [77, 78, 79]
