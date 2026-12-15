"""app/fileio.py and hpo/core (files.py, and the lock in store.py) are two copies of one behaviour (ADR hpo-0007 keeps hpo/core
free of repo code): the same cases run against both. App-only, and tested on app.fileio alone: a lock written before the
machine last started is stale, a live lock older than staleAfterHours is named with its age, read_json names the file, and a
write the destination still refuses reads "<path> is open in another program". This suite is the one environment that can
import both copies."""

import os
import subprocess
import sys
import time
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
    def denied(source, target):
        raise PermissionError("in use")

    monkeypatch.setattr(impl.files.os, "replace", denied)
    monkeypatch.setattr(impl.files.time, "sleep", lambda seconds: None)
    with pytest.raises(PermissionError, match="a.json"):
        impl.files.write_text_atomic(tmp_path / "a.json", "x")
    assert list(tmp_path.iterdir()) == []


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
def test_a_stale_lock_is_taken_over(impl, tmp_path, holder):
    path = tmp_path / ".lock"
    path.write_text(str(dead_pid() if holder == "dead" else os.getpid()), encoding="utf-8")
    with impl.locks.exclusive_lock(path):
        assert path.read_text(encoding="utf-8") == str(os.getpid())
    assert not path.exists()


@pytest.mark.parametrize("text", ["", "²", "123 2026-12-15T09:00:00", "99999999999999999999"])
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


# --- app only ---------------------------------------------------------------------------------------------------------
def test_app_a_lock_written_before_the_machine_started_is_stale(tmp_path, monkeypatch):
    """Its process id may belong to another program since the restart (a power cut); hpo/core's lock has no such rule."""
    path = tmp_path / ".lock"
    path.write_text(str(os.getppid()), encoding="utf-8")  # alive, but not the lock's writer
    written = time.time() - 2 * 3600
    os.utime(path, (written, written))
    monkeypatch.setattr(fileio, "_boot_time", lambda: time.time() - 3600)
    assert not fileio.lock_held(path)
    with fileio.exclusive_lock(path):
        assert path.read_text(encoding="utf-8") == str(os.getpid())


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


def test_app_read_json_names_the_file_in_every_error(tmp_path):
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
        with pytest.raises(error) as raised:
            fileio.read_json(path)
        assert str(path) in str(raised.value) and text in str(raised.value)


def test_app_a_write_refused_for_good_says_the_file_is_open_in_another_program(tmp_path, monkeypatch):
    def denied(source, target):
        raise PermissionError("in use")

    monkeypatch.setattr(fileio.os, "replace", denied)
    monkeypatch.setattr(fileio.time, "sleep", lambda seconds: None)
    with pytest.raises(PermissionError, match=f"^{tmp_path / 'a.csv'} is open in another program$"):
        fileio.write_text_atomic(tmp_path / "a.csv", "x")
