"""The trial store: asked/finished events round-trip through trials.jsonl, a torn last line is dropped, returns live in
parquet, and the run lock refuses a second holder but takes over one whose process is gone."""

import json
import os
import subprocess
import sys
import threading
import time

import pandas as pd
import pytest

from hpo.core import files
from hpo.core import store as store_module
from hpo.core.ports import TrialResult
from hpo.core.store import Busy, TrialStore, exclusive_lock

METRICS = {"windows.medianExcess": 0.1234567890123456, "postTax.cagr": 0.0712, "postTax.sharpe": None}


def _result(dates=("2020-01-01", "2020-01-02", "2020-01-03"), values=(0.01, -0.002, 0.0037), metrics=None):
    returns = pd.Series(list(values), index=pd.Index(list(dates), name="date"), dtype="float64")
    return TrialResult(
        returns=returns,
        metrics=dict(METRICS if metrics is None else metrics),
        trades=42,
        try_key="abc123",
        lookback_sessions=250,
        manifest={"engine": "v2", "seed": 7},
    )


def test_round_trip(tmp_path):
    store = TrialStore(tmp_path)
    store.asked_batch([(0, {"sizing.minNewOrderInr": 3000, "exit.atrMult": 2.5})], batch=0)
    store.asked_batch([(1, {"sizing.minNewOrderInr": 4000, "exit.atrMult": 3.0})], batch=0)
    store.finished(0, "ok", 0.1234567890123456, _result(), None)

    records = TrialStore(tmp_path).records()
    assert [r["number"] for r in records] == [0, 1]
    assert [r["status"] for r in records] == ["ok", "asked"]
    first, second = records
    assert first["metrics"] == METRICS
    assert first["value"] == 0.1234567890123456
    assert first["params"] == {"sizing.minNewOrderInr": 3000, "exit.atrMult": 2.5}
    assert (first["batch"], first["plateau"], first["trades"], first["tryKey"], first["lookbackSessions"]) == (0, False, 42, "abc123", 250)
    assert first["manifest"] == {"engine": "v2", "seed": 7}
    assert first["error"] is None
    assert second["params"] == {"sizing.minNewOrderInr": 4000, "exit.atrMult": 3.0}
    assert (second["value"], second["metrics"], second["trades"]) == (None, None, None)
    assert "event" not in first and isinstance(first["at"], str)

    lines = (tmp_path / "trials.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["event"] for line in lines] == ["asked", "asked", "finished"]


def test_failed_and_plateau_kept(tmp_path):
    store = TrialStore(tmp_path)
    store.asked_batch([(3, {"a": 1})], batch=2, plateau=True)
    store.finished(3, "failed", float("-inf"), None, "ValueError: topN must be positive")
    (record,) = store.records()
    assert (record["status"], record["plateau"], record["batch"]) == ("failed", True, 2)
    assert record["error"] == "ValueError: topN must be positive"
    assert record["value"] is None
    assert record["metrics"] is None and record["tryKey"] is None


def test_non_finite_metrics_stored_as_none(tmp_path):
    store = TrialStore(tmp_path)
    store.asked_batch([(0, {})], batch=0)
    store.finished(0, "infeasible", 0.5, _result(metrics={"postTax.cagr": float("nan"), "postTax.calmar": float("inf"), "postTax.sharpe": 1.5}), None)
    assert store.records()[0]["metrics"] == {"postTax.cagr": None, "postTax.calmar": None, "postTax.sharpe": 1.5}
    assert "NaN" not in (tmp_path / "trials.jsonl").read_text(encoding="utf-8")


def test_reasked_number_takes_latest_status(tmp_path):
    store = TrialStore(tmp_path)
    store.asked_batch([(0, {"a": 1})], batch=0)
    store.asked_batch([(1, {"a": 2})], batch=0)
    store.finished(1, "ok", 0.2, _result(), None)
    store.asked_batch([(0, {"a": 1})], batch=0)
    store.finished(0, "ok", 0.3, _result(), None)
    assert [(r["number"], r["status"], r["value"]) for r in store.records()] == [(0, "ok", 0.3), (1, "ok", 0.2)]


def test_asked_refuses_a_finished_number(tmp_path):
    store = TrialStore(tmp_path)
    store.asked_batch([(0, {"a": 1})], batch=0)
    store.finished(0, "failed", 0.0, None, "boom")
    before = (tmp_path / "trials.jsonl").read_bytes()
    with pytest.raises(ValueError, match="already finished"):
        store.asked_batch([(0, {"a": 2})], batch=1)
    assert (tmp_path / "trials.jsonl").read_bytes() == before
    assert store.records()[0]["status"] == "failed"


class _CountingFile:
    """Wraps an open file and logs each write() it gets."""

    def __init__(self, f, writes):
        self._f, self._writes = f, writes

    def write(self, text):
        self._writes.append(text)
        return self._f.write(text)

    def __enter__(self):
        self._f.__enter__()
        return self

    def __exit__(self, *exc):
        return self._f.__exit__(*exc)

    def __getattr__(self, name):
        return getattr(self._f, name)


def test_asked_batch_is_one_write_and_one_sync(tmp_path, monkeypatch):
    store = TrialStore(tmp_path)
    store.asked_batch([(0, {"a": 0})], batch=0)
    appends, syncs = [], []
    real_open, real_fsync = open, os.fsync

    def counting_open(path, mode="r", *args, **kwargs):
        f = real_open(path, mode, *args, **kwargs)
        return _CountingFile(f, appends) if "a" in mode else f

    def counting_fsync(fd):
        syncs.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(store_module, "open", counting_open, raising=False)
    monkeypatch.setattr(os, "fsync", counting_fsync)
    store.asked_batch([(1, {"a": 1}), (2, {"a": 2}), (3, {"a": 3})], batch=1, want=4)
    monkeypatch.undo()

    assert len(appends) == 1 and len(syncs) == 1
    assert [json.loads(line)["number"] for line in appends[0].splitlines()] == [1, 2, 3]
    records = store.records()
    assert [(r["number"], r["batch"], r["status"], r["params"]) for r in records[1:]] == [(n, 1, "asked", {"a": n}) for n in (1, 2, 3)]
    assert {(r["want"], r["size"], r["plateau"]) for r in records[1:]} == {(4, 3, False)}


def test_asked_batch_plateau_flag(tmp_path):
    store = TrialStore(tmp_path)
    store.asked_batch([(5, {"a": 1}), (6, {"a": 2})], batch=2, plateau=True)
    assert [(r["number"], r["plateau"], r["batch"], r["want"]) for r in store.records()] == [(5, True, 2, None), (6, True, 2, None)]


def test_asked_batch_is_all_or_nothing(tmp_path):
    store = TrialStore(tmp_path)
    store.asked_batch([(0, {"a": 1})], batch=0)
    store.finished(0, "failed", 0.0, None, "boom")
    before = (tmp_path / "trials.jsonl").read_bytes()
    with pytest.raises(ValueError, match="already finished"):
        store.asked_batch([(1, {"a": 2}), (0, {"a": 1}), (2, {"a": 3})], batch=1, want=3)
    with pytest.raises(ValueError, match="^asked twice in one batch: 1$"):
        store.asked_batch([(1, {"a": 2}), (1, {"a": 3})], batch=1, want=2)
    assert (tmp_path / "trials.jsonl").read_bytes() == before


def test_asked_batch_of_nothing_writes_nothing(tmp_path):
    store = TrialStore(tmp_path)
    store.asked_batch([], batch=0, want=2)
    assert not (tmp_path / "trials.jsonl").exists()


def test_finished_refuses_unknown_status_and_ok_without_result(tmp_path):
    store = TrialStore(tmp_path)
    store.asked_batch([(0, {})], batch=0)
    with pytest.raises(ValueError, match=r"^try 0: status 'done' is not one of \('ok', 'failed', 'infeasible'\)$"):
        store.finished(0, "done", 0.1, _result(), None)
    with pytest.raises(ValueError, match="^try 0: an ok try needs its result$"):
        store.finished(0, "ok", 0.1, None, None)
    assert store.records()[0]["status"] == "asked"


def test_empty_store(tmp_path):
    store = TrialStore(tmp_path / "new")
    assert store.records() == []
    assert store.returns_matrix([]).empty


def test_torn_last_line_ignored(tmp_path):
    store = TrialStore(tmp_path)
    store.asked_batch([(0, {"a": 1})], batch=0)
    store.finished(0, "ok", 0.1, _result(), None)
    with open(tmp_path / "trials.jsonl", "a", encoding="utf-8") as f:
        f.write('{"event": "asked", "number": 1, "batch": 0, "par')

    records = TrialStore(tmp_path).records()
    assert [(r["number"], r["status"]) for r in records] == [(0, "ok")]

    store.asked_batch([(1, {"a": 2})], batch=0)
    assert [(r["number"], r["status"]) for r in TrialStore(tmp_path).records()] == [(0, "ok"), (1, "asked")]


def test_line_start_scans_back_across_chunks(tmp_path):
    path = tmp_path / "log"
    path.write_bytes(b'{"a":1}\n{"b":"0123456789012345')
    with open(path, "rb") as f:
        assert store_module._line_start(f, path.stat().st_size, chunk=4) == 8
    path.write_bytes(b"no newline at all")
    with open(path, "rb") as f:
        assert store_module._line_start(f, path.stat().st_size, chunk=4) == 0


def test_complete_last_line_without_newline_kept(tmp_path):
    store = TrialStore(tmp_path)
    store.asked_batch([(0, {"a": 1})], batch=0)
    path = tmp_path / "trials.jsonl"
    path.write_text(path.read_text(encoding="utf-8").rstrip("\n"), encoding="utf-8")
    store.asked_batch([(1, {"a": 2})], batch=0)
    assert [r["number"] for r in store.records()] == [0, 1]


def test_corrupt_middle_line_raises(tmp_path):
    store = TrialStore(tmp_path)
    store.asked_batch([(0, {})], batch=0)
    path = tmp_path / "trials.jsonl"
    path.write_text("not json\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(ValueError, match="line 1"):
        store.records()


def test_returns_parquet(tmp_path):
    store = TrialStore(tmp_path)
    store.asked_batch([(5, {})], batch=1)
    result = _result()
    store.finished(5, "ok", 0.1, result, None)
    assert (tmp_path / "returns" / "5.parquet").is_file()
    assert list((tmp_path / "returns").iterdir()) == [tmp_path / "returns" / "5.parquet"]
    pd.testing.assert_series_equal(TrialStore(tmp_path).returns(5), result.returns.rename(5))


def test_returns_write_is_retried_while_windows_holds_the_file(tmp_path, monkeypatch):
    """The returns file goes through the shared atomic writer: a reader that still has it open on Windows makes the move
    fail for a moment, and the move is retried."""
    real_replace = os.replace
    failures = [PermissionError("in use")]

    def flaky(source, target):
        if failures:
            raise failures.pop()
        real_replace(source, target)

    monkeypatch.setattr(files.os, "replace", flaky)
    monkeypatch.setattr(files.time, "sleep", lambda _: None)
    result = _result()
    TrialStore(tmp_path).finished(5, "ok", 0.1, result, None)
    assert not failures and list((tmp_path / "returns").iterdir()) == [tmp_path / "returns" / "5.parquet"]
    pd.testing.assert_series_equal(TrialStore(tmp_path).returns(5), result.returns.rename(5))


def test_returns_matrix_inner_join(tmp_path):
    store = TrialStore(tmp_path)
    store.finished(0, "ok", 0.1, _result(dates=("2020-01-01", "2020-01-02", "2020-01-03"), values=(0.1, 0.2, 0.3)), None)
    store.finished(1, "ok", 0.2, _result(dates=("2020-01-02", "2020-01-03", "2020-01-06"), values=(1.0, 2.0, 3.0)), None)
    matrix = store.returns_matrix([1, 0])
    assert list(matrix.columns) == [1, 0]
    assert list(matrix.index) == ["2020-01-02", "2020-01-03"]
    assert matrix[0].tolist() == [0.2, 0.3]
    assert matrix[1].tolist() == [1.0, 2.0]


def test_lock_busy(tmp_path):
    first, second = TrialStore(tmp_path), TrialStore(tmp_path)
    with first.lock():
        assert (tmp_path / ".lock").read_text(encoding="utf-8") == str(os.getpid())
        with pytest.raises(Busy, match=str(os.getpid())):
            with second.lock():
                pass
        assert (tmp_path / ".lock").exists()
    assert not (tmp_path / ".lock").exists()
    with second.lock():
        pass


def test_stale_lock_taken_over(tmp_path):
    pid = int(subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True, check=True).stdout)
    (tmp_path / ".lock").write_text(str(pid), encoding="utf-8")
    with TrialStore(tmp_path).lock():
        assert (tmp_path / ".lock").read_text(encoding="utf-8") == str(os.getpid())
    assert not (tmp_path / ".lock").exists()


def test_unreadable_lock_is_busy(tmp_path):
    (tmp_path / ".lock").write_text("", encoding="utf-8")
    with pytest.raises(Busy, match="holds no process id; remove it if no run is going"):
        with TrialStore(tmp_path).lock():
            pass
    assert (tmp_path / ".lock").exists()


def test_garbage_lock_is_busy_not_value_error(tmp_path):
    (tmp_path / ".lock").write_text("\u00b2", encoding="utf-8")
    with pytest.raises(Busy, match="holds no process id; remove it if no run is going"):
        with TrialStore(tmp_path).lock():
            pass
    assert (tmp_path / ".lock").read_text(encoding="utf-8") == "\u00b2"


@pytest.mark.parametrize("text", ["99999999999999999999", "9" * 5000, "4294967296"])
def test_oversized_pid_is_busy_not_an_error(tmp_path, text):
    (tmp_path / ".lock").write_text(text, encoding="utf-8")
    with pytest.raises(Busy, match="holds no process id; remove it if no run is going"):
        with TrialStore(tmp_path).lock():
            pass


def test_failed_pid_write_leaves_no_lock(tmp_path, monkeypatch):
    lock = tmp_path / ".lock"

    def broken_fdopen(fd, *args, **kwargs):
        os.close(fd)
        raise OSError("disk full")

    monkeypatch.setattr(store_module.os, "fdopen", broken_fdopen)
    with pytest.raises(OSError, match="disk full"):
        with exclusive_lock(lock):
            pass
    monkeypatch.undo()
    assert not lock.exists()
    with exclusive_lock(lock):
        assert lock.exists()


def test_lock_is_exclusive_across_threads(tmp_path):
    lock = tmp_path / ".lock"
    outcomes = []
    start = threading.Barrier(8)

    def worker():
        start.wait()
        try:
            with exclusive_lock(lock):
                outcomes.append("held")
                threading.Event().wait(0.05)
        except Busy:
            outcomes.append("busy")

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(outcomes) == 8
    assert "held" in outcomes
    assert not lock.exists()


def test_lock_held_by_live_process_is_busy(tmp_path):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        (tmp_path / ".lock").write_text(str(child.pid), encoding="utf-8")
        with pytest.raises(Busy, match=str(child.pid)):
            with TrialStore(tmp_path).lock():
                pass
        assert (tmp_path / ".lock").read_text(encoding="utf-8") == str(child.pid)
    finally:
        child.kill()
        child.wait()


def test_lock_with_our_pid_not_held_is_taken_over(tmp_path):
    (tmp_path / ".lock").write_text(str(os.getpid()), encoding="utf-8")
    with TrialStore(tmp_path).lock():
        assert (tmp_path / ".lock").read_text(encoding="utf-8") == str(os.getpid())
        with pytest.raises(Busy, match=str(os.getpid())):
            with TrialStore(tmp_path).lock():
                pass
        assert (tmp_path / ".lock").exists()
    assert not (tmp_path / ".lock").exists()


def test_lock_permission_error_is_busy(tmp_path, monkeypatch):
    def denied(*args, **kwargs):
        raise PermissionError("access denied")

    monkeypatch.setattr(store_module.os, "open", denied)
    with pytest.raises(Busy, match=r"can't be created \(access denied\)"):
        with TrialStore(tmp_path).lock():
            pass
    assert not (tmp_path / ".lock").exists()


def test_lock_release_tolerates_permission_error(tmp_path, monkeypatch):
    path = tmp_path / ".lock"
    with exclusive_lock(path):

        def denied(self, missing_ok=False):
            raise PermissionError("access denied")

        monkeypatch.setattr(store_module.Path, "unlink", denied)
    monkeypatch.undo()
    assert path.exists()
    with exclusive_lock(path):
        pass
    assert not path.exists()


def test_exclusive_lock_helper(tmp_path):
    path = tmp_path / "sub" / "ledger.lock"
    with exclusive_lock(path):
        with pytest.raises(Busy):
            with exclusive_lock(path):
                pass
    assert not path.exists()


def test_waiting_on_a_lock_this_process_holds_fails_at_once(tmp_path):
    path = tmp_path / "ledger.lock"
    with exclusive_lock(path):
        started = time.monotonic()
        with pytest.raises(Busy, match=str(os.getpid())):
            with exclusive_lock(path, wait=5):
                pass
        assert time.monotonic() - started < 0.5


def test_waiting_outlasts_a_lock_with_no_process_id(tmp_path):
    path = tmp_path / "ledger.lock"
    path.write_text("", encoding="utf-8")
    remover = threading.Timer(0.2, path.unlink)
    remover.start()
    try:
        with exclusive_lock(path, wait=5):
            assert path.read_text(encoding="utf-8") == str(os.getpid())
    finally:
        remover.join()
    assert not path.exists()


def test_waiting_gives_up_with_the_last_busy(tmp_path):
    path = tmp_path / "ledger.lock"
    path.write_text("", encoding="utf-8")
    started = time.monotonic()
    with pytest.raises(Busy, match="no process id"):
        with exclusive_lock(path, wait=0.2):
            pass
    assert 0.2 <= time.monotonic() - started < 2
    assert path.read_text(encoding="utf-8") == ""


def test_conditions_round_trip(tmp_path):
    store = TrialStore(tmp_path / "s")
    assert store.conditions() is None
    conditions = {"inSampleStart": "2014-01-01", "inSampleEnd": "2024-12-31", "caps": {"postTax.maxDrawdown": {"min": -0.35}}}
    store.set_conditions(conditions)
    assert TrialStore(tmp_path / "s").conditions() == conditions
    assert sorted(p.name for p in (tmp_path / "s").iterdir()) == ["conditions.json"]
