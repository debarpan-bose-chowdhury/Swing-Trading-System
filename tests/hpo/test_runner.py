"""The runner: a study runs its tries, records each, counts ok and infeasible tries in the lifetime ledger and gates the
best; a stop or a crash mid-study resumes to the same store as a straight run (Review Focus 1); a try whose backtest raises
is logged as failed and the study goes on (Focus 2); with fewer than two feasible tries the gate says no setting
qualified (Focus 3); the spawn pool gives the same values as in-process evaluation (Focus 5); the holdout and the
strategy's limits are never crossed."""

import itertools
import json
import os
import signal
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pandas as pd
import pytest

from hpo.core import runner
from hpo.core.runner import gate_study, run_study
from hpo.core.space import space_from_plain
from hpo.core.store import Busy, TrialStore
from hpo.core.study import StudyError, StudySpec
from hpo.core.tries import TryLedger
from tests.hpo.fakes import LOCKED, OVERFITTING, START, FakeEvaluator, FakeGuard, FakeTunable, fake_factory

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


def _run(tmp_path, spec=SPEC, factory=None, stop=None, start=START, name="study", guard=None, **more):
    return run_study(
        spec,
        tunable=FakeTunable(),
        guard=guard or FakeGuard(),
        make_evaluator=factory or fake_factory(),
        overfitting=OVERFITTING,
        start=start,
        folder=tmp_path / name,
        ledger=TryLedger(tmp_path / f"{name}-tries.json"),
        stop=stop,
        **more,
    )


def _conditions(spec=SPEC, start=START, end="2025-12-31", fingerprint=None, ledger=None) -> dict:
    """The conditions a first run of spec records."""
    study = {"strategy": spec.strategy, "overlays": list(spec.overlays), "params": spec.params, "goal": spec.goal, "sampler": spec.sampler,
             "seed": spec.seed, "engine": spec.engine}
    return {"inSampleStart": start, "inSampleEnd": end, "caps": spec.caps, "study": study, "fingerprint": fingerprint, "ledger": ledger}


def _state(folder):
    return [(r["number"], r["batch"], r["plateau"], r["params"], r["status"], r["value"], r["tryKey"]) for r in TrialStore(folder).records()]


def _counted_keys(folder):
    return {r["tryKey"] for r in TrialStore(folder).records() if r["status"] in ("ok", "infeasible")}


def _thread_pool(workers, make_evaluator):
    return ThreadPoolExecutor(max_workers=workers, initializer=runner._start_worker, initargs=(make_evaluator,))


@pytest.fixture
def threads(monkeypatch):
    """Run the pool's batches on threads, with a worker evaluator slot of this test's own."""
    monkeypatch.setattr(runner, "_pool", _thread_pool)
    monkeypatch.setattr(runner, "_WORKER", {})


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
    assert outcome.used_up is False
    assert f"windows.medianExcess {best['value']:.4g})" in outcome.message


class Ulcer(FakeEvaluator):
    """A FakeEvaluator that also reports an ulcer index (a minimised goal): the drawdown's size."""

    def evaluate(self, params, start, end):
        result = super().evaluate(params, start, end)
        return replace(result, metrics=result.metrics | {"postTax.ulcerIndex": -result.metrics["postTax.maxDrawdown"]})


def test_minimised_goal_shows_in_its_own_units_in_the_message(tmp_path):
    outcome = _run(tmp_path, spec=replace(SPEC, goal="postTax.ulcerIndex", tries=6), factory=Ulcer)
    ulcer = outcome.best["metrics"]["postTax.ulcerIndex"]
    assert ulcer > 0 and outcome.best["value"] == -ulcer
    assert f"(postTax.ulcerIndex {ulcer:.4g})" in outcome.message
    assert "-" not in outcome.message.split("(postTax.ulcerIndex ", 1)[1].split(")", 1)[0]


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


def test_returns_without_dates_fail_the_try_and_the_study_goes_on(tmp_path):
    class Undated(FakeEvaluator):
        def evaluate(self, params, start, end):
            result = super().evaluate(params, start, end)
            if params["a"] % 2:
                return replace(result, returns=result.returns.reset_index(drop=True))
            return result

    _run(tmp_path, spec=replace(SPEC, tries=6), factory=Undated)
    records = TrialStore(tmp_path / "study").records()
    search = [r for r in records if not r.get("plateau")]
    assert len(search) == 6 and all(r["status"] != "asked" for r in records)
    for record in records:
        undated = record["params"]["a"] % 2 == 1
        assert (record["status"] == "failed") == undated
        assert (record["error"] or "").startswith("ContractError") == undated
    assert _run(tmp_path, spec=replace(SPEC, tries=6), factory=Undated).tries_this_run == 6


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


def test_review_focus_1_crash_mid_batch_of_three(tmp_path, monkeypatch, threads):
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


def test_review_focus_1_stop_after_a_batch_of_three(tmp_path, threads):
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


def test_a_ledger_that_lost_this_studys_keys_stops_the_gate(tmp_path):
    """S1-HPO-038: fewer lifetime tries make the deflated Sharpe check easier."""
    _run(tmp_path)
    path = tmp_path / "study-tries.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["strategies"]["fake"].pop()
    path.write_text(json.dumps(doc), encoding="utf-8")
    with pytest.raises(RuntimeError, match="tries ledger shrank.* lost 1 of the keys of 'fake'"):
        _run(tmp_path)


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
    assert outcome.used_up is True


def test_space_used_up_without_a_qualifier_says_so(tmp_path):
    spec = replace(SPEC, params={"a": {"low": 0, "high": 0}, "boom": {}}, sampler="grid", tries=10)
    outcome = _run(tmp_path, spec=spec)
    assert outcome.exit_code == 3 and outcome.gate is None
    assert outcome.used_up is True


def test_each_batch_is_asked_in_one_append(tmp_path, monkeypatch, threads):
    calls = []
    real = TrialStore.asked_batch

    def spy(self, entries, **fields):
        calls.append(([number for number, _ in entries], fields))
        return real(self, entries, **fields)

    monkeypatch.setattr(TrialStore, "asked_batch", spy)
    _run(tmp_path, spec=replace(SPEC, workers=3, tries=7))
    search = [(numbers, fields) for numbers, fields in calls if not fields.get("plateau")]
    plateau = [(numbers, fields) for numbers, fields in calls if fields.get("plateau")]
    assert [numbers for numbers, _ in search] == [[0, 1, 2], [3, 4, 5], [6]]
    assert [(fields["batch"], fields["want"]) for _, fields in search] == [(0, 3), (1, 3), (2, 1)]
    assert plateau and all(1 <= len(numbers) <= 3 for numbers, _ in plateau)
    records = TrialStore(tmp_path / "study").records()
    assert [r["number"] for r in records if r["plateau"]] == [n for numbers, _ in plateau for n in numbers]


USED_UP = replace(SPEC, params={"a": {"low": 4, "high": 6}, "b": {"low": 0.4, "high": 0.5}}, sampler="grid", tries=10, workers=4)


def test_used_up_study_stays_done(tmp_path, monkeypatch, threads):
    first = _run(tmp_path, spec=USED_UP)
    search = [r for r in TrialStore(tmp_path / "study").records() if not r["plateau"]]
    assert [(r["batch"], r["want"], r["size"]) for r in search] == [(0, 4, 4)] * 4 + [(1, 4, 2)] * 2
    assert "ran out after 6 of 10" in first.message
    before = _state(tmp_path / "study")

    def no_sampler(*args, **kwargs):
        raise AssertionError("a used-up study asked the sampler again")

    def refuse(call):
        raise AssertionError("a used-up study ran a try again")

    monkeypatch.setattr(runner, "make_sampler", no_sampler)
    again = _run(tmp_path, spec=USED_UP, factory=lambda: Hooked(refuse))
    assert _state(tmp_path / "study") == before
    assert (again.exit_code, again.best, again.tries_this_run, again.lifetime, again.message) == (
        first.exit_code,
        first.best,
        first.tries_this_run,
        first.lifetime,
        first.message,
    )
    assert again.gate.checks == first.gate.checks


def test_a_torn_batch_is_not_taken_for_a_used_up_space(tmp_path, threads):
    folder = tmp_path / "study"
    TrialStore(folder).set_conditions(_conditions(ledger=runner._where(tmp_path / "study-tries.json")))  # as a first run records them
    TrialStore(folder).asked_batch([(0, {"a": 6, "b": 0.5}), (1, {"a": 5, "b": 0.5}), (2, {"a": 7, "b": 0.5})], batch=0, want=3)
    log = folder / "trials.jsonl"
    log.write_text("".join(log.read_text(encoding="utf-8").splitlines(keepends=True)[:2]), encoding="utf-8")
    outcome = _run(tmp_path, spec=replace(SPEC, workers=3, tries=6))
    search = [r for r in TrialStore(folder).records() if not r["plateau"]]
    assert len(search) == 6 and all(r["status"] == "ok" for r in search)
    assert "ran out" not in outcome.message
    assert outcome.used_up is False


def test_holdout_day_is_compared_as_a_date(tmp_path):
    guard = FakeGuard("20260101")
    with pytest.raises(StudyError, match="is on or after the holdout start 2026-01-01; the study must end before the holdout$"):
        _run(tmp_path, start=LOCKED, guard=guard)
    seen = []

    class Leaky(FakeEvaluator):
        def evaluate(self, params, start, end):
            seen.append(end)
            result = super().evaluate(params, start, end)
            if params["a"] % 2:
                return replace(result, returns=pd.concat([result.returns, pd.Series([0.0], index=[LOCKED])]))
            return result

    _run(tmp_path, spec=replace(SPEC, tries=6), factory=Leaky, guard=guard)
    assert set(seen) == {"2025-12-31"}
    for record in TrialStore(tmp_path / "study").records():
        leaked = record["params"]["a"] % 2 == 1
        assert (record["status"] == "failed") == leaked
        assert (record["error"] or "").startswith("HoldoutError") == leaked


def _limits_neighbours(spec, best):
    space = space_from_plain(*FakeTunable().space("fake")).subset(list(spec.params), fixed=FakeTunable().defaults("fake", []))
    return space.neighbours(best)


def _key(params):
    return tuple(sorted(params.items()))


def test_plateau_neighbours_step_past_the_study_box(tmp_path):
    spec = replace(SPEC, params={"a": {"low": 4, "high": 6}, "b": {"low": 0.4, "high": 0.5}}, sampler="grid", tries=6)
    outcome = _run(tmp_path, spec=spec)
    records = TrialStore(tmp_path / "study").records()
    searched = {_key(r["params"]) for r in records if not r["plateau"]}
    expected = {_key(p) for p in _limits_neighbours(spec, outcome.best["params"])}
    outside = {key for key in expected if key not in searched}
    assert outside
    assert {_key(r["params"]) for r in records if r["plateau"]} == outside


def test_plateau_neighbours_of_a_setting_narrowed_to_one_value(tmp_path):
    spec = replace(SPEC, params={"a": {"low": 6, "high": 6}, "b": {"low": 0.4, "high": 0.6}}, sampler="grid", tries=3)
    outcome = _run(tmp_path, spec=spec)
    assert outcome.best["params"]["a"] == 6
    plateau = [r["params"] for r in TrialStore(tmp_path / "study").records() if r["plateau"]]
    assert {(p["a"], p["b"]) for p in plateau} >= {(5, outcome.best["params"]["b"]), (7, outcome.best["params"]["b"])}
    assert {_key(p) for p in _limits_neighbours(spec, outcome.best["params"])} >= {_key(p) for p in plateau}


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
        overfitting=OVERFITTING,
        start=START,
        folder=tmp_path / "study",
        ledger=TryLedger(tmp_path / "study-tries.json"),
    )
    assert again.gate.checks == first.gate.checks and again.exit_code == first.exit_code


@pytest.mark.parametrize("workers", [1, 3, 4])
def test_gate_study_on_a_used_up_study_says_so(tmp_path, threads, workers):
    spec = replace(USED_UP, workers=workers)
    first = _run(tmp_path, spec=spec)
    before = _state(tmp_path / "study")
    again = gate_study(
        spec,
        tunable=FakeTunable(),
        guard=FakeGuard(),
        make_evaluator=FakeEvaluator, overfitting=OVERFITTING,
        start=START,
        folder=tmp_path / "study",
        ledger=TryLedger(tmp_path / "study-tries.json"),
    )
    assert first.used_up and again.used_up
    assert again.message == first.message
    assert _state(tmp_path / "study") == before


@pytest.mark.parametrize("start", [LOCKED, "2026-03-02"])
def test_refuses_holdout(tmp_path, start):
    with pytest.raises(StudyError, match=f"^start {start} is on or after the holdout start 2026-01-01; the study must end before the holdout$"):
        _run(tmp_path, start=start)
    assert not (tmp_path / "study").exists()


def test_refuses_a_bad_start(tmp_path):
    with pytest.raises(StudyError, match=r"^start: must be an ISO date \(got '2018-13-01'\)$"):
        _run(tmp_path, start="2018-13-01")


def test_narrow_refused(tmp_path):
    with pytest.raises(StudyError, match="outside the strategy's limits"):
        _run(tmp_path, spec=replace(SPEC, params={"a": {"low": -5, "high": 3}}))
    assert not (tmp_path / "study").exists()


def test_the_store_records_the_span_caps_and_study(tmp_path):
    spec = replace(SPEC, tries=3, caps={"postTax.maxDrawdown": {"min": -0.5}}, params={"a": {"low": 2, "high": 9}, "b": {}}, engine="fake")
    _run(tmp_path, spec=spec, fingerprint="f" * 64)
    assert TrialStore(tmp_path / "study").conditions() == {
        "inSampleStart": START, "inSampleEnd": "2025-12-31", "caps": {"postTax.maxDrawdown": {"min": -0.5}},
        "study": {"strategy": "fake", "overlays": [], "params": {"a": {"low": 2, "high": 9}, "b": {}}, "goal": "windows.medianExcess",
                  "sampler": "tpe", "seed": 1, "engine": "fake"},
        "fingerprint": "f" * 64, "ledger": runner._where(tmp_path / "study-tries.json")}


def test_resume_refuses_a_moved_span(tmp_path):
    _run(tmp_path, spec=replace(SPEC, tries=3))
    before = _state(tmp_path / "study")
    with pytest.raises(StudyError, match="in-sample end moved from 2025-12-31 to 2025-06-30"):
        _run(tmp_path, spec=replace(SPEC, tries=6), guard=FakeGuard("2025-07-01"))
    with pytest.raises(StudyError, match="in-sample start moved from 2018-01-01 to 2018-02-01"):
        _run(tmp_path, spec=replace(SPEC, tries=6), start="2018-02-01")
    with pytest.raises(StudyError, match="the in-sample end moved"):
        gate_study(replace(SPEC, tries=3), tunable=FakeTunable(), guard=FakeGuard("2025-07-01"), make_evaluator=fake_factory(), overfitting=OVERFITTING,
                   start=START, folder=tmp_path / "study", ledger=TryLedger(tmp_path / "study-tries.json"))
    assert _state(tmp_path / "study") == before


def test_resume_refuses_other_caps(tmp_path):
    _run(tmp_path, spec=replace(SPEC, tries=3))
    with pytest.raises(StudyError, match=r'the caps changed from \{\} to \{"postTax\.maxDrawdown": \{"min": -0\.35\}\}'):
        _run(tmp_path, spec=replace(SPEC, tries=6, caps={"postTax.maxDrawdown": {"min": -0.35}}))


def test_a_store_without_recorded_conditions_is_refused(tmp_path):
    TrialStore(tmp_path / "study").asked_batch([(0, {"a": 6, "b": 0.5})], batch=0)
    with pytest.raises(StudyError, match="no record of the in-sample span and caps"):
        _run(tmp_path)


def test_a_store_without_tries_takes_the_new_conditions(tmp_path):
    TrialStore(tmp_path / "study").set_conditions(_conditions(start="2010-01-01", end="2011-01-01"))
    _run(tmp_path, spec=replace(SPEC, tries=3))
    assert TrialStore(tmp_path / "study").conditions()["inSampleStart"] == START


@pytest.mark.parametrize(("change", "named"), [
    ({"goal": "postTax.cagr"}, "the study's goal changed from windows.medianExcess to postTax.cagr"),
    ({"sampler": "random"}, "the study's sampler changed from tpe to random"),
    ({"seed": 2}, "the study's seed changed from 1 to 2"),
    ({"params": {"a": {"low": 3}, "b": {}}}, "the study's params changed from {\"a\": {}, \"b\": {}} to {\"a\": {\"low\": 3}, \"b\": {}}"),
    ({"overlays": ("more.json",)}, "the study's overlays changed from [] to [\"more.json\"]"),
    ({"engine": "other"}, "the study's engine changed from None to other"),
])
def test_resume_refuses_another_study(tmp_path, change, named):
    _run(tmp_path, spec=replace(SPEC, tries=3))
    before = _state(tmp_path / "study")
    with pytest.raises(StudyError, match="changed since its tries were scored") as raised:
        _run(tmp_path, spec=replace(SPEC, tries=6, **change))
    assert named in str(raised.value)
    assert _state(tmp_path / "study") == before


def test_resume_refuses_other_configs(tmp_path):
    _run(tmp_path, spec=replace(SPEC, tries=3), fingerprint="a" * 64)
    with pytest.raises(StudyError, match=f"fingerprint {'a' * 12} to {'b' * 12}"):
        _run(tmp_path, spec=replace(SPEC, tries=6), fingerprint="b" * 64)
    with pytest.raises(StudyError, match=f"fingerprint {'a' * 12} to none"):
        gate_study(replace(SPEC, tries=3), tunable=FakeTunable(), guard=FakeGuard(), make_evaluator=fake_factory(), overfitting=OVERFITTING, start=START,
                   folder=tmp_path / "study", ledger=TryLedger(tmp_path / "study-tries.json"))


def test_resume_refuses_another_ledger(tmp_path):
    _run(tmp_path, spec=replace(SPEC, tries=3))
    before = _state(tmp_path / "study")
    for scorer in (run_study, gate_study):
        with pytest.raises(StudyError, match="the lifetime ledger changed from .*study-tries.json to .*other-tries.json"):
            scorer(replace(SPEC, tries=6), tunable=FakeTunable(), guard=FakeGuard(), make_evaluator=fake_factory(), overfitting=OVERFITTING, start=START,
                   folder=tmp_path / "study", ledger=TryLedger(tmp_path / "other-tries.json"))
    assert _state(tmp_path / "study") == before
    assert not (tmp_path / "other-tries.json").exists()


def test_resume_with_more_tries_or_other_workers_is_accepted(tmp_path, threads):
    _run(tmp_path, spec=replace(SPEC, tries=3), fingerprint="a" * 64)
    _run(tmp_path, spec=replace(SPEC, tries=6, workers=2), fingerprint="a" * 64)
    assert len([r for r in TrialStore(tmp_path / "study").records() if not r["plateau"]]) == 6


def test_fresh_refuses_a_started_store_and_writes_nothing(tmp_path):
    _run(tmp_path, spec=replace(SPEC, tries=3))
    before = _state(tmp_path / "study")
    with pytest.raises(runner.StudyStarted, match="already holds"):
        _run(tmp_path, spec=replace(SPEC, tries=6), fresh=True)
    assert _state(tmp_path / "study") == before


def test_not_fresh_refuses_an_empty_store_and_writes_nothing(tmp_path):
    with pytest.raises(runner.StudyNotStarted, match="holds no tries"):
        _run(tmp_path, fresh=False)
    with pytest.raises(runner.StudyNotStarted, match="holds no tries"):
        gate_study(SPEC, tunable=FakeTunable(), guard=FakeGuard(), make_evaluator=fake_factory(), overfitting=OVERFITTING,
                   start=START, folder=tmp_path / "study",
                   ledger=TryLedger(tmp_path / "study-tries.json"), fresh=False)
    assert not (tmp_path / "study").exists()
    (tmp_path / "study").mkdir()
    with pytest.raises(runner.StudyNotStarted):
        _run(tmp_path, fresh=False)
    assert list((tmp_path / "study").iterdir()) == []


def test_a_busy_store_is_busy_before_it_is_judged(tmp_path):
    _run(tmp_path, spec=replace(SPEC, tries=3))
    (tmp_path / "study/.lock").write_text(str(os.getppid()))
    for fresh in (True, False, None):
        with pytest.raises(Busy):
            _run(tmp_path, spec=replace(SPEC, tries=6, goal="postTax.cagr"), fresh=fresh)
    with pytest.raises(Busy):
        gate_study(SPEC, tunable=FakeTunable(), guard=FakeGuard(), make_evaluator=fake_factory(), overfitting=OVERFITTING,
                   start=START, folder=tmp_path / "study",
                   ledger=TryLedger(tmp_path / "study-tries.json"), warn_unfinished=lambda count: pytest.fail("warned before the lock"))


def test_gate_warns_about_unfinished_tries_under_the_lock(tmp_path):
    _run(tmp_path, spec=replace(SPEC, tries=3))
    TrialStore(tmp_path / "study").asked_batch([(99, {"a": 1, "b": 0.1})], batch=50, want=1)
    seen = []

    def warn(count):
        seen.append((count, (tmp_path / "study/.lock").exists()))

    gate_study(replace(SPEC, tries=3), tunable=FakeTunable(), guard=FakeGuard(), make_evaluator=fake_factory(), overfitting=OVERFITTING, start=START,
               folder=tmp_path / "study", ledger=TryLedger(tmp_path / "study-tries.json"), warn_unfinished=warn)
    assert seen == [(1, True)]


def test_finish_is_called_with_the_outcome_under_the_lock(tmp_path):
    seen = []
    outcome = _run(tmp_path, spec=replace(SPEC, tries=3), finish=lambda o: seen.append((o, (tmp_path / "study/.lock").exists())))
    assert seen == [(outcome, True)]
    seen.clear()
    again = gate_study(replace(SPEC, tries=3), tunable=FakeTunable(), guard=FakeGuard(), make_evaluator=fake_factory(), overfitting=OVERFITTING, start=START,
                       folder=tmp_path / "study", ledger=TryLedger(tmp_path / "study-tries.json"),
                       finish=lambda o: seen.append((o, (tmp_path / "study/.lock").exists())))
    assert seen == [(again, True)]


def test_the_pool_runs_at_most_one_process_per_cpu(monkeypatch):
    """A batch still holds `workers` tries (so the batches don't depend on the machine); the pool runs them on at most one
    process per CPU."""
    monkeypatch.setattr(runner.os, "cpu_count", lambda: 2)
    pool = runner._pool(8, fake_factory())
    try:
        assert pool._max_workers == 2
    finally:
        pool.shutdown()
    monkeypatch.setattr(runner.os, "cpu_count", lambda: None)
    pool = runner._pool(3, fake_factory())
    try:
        assert pool._max_workers == 1
    finally:
        pool.shutdown()


def test_the_main_process_wakes_while_the_pool_works(threads, monkeypatch):
    """The wait for the pool is timed, so the main process wakes while a try still runs. On Windows a Ctrl-C handler only
    runs when the main thread's wait returns; an untimed wait held the "stopping" message until a try finished (seen on
    Beast, 14 Dec 2026)."""
    release = threading.Event()

    class Slow:
        def evaluate(self, params, start, end):
            release.wait(10)
            return params["x"]

    waits = []
    real_wait = runner.wait

    def watched(pending, timeout=None, return_when=None):
        done, rest = real_wait(pending, timeout=timeout, return_when=return_when)
        waits.append((timeout, len(done)))
        if not done:  # the main process woke with the try still running: let the try finish
            release.set()
        return done, rest

    monkeypatch.setattr(runner, "wait", watched)
    monkeypatch.setattr(runner, "_POLL_SECONDS", 0.05)
    evaluations = runner._Evaluations(2, Slow, START, LOCKED)
    try:
        results = sorted(evaluations.run([(0, {"x": 1}), (1, {"x": 2})]))
    finally:
        evaluations.close()
    assert results == [(0, 1, None), (1, 2, None)]
    assert all(timeout == 0.05 for timeout, _ in waits)
    assert waits[0][1] == 0


def test_a_holdout_guard_giving_no_iso_date_is_refused():
    from types import SimpleNamespace

    from hpo.core import runner as core_runner
    from hpo.core.study import StudyError

    assert core_runner._locked_day(SimpleNamespace(first_locked_day=lambda: "2024-12-11")) == "2024-12-11"
    for bad in ("11/12/2024", None):
        with pytest.raises(StudyError, match="first locked day must be an ISO date"):
            core_runner._locked_day(SimpleNamespace(first_locked_day=lambda bad=bad: bad))
