"""app/fileio.py and hpo/core (files.py, and the lock in store.py) are two copies of one behaviour (ADR hpo-0007 keeps hpo/core
free of repo code): the same cases run against both. App-only, and tested on app.fileio alone: a lock or a take-over guard
holding no process id and written before the machine last started is stale (a live process id is busy even so), a live lock
older than staleAfterHours is named with its age, read_json names the file, and a write the destination still refuses reads
"<path> is open in another program". This suite is the one environment that can
import both copies."""

import os
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import cli, fileio
from hpo.core import files as hpo_files
from hpo.core import store as hpo_store
from tests.pids import dead_pid

IMPLS = [
    pytest.param(SimpleNamespace(files=fileio, locks=fileio, Busy=cli.Busy), id="app.fileio"),
    pytest.param(SimpleNamespace(files=hpo_files, locks=hpo_store, Busy=hpo_store.Busy), id="hpo.core"),
]


@pytest.fixture(params=IMPLS)
def impl(request):
    return request.param


def test_text_is_written_whole_with_lf_line_ends(impl, tmp_path):
    path = tmp_path / "out" / "a.json"
    assert impl.files.write_text_atomic(path, "one\ntwo\n") == path
    assert path.read_bytes() == b"one\ntwo\n"
    assert sorted(p.name for p in path.parent.iterdir()) == ["a.json"]


def test_bytes_replace_an_existing_file(impl, tmp_path):
    path = tmp_path / "a.parquet"
    path.write_bytes(b"old")
    impl.files.write_bytes_atomic(path, b"PAR1\r\n\x00")
    assert path.read_bytes() == b"PAR1\r\n\x00"
    assert list(tmp_path.iterdir()) == [path]


def test_a_replace_refused_while_the_file_is_in_use_is_retried(impl, tmp_path, monkeypatch):
    path, real, failures, sleeps = tmp_path / "a.json", os.replace, [PermissionError("in use")] * 2, []

    def flaky(source, target):
        if failures:
            raise failures.pop()
        real(source, target)

    monkeypatch.setattr(impl.files.os, "replace", flaky)
    monkeypatch.setattr(impl.files.time, "sleep", sleeps.append)
    impl.files.write_text_atomic(path, "{}\n")
    assert (sleeps, path.read_text(encoding="utf-8")) == ([0.05, 0.1], "{}\n")
    assert list(tmp_path.iterdir()) == [path]


def test_a_replace_refused_for_good_names_the_path_and_leaves_no_temp(impl, tmp_path, monkeypatch):
    sleeps = []

    def denied(source, target):
        raise PermissionError("in use")

    monkeypatch.setattr(impl.files.os, "replace", denied)
    monkeypatch.setattr(impl.files.time, "sleep", sleeps.append)
    with pytest.raises(PermissionError, match="a.json"):
        impl.files.write_text_atomic(tmp_path / "a.json", "x")
    assert sleeps == [0.05, 0.1, 0.2, 0.4, 0.4, 0.4, 0.4, 0.4, 0.4]
    assert list(tmp_path.iterdir()) == []


def test_the_encoding_is_honoured(impl, tmp_path):
    path = tmp_path / "a.txt"
    impl.files.write_text_atomic(path, "new · ü")
    assert path.read_text(encoding="utf-8") == "new · ü"  # UTF-8 unless told otherwise
    with pytest.raises(UnicodeEncodeError):
        impl.files.write_text_atomic(path, "ü", encoding="ascii")
    assert list(tmp_path.iterdir()) == [path]


def test_other_errors_are_not_retried(impl, tmp_path, monkeypatch):
    sleeps = []

    def broken(source, target):
        raise OSError("disk gone")

    monkeypatch.setattr(impl.files.os, "replace", broken)
    monkeypatch.setattr(impl.files.time, "sleep", sleeps.append)
    with pytest.raises(OSError, match="disk gone"):
        impl.files.write_text_atomic(tmp_path / "a.txt", "x")
    assert (sleeps, list(tmp_path.iterdir())) == ([], [])


def test_a_key_named_twice_is_refused_at_any_depth(impl):
    assert impl.files.loads_unique('{"a": {"b": 1}, "c": [{"d": 2}]}') == {"a": {"b": 1}, "c": [{"d": 2}]}
    for text, name in (('{"a": 1, "a": 2}', "a"), ('{"x": [{"b": 1, "b": 1}]}', "b")):
        with pytest.raises(impl.files.DuplicateName) as raised:
            impl.files.loads_unique(text)
        assert raised.value.args == (name,)


def test_the_lock_is_exclusive_holds_the_process_id_and_is_released(impl, tmp_path):
    path = tmp_path / "sub" / ".lock"
    with impl.locks.exclusive_lock(path):
        assert path.read_text(encoding="utf-8") == str(os.getpid())
        with pytest.raises(impl.Busy, match=str(os.getpid())), impl.locks.exclusive_lock(path):
            pass
    assert not path.exists()


def test_a_lock_held_by_a_live_process_is_busy_and_kept(impl, tmp_path):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        path = tmp_path / ".lock"
        path.write_text(str(child.pid), encoding="utf-8")
        with pytest.raises(impl.Busy, match=f"held by process {child.pid}"), impl.locks.exclusive_lock(path):
            pass
        assert path.read_text(encoding="utf-8") == str(child.pid)
    finally:
        child.kill()
        child.wait()


@pytest.mark.parametrize("holder", ["dead", "this process, not holding it"])
def test_a_stale_lock_is_taken_over_with_a_warning_naming_the_old_holder(impl, tmp_path, holder, caplog):
    path, old = tmp_path / ".lock", dead_pid() if holder == "dead" else os.getpid()
    path.write_text(str(old), encoding="utf-8")
    with caplog.at_level("WARNING", logger=impl.locks.__name__), impl.locks.exclusive_lock(path):
        assert path.read_text(encoding="utf-8") == str(os.getpid())
    assert [(r.levelname, r.getMessage()) for r in caplog.records] == [("WARNING", f"took over stale lock {path} of process {old}")]
    assert list(tmp_path.iterdir()) == []  # no lock and no take-over guard left


CHILD = """import importlib, os, sys, time
from pathlib import Path
locks = importlib.import_module(sys.argv[1])
lock, held, release = map(Path, sys.argv[2:])
with locks.exclusive_lock(lock):
    held.write_text(str(os.getpid()))
    while not release.exists():
        time.sleep(0.02)
"""


def test_two_runs_meeting_one_stale_lock_never_both_hold_it(impl, tmp_path, monkeypatch):
    """B-1 (review round 5): B read a dead process's lock, another run took the lock over before B removed it, and B's unlink
    then removed that run's fresh lock, so both held it. B now removes the lock only if it still holds the text it judged."""
    path, held, release = tmp_path / ".lock", tmp_path / "held", tmp_path / "release"
    dead = dead_pid()
    path.write_text(str(dead), encoding="utf-8")
    real, other = impl.locks._running, []

    def running(pid):
        if pid == dead and not other:  # B has read the stale lock: the other run takes it over now
            env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
            other.append(subprocess.Popen([sys.executable, "-c", CHILD, impl.locks.__name__, str(path), str(held), str(release)], env=env))
            deadline = time.monotonic() + 30
            while not held.exists():
                assert other[0].poll() is None and time.monotonic() < deadline, "the other run never took the lock"
                time.sleep(0.02)
        return real(pid)

    monkeypatch.setattr(impl.locks, "_running", running)
    try:
        with pytest.raises(impl.Busy) as busy, impl.locks.exclusive_lock(path):
            pass
        pid = held.read_text()  # the child's own id: on Windows a venv's python.exe is a launcher with another id
        assert f"is held by process {pid}" in str(busy.value)
        assert path.read_text(encoding="utf-8") == pid
        assert other[0].poll() is None
    finally:
        release.write_text("1")
        for child in other:
            child.wait(timeout=30)
    assert other[0].returncode == 0
    assert not path.exists()


def test_a_take_over_guard_holding_no_process_id_is_busy_and_names_it(impl, tmp_path):
    """A guard holding no process id (one an older version, or a person, left) may be a live take-over: the stale lock then
    stays until the guard is removed."""
    path, guard = tmp_path / ".lock", tmp_path / ".lock.takeover"
    path.write_text(str(dead_pid()), encoding="utf-8")
    guard.touch()
    with pytest.raises(impl.Busy, match=re.escape(f"is being taken over by another run; remove {guard} if no run is going")):
        with impl.locks.exclusive_lock(path):
            pass
    assert sorted(p.name for p in tmp_path.iterdir()) == [".lock", ".lock.takeover"]


def test_the_take_over_guard_holds_the_taking_process_id(impl, tmp_path, monkeypatch):
    path, guard = tmp_path / ".lock", tmp_path / ".lock.takeover"
    path.write_text(str(dead_pid()), encoding="utf-8")
    real, seen = Path.read_text, []

    def spy(self, *args, **kwargs):
        if self == path and guard.exists():  # the take-over's re-read of the lock, under the guard
            seen.append(real(guard, encoding="utf-8"))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy)
    with impl.locks.exclusive_lock(path):
        pass
    assert seen == [str(os.getpid())]


def test_a_take_over_guard_of_an_ended_process_is_cleared_and_the_lock_taken_over(impl, tmp_path, caplog):
    """Round 6 (B): the guard held no process id, so a run killed inside its take-over (Task Scheduler's time limit) left a
    guard that gave that stage exit 2, and no mail, until someone removed it. It now holds the process id and is judged as a
    lock is: one whose process has ended is removed, with a warning."""
    path, guard, old = tmp_path / ".lock", tmp_path / ".lock.takeover", dead_pid()
    path.write_text(str(old), encoding="utf-8")
    guard.write_text(str(old), encoding="utf-8")
    with caplog.at_level("WARNING", logger=impl.locks.__name__), impl.locks.exclusive_lock(path):
        assert path.read_text(encoding="utf-8") == str(os.getpid())
    assert [r.getMessage() for r in caplog.records] == [f"removed take-over guard {guard} of process {old}",
                                                        f"took over stale lock {path} of process {old}"]
    assert list(tmp_path.iterdir()) == []


def test_a_take_over_guard_of_a_live_process_is_busy_naming_it_and_kept(impl, tmp_path):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        path, guard = tmp_path / ".lock", tmp_path / ".lock.takeover"
        path.write_text(str(dead_pid()), encoding="utf-8")
        guard.write_text(str(child.pid), encoding="utf-8")
        with pytest.raises(impl.Busy, match=f"is being taken over by process {child.pid}$"), impl.locks.exclusive_lock(path):
            pass
        assert guard.read_text(encoding="utf-8") == str(child.pid)
        assert sorted(p.name for p in tmp_path.iterdir()) == [".lock", ".lock.takeover"]
    finally:
        child.kill()
        child.wait()


@pytest.mark.parametrize("text", ["", "²", "123 2026-12-15T09:00:00", "99999999999999999999", "9" * 5000, "4294967296"])
def test_a_lock_holding_no_process_id_is_busy_and_kept(impl, tmp_path, text):
    path = tmp_path / ".lock"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(impl.Busy, match="holds no process id; remove it if no run is going"), impl.locks.exclusive_lock(path):
        pass
    assert path.read_text(encoding="utf-8") == text


KILLED_WHILE_TAKING = """import importlib, os, sys
locks = importlib.import_module(sys.argv[1])
locks._write_own_pid = lambda fd: os._exit(9)  # killed while writing its id
with locks.exclusive_lock(sys.argv[2]):
    pass
"""


def test_a_run_killed_while_taking_the_lock_leaves_no_empty_lock(impl, tmp_path):
    """QA on pull request 30 (same cause as #37 item 19): the lock was created empty and the id written after it, so a run
    killed in between (Task Scheduler's time limit, a closed console) left an empty lock that kept every later run busy. The
    lock now holds the id from the moment it exists: a kill leaves only the temp file, and the next run takes the lock and
    removes that file."""
    path = tmp_path / ".lock"
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    child = subprocess.run([sys.executable, "-c", KILLED_WHILE_TAKING, impl.locks.__name__, str(path)], env=env, timeout=60, check=False)
    assert child.returncode == 9
    assert not path.exists()
    with impl.locks.exclusive_lock(path):
        assert path.read_text(encoding="utf-8") == str(os.getpid())
    assert list(tmp_path.iterdir()) == []


def test_taking_the_lock_removes_temp_files_of_ended_runs_only(impl, tmp_path):
    """QA re-run on Windows: 40 random kills left 14 temp files beside the lock. The run that takes the lock now removes
    those of ended processes, its take-over guard's included; a live process's temp file is its attempt in progress."""
    dead, live = dead_pid(), os.getppid()
    ended = [tmp_path / f"..lock.{dead}.7.tmp", tmp_path / f"..lock.takeover.{dead}.7.tmp"]
    kept = [tmp_path / f"..lock.{live}.7.tmp", tmp_path / f".other.{dead}.7.tmp", tmp_path / "..lock.notes.tmp"]
    for temp in ended + kept:
        temp.write_text(str(dead), encoding="utf-8")
    with impl.locks.exclusive_lock(tmp_path / ".lock"):
        pass
    assert sorted(tmp_path.iterdir()) == sorted(kept)


def test_a_lock_that_could_not_be_written_is_not_created(impl, tmp_path, monkeypatch):
    def full(fd):
        os.close(fd)
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(impl.locks, "_write_own_pid", full)
    with pytest.raises(OSError, match="No space left"), impl.locks.exclusive_lock(tmp_path / ".lock"):
        pass
    assert list(tmp_path.iterdir()) == []


def test_a_lock_that_could_not_be_named_leaves_no_temp_file(impl, tmp_path, monkeypatch):
    def refused(*args):
        raise OSError(5, "Input/output error")

    monkeypatch.setattr(impl.locks.os, "rename" if os.name == "nt" else "link", refused)
    with pytest.raises(OSError, match="Input/output error"), impl.locks.exclusive_lock(tmp_path / ".lock"):
        pass
    assert list(tmp_path.iterdir()) == []


def test_waiting_gives_up_with_the_last_busy(impl, tmp_path):
    path = tmp_path / ".lock"
    path.write_text("", encoding="utf-8")
    started = time.monotonic()
    with pytest.raises(impl.Busy, match="no process id"), impl.locks.exclusive_lock(path, wait=0.2):
        pass
    assert 0.2 <= time.monotonic() - started < 2


# --- app only ---------------------------------------------------------------------------------------------------------
def test_app_a_live_lock_or_guard_written_before_the_machine_started_is_busy(tmp_path, monkeypatch):
    """The before-boot test ran before the live-process test, so after the wall clock stepped forward (a time sync) a running
    holder's lock or take-over guard read as written before the boot and was taken over: two runs held it. A live process id
    is now always busy; the before-boot rule applies only to a file holding no process id."""
    path, guard = tmp_path / ".lock", tmp_path / ".lock.takeover"
    written = time.time() - 2 * 3600
    monkeypatch.setattr(fileio, "_boot_time", lambda: time.time() - 3600)
    path.write_text(str(os.getppid()), encoding="utf-8")
    os.utime(path, (written, written))
    assert fileio.lock_held(path)
    with pytest.raises(cli.Busy, match=f"held by process {os.getppid()}$"), fileio.exclusive_lock(path):
        pass
    path.write_text(str(dead_pid()), encoding="utf-8")
    guard.write_text(str(os.getppid()), encoding="utf-8")
    os.utime(guard, (written, written))
    with pytest.raises(cli.Busy, match=f"is being taken over by process {os.getppid()}$"), fileio.exclusive_lock(path):
        pass
    assert guard.read_text(encoding="utf-8") == str(os.getppid())


@pytest.mark.parametrize(("text", "named"), [("", "''"), ("123 2026-12-15T09:00:00", "'123 2026-12-15T09:00:00'")])
def test_app_an_old_format_lock_written_before_the_machine_started_is_taken_over_naming_its_text(tmp_path, monkeypatch, caplog, text, named):
    path = tmp_path / ".lock"
    path.write_text(text, encoding="utf-8")
    written = time.time() - 2 * 3600
    os.utime(path, (written, written))
    monkeypatch.setattr(fileio, "_boot_time", lambda: time.time() - 3600)
    with caplog.at_level("WARNING", logger="app.fileio"), fileio.exclusive_lock(path):
        pass
    assert [r.getMessage() for r in caplog.records] == [f"took over stale lock {path} of process {named}"]


def test_app_a_take_over_guard_holding_no_process_id_written_before_the_machine_started_is_cleared(tmp_path, monkeypatch):
    """A crash between creating the guard and writing its process id can't leave exit 2 for good: after a restart the guard is
    removed and the stale lock taken over."""
    path, guard = tmp_path / ".lock", tmp_path / ".lock.takeover"
    path.write_text(str(dead_pid()), encoding="utf-8")
    guard.write_text("", encoding="utf-8")
    written = time.time() - 2 * 3600
    os.utime(guard, (written, written))
    monkeypatch.setattr(fileio, "_boot_time", lambda: time.time() - 3600)
    with fileio.exclusive_lock(path):
        assert path.read_text(encoding="utf-8") == str(os.getpid())
    assert list(tmp_path.iterdir()) == []


def test_app_a_live_lock_older_than_stale_after_is_named_with_its_age_and_kept(tmp_path, monkeypatch):
    path = tmp_path / ".lock"
    path.write_text(str(os.getppid()), encoding="utf-8")
    written = time.time() - 7 * 3600
    os.utime(path, (written, written))
    monkeypatch.setattr(fileio, "_boot_time", lambda: time.time() - 30 * 86400)
    assert fileio.lock_held(path)
    with pytest.raises(cli.Busy, match=rf"held by process {os.getppid()}, for 7.0 hours \(more than staleAfterHours 6\)"):
        with fileio.exclusive_lock(path, stale_after_hours=6):
            pass
    assert path.read_text(encoding="utf-8") == str(os.getppid())


def test_app_lock_held_follows_the_lock(tmp_path):
    path = tmp_path / ".lock"
    assert not fileio.lock_held(path)
    with fileio.exclusive_lock(path):
        assert fileio.lock_held(path)
    path.write_text(str(dead_pid()), encoding="utf-8")
    assert not fileio.lock_held(path)
    path.write_text("not a process id", encoding="utf-8")
    assert fileio.lock_held(path)


def test_app_read_json_names_the_file_in_every_error_and_read_json_inside_refuses_a_file_outside(tmp_path):
    good, twice, broken, folder = tmp_path / "good.json", tmp_path / "twice.json", tmp_path / "broken.json", tmp_path / "folder"
    good.write_text('{"a": [1]}', encoding="utf-8")
    twice.write_text('{"a": {"b": 1, "b": 2}}', encoding="utf-8")
    broken.write_text('{"a": ', encoding="utf-8")
    folder.mkdir()
    assert fileio.read_json(good) == {"a": [1]}
    for path, error, text in ((tmp_path / "nope.json", FileNotFoundError, "nope.json: no such file"),
                              (twice, ValueError, "twice.json: b: named twice in one object"),
                              (broken, ValueError, "broken.json: invalid JSON: Expecting value (line 1 column 7)"),
                              (folder, IsADirectoryError, "folder: a folder, not a file")):
        for read in (fileio.read_json, lambda p: fileio.read_json_inside(p, tmp_path, tmp_path)):
            with pytest.raises(error) as raised:
                read(path)
            assert str(path) in str(raised.value) and text in str(raised.value)
    assert fileio.read_json_inside(good, tmp_path / "folder", tmp_path) == {"a": [1]}  # inside either folder is enough
    for outside in (good, tmp_path / "folder" / ".." / "good.json"):
        with pytest.raises(ValueError, match="outside the working directory and the repository"):
            fileio.read_json_inside(outside, tmp_path / "folder", tmp_path / "folder")


def test_app_a_write_refused_for_good_says_the_file_is_open_in_another_program(tmp_path, monkeypatch):
    def denied(source, target):
        raise PermissionError("in use")

    monkeypatch.setattr(fileio.os, "replace", denied)
    monkeypatch.setattr(fileio.time, "sleep", lambda seconds: None)
    with pytest.raises(PermissionError, match=f"^{re.escape(str(tmp_path / 'a.csv'))} is open in another program$"):
        fileio.write_text_atomic(tmp_path / "a.csv", "x")
