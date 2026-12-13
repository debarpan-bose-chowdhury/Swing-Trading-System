"""The runner: a study runs its tries, records each, counts ok and infeasible tries in the lifetime ledger and gates the
best; a stop or a crash mid-study resumes to the same store as a straight run (Review Focus 1); a try whose backtest raises
is logged as failed and the study goes on (Focus 2); with fewer than two feasible tries the gate says no setting
qualified (Focus 3); the spawn pool gives the same values as in-process evaluation (Focus 5); the holdout and the
strategy's limits are never crossed."""

import itertools
import os
import signal
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pandas as pd
import pytest

from hpo.core import runner
from hpo.core.runner import gate_study, run_study
from hpo.core.store import TrialStore
from hpo.core.study import StudyError, StudySpec
from hpo.core.tries import TryLedger
from tests.hpo.fakes import LOCKED, START, FakeEvaluator, FakeGuard, FakeTunable, fake_factory

CHECKS = {"pbo", "deflatedSharpe", "retention", "plateau"}
SPEC = StudySpec(
    name="fake_study",
    strategy="fake",
    overlays=(),
    params={"a": {}, "b": {}},
    goal="windows.medianExcess",
    caps={},
    sampler="tpe",
    tries=12,
    seed=1,
    workers=1,
)


class Crash(BaseException):
    """A crash the runner must not catch, like the process dying mid-batch."""


class Hooked(FakeEvaluator):
    """A FakeEvaluator that runs hook(call number) before each evaluation."""

    def __init__(self, hook):
        super().__init__()
        self.hook = hook
        self.calls = itertools.count(1)

    def evaluate(self, params, start, end):
        self.hook(next(self.calls))
        return super().evaluate(params, start, end)


def _run(tmp_path, spec=SPEC, factory=None, stop=None, start=START, name="study"):
    return run_study(
        spec,
        tunable=FakeTunable(),
        guard=FakeGuard(),
        make_evaluator=factory or fake_factory(),
        start=start,
        folder=tmp_path / name,
        ledger=TryLedger(tmp_path / f"{name}-tries.json"),
        stop=stop,
    )


def _state(folder):
    return [(r["number"], r["batch"], r["plateau"], r["params"], r["status"], r["value"], r["tryKey"]) for r in TrialStore(folder).records()]


def _counted_keys(folder):
    return {r["tryKey"] for r in TrialStore(folder).records() if r["status"] in ("ok", "infeasible")}


def _thread_pool(workers, make_evaluator):
    return ThreadPoolExecutor(max_workers=workers, initializer=runner._start_worker, initargs=(make_evaluator,))


def test_end_to_end_fake(tmp_path):
    outcome = _run(tmp_path)
    records = TrialStore(tmp_path / "study").records()
    search = [r for r in records if not r["plateau"]]
    assert [r["status"] for r in search] == ["ok"] * 12
    assert [r["number"] for r in search] == list(range(12))
    assert all(r["plateau"] for r in records[12:]) and records[12:]
    ledger = TryLedger(tmp_path / "study-tries.json")
    assert ledger.count("fake") == len(_counted_keys(tmp_path / "study")) == outcome.lifetime
    assert outcome.exit_code in (0, 3)
    assert set(outcome.gate.checks) == CHECKS
    assert outcome.tries_this_run == 12
    best = max(search, key=lambda r: r["value"])
    assert outcome.best["number"] == best["number"] and outcome.best["params"] == best["params"]
    assert (outcome.exit_code == 0) == outcome.gate.passed


def test_evaluator_gets_the_in_sample_span(tmp_path):
    seen = []

    class Recording(FakeEvaluator):
        def evaluate(self, params, start, end):
            seen.append((start, end))
            return super().evaluate(params, start, end)

    _run(tmp_path, spec=replace(SPEC, tries=3), factory=Recording)
    assert seen and set(seen) == {(START, "2025-12-31")}


def test_returns_reaching_the_holdout_fail_the_try(tmp_path):
    class Leaky(FakeEvaluator):
        def evaluate(self, params, start, end):
            result = super().evaluate(params, start, end)
            if params["a"] % 2:
                return replace(result, returns=pd.concat([result.returns, pd.Series([0.0], index=[LOCKED])]))
            return result

    _run(tmp_path, spec=replace(SPEC, tries=6), factory=Leaky)
    for record in TrialStore(tmp_path / "study").records():
        leaked = record["params"]["a"] % 2 == 1
        assert (record["status"] == "failed") == leaked
        assert (record["error"] or "").startswith("HoldoutError") == leaked


def test_rerun_of_a_finished_study_evaluates_nothing(tmp_path):
    first = _run(tmp_path)
    before = _state(tmp_path / "study")

    def refuse(call):
        raise AssertionError("a finished study ran a try again")

    again = _run(tmp_path, factory=lambda: Hooked(refuse))
    assert _state(tmp_path / "study") == before
    assert (again.exit_code, again.best, again.lifetime) == (first.exit_code, first.best, first.lifetime)
    assert again.gate.checks == first.gate.checks


def _straight(tmp_path, spec):
    _run(tmp_path, spec=spec, name="straight")
    return _state(tmp_path / "straight")


def test_review_focus_1_resume_after_stop(tmp_path):
    straight = _straight(tmp_path, SPEC)
    stop = threading.Event()

    def stop_in_second_batch(call):
        if call == 2:
            stop.set()

    stopped = _run(tmp_path, factory=lambda: Hooked(stop_in_second_batch), stop=stop)
    assert stopped.exit_code == 1 and "resume" in stopped.message
    assert [r["status"] for r in TrialStore(tmp_path / "study").records()] == ["ok", "ok"]
    resumed = _run(tmp_path)
    assert _state(tmp_path / "study") == straight
    assert resumed.exit_code in (0, 3)
    assert TryLedger(tmp_path / "study-tries.json").count("fake") == len(_counted_keys(tmp_path / "study"))


def test_review_focus_1_resume_after_crash(tmp_path):
    straight = _straight(tmp_path, SPEC)

    def crash_on_third(call):
        if call == 3:
            raise Crash

    with pytest.raises(Crash):
        _run(tmp_path, factory=lambda: Hooked(crash_on_third))
    records = TrialStore(tmp_path / "study").records()
    assert [r["status"] for r in records] == ["ok", "ok", "asked"]
    asked = records[2]["params"]

    ran = []

    def watch(call):
        ran.append(call)

    _run(tmp_path, factory=lambda: Hooked(watch))
    assert _state(tmp_path / "study") == straight
    assert TrialStore(tmp_path / "study").records()[2]["params"] == asked
    assert len(ran) == len(straight) - 2
    assert TryLedger(tmp_path / "study-tries.json").count("fake") == len(_counted_keys(tmp_path / "study"))


def test_review_focus_1_crash_mid_batch_of_three(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "_pool", _thread_pool)
    spec = replace(SPEC, workers=3)
    straight = _straight(tmp_path, spec)
    lock = threading.Lock()
    finished = []
    real = TrialStore.finished

    def crash_on_fifth_record(self, number, *args):
        with lock:
            finished.append(number)
            if len(finished) == 5:
                raise Crash
        return real(self, number, *args)

    monkeypatch.setattr(TrialStore, "finished", crash_on_fifth_record)
    with pytest.raises(Crash):
        _run(tmp_path, spec=spec)
    monkeypatch.setattr(TrialStore, "finished", real)
    statuses = [r["status"] for r in TrialStore(tmp_path / "study").records()]
    assert statuses[:3] == ["ok"] * 3 and statuses.count("ok") == 4 and len(statuses) == 6

    resumed = _run(tmp_path, spec=spec)
    assert _state(tmp_path / "study") == straight
    assert resumed.exit_code in (0, 3)
    assert TryLedger(tmp_path / "study-tries.json").count("fake") == len(_counted_keys(tmp_path / "study"))


def test_review_focus_1_stop_after_a_batch_of_three(tmp_path, monkeypatch):
    monkeypatch.setattr(runner, "_pool", _thread_pool)
    spec = replace(SPEC, workers=3)
    straight = _straight(tmp_path, spec)
    stop = threading.Event()

    def stop_in_second_batch(call):
        if call == 4:
            stop.set()

    hooked = Hooked(stop_in_second_batch)
    stopped = _run(tmp_path, spec=spec, factory=lambda: hooked, stop=stop)
    assert stopped.exit_code == 1
    assert [r["status"] for r in TrialStore(tmp_path / "study").records()] == ["ok"] * 6
    _run(tmp_path, spec=spec)
    assert _state(tmp_path / "study") == straight


def test_review_focus_2_failed_try(tmp_path):
    spec = replace(SPEC, params={"a": {"low": 0, "high": 2}, "boom": {}}, tries=6)
    outcome = _run(tmp_path, spec=spec)
    search = [r for r in TrialStore(tmp_path / "study").records() if not r["plateau"]]
    failed = [r for r in search if r["params"]["boom"] == 1]
    assert len(search) == 6 and len(failed) == 3
    for record in failed:
        assert (record["status"], record["error"], record["value"], record["tryKey"]) == ("failed", "ValueError: rejected", None, None)
    assert all(r["status"] == "ok" for r in search if r["params"]["boom"] == 0)
    ledger = TryLedger(tmp_path / "study-tries.json")
    assert ledger.count("fake") == len(_counted_keys(tmp_path / "study"))
    assert outcome.exit_code in (0, 3) and outcome.gate is not None
    assert outcome.best["params"]["boom"] == 0


def test_review_focus_3_no_qualifier(tmp_path):
    spec = replace(SPEC, caps={"postTax.cagr": {"min": 5.0}}, tries=4)
    outcome = _run(tmp_path, spec=spec)
    records = TrialStore(tmp_path / "study").records()
    assert [r["status"] for r in records] == ["infeasible"] * 4
    assert outcome.exit_code == 3
    assert outcome.message.startswith("no setting qualified")
    assert "4 broke a cap" in outcome.message
    assert (outcome.best, outcome.gate) == (None, None)
    assert not list((tmp_path / "study").glob("candidate*"))
    assert TryLedger(tmp_path / "study-tries.json").count("fake") == 4


def test_review_focus_3_one_qualifier(tmp_path):
    spec = replace(SPEC, params={"a": {"low": 0, "high": 0}, "boom": {}}, tries=2)
    outcome = _run(tmp_path, spec=spec)
    assert outcome.exit_code == 3 and outcome.message.startswith("no setting qualified: 1 of 2")
    assert outcome.gate is None


def test_space_used_up_ends_short_and_still_gates(tmp_path):
    spec = replace(SPEC, params={"a": {"low": 4, "high": 6}, "b": {"low": 0.4, "high": 0.5}}, sampler="grid", tries=10)
    outcome = _run(tmp_path, spec=spec)
    search = [r for r in TrialStore(tmp_path / "study").records() if not r["plateau"]]
    assert len(search) == 6 and outcome.tries_this_run == 6
    assert "6 of 10" in outcome.message
    assert outcome.gate is not None


def test_review_focus_5_spawn_pool(tmp_path):
    spec = replace(SPEC, params={"a": {"low": 6, "high": 7}, "b": {"low": 0.4, "high": 0.5}, "boom": {}}, sampler="grid", tries=8)
    one = _run(tmp_path, spec=spec, name="one")
    two = _run(tmp_path, spec=replace(spec, workers=2), name="two")

    def values(name):
        return {tuple(sorted(r["params"].items())): (r["status"], r["value"], r["tryKey"]) for r in TrialStore(tmp_path / name).records()}

    assert values("two") == values("one")
    assert [r["error"] for r in TrialStore(tmp_path / "two").records()].count("ValueError: rejected") == 4
    pids = {name: {r["manifest"]["pid"] for r in TrialStore(tmp_path / name).records() if r["manifest"]} for name in ("one", "two")}
    assert pids["one"] == {os.getpid()} and os.getpid() not in pids["two"]
    assert [r["batch"] for r in TrialStore(tmp_path / "two").records() if not r["plateau"]] == [0, 0, 1, 1, 2, 2, 3, 3]
    assert (two.exit_code, two.best["params"], two.lifetime) == (one.exit_code, one.best["params"], one.lifetime)


def test_worker_ignores_ctrl_c(monkeypatch):
    handlers = []
    monkeypatch.setattr(runner, "_WORKER", {})
    monkeypatch.setattr(runner.signal, "signal", lambda *args: handlers.append(args))
    runner._start_worker(fake_factory())
    assert handlers == [(signal.SIGINT, signal.SIG_IGN)]
    assert isinstance(runner._WORKER["evaluator"], FakeEvaluator)


def test_gate_study_regates_without_searching(tmp_path):
    first = _run(tmp_path, spec=replace(SPEC, tries=5))

    def refuse(call):
        raise AssertionError("gate_study ran a try")

    again = gate_study(
        replace(SPEC, tries=5),
        tunable=FakeTunable(),
        guard=FakeGuard(),
        make_evaluator=lambda: Hooked(refuse),
        start=START,
        folder=tmp_path / "study",
        ledger=TryLedger(tmp_path / "study-tries.json"),
    )
    assert again.gate.checks == first.gate.checks and again.exit_code == first.exit_code


@pytest.mark.parametrize("start", [LOCKED, "2026-03-02"])
def test_refuses_holdout(tmp_path, start):
    with pytest.raises(StudyError, match="holdout"):
        _run(tmp_path, start=start)
    assert not (tmp_path / "study").exists()


def test_refuses_a_bad_start(tmp_path):
    with pytest.raises(StudyError, match="start"):
        _run(tmp_path, start="2018-13-01")


def test_narrow_refused(tmp_path):
    with pytest.raises(StudyError, match="outside the strategy's limits"):
        _run(tmp_path, spec=replace(SPEC, params={"a": {"low": -5, "high": 3}}))
    assert not (tmp_path / "study").exists()
