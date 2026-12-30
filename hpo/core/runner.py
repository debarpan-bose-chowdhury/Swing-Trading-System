"""The run loop: build the study's space, search it in batches of `workers` tries (re-running any try a crash or a stop left
unfinished, with its settings and number), record each result in the store and the lifetime ledger, then gate the best
feasible try: run its neighbours as plateau runs and judge the four checks.

The store is the one source of truth, so a resumed study does exactly what a straight one does: each batch's sampler is
built from the finished search tries in number order and the batch index recorded in the store, and each batch's tries are
asked in one append that records how many points the batch wanted, so a search the sampler ended short stays ended. The
best try's plateau neighbours come from the strategy's limits, not the study's narrower box. A try's key goes into the
ledger before its result is recorded, so a crash in between re-runs the try and adds the same key again (a no-op). Results
come back to the main process, which alone writes the store and the ledger. With workers > 1 the tries run in a spawn
process pool of at most one process per CPU (one evaluator per process, built by the picklable factory); with workers == 1 they run in this process. An
evaluator that raises makes its try failed, with the error text, and the study goes on. Workers ignore Ctrl-C, so a stop
lets the running batch finish.

The store records the conditions its tries were scored under on the first run: the in-sample start and end, the study's caps
(the default caps included), the study itself (strategy, overlays, params as written with their narrowing, goal, sampler,
seed and engine), the caller's fingerprint of the configs, data and code it runs on (so an edited overlay file shows) and the path
of the ledger its tries are counted in, relative to the folder the command runs from (absolute on another drive). A later run or
gate of a store whose tries were scored under other conditions (an unpinned holdout moves as the data grows; a study file
may be edited) is refused, naming what changed, rather than mixing scores. The study's tries and workers stay free: more
tries extend a study, and other workers only move the batch boundaries.

Everything that judges the store happens under its lock, so a second run of a busy study is told it is busy before anything
else: whether the store must be new (run) or started (resume, gate, report), the conditions, and the gate's note of tries
asked but never finished."""

import json
import math
import multiprocessing
import os
import signal
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, Executor, ProcessPoolExecutor, wait
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from hpo.core.objectives import GOALS, Goal, score
from hpo.core.ports import Evaluator, EvaluatorFactory, HoldoutGuard, Judged, OverfittingChecks, TrialResult, Tunable
from hpo.core.sampler import make_sampler
from hpo.core.space import SearchSpace, SpaceError, space_from_plain
from hpo.core.store import TrialStore
from hpo.core.study import StudyError, StudySpec
from hpo.core.tries import TryLedger


@dataclass(frozen=True)
class Outcome:
    """How a study ended: the best feasible try's record (None when none qualified), the gate's verdict, the study's
    finished search tries, the strategy's lifetime try count, the exit code (0 ok, 1 failed or stopped, 3 gate not met), one
    sentence for a person, and whether the sampler ran out of new settings before the study's tries were done."""

    best: dict | None
    gate: Judged | None
    tries_this_run: int
    lifetime: int
    exit_code: int
    message: str
    used_up: bool = False


_WORKER: dict[str, Evaluator] = {}
_POLL_SECONDS = 0.5  # how often the main process wakes while it waits for the pool, so Ctrl-C is seen promptly


def _start_worker(make_evaluator: EvaluatorFactory) -> None:
    """Pool initializer: ignore Ctrl-C (the main process stops after the batch) and build this worker's evaluator."""
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGINT, signal.SIG_IGN)
    _WORKER["evaluator"] = make_evaluator()


def _attempt(evaluator: Evaluator, params: dict, start: str, end: str) -> tuple[TrialResult | None, str | None]:
    try:
        return evaluator.evaluate(dict(params), start, end), None
    except Exception as error:
        return None, f"{type(error).__name__}: {error}"


def _evaluate_in_worker(params: dict, start: str, end: str) -> tuple[TrialResult | None, str | None]:
    return _attempt(_WORKER["evaluator"], params, start, end)


def _pool(workers: int, make_evaluator: EvaluatorFactory) -> Executor:
    """A spawn pool of at most one process per CPU (a batch of `workers` tries then queues on fewer processes)."""
    processes = min(workers, os.cpu_count() or 1)
    return ProcessPoolExecutor(max_workers=processes, mp_context=multiprocessing.get_context("spawn"), initializer=_start_worker,
                               initargs=(make_evaluator,))


class _Evaluations:
    """Runs tries in this process (workers == 1) or a spawn pool, building either only when a try needs it."""

    def __init__(self, workers: int, make_evaluator: EvaluatorFactory, start: str, end: str):
        self._workers, self._make, self._start, self._end = workers, make_evaluator, start, end
        self._evaluator: Evaluator | None = None
        self._executor: Executor | None = None

    def run(self, jobs: list[tuple[int, dict]]) -> Iterator[tuple[int, TrialResult | None, str | None]]:
        """(number, result, error) for each job, as each finishes."""
        if not jobs:
            return
        if self._workers == 1:
            for number, params in jobs:
                if self._evaluator is None:
                    self._evaluator = self._make()
                yield number, *_attempt(self._evaluator, params, self._start, self._end)
            return
        if self._executor is None:
            self._executor = _pool(self._workers, self._make)
        futures = {self._executor.submit(_evaluate_in_worker, params, self._start, self._end): number for number, params in jobs}
        pending = set(futures)
        while pending:
            # A short timed wait, not one long block: on Windows a Ctrl-C handler only runs once the main thread's wait
            # returns, so an untimed wait would hold the "stopping" message (and a second Ctrl-C) until a try finished.
            done, pending = wait(pending, timeout=_POLL_SECONDS, return_when=FIRST_COMPLETED)
            for future in done:
                yield futures[future], *future.result()

    def close(self) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=True, cancel_futures=True)


def _key(params: dict) -> str:
    return json.dumps(params, sort_keys=True)


def _history_value(record: dict) -> float | None:
    """The sampler's view of a finished try: None failed, -inf broke a cap, else its score."""
    if record["status"] == "failed":
        return None
    if record["status"] == "infeasible":
        return -math.inf
    return record["value"]


def study_spaces(spec: StudySpec, tunable: Tunable) -> tuple[SearchSpace, SearchSpace]:
    """The strategy's limits for the tuned settings (untuned ones fixed at their defaults), and the study's box within them."""
    try:
        limits = space_from_plain(*tunable.space(spec.strategy)).subset(list(spec.params), fixed=tunable.defaults(spec.strategy, list(spec.overlays)))
        return limits, limits.narrow({name: {k: v for k, v in entry.items() if k in ("low", "high")} for name, entry in spec.params.items()})
    except SpaceError as error:
        raise StudyError(str(error)) from error


def _locked_day(guard: HoldoutGuard) -> str:
    """The holdout's first day as YYYY-MM-DD, whatever ISO form the guard gives it in."""
    day = guard.first_locked_day()
    try:
        return date.fromisoformat(day).isoformat()
    except (TypeError, ValueError) as error:
        raise StudyError(f"the holdout guard's first locked day must be an ISO date (got {day!r})") from error


def in_sample_end(start: str, locked: str) -> str:
    """The day before the holdout starts; refuses a start that isn't an ISO date or isn't before the holdout."""
    try:
        first = date.fromisoformat(start)
    except (TypeError, ValueError) as error:
        raise StudyError(f"start: must be an ISO date (got {start!r})") from error
    holdout = date.fromisoformat(locked)
    if first >= holdout:
        raise StudyError(f"start {first} is on or after the holdout start {locked}; the study must end before the holdout")
    return (holdout - timedelta(days=1)).isoformat()


class StudyStarted(StudyError):
    """A fresh run asked of a store that already holds tries."""


class StudyNotStarted(StudyError):
    """A resume, gate or report asked of a store that holds no tries."""


_SPAN = (("inSampleStart", "the in-sample start"), ("inSampleEnd", "the in-sample end"))
_STUDY = ("strategy", "overlays", "params", "goal", "sampler", "seed", "engine")


def _conditions(spec: StudySpec, start: str, end: str, fingerprint: str | None, ledger: TryLedger) -> dict:
    study = {"strategy": spec.strategy, "overlays": list(spec.overlays), "params": spec.params, "goal": spec.goal, "sampler": spec.sampler,
             "seed": spec.seed, "engine": spec.engine}
    return json.loads(json.dumps({"inSampleStart": start, "inSampleEnd": end, "caps": spec.caps, "study": study, "fingerprint": fingerprint,
                                  "ledger": _where(ledger.path)}))


def _where(path) -> str:
    """The ledger's path relative to the working folder (the repo root the CLI runs from), so moving the whole folder keeps a
    study resumable; an absolute path when it is on another drive."""
    resolved = Path(path).resolve()
    try:
        return Path(os.path.relpath(resolved)).as_posix()
    except ValueError:  # Windows: another drive has no relative path
        return resolved.as_posix()


def _changes(recorded: dict, now: dict) -> list[str]:
    """What differs between the recorded conditions and these, one phrase each."""
    changes = [f"{label} moved from {recorded.get(key)} to {now[key]}" for key, label in _SPAN if recorded.get(key) != now[key]]
    if recorded.get("caps") != now["caps"]:
        changes.append(f"the caps changed from {_shown(recorded.get('caps'))} to {_shown(now['caps'])}")
    study = recorded.get("study") or {}
    changes += [f"the study's {key} changed from {_shown(study.get(key))} to {_shown(now['study'][key])}" for key in _STUDY
                if study.get(key) != now["study"][key]]
    then, fingerprint = recorded.get("fingerprint"), now["fingerprint"]
    if then != fingerprint:
        changes.append(f"the configs, data or code it runs on changed (fingerprint {_short(then)} to {_short(fingerprint)})")
    if recorded.get("ledger") != now["ledger"]:
        changes.append(f"the lifetime ledger changed from {recorded.get('ledger')} to {now['ledger']}")
    return changes


def _short(fingerprint: str | None) -> str:
    return "none" if fingerprint is None else fingerprint[:12]


def _settle_conditions(store: TrialStore, conditions: dict) -> None:
    """Record the conditions in a store that holds no try yet; refuse a store whose tries were scored under other ones."""
    recorded = store.conditions()
    if not store.records():
        if recorded != conditions:
            store.set_conditions(conditions)
        return
    if recorded is None:
        raise StudyError(f"{store.folder} holds tries but no record of the in-sample span and caps they were scored under (a store "
                         "from before they were recorded); start a new study under another name")
    changes = _changes(recorded, conditions)
    if changes:
        raise StudyError(f"{store.folder}: the conditions changed since its tries were scored ({'; '.join(changes)}); start a new study "
                         "under another name to tune on the new conditions")


def _settle_store(store: TrialStore, fresh: bool | None) -> list[dict]:
    """The store's records; refuses a started store when fresh, an empty one when fresh is False."""
    records = store.records()
    where = Path(store.folder).as_posix()
    if fresh and records:
        raise StudyStarted(f"{where} already holds {len(records)} tries")
    if fresh is False and not records:
        raise StudyNotStarted(f"{where} holds no tries")
    return records


def _shown(value) -> str:
    return json.dumps(value, sort_keys=True) if isinstance(value, dict | list) else str(value)


def _last_day(returns: pd.Series) -> str | None:
    return date.fromisoformat(str(max(returns.index))[:10]).isoformat() if len(returns) else None


def _used_up(search: list[dict]) -> bool:
    """Whether the last search batch came back short (fewer points than it wanted, all of them recorded) and has finished:
    the sampler said the space is used up."""
    if not search:
        return False
    last = max(r["batch"] for r in search)
    members = [r for r in search if r["batch"] == last]
    want, size = members[0].get("want"), members[0].get("size")
    return want is not None and size == len(members) < want and all(r["status"] != "asked" for r in members)


@dataclass
class _Study:
    spec: StudySpec
    limits: SearchSpace
    space: SearchSpace
    goal: Goal
    store: TrialStore
    ledger: TryLedger
    evaluations: _Evaluations
    locked: str
    stop: threading.Event | None
    overfitting: OverfittingChecks

    def stopped(self) -> bool:
        return self.stop is not None and self.stop.is_set()

    def evaluate(self, jobs: list[tuple[int, dict]]) -> None:
        for number, result, error in self.evaluations.run(jobs):
            self._record(number, result, error)

    def _record(self, number: int, result: TrialResult | None, error: str | None) -> None:
        try:
            last = None if result is None else _last_day(result.returns)
        except (TypeError, ValueError):
            index = result.returns.index
            result, error, last = None, f"ContractError: the returns' index must hold ISO session dates (got {index[-1]!r})", None
        if last is not None and last >= self.locked:
            result, error = None, f"HoldoutError: the returns reach {last}, on or after the holdout start {self.locked}"
        if result is None:
            self.store.finished(number, "failed", -math.inf, None, error)
            return
        value, feasible = score(self.goal, result.metrics, self.spec.caps)
        status = "ok" if feasible and math.isfinite(value) else "infeasible"
        self.ledger.add(self.spec.strategy, [result.try_key])
        self.store.finished(number, status, value if status == "ok" else -math.inf, result, None)

    def search(self) -> str:
        """Run the search until it has `tries` tries; returns "done", "short" (the sampler said the space is used up) or
        "stopped" (once the running batch is recorded)."""
        ran = False
        while True:
            records = self.store.records()
            search = [r for r in records if not r["plateau"]]
            jobs = [(r["number"], r["params"]) for r in search if r["status"] == "asked"]
            if not jobs:
                if _used_up(search):
                    return "short"
                if len(search) >= self.spec.tries:
                    return "done"
            if ran and self.stopped():
                return "stopped"
            if not jobs:
                batch, want, points = self._ask(search)
                if not points:
                    return "short"
                jobs = list(enumerate(points, 1 + max((r["number"] for r in records), default=-1)))
                self.store.asked_batch(jobs, batch=batch, want=want)
            self.evaluate(jobs)
            ran = True

    def _ask(self, search: list[dict]) -> tuple[int, int, list[dict]]:
        """The next search batch's index, the points it wants and the sampler's new points (asks only, runs nothing)."""
        batch = 1 + max((r["batch"] for r in search), default=-1)
        want = min(self.spec.workers, self.spec.tries - len(search))
        history = [(r["params"], _history_value(r)) for r in search]
        try:
            points = make_sampler(self.space, self.spec.sampler, self.spec.seed, history, batch).ask(want)
        except SpaceError as error:
            raise StudyError(str(error)) from error
        return batch, want, points

    def settled(self) -> str:
        """How the search ended, without running or recording a try: "short" when the space is used up (a recorded short
        batch, or the sampler has no new point for the next batch), else "done"."""
        search = [r for r in self.store.records() if not r["plateau"]]
        if _used_up(search):
            return "short"
        if len(search) >= self.spec.tries or any(r["status"] == "asked" for r in search):
            return "done"
        return "short" if not self._ask(search)[2] else "done"

    def plateau(self, best: dict) -> list[float] | None:
        """The goal values of the best try's neighbours one step either side within the strategy's limits (not the study's
        box), running each neighbour no finished try holds as a plateau run, in batches of `workers`; None when stopped."""
        try:
            neighbours = self.limits.neighbours(best["params"])
        except SpaceError as error:
            raise StudyError(str(error)) from error
        while True:
            records = self.store.records()
            finished = {_key(r["params"]): r for r in records if r["status"] != "asked"}
            missing = [params for params in neighbours if _key(params) not in finished]
            if not missing:
                return [finished[_key(p)]["value"] if finished[_key(p)]["status"] == "ok" else -math.inf for p in neighbours]
            if self.stopped():
                return None
            unfinished = {_key(r["params"]): r["number"] for r in records if r["plateau"] and r["status"] == "asked"}
            batch = 1 + max((r["batch"] for r in records if not r["plateau"]), default=-1)
            following = 1 + max((r["number"] for r in records), default=-1)
            jobs, new = [], []
            for params in missing[: self.spec.workers]:
                number = unfinished.get(_key(params))
                if number is None:
                    number, following = following, following + 1
                    new.append((number, params))
                jobs.append((number, params))
            self.store.asked_batch(new, batch=batch, plateau=True)
            self.evaluate(jobs)

    def gate(self, ending: str) -> "Outcome":
        records = self.store.records()
        search = [r for r in records if not r["plateau"] and r["status"] != "asked"]
        qualified = [r for r in search if r["status"] == "ok" and r["value"] is not None]
        tries = len(search)
        used_up = ending == "short"
        short = ""
        if used_up:
            short = f"the search space ran out after {tries} of {self.spec.tries} tries, and "
        elif tries < self.spec.tries:
            short = f"the study holds only {tries} of {self.spec.tries} finished tries, and "
        if len(qualified) < 2:
            failed = sum(r["status"] == "failed" for r in search)
            infeasible = sum(r["status"] == "infeasible" for r in search)
            reason = f"{len(qualified)} of {tries} tries finished within the caps ({failed} failed, {infeasible} broke a cap)"
            message = f"no setting qualified: {short}{reason}; the gate needs at least 2."
            return Outcome(None, None, tries, self._lifetime(), 3, message, used_up)
        best = max(qualified, key=lambda r: (r["value"], -r["number"]))
        neighbour_values = self.plateau(best)
        if neighbour_values is None:
            message = f"Stopped during the plateau runs after {tries} tries; resume the study to finish the gate."
            return Outcome(best, None, tries, self._lifetime(), 1, message, used_up)
        lifetime = self._lifetime()
        result = self.overfitting.judge(
            matrix=self.store.returns_matrix([r["number"] for r in qualified]),
            best_returns=self.store.returns(best["number"]),
            n=lifetime,
            purge_sessions=best["lookbackSessions"],
            best_value=best["value"],
            neighbour_values=neighbour_values,
            tolerance=self.goal.tolerance,
        )
        found = f"try {best['number']} ({self.spec.goal} {self.goal.shown(best['value']):.4g})"
        if result.passed:
            message = f"{short}{found} passed all four checks ({lifetime} lifetime tries)."
        else:
            failed = ", ".join(result.checks[name]["label"] for name in result.failed())
            message = f"{short}{found} failed the gate on {failed} ({lifetime} lifetime tries)."
        return Outcome(best, result, tries, lifetime, 0 if result.passed else 3, message[0].upper() + message[1:], used_up)

    def _lifetime(self) -> int:
        return self.ledger.count(self.spec.strategy)


def _run(
    spec: StudySpec,
    tunable: Tunable,
    guard: HoldoutGuard,
    make_evaluator: EvaluatorFactory,
    overfitting: OverfittingChecks,
    start: str,
    folder: Path,
    ledger: TryLedger,
    stop: threading.Event | None,
    search: bool,
    fresh: bool | None,
    fingerprint: str | None,
    warn_unfinished: Callable[[int], None] | None = None,
    finish: Callable[[Outcome], None] | None = None,
) -> Outcome:
    limits, space = study_spaces(spec, tunable)
    locked = _locked_day(guard)
    end = in_sample_end(start, locked)
    store = TrialStore(folder)
    if fresh is False and not store.folder.exists():  # no folder, no lock in it: nothing to wait for, and nothing is written
        _settle_store(store, fresh)
    evaluations = _Evaluations(spec.workers, make_evaluator, start, end)
    with store.lock():
        records = _settle_store(store, fresh)
        _settle_conditions(store, _conditions(spec, start, end, fingerprint, ledger))
        if lost := {r["tryKey"] for r in records if r.get("tryKey")} - ledger.keys(spec.strategy):  # fewer tries make the gate easier
            raise RuntimeError(f"tries ledger shrank: {ledger.path} lost {len(lost)} of the keys of {spec.strategy!r} this study recorded")
        unfinished = sum(r["status"] == "asked" for r in records if not r["plateau"])
        if unfinished and warn_unfinished is not None:
            warn_unfinished(unfinished)
        try:
            study = _Study(spec, limits, space, GOALS[spec.goal], store, ledger, evaluations, locked, stop, overfitting)
            ending = study.search() if search else study.settled()
            if ending == "stopped":
                tries = sum(1 for r in store.records() if not r["plateau"] and r["status"] != "asked")
                message = f"Stopped after {tries} of {spec.tries} tries; resume the study to carry on."
                outcome = Outcome(None, None, tries, ledger.count(spec.strategy), 1, message)
            else:
                outcome = study.gate(ending)
        finally:
            evaluations.close()
        if finish is not None:
            finish(outcome)
        return outcome


def run_study(
    spec: StudySpec,
    *,
    tunable: Tunable,
    guard: HoldoutGuard,
    make_evaluator: EvaluatorFactory,
    overfitting: OverfittingChecks,
    start: str,
    folder: Path,
    ledger: TryLedger,
    stop: threading.Event | None = None,
    fresh: bool | None = None,
    fingerprint: str | None = None,
    finish: Callable[[Outcome], None] | None = None,
) -> Outcome:
    """Run or resume the study in folder over start..the day before the holdout, then gate its best try. fresh True refuses a
    store that already holds tries (StudyStarted), False one that holds none (StudyNotStarted), None either way; fingerprint
    is recorded with the conditions and must match on resume; finish, when given, is called with the outcome while the
    study's lock is still held (to write what depends on it). Raises StudyError for a space the strategy's limits refuse, a
    start on or after the holdout or changed conditions, and Busy (before any of the store's checks) when another run holds
    the study. overfitting: the four checks that gate the best try (the Evaluator's)."""
    return _run(spec, tunable, guard, make_evaluator, overfitting, start, folder, ledger, stop, True, fresh, fingerprint, finish=finish)


def gate_study(
    spec: StudySpec,
    *,
    tunable: Tunable,
    guard: HoldoutGuard,
    make_evaluator: EvaluatorFactory,
    overfitting: OverfittingChecks,
    start: str,
    folder: Path,
    ledger: TryLedger,
    stop: threading.Event | None = None,
    fresh: bool | None = None,
    fingerprint: str | None = None,
    warn_unfinished: Callable[[int], None] | None = None,
    finish: Callable[[Outcome], None] | None = None,
) -> Outcome:
    """Gate the study in folder again without searching: only plateau runs it doesn't hold yet are run. fresh, fingerprint
    and finish as for run_study; warn_unfinished is called under the lock with the number of search tries asked but never
    finished, when there are any."""
    return _run(spec, tunable, guard, make_evaluator, overfitting, start, folder, ledger, stop, False, fresh, fingerprint, warn_unfinished, finish)
