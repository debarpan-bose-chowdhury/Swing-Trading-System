"""The writer lock: one writer at a time, a lock left by a dead or long-gone run is reclaimed, and Windows never sees os.kill."""

import json
import logging
import os
import socket
import time

import pytest

from marketdata.errors import Busy
from marketdata.storage import lock as lock_mod
from marketdata.storage.lock import LOCK_NAME, WriterLock, pid_alive

HOST = socket.gethostname()


def plant(home, pid: int, host: str = HOST, age_hours: float = 0.0, text: str | None = None):
    """A lock file left by another run, its mtime age_hours in the past."""
    path = home / LOCK_NAME
    path.write_text(text if text is not None else json.dumps({"pid": pid, "host": host, "started": "2026-12-14T20:30:00+05:30"}), encoding="utf-8")
    then = time.time() - age_hours * 3600
    os.utime(path, (then, then))
    return path


def test_lock_busy_and_stale(tmp_path, caplog):
    with WriterLock(tmp_path, stale_after_hours=6):
        with pytest.raises(Busy):
            with WriterLock(tmp_path, stale_after_hours=6):
                pass
    assert not (tmp_path / LOCK_NAME).exists()

    plant(tmp_path, pid=424242)
    with caplog.at_level(logging.WARNING, logger="marketdata.storage"):
        with WriterLock(tmp_path, stale_after_hours=6, alive=lambda pid: False):
            held = json.loads((tmp_path / LOCK_NAME).read_text(encoding="utf-8"))
            assert held["pid"] == os.getpid() and held["host"] == HOST and held["started"]
    assert "424242" in caplog.text

    plant(tmp_path, pid=424242, age_hours=7)
    with WriterLock(tmp_path, stale_after_hours=6, alive=lambda pid: True):
        pass
    assert not (tmp_path / LOCK_NAME).exists()


def test_live_pid_on_this_host_is_busy(tmp_path):
    plant(tmp_path, pid=424242, age_hours=1)
    with pytest.raises(Busy, match="424242"):
        with WriterLock(tmp_path, stale_after_hours=6, alive=lambda pid: True):
            pass
    assert (tmp_path / LOCK_NAME).exists()


def test_other_host_reclaimed_only_by_age(tmp_path):
    seen = []
    plant(tmp_path, pid=424242, host="another-pc", age_hours=1)
    with pytest.raises(Busy):
        with WriterLock(tmp_path, stale_after_hours=6, alive=lambda pid: seen.append(pid) or False):
            pass
    assert seen == []  # another host's PID means nothing here
    plant(tmp_path, pid=424242, host="another-pc", age_hours=6.5)
    with WriterLock(tmp_path, stale_after_hours=6, alive=lambda pid: False):
        pass


def test_unreadable_lock_reclaimed_after_the_guard_age(tmp_path):
    plant(tmp_path, pid=0, text="")  # a writer may be between create and write right now
    with pytest.raises(Busy):
        with WriterLock(tmp_path, stale_after_hours=6, alive=lambda pid: False):
            pass
    plant(tmp_path, pid=0, text="", age_hours=2 / 60)  # a power cut between create and write, two minutes ago: not 6 h of busy retries
    with WriterLock(tmp_path, stale_after_hours=6, alive=lambda pid: True):
        pass
    plant(tmp_path, pid=0, text='{"pid": 4', age_hours=7)
    with WriterLock(tmp_path, stale_after_hours=6, alive=lambda pid: True):
        pass


def test_exit_leaves_a_lock_that_is_no_longer_ours(tmp_path):
    with WriterLock(tmp_path, stale_after_hours=6):
        plant(tmp_path, pid=424242)  # another run reclaimed ours (we ran past stale_after_hours)
    assert json.loads((tmp_path / LOCK_NAME).read_text(encoding="utf-8"))["pid"] == 424242


def test_lock_released_on_exception(tmp_path):
    with pytest.raises(RuntimeError):
        with WriterLock(tmp_path, stale_after_hours=6):
            raise RuntimeError("boom")
    assert not (tmp_path / LOCK_NAME).exists()


def test_pid_alive_posix_branch():
    def gone(pid, sig):
        raise ProcessLookupError

    def denied(pid, sig):
        raise PermissionError

    assert pid_alive(1, platform="linux", kill=gone) is False
    assert pid_alive(1, platform="linux", kill=denied) is True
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


def test_two_reclaimers_never_both_win(tmp_path):
    import threading

    plant(tmp_path, pid=424242)
    inside, go = threading.Event(), threading.Event()
    results = {}

    def pause():  # the first reclaimer stops inside the guard, after judging the lock stale and before re-reading and removing it
        inside.set()
        go.wait(5)

    def first():
        try:
            with WriterLock(tmp_path, stale_after_hours=6, alive=lambda pid: False, pause=pause):
                results["first"] = json.loads((tmp_path / LOCK_NAME).read_text(encoding="utf-8"))["pid"]
        except Busy:
            results["first"] = "busy"

    t = threading.Thread(target=first)
    t.start()
    assert inside.wait(5)
    with pytest.raises(Busy, match="reclaiming"):  # the second reclaimer meets the guard
        with WriterLock(tmp_path, stale_after_hours=6, alive=lambda pid: False):
            pass
    go.set()
    t.join(5)
    assert results == {"first": os.getpid()}
    assert not (tmp_path / LOCK_NAME).exists() and not (tmp_path / (LOCK_NAME + ".reclaim")).exists()


def test_a_reclaimer_that_lost_the_race_is_busy(tmp_path):
    plant(tmp_path, pid=424242)
    winner = []

    def pause():  # after we judged it stale, another writer reclaims first and holds the lock
        winner.append(plant(tmp_path, pid=os.getpid() + 1))

    with pytest.raises(Busy):
        with WriterLock(tmp_path, stale_after_hours=6, alive=lambda pid: pid == os.getpid() + 1, pause=pause):
            pass
    assert json.loads((tmp_path / LOCK_NAME).read_text(encoding="utf-8"))["pid"] == os.getpid() + 1


def test_reclaim_guard_left_by_a_crash_is_reclaimed_by_age(tmp_path):
    guard = tmp_path / (LOCK_NAME + ".reclaim")
    plant(tmp_path, pid=424242)
    guard.write_text("", encoding="utf-8")
    with pytest.raises(Busy, match="reclaiming"):
        with WriterLock(tmp_path, stale_after_hours=6, alive=lambda pid: False):
            pass
    then = time.time() - 120
    os.utime(guard, (then, then))
    with WriterLock(tmp_path, stale_after_hours=6, alive=lambda pid: False):
        pass
    assert not guard.exists()


def test_refresh_checks_ownership_and_resets_age(tmp_path):
    with WriterLock(tmp_path, stale_after_hours=6) as lock:
        then = time.time() - 3600
        os.utime(lock.path, (then, then))
        lock.refresh()
        assert time.time() - lock.path.stat().st_mtime < 60
        plant(tmp_path, pid=424242)
        with pytest.raises(Busy, match="reclaimed"):
            lock.refresh()


def test_a_reclaimer_never_removes_a_guard_it_does_not_own(tmp_path):
    guard = tmp_path / (LOCK_NAME + ".reclaim")
    plant(tmp_path, pid=424242)

    def pause():  # while we hold the guard, another reclaimer judged it stale and replaced it with its own
        guard.write_text("another-reclaimer", encoding="utf-8")

    with WriterLock(tmp_path, stale_after_hours=6, alive=lambda pid: False, pause=pause):
        pass
    assert guard.read_text(encoding="utf-8") == "another-reclaimer"


def test_a_stale_guard_replaced_while_judged_is_not_removed(tmp_path):
    guard = tmp_path / (LOCK_NAME + ".reclaim")
    plant(tmp_path, pid=424242)
    guard.write_text("crashed-reclaimer", encoding="utf-8")
    calls = []

    def clock():  # the second reading is the guard's age: it looks stale, and meanwhile another reclaimer has replaced it
        calls.append(1)
        if len(calls) == 2:
            guard.write_text("another-reclaimer", encoding="utf-8")
            return time.time() + 3600
        return time.time()

    with pytest.raises(Busy, match="reclaiming"):
        with WriterLock(tmp_path, stale_after_hours=6, alive=lambda pid: False, clock=clock):
            pass
    assert guard.read_text(encoding="utf-8") == "another-reclaimer"
    assert json.loads((tmp_path / LOCK_NAME).read_text(encoding="utf-8"))["pid"] == 424242


def test_lock_file_is_fsynced_when_made(tmp_path, monkeypatch):
    synced = []
    real = os.fsync
    monkeypatch.setattr(lock_mod.os, "fsync", lambda fd: synced.append(fd) or real(fd))
    with WriterLock(tmp_path, stale_after_hours=6):
        assert synced  # a power cut right after must not leave an empty lock


def test_lock_file_content_is_logged_only_as_checked_fields(tmp_path, caplog):
    forged = {"pid": 424242, "host": "pc\n2026-12-14 WARNING forged line", "started": "2026-12-14T20:30:00+05:30\r\nforged", "x": "\n"}
    plant(tmp_path, pid=0, text=json.dumps(forged))
    with pytest.raises(Busy) as busy:  # another host's fresh lock
        with WriterLock(tmp_path, stale_after_hours=6):
            pass
    assert str(busy.value).endswith(": PID 424242, host ?, started ?")
    plant(tmp_path, pid=0, text=json.dumps(forged), age_hours=7)
    with caplog.at_level(logging.WARNING, logger="marketdata.storage"):
        with WriterLock(tmp_path, stale_after_hours=6):
            pass
    assert "\n" not in caplog.text.strip() and "\r" not in caplog.text and "forged" not in caplog.text
    assert "held by PID 424242)" in caplog.text  # only the int PID is logged, never the file's text
    assert lock_mod.describe({"pid": 7, "host": "BEAST", "started": "2026-12-14T20:30:00+05:30"}) == (
        "PID 7, host BEAST, started 2026-12-14T20:30:00+05:30"
    )
    assert lock_mod.describe({"pid": True, "host": 3}) == "PID ?, host ?, started ?"
