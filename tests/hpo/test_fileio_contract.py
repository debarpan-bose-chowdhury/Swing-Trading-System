"""app/fileio.py, hpo/core (files.py, and the lock in store.py) and marketdata (files.py, and the writer lock in storage/lock.py)
are three copies of one behaviour (ADR hpo-0007 keeps hpo/core free of repo code, ADR marketdata-0005 keeps marketdata
standalone): the same cases run against each. The write, JSON and lock cases run against all three, the before-boot rule
included: a lock or a take-over guard written before the machine last started is stale whatever it holds (no process that held
it then can still run, so a live process id there is a reused one), except a lock this process holds.
App and marketdata, not hpo.core: a live lock older than staleAfterHours is named with its age.
App-only, and tested on app.fileio alone: lock_held, an old-format lock taken over is named by its text (marketdata logs only
checked fields, tests/marketdata/test_lock.py), read_json names the file, and a write the destination still refuses reads
"<path> is open in another program" (marketdata's read_json and refusal message are tested in tests/marketdata/test_files.py).
The marketdata lock differs from app.fileio's on purpose in three small ways, each on the safe side and tested in
tests/marketdata/test_lock.py: on POSIX an os.kill error other than ProcessLookupError or PermissionError counts the holder
as alive (app counts it dead), so a lock that may be live is never taken over; a lock file that isn't UTF-8 reads as holding
no process id (app raises UnicodeDecodeError); and a Busy prints staleAfterHours with :g (6.0 reads "6"; app prints "6.0").
This suite is the one environment that can import every copy."""

import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import cli, fileio
from hpo.core import files as hpo_files
from hpo.core import store as hpo_store
from marketdata import errors as marketdata_errors
from marketdata import files as marketdata_files
from marketdata.storage import lock as marketdata_lock
from tests.pids import dead_pid

LOCKS = [
    pytest.param(SimpleNamespace(locks=fileio, Busy=cli.Busy), id="app.fileio"),
    pytest.param(SimpleNamespace(locks=hpo_store, Busy=hpo_store.Busy), id="hpo.core"),
    pytest.param(SimpleNamespace(locks=marketdata_lock, Busy=marketdata_errors.Busy), id="marketdata.lock"),
]
AGE_LOCKS = [  # the copies with the staleAfterHours wording
    pytest.param(SimpleNamespace(locks=fileio, Busy=cli.Busy), id="app.fileio"),
    pytest.param(SimpleNamespace(locks=marketdata_lock, Busy=marketdata_errors.Busy), id="marketdata.lock"),
]
WRITERS = [
    pytest.param(fileio, id="app.fileio"),
    pytest.param(hpo_files, id="hpo.core"),
    pytest.param(marketdata_files, id="marketdata.files"),
]


@pytest.fixture(params=LOCKS)
def impl(request):
    return request.param


@pytest.fixture(params=AGE_LOCKS)
def aged(request):
    return request.param


@pytest.fixture(params=WRITERS)
def files(request):
    return request.param


def test_text_is_written_whole_with_lf_line_ends(files, tmp_path):
    path = tmp_path / "out" / "a.json"
    assert files.write_text_atomic(path, "one\ntwo\n") == path
    assert path.read_bytes() == b"one\ntwo\n"
    assert sorted(p.name for p in path.parent.iterdir()) == ["a.json"]


def test_bytes_replace_an_existing_file(files, tmp_path):
    path = tmp_path / "a.parquet"
    path.write_bytes(b"old")
    files.write_bytes_atomic(path, b"PAR1\r\n\x00")
    assert path.read_bytes() == b"PAR1\r\n\x00"
    assert list(tmp_path.iterdir()) == [path]


def test_a_replace_refused_while_the_file_is_in_use_is_retried(files, tmp_path, monkeypatch):
    path, real, failures, sleeps = tmp_path / "a.json", os.replace, [PermissionError("in use")] * 2, []

    def flaky(source, target):
        if failures:
            raise failures.pop()
        real(source, target)

    monkeypatch.setattr(files.os, "replace", flaky)
    monkeypatch.setattr(files.time, "sleep", sleeps.append)
    files.write_text_atomic(path, "{}\n")
    assert (sleeps, path.read_text(encoding="utf-8")) == ([0.05, 0.1], "{}\n")
    assert list(tmp_path.iterdir()) == [path]


def test_a_replace_refused_for_good_names_the_path_and_leaves_no_temp(files, tmp_path, monkeypatch):
    sleeps = []

    def denied(source, target):
        raise PermissionError("in use")

    monkeypatch.setattr(files.os, "replace", denied)
    monkeypatch.setattr(files.time, "sleep", sleeps.append)
    with pytest.raises(PermissionError, match="a.json"):
        files.write_text_atomic(tmp_path / "a.json", "x")
    assert sleeps == [0.05, 0.1, 0.2, 0.4, 0.4, 0.4, 0.4, 0.4, 0.4]
    assert list(tmp_path.iterdir()) == []


def test_the_encoding_is_honoured(files, tmp_path):
    path = tmp_path / "a.txt"
    files.write_text_atomic(path, "new · ü")
    assert path.read_text(encoding="utf-8") == "new · ü"  # UTF-8 unless told otherwise
    with pytest.raises(UnicodeEncodeError):
        files.write_text_atomic(path, "ü", encoding="ascii")
    assert list(tmp_path.iterdir()) == [path]


def test_other_errors_are_not_retried(files, tmp_path, monkeypatch):
    sleeps = []

    def broken(source, target):
        raise OSError("disk gone")

    monkeypatch.setattr(files.os, "replace", broken)
    monkeypatch.setattr(files.time, "sleep", sleeps.append)
    with pytest.raises(OSError, match="disk gone"):
        files.write_text_atomic(tmp_path / "a.txt", "x")
    assert (sleeps, list(tmp_path.iterdir())) == ([], [])


def test_a_key_named_twice_is_refused_at_any_depth(files):
    assert files.loads_unique('{"a": {"b": 1}, "c": [{"d": 2}]}') == {"a": {"b": 1}, "c": [{"d": 2}]}
    for text, name in (('{"a": 1, "a": 2}', "a"), ('{"x": [{"b": 1, "b": 1}]}', "b")):
        with pytest.raises(files.DuplicateName) as raised:
            files.loads_unique(text)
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


CHILD = """import importlib, sys, time
from pathlib import Path
locks = importlib.import_module(sys.argv[1])
lock, held, release = map(Path, sys.argv[2:])
with locks.exclusive_lock(lock):
    held.write_text("1")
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
        assert f"is held by process {other[0].pid}" in str(busy.value)
        assert path.read_text(encoding="utf-8") == str(other[0].pid)
        assert other[0].poll() is None
    finally:
        release.write_text("1")
        for child in other:
            child.wait(timeout=30)
    assert other[0].returncode == 0
    assert not path.exists()


def test_a_take_over_guard_holding_no_process_id_is_busy_and_names_it(impl, tmp_path):
    """A guard holding no process id (one being written, or one an older version left) may be a live take-over: the stale lock
    then stays until the guard is removed."""
    path, guard = tmp_path / ".lock", tmp_path / ".lock.takeover"
    path.write_text(str(dead_pid()), encoding="utf-8")
    guard.touch()
    with pytest.raises(impl.Busy, match=f"is being taken over by another run; remove {guard} if no run is going"):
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


def test_waiting_gives_up_with_the_last_busy(impl, tmp_path):
    path = tmp_path / ".lock"
    path.write_text("", encoding="utf-8")
    started = time.monotonic()
    with pytest.raises(impl.Busy, match="no process id"), impl.locks.exclusive_lock(path, wait=0.2):
        pass
    assert 0.2 <= time.monotonic() - started < 2


# --- the before-boot rule ------------------------------------------------------------------------------------------------
def test_a_live_process_id_in_a_lock_or_guard_written_before_the_machine_started_is_taken_over(impl, tmp_path, monkeypatch, caplog):
    """Final review I-2: no process that held a lock before the last start still runs, so a lock or guard written before it is
    stale whatever process id it holds. On Windows ids are reused freely after a restart (and ACCESS_DENIED counts as alive), so a
    lock a power cut left could match an unrelated running process and give exit 2 every night."""
    path, guard = tmp_path / ".lock", tmp_path / ".lock.takeover"
    written = time.time() - 2 * 3600
    monkeypatch.setattr(impl.locks, "_boot_time", lambda: time.time() - 3600)
    path.write_text(str(os.getppid()), encoding="utf-8")
    os.utime(path, (written, written))
    with caplog.at_level("WARNING", logger=impl.locks.__name__), impl.locks.exclusive_lock(path):
        assert path.read_text(encoding="utf-8") == str(os.getpid())
    assert [r.getMessage() for r in caplog.records] == [f"took over stale lock {path} of process {os.getppid()}"]
    path.write_text(str(dead_pid()), encoding="utf-8")
    guard.write_text(str(os.getppid()), encoding="utf-8")
    os.utime(guard, (written, written))
    with impl.locks.exclusive_lock(path):
        assert path.read_text(encoding="utf-8") == str(os.getpid())
    assert list(tmp_path.iterdir()) == []


def test_a_live_lock_or_guard_written_since_the_machine_started_is_busy(impl, tmp_path, monkeypatch):
    """Within the minute of slack around the start time a lock is not called older than it (clock jitter), so a live one there
    stays busy, as does one written later."""
    path, guard = tmp_path / ".lock", tmp_path / ".lock.takeover"
    boot = time.time() - 3600
    monkeypatch.setattr(impl.locks, "_boot_time", lambda: boot)
    for written in (boot - 30, boot + 60):
        path.write_text(str(os.getppid()), encoding="utf-8")
        os.utime(path, (written, written))
        with pytest.raises(impl.Busy, match=f"held by process {os.getppid()}$"), impl.locks.exclusive_lock(path):
            pass
    path.write_text(str(dead_pid()), encoding="utf-8")
    guard.write_text(str(os.getppid()), encoding="utf-8")
    os.utime(guard, (boot + 60, boot + 60))
    with pytest.raises(impl.Busy, match=f"is being taken over by process {os.getppid()}$"), impl.locks.exclusive_lock(path):
        pass
    assert guard.read_text(encoding="utf-8") == str(os.getppid())


def test_a_lock_this_process_holds_is_busy_even_if_it_reads_as_written_before_the_machine_started(impl, tmp_path, monkeypatch):
    """A forward clock step can make a held lock read as older than the start: this process still never takes its own over."""
    path = tmp_path / ".lock"
    with impl.locks.exclusive_lock(path):
        written = time.time() - 2 * 3600
        os.utime(path, (written, written))
        monkeypatch.setattr(impl.locks, "_boot_time", lambda: time.time() - 3600)
        with pytest.raises(impl.Busy, match=str(os.getpid())), impl.locks.exclusive_lock(path):
            pass
        assert path.read_text(encoding="utf-8") == str(os.getpid())
    assert not path.exists()


def test_a_lock_holding_no_process_id_written_before_the_machine_started_is_taken_over(impl, tmp_path, monkeypatch, caplog):
    path = tmp_path / ".lock"
    path.write_text("123 2026-12-15T09:00:00", encoding="utf-8")
    written = time.time() - 2 * 3600
    os.utime(path, (written, written))
    monkeypatch.setattr(impl.locks, "_boot_time", lambda: time.time() - 3600)
    with caplog.at_level("WARNING", logger=impl.locks.__name__), impl.locks.exclusive_lock(path):
        assert path.read_text(encoding="utf-8") == str(os.getpid())
    assert [r.getMessage().startswith(f"took over stale lock {path} of ") for r in caplog.records] == [True]
    assert list(tmp_path.iterdir()) == []


def test_a_take_over_guard_holding_no_process_id_written_before_the_machine_started_is_cleared(impl, tmp_path, monkeypatch):
    """A crash between creating the guard and writing its process id can't leave exit 2 for good: after a restart the guard is
    removed and the stale lock taken over."""
    path, guard = tmp_path / ".lock", tmp_path / ".lock.takeover"
    path.write_text(str(dead_pid()), encoding="utf-8")
    guard.write_text("", encoding="utf-8")
    written = time.time() - 2 * 3600
    os.utime(guard, (written, written))
    monkeypatch.setattr(impl.locks, "_boot_time", lambda: time.time() - 3600)
    with impl.locks.exclusive_lock(path):
        assert path.read_text(encoding="utf-8") == str(os.getpid())
    assert list(tmp_path.iterdir()) == []


# --- app and marketdata ----------------------------------------------------------------------------------------------
def test_a_live_lock_older_than_stale_after_is_named_with_its_age_and_kept(aged, tmp_path, monkeypatch):
    path = tmp_path / ".lock"
    path.write_text(str(os.getppid()), encoding="utf-8")
    written = time.time() - 7 * 3600
    os.utime(path, (written, written))
    monkeypatch.setattr(aged.locks, "_boot_time", lambda: time.time() - 30 * 86400)
    with pytest.raises(aged.Busy, match=rf"held by process {os.getppid()}, for 7.0 hours \(more than staleAfterHours 6\)"):
        with aged.locks.exclusive_lock(path, stale_after_hours=6):
            pass
    assert path.read_text(encoding="utf-8") == str(os.getppid())


# --- app only ---------------------------------------------------------------------------------------------------------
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


def test_app_lock_held_follows_the_lock(tmp_path, monkeypatch):
    """lock_held is exclusive_lock's test: a live process id is held even when older than staleAfterHours, but not when
    written before the boot (a reused id)."""
    path = tmp_path / ".lock"
    assert not fileio.lock_held(path)
    path.write_text(str(os.getppid()), encoding="utf-8")
    written = time.time() - 7 * 3600
    os.utime(path, (written, written))
    monkeypatch.setattr(fileio, "_boot_time", lambda: time.time() - 30 * 86400)
    assert fileio.lock_held(path)
    monkeypatch.setattr(fileio, "_boot_time", lambda: time.time() - 3600)
    assert not fileio.lock_held(path)
    path.unlink()
    with fileio.exclusive_lock(path):
        assert fileio.lock_held(path)
        os.utime(path, (written, written))
        assert fileio.lock_held(path)  # this process's own lock, whatever the clock says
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
                              (folder, OSError, "folder: can't be read")):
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
    with pytest.raises(PermissionError, match=f"^{tmp_path / 'a.csv'} is open in another program$"):
        fileio.write_text_atomic(tmp_path / "a.csv", "x")
