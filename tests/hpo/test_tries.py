"""The lifetime try ledger: adding is idempotent per key, the file only grows, its bytes are fixed, a missing file counts
zero, a malformed one is refused, and every add re-reads the file under the lock."""

import json
import multiprocessing
import os
import threading
import time

import pytest

from hpo.core import files
from hpo.core.store import Busy, exclusive_lock
from hpo.core.tries import TryLedger

A = "a" * 64
B = "b" * 64
C = "c" * 64


def test_add_is_idempotent(tmp_path):
    ledger = TryLedger(tmp_path / "tries.json")
    assert ledger.add("LiveRules", [A, A]) == 1
    assert ledger.add("LiveRules", [A]) == 1
    assert ledger.add("LiveRules", [A, B]) == 2
    assert ledger.count("LiveRules") == 2
    assert ledger.keys("LiveRules") == {A, B}
    assert TryLedger(tmp_path / "tries.json").count("LiveRules") == 2


def test_only_grows(tmp_path):
    path = tmp_path / "tries.json"
    ledger = TryLedger(path)
    ledger.add("LiveRules", [A, B])
    path.write_text(json.dumps({"strategies": {"LiveRules": [A]}}), encoding="ascii")
    before = path.read_bytes()

    with pytest.raises(RuntimeError, match="tries ledger shrank"):
        ledger.add("LiveRules", [C])
    assert path.read_bytes() == before


def test_only_grows_after_a_read(tmp_path):
    path = tmp_path / "tries.json"
    TryLedger(path).add("LiveRules", [A, B])
    reader = TryLedger(path)
    assert reader.count("LiveRules") == 2
    path.write_text(json.dumps({"strategies": {"LiveRules": [B]}}), encoding="ascii")

    with pytest.raises(RuntimeError, match="tries ledger shrank"):
        reader.add("Simple", [C])


def test_a_strategy_disappearing_counts_as_shrinking(tmp_path):
    path = tmp_path / "tries.json"
    ledger = TryLedger(path)
    ledger.add("LiveRules", [A])
    ledger.add("Simple", [B])
    path.write_text(json.dumps({"strategies": {"Simple": [B]}}), encoding="ascii")

    with pytest.raises(RuntimeError, match="tries ledger shrank"):
        ledger.add("Simple", [C])


def test_a_deleted_file_counts_as_shrinking(tmp_path):
    path = tmp_path / "tries.json"
    ledger = TryLedger(path)
    ledger.add("LiveRules", [A])
    path.unlink()

    with pytest.raises(RuntimeError, match="tries ledger shrank"):
        ledger.add("LiveRules", [B])
    assert not path.exists()


def test_format(tmp_path):
    path = tmp_path / "tries.json"
    ledger = TryLedger(path)
    ledger.add("Simple", [C, A])
    ledger.add("LiveRules", [B])

    expected = '{\n  "strategies": {\n    "LiveRules": [\n      "' + B + '"\n    ],\n    "Simple": [\n      "' + A + '",\n      "' + C + '"\n    ]\n  }\n}\n'
    assert path.read_bytes() == expected.encode("ascii")
    assert sorted(p.name for p in tmp_path.iterdir()) == ["tries.json"]


def test_missing_file_counts_zero(tmp_path):
    ledger = TryLedger(tmp_path / "tries.json")
    assert ledger.count("LiveRules") == 0
    assert ledger.keys("LiveRules") == set()
    assert not (tmp_path / "tries.json").exists()


def test_adding_nothing_new_does_not_rewrite(tmp_path):
    path = tmp_path / "tries.json"
    ledger = TryLedger(path)
    assert ledger.add("LiveRules", []) == 0
    assert not path.exists()

    ledger.add("LiveRules", [A])
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))  # still valid JSON; a rewrite would restore the \n bytes
    before = path.read_bytes()
    assert ledger.add("LiveRules", [A]) == 1
    assert path.read_bytes() == before


def test_add_merges_what_another_run_added(tmp_path):
    path = tmp_path / "tries.json"
    first = TryLedger(path)
    second = TryLedger(path)
    first.add("LiveRules", [A])
    second.add("LiveRules", [B])

    assert first.add("LiveRules", [C]) == 3
    assert TryLedger(path).keys("LiveRules") == {A, B, C}


def test_add_is_refused_at_once_while_this_process_holds_the_lock(tmp_path):
    path = tmp_path / "tries.json"
    ledger = TryLedger(path)
    with exclusive_lock(tmp_path / "tries.json.lock"):
        started = time.monotonic()
        with pytest.raises(Busy, match="tries ledger"):
            ledger.add("LiveRules", [A])
        assert time.monotonic() - started < 1.0
    assert not path.exists()
    assert ledger.add("LiveRules", [A]) == 1
    assert not (tmp_path / "tries.json.lock").exists()


def _add_each(path, worker, count, results):
    try:
        ledger = TryLedger(path)
        for i in range(count):
            ledger.add("LiveRules", [f"{worker}-{i}"])
    except BaseException as error:
        results.put(f"{worker}: {error!r}")
    else:
        results.put("ok")


def _hold_lock(lock, held, release, seconds):
    with exclusive_lock(lock):
        held.set()
        release.wait(seconds)


def _spawn(target, *args):
    process = multiprocessing.get_context("spawn").Process(target=target, args=args)
    process.start()
    return process


def test_adds_from_several_processes_all_land(tmp_path):
    path = tmp_path / "tries.json"
    context = multiprocessing.get_context("spawn")
    results = context.Queue()
    workers, each = 4, 25
    processes = [_spawn(_add_each, path, worker, each, results) for worker in range(workers)]
    outcomes = [results.get(timeout=60) for _ in processes]
    for process in processes:
        process.join(timeout=60)

    assert outcomes == ["ok"] * workers
    assert TryLedger(path).count("LiveRules") == workers * each
    assert sorted(p.name for p in tmp_path.iterdir()) == ["tries.json"]


def _hold_lock_until_released(lock, held, release, released):
    with exclusive_lock(lock):
        held.set()
        release.wait(60)
        released.set()  # still holding the lock, so an add that got it came after this


def test_add_waits_for_another_process_to_release_the_lock(tmp_path):
    path = tmp_path / "tries.json"
    context = multiprocessing.get_context("spawn")
    held, release, released = context.Event(), context.Event(), context.Event()
    holder = _spawn(_hold_lock_until_released, tmp_path / "tries.json.lock", held, release, released)
    letting_go = threading.Timer(0.3, release.set)
    try:
        assert held.wait(30)
        letting_go.start()
        assert TryLedger(path).add("LiveRules", [A]) == 1
        assert released.is_set()  # the add got the lock only once the holder let go: it waited
    finally:
        letting_go.cancel()
        release.set()
        holder.join(timeout=30)
    assert holder.exitcode == 0
    assert not (tmp_path / "tries.json.lock").exists()


def test_a_ledger_this_process_holds_is_busy_at_once_without_claiming_a_wait(tmp_path):
    path = tmp_path / "tries.json"
    started = time.monotonic()
    with exclusive_lock(tmp_path / "tries.json.lock"):
        with pytest.raises(Busy) as caught:
            TryLedger(path, wait=10).count("LiveRules")
    assert time.monotonic() - started < 5
    lock = tmp_path / "tries.json.lock"
    assert str(caught.value) == f"busy: the tries ledger {path} could not be locked (busy: {lock} is held by process {os.getpid()})"


def test_add_gives_up_naming_the_ledger_when_the_lock_stays_held(tmp_path):
    path = tmp_path / "tries.json"
    context = multiprocessing.get_context("spawn")
    held, release = context.Event(), context.Event()
    holder = _spawn(_hold_lock, tmp_path / "tries.json.lock", held, release, 60)
    try:
        assert held.wait(30)
        started = time.monotonic()
        with pytest.raises(Busy, match="tries ledger") as caught:
            TryLedger(path, wait=0.3).add("LiveRules", [A])
        assert 0.3 <= time.monotonic() - started < 5
        assert str(path) in str(caught.value)
        with pytest.raises(Busy, match="tries ledger"):
            TryLedger(path, wait=0.1).count("LiveRules")
    finally:
        release.set()
        holder.join(timeout=30)
    assert not path.exists()


def test_add_writes_through_the_shared_atomic_writer(tmp_path, monkeypatch):
    path = tmp_path / "tries.json"
    sleeps = []

    def denied(source, target):
        raise PermissionError("in use")

    monkeypatch.setattr(files.os, "replace", denied)
    monkeypatch.setattr(files.time, "sleep", sleeps.append)
    with pytest.raises(PermissionError, match="tries.json"):
        TryLedger(path).add("LiveRules", [A])
    assert len(sleeps) == 9
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize(
    "text",
    [
        '{"strategies": {"LiveRules": ["abc"], "LiveRules": ["abd"]}}',
        '{"strategies": {"LiveRules": ["abc"]}, "strategies": {"LiveRules": ["abc"]}}',
    ],
)
def test_duplicate_names_are_refused(tmp_path, text):
    path = tmp_path / "tries.json"
    path.write_text(text, encoding="ascii")
    with pytest.raises(ValueError, match="tries.json.*twice"):
        TryLedger(path).count("LiveRules")
    with pytest.raises(ValueError, match="tries.json.*twice"):
        TryLedger(path).add("LiveRules", [A])
    assert path.read_text(encoding="ascii") == text


@pytest.mark.parametrize(
    "text",
    [
        "{not json",
        "[]",
        "{}",
        '{"strategies": []}',
        '{"strategies": {}, "extra": 1}',
        '{"strategies": {"LiveRules": "abc"}}',
        '{"strategies": {"LiveRules": [1]}}',
        '{"strategies": {"LiveRules": [""]}}',
        '{"strategies": {"": ["abc"]}}',
    ],
)
def test_malformed_file_is_refused(tmp_path, text):
    path = tmp_path / "tries.json"
    path.write_text(text, encoding="ascii")
    ledger = TryLedger(path)

    malformed = r"tries\.json: (not JSON \(|expected \{|the keys of 'LiveRules' must be|strategy name '' is empty)"
    with pytest.raises(ValueError, match=malformed):
        ledger.count("LiveRules")
    with pytest.raises(ValueError, match=malformed):
        ledger.add("LiveRules", [A])
    assert path.read_text(encoding="ascii") == text


def test_undecodable_file_is_refused(tmp_path):
    path = tmp_path / "tries.json"
    path.write_bytes(b'{"strategies": {"\xff": []}}')
    with pytest.raises(ValueError, match=r"tries\.json: not JSON \('utf-8' codec can't decode"):
        TryLedger(path).count("LiveRules")


@pytest.mark.parametrize("strategy", ["", "   ", " LiveRules", 3, None])
def test_bad_strategy_names_are_refused(tmp_path, strategy):
    ledger = TryLedger(tmp_path / "tries.json")
    with pytest.raises(ValueError):
        ledger.add(strategy, [A])
    with pytest.raises(ValueError):
        ledger.count(strategy)
    assert not (tmp_path / "tries.json").exists()


@pytest.mark.parametrize("keys", [[""], [None], [7], [A, ""], A])
def test_bad_keys_are_refused(tmp_path, keys):
    ledger = TryLedger(tmp_path / "tries.json")
    with pytest.raises(ValueError):
        ledger.add("LiveRules", keys)
    assert not (tmp_path / "tries.json").exists()
