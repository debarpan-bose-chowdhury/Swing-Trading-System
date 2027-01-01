"""app/fileio.py, hpo/core (files.py, and the lock in store.py), marketdata (files.py, and the writer lock in storage/lock.py)
and portfolio/files.py are four copies of one behaviour (strategy_sdk/files.py a fifth, of the writer alone) (ADR hpo-0007 keeps
hpo/core free of repo code, ADR marketdata-0005 keeps marketdata standalone, ADR portfolio-0011 the portfolio): the same cases
run against each. The write, JSON and lock cases
run against all four, the reused-process-id
rule among them (a live process that started after its lock or take-over guard was written is not its holder; the start-time
probe, _started, is patched as _running is).
A lock or a take-over guard holding no process id and written before the machine last started is stale (a live process id is busy
even so); one that isn't UTF-8 reads as holding none. App, marketdata and portfolio, not hpo.core: a live lock older than
staleAfterHours is named with its age.
App-only, and tested on app.fileio alone: an old-format lock taken over is named by its text (marketdata logs only
checked fields, tests/marketdata/test_lock.py), read_json names the file, and a write the destination still refuses reads
"<path> is open in another program" (marketdata's read_json and refusal message are tested in tests/marketdata/test_files.py).
The marketdata lock differs from app.fileio's on purpose in two small ways, each on the safe side and tested in
tests/marketdata/test_lock.py: on POSIX an os.kill error other than ProcessLookupError or PermissionError counts the holder
as alive (app counts it dead), so a lock that may be live is never taken over; and a Busy prints staleAfterHours with :g (6.0 reads "6"; app prints "6.0").
This suite is the one environment that can import every copy."""

import os
import re
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from app import cli, fileio
from backtest import files as backtest_files
from hpo.core import files as hpo_files
from hpo.core import store as hpo_store
from marketdata import errors as marketdata_errors
from marketdata import files as marketdata_files
from marketdata.storage import lock as marketdata_lock
from portfolio import errors as portfolio_errors
from portfolio import files as portfolio_files
from strategy_sdk import files as sdk_files
from tests.awkward_locks import check_awkward_lock_files
from tests.pids import dead_pid

LOCKS = [
    pytest.param(SimpleNamespace(locks=fileio, Busy=cli.Busy), id="app.fileio"),
    pytest.param(SimpleNamespace(locks=hpo_store, Busy=hpo_store.Busy), id="hpo.core"),
    pytest.param(SimpleNamespace(locks=marketdata_lock, Busy=marketdata_errors.Busy), id="marketdata.lock"),
    pytest.param(SimpleNamespace(locks=portfolio_files, Busy=portfolio_errors.Busy), id="portfolio.files"),
]
BOOT_LOCKS = [  # the copies with the staleAfterHours wording
    pytest.param(SimpleNamespace(locks=fileio, Busy=cli.Busy), id="app.fileio"),
    pytest.param(SimpleNamespace(locks=marketdata_lock, Busy=marketdata_errors.Busy), id="marketdata.lock"),
    pytest.param(SimpleNamespace(locks=portfolio_files, Busy=portfolio_errors.Busy), id="portfolio.files"),
]
WRITERS = [
    pytest.param(fileio, id="app.fileio"),
    pytest.param(backtest_files, id="backtest.files"),
    pytest.param(hpo_files, id="hpo.core"),
    pytest.param(marketdata_files, id="marketdata.files"),
    pytest.param(portfolio_files, id="portfolio.files"),
    pytest.param(sdk_files, id="strategy_sdk.files"),
]


@pytest.fixture(params=LOCKS)
def impl(request):
    return request.param


@pytest.fixture(params=BOOT_LOCKS)
def booted(request):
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


@pytest.mark.parametrize("files", [p for p in WRITERS if p.id != "strategy_sdk.files"])  # the SDK copy writes only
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


# --- a live process id that was reused (all three) ---------------------------------------------------------------------
def _written_hours_ago(path: Path, text: str, hours: float) -> float:
    path.write_text(text, encoding="utf-8")
    then = time.time() - hours * 3600
    os.utime(path, (then, then))
    return then


def test_a_live_lock_whose_process_started_after_it_was_written_is_taken_over_with_a_warning(impl, tmp_path, monkeypatch, caplog):
    """A power cut left the lock; after the restart its process id went to a process that started after the lock was written,
    so it can't have written it (I-2). The start time is the process's own stamp, so no clock step can make this true of the
    real holder."""
    path, holder = tmp_path / ".lock", os.getppid()
    written = _written_hours_ago(path, str(holder), 2)
    monkeypatch.setattr(impl.locks, "_started", lambda pid: written + 60 if pid == holder else None)
    with caplog.at_level("WARNING", logger=impl.locks.__name__), impl.locks.exclusive_lock(path):
        assert path.read_text(encoding="utf-8") == str(os.getpid())
    assert [r.getMessage() for r in caplog.records] == [
        f"process {holder} started after {path} was last written: its process id was reused",
        f"took over stale lock {path} of process {holder}",
    ]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("started", [-3600, 2, None], ids=["started before", "within the slack", "start unknown"])
def test_a_live_lock_whose_process_started_before_it_was_written_or_whose_start_is_unknown_is_busy(impl, tmp_path, monkeypatch, caplog, started):
    path, holder = tmp_path / ".lock", os.getppid()
    written = _written_hours_ago(path, str(holder), 2)
    monkeypatch.setattr(impl.locks, "_started", lambda pid: None if started is None else written + started)
    with caplog.at_level("WARNING", logger=impl.locks.__name__):
        with pytest.raises(impl.Busy, match=f"held by process {holder}$"), impl.locks.exclusive_lock(path):
            pass
    assert (path.read_text(encoding="utf-8"), caplog.records) == (str(holder), [])


def test_a_live_take_over_guard_whose_process_started_after_it_was_written_is_cleared(impl, tmp_path, monkeypatch, caplog):
    path, guard, holder, dead = tmp_path / ".lock", tmp_path / ".lock.takeover", os.getppid(), dead_pid()
    path.write_text(str(dead), encoding="utf-8")
    written = _written_hours_ago(guard, str(holder), 2)
    monkeypatch.setattr(impl.locks, "_started", lambda pid: written + 60 if pid == holder else None)
    with caplog.at_level("WARNING", logger=impl.locks.__name__), impl.locks.exclusive_lock(path):
        assert path.read_text(encoding="utf-8") == str(os.getpid())
    assert [r.getMessage() for r in caplog.records] == [
        f"process {holder} started after {guard} was last written: its process id was reused",
        f"removed take-over guard {guard} of process {holder}",
        f"took over stale lock {path} of process {dead}",
    ]
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("started", [-3600, None], ids=["started before", "start unknown"])
def test_a_live_take_over_guard_whose_process_started_before_it_was_written_or_whose_start_is_unknown_is_busy(impl, tmp_path, monkeypatch, started):
    path, guard, holder = tmp_path / ".lock", tmp_path / ".lock.takeover", os.getppid()
    path.write_text(str(dead_pid()), encoding="utf-8")
    written = _written_hours_ago(guard, str(holder), 2)
    monkeypatch.setattr(impl.locks, "_started", lambda pid: None if started is None else written + started)
    with pytest.raises(impl.Busy, match=f"is being taken over by process {holder}$"), impl.locks.exclusive_lock(path):
        pass
    assert sorted(p.name for p in tmp_path.iterdir()) == [".lock", ".lock.takeover"]


def test_this_process_never_takes_over_its_own_lock_whatever_its_start_reads(impl, tmp_path, monkeypatch):
    path = tmp_path / ".lock"
    monkeypatch.setattr(impl.locks, "_started", lambda pid: time.time() + 3600)
    with impl.locks.exclusive_lock(path):
        with pytest.raises(impl.Busy, match=f"held by process {os.getpid()}"), impl.locks.exclusive_lock(path):
            pass
        assert path.read_text(encoding="utf-8") == str(os.getpid())


def test_a_real_process_is_its_locks_holder_unless_it_started_after_the_lock_was_written(impl, tmp_path):
    """The real start-time probe: a lock written after its process started is busy everywhere. Moved back to before that start,
    it is a reused id on Windows, where the creation time is read; elsewhere no start time is read, so it stays busy."""
    assert impl.locks._started(dead_pid()) is None
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        path = tmp_path / ".lock"
        path.write_text(str(child.pid), encoding="utf-8")
        started = impl.locks._started(child.pid)
        if sys.platform == "win32":
            assert started is not None and started <= path.stat().st_mtime + 2 and time.time() - started < 60
        else:
            assert started is None
        with pytest.raises(impl.Busy, match=f"held by process {child.pid}$"), impl.locks.exclusive_lock(path):
            pass
        before = (started if started is not None else time.time()) - 3600
        os.utime(path, (before, before))
        if sys.platform == "win32":
            with impl.locks.exclusive_lock(path):
                assert path.read_text(encoding="utf-8") == str(os.getpid())
        else:
            with pytest.raises(impl.Busy, match=f"held by process {child.pid}$"), impl.locks.exclusive_lock(path):
                pass
    finally:
        child.kill()
        child.wait()


# --- app and marketdata ----------------------------------------------------------------------------------------------
def test_a_live_lock_or_guard_written_before_the_machine_started_is_busy(impl, tmp_path, monkeypatch):
    """The before-boot test ran before the live-process test, so after the wall clock stepped forward (a time sync) a running
    holder's lock or take-over guard read as written before the boot and was taken over: two runs held it. A live process id
    is now always busy; the before-boot rule applies only to a file holding no process id."""
    path, guard = tmp_path / ".lock", tmp_path / ".lock.takeover"
    written = time.time() - 2 * 3600
    monkeypatch.setattr(impl.locks, "_boot_time", lambda: time.time() - 3600)
    monkeypatch.setattr(impl.locks, "_started", lambda pid: time.time() - 30 * 86400)  # started before its lock was written
    path.write_text(str(os.getppid()), encoding="utf-8")
    os.utime(path, (written, written))
    with pytest.raises(impl.Busy, match=f"held by process {os.getppid()}$"), impl.locks.exclusive_lock(path):
        pass
    path.write_text(str(dead_pid()), encoding="utf-8")
    guard.write_text(str(os.getppid()), encoding="utf-8")
    os.utime(guard, (written, written))
    with pytest.raises(impl.Busy, match=f"is being taken over by process {os.getppid()}$"), impl.locks.exclusive_lock(path):
        pass
    assert guard.read_text(encoding="utf-8") == str(os.getppid())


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


def test_a_live_lock_older_than_stale_after_is_named_with_its_age_and_kept(booted, tmp_path, monkeypatch):
    path = tmp_path / ".lock"
    path.write_text(str(os.getppid()), encoding="utf-8")
    written = time.time() - 7 * 3600
    os.utime(path, (written, written))
    monkeypatch.setattr(booted.locks, "_boot_time", lambda: time.time() - 30 * 86400)
    monkeypatch.setattr(booted.locks, "_started", lambda pid: time.time() - 30 * 86400)  # started before its lock was written
    with pytest.raises(booted.Busy, match=rf"held by process {os.getppid()}, for 7.0 hours \(more than staleAfterHours 6\)"):
        with booted.locks.exclusive_lock(path, stale_after_hours=6):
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


@pytest.mark.parametrize("fileio", [fileio, backtest_files], ids=["app.fileio", "backtest.files"])
def test_app_read_json_names_the_file_in_every_error_and_read_json_inside_refuses_a_file_outside(tmp_path, fileio):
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


# --- a file another program holds (Windows: an antivirus, a sync client or a second run) ---------------------------------
def _denied_for(monkeypatch, method: str, target: Path):
    """Path.<method> raises PermissionError for target alone (what Windows gives while another program has the file open)."""
    real = getattr(Path, method)

    def denied(self, *a, **k):
        if Path(self) == target:
            raise PermissionError(13, "in use")
        return real(self, *a, **k)

    monkeypatch.setattr(Path, method, denied)


def test_a_lock_that_cant_be_created_is_busy_naming_it(impl, tmp_path, monkeypatch):
    path = tmp_path / ".lock"

    def denied(p):
        raise PermissionError(13, "in use")

    monkeypatch.setattr(impl.locks, "_create_holding_own_pid", denied)
    with pytest.raises(impl.Busy, match=r"\.lock can't be created .*another run may be holding or removing it"), impl.locks.exclusive_lock(path):
        pass


def test_a_lock_that_cant_be_read_is_busy_and_kept(impl, tmp_path, monkeypatch):
    path = tmp_path / ".lock"
    path.write_text(str(dead_pid()), encoding="utf-8")
    _denied_for(monkeypatch, "read_text", path)
    with pytest.raises(impl.Busy, match=r"\.lock can't be read .*another run may be holding it"), impl.locks.exclusive_lock(path):
        pass
    monkeypatch.undo()
    assert path.exists()


def test_a_take_over_guard_that_cant_be_created_is_busy_and_the_lock_kept(impl, tmp_path, monkeypatch):
    path, old = tmp_path / ".lock", dead_pid()
    path.write_text(str(old), encoding="utf-8")
    real = impl.locks._create_holding_own_pid

    def guard_denied(p):
        if Path(p).name.endswith(".takeover"):
            raise PermissionError(13, "in use")
        return real(p)

    monkeypatch.setattr(impl.locks, "_create_holding_own_pid", guard_denied)
    with pytest.raises(impl.Busy, match=r"\.takeover can't be created .*taking .*over"), impl.locks.exclusive_lock(path):
        pass
    assert path.read_text(encoding="utf-8") == str(old)


def test_a_take_over_guard_that_cant_be_read_is_busy(impl, tmp_path, monkeypatch):
    path, guard, old = tmp_path / ".lock", tmp_path / ".lock.takeover", dead_pid()
    path.write_text(str(old), encoding="utf-8")
    guard.write_text(str(old), encoding="utf-8")
    _denied_for(monkeypatch, "read_text", guard)
    with pytest.raises(impl.Busy, match=r"\.takeover can't be read .*taking .*over"), impl.locks.exclusive_lock(path):
        pass


def test_a_stale_lock_that_cant_be_removed_is_busy_and_leaves_no_guard(impl, tmp_path, monkeypatch):
    path, old = tmp_path / ".lock", dead_pid()
    path.write_text(str(old), encoding="utf-8")
    _denied_for(monkeypatch, "unlink", path)
    with pytest.raises(impl.Busy, match=r"\.lock can't be removed .*another run may be holding it"), impl.locks.exclusive_lock(path):
        pass
    monkeypatch.undo()
    assert path.read_text(encoding="utf-8") == str(old)
    assert not (tmp_path / ".lock.takeover").exists()


def test_a_lock_whose_holder_cant_be_read_after_its_run_is_left_alone(impl, tmp_path, monkeypatch):
    """Releasing reads the lock to see it is still this process's: a lock gone or unreadable by then is not removed."""
    path = tmp_path / ".lock"
    with impl.locks.exclusive_lock(path):
        path.unlink()
    assert not path.exists()


def test_process_ids_that_cant_be_a_process_read_as_none_and_are_not_running(impl):
    for text in ("", "abc", "-5", "12 34", str(2**31)):
        assert impl.locks._pid(text) is None, text
    assert impl.locks._pid(" 42\n") == 42
    assert not impl.locks._running(0)
    assert impl.locks._running(os.getpid())


READERS = [pytest.param(fileio.read_json, id="app.fileio"), pytest.param(portfolio_files.read_json, id="portfolio.files"),
           pytest.param(lambda p: fileio.read_json_inside(p, p.parent, p.parent), id="app.read_json_inside")]


@pytest.mark.parametrize("read", [*READERS, pytest.param(marketdata_files.read_json, id="marketdata.files")])
def test_json_nested_too_deeply_is_named(read, tmp_path):
    deep = tmp_path / "deep.json"
    deep.write_text("[" * 100_000 + "]" * 100_000, encoding="utf-8")
    with pytest.raises(ValueError, match=r"deep\.json: invalid JSON: nested too deeply"):
        read(deep)


@pytest.mark.parametrize("read", READERS)
def test_a_json_file_that_cant_be_read_or_isnt_text_is_named(read, tmp_path, monkeypatch):
    latin, held = tmp_path / "latin.json", tmp_path / "held.json"
    latin.write_bytes(b'{"a": "\xe9"}')
    held.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match=r"latin\.json: not UTF-8 text"):
        read(latin)
    real_open, real_bytes = open, Path.read_bytes

    def denied_bytes(self):
        if Path(self) == held:
            raise PermissionError(13, "Permission denied")
        return real_bytes(self)

    def denied_open(file, *a, **k):
        if Path(file) == held:
            raise PermissionError(13, "Permission denied")
        return real_open(file, *a, **k)

    monkeypatch.setattr(Path, "read_bytes", denied_bytes)
    monkeypatch.setattr("builtins.open", denied_open)
    with pytest.raises(OSError, match=r"held\.json: can't be read \(Permission denied\)"):
        read(held)


def test_portfolio_located_names_what_is_there_or_refuses(tmp_path):
    (tmp_path / "Sub").mkdir()
    (tmp_path / "Sub" / "a.json").write_text("{}", encoding="utf-8")
    assert portfolio_files.located(tmp_path / "Sub" / "a.json") == (tmp_path / "Sub" / "a.json").resolve()
    with pytest.raises(FileNotFoundError, match="no such file"):
        portfolio_files.located(tmp_path / "Sub" / "b.json")


@pytest.mark.parametrize("impl", LOCKS)
def test_bytes_that_are_no_text_hold_no_process_id(impl, tmp_path):
    """A lock spoiled by a power cut crashed three of the copies with UnicodeDecodeError (campaign suite 6)."""
    path, guard, spoiled = tmp_path / ".lock", tmp_path / ".lock.takeover", bytes([255, 254, 0, 200])
    path.write_bytes(spoiled)
    with pytest.raises(impl.Busy, match="holds no process id"), impl.locks.exclusive_lock(path):
        pass
    guard.write_bytes(spoiled)
    for p in (path, guard):
        os.utime(p, (1e9, 1e9))  # 2001: before the machine started
    with impl.locks.exclusive_lock(path):
        assert path.read_text(encoding="utf-8") == str(os.getpid())
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("impl", LOCKS)
def test_a_file_another_run_is_reading_is_removed_a_moment_later(impl, tmp_path, monkeypatch):
    """Windows refuses to remove a file another process has open: the take-over then ended in a bare PermissionError."""
    path, real, refused = tmp_path / ".lock", Path.unlink, []

    def busy(self, missing_ok=False):
        if self.name == ".lock.takeover" and len(refused) < 3:
            refused.append(self)
            raise PermissionError(13, "used by another process")
        real(self, missing_ok=missing_ok)

    path.write_text(str(dead_pid()), encoding="utf-8")
    monkeypatch.setattr(Path, "unlink", busy)
    with impl.locks.exclusive_lock(path):
        assert path.read_text(encoding="utf-8") == str(os.getpid())
    assert len(refused) == 3 and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("impl", LOCKS)
def test_lock_files_that_are_no_text_or_in_use_are_got_past(impl, tmp_path, monkeypatch):
    """Each layer runs this check on its own copy as well (tests/awkward_locks.py)."""
    check_awkward_lock_files(impl.locks, impl.Busy, tmp_path, monkeypatch)
