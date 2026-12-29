"""The command line (hpo/run.py): engines chosen by name (the fake engine runs a study end to end, an unknown one is
refused); --check writes nothing; a second run of a busy study exits 2 and writes nothing (Review
Focus 4); run, resume, gate and report on the synthetic world and on the fakes; the holdout command, with --reopen-holdout
only for a strategy already opened; the candidate overlay; Ctrl-C; exit codes and one-line errors; the shipped study files;
the seeded ledger; and the acceptance runs (Task 13): a 12-try study stopped after its first batch, resumed, finished,
gated and reported, on the synthetic world in this process and on the fake engine in a spawn pool."""

import contextlib
import io
import json
import os
import signal
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from backtest import data as bt_data
from evaluator.api import CHECK_LABELS, GateResult
from hpo import engines
from hpo import run as cli
from hpo.adapters.swing import ENGINE as SWING
from hpo.adapters.swing import SwingTunable, check_overlays
from hpo.core import runner
from hpo.core.runner import study_spaces
from hpo.core.store import TrialStore
from hpo.core.study import load_study
from hpo.core.tries import TryLedger
from tests.backtest.engine import test_runner as tr
from tests.hpo import fakes
from tests.hpo.fakes import FakeEvaluator, FakeGuard

REPO = Path(__file__).resolve().parents[2]
STUDIES = REPO / "hpo/studies"
STRATEGY = "momentum_rotation"  # backtest.json's strategy, as a study names it: its lifetime tries are counted per strategy
MONTHLY_STUDY = "vol_adjusted_monthly_core_v1"
TOP_N = [f"{r}_{g}_top_n" for r in ("bull", "trend", "weak", "bear") for g in ("largecap", "midcap", "smallcap")]
LOOKBACK = [n.replace("top_n", "lookback") for n in TOP_N]


def call(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


@contextlib.contextmanager
def ctrl_c_after_the_first_try():
    """One Ctrl-C, sent right after the first try's result is recorded (in the main process, which alone writes the store)."""
    finished = TrialStore.finished
    calls = []

    def record(store, *args, **kwargs):
        finished(store, *args, **kwargs)
        calls.append(args[0])
        if len(calls) == 1:
            signal.raise_signal(signal.SIGINT)

    with patch.object(TrialStore, "finished", record):
        yield calls


def counted(records: list[dict]) -> set[str]:
    """The try keys the lifetime ledger counts: finished tries that didn't fail, plateau runs included."""
    return {r["tryKey"] for r in records if r["status"] in ("ok", "infeasible")}


def check_acceptance(test, folder: Path, ledger: Path, strategy: str, study: str, workers: int, tries: int, more: tuple[str, ...] = ()) -> None:
    """Run a study of `tries` tries, stop it once its first batch (`workers` tries) is recorded, resume it to the end and check
    that it judged the four checks (with plateau runs) and wrote both reports, that no finished try was run again and that
    the ledger counts each distinct try once."""
    with ctrl_c_after_the_first_try():
        code, out, err = call("run", study, *more)
    test.assertEqual(code, 1, err)
    test.assertIn("stopping once the running tries are recorded", err)
    test.assertIn("stopped; resume with: uv run --project hpo python -m hpo.run resume", err)
    stopped = TrialStore(folder).records()
    test.assertEqual([(r["number"], r["batch"], r["status"] != "asked") for r in stopped], [(n, 0, True) for n in range(workers)])
    test.assertEqual(json.loads((folder / "report.json").read_text(encoding="utf-8"))["exitCode"], 1)  # the stopped run reports too
    test.assertFalse((folder / "candidate.json").exists())
    code, out, err = call("resume", study, *more)
    test.assertIn(code, (0, 3), err)
    test.assertEqual(err, "")
    records = TrialStore(folder).records()
    search = [r for r in records if not r["plateau"]]
    test.assertEqual([r["number"] for r in search], list(range(tries)))
    test.assertTrue(all(r["status"] != "asked" for r in records))
    test.assertEqual(records[:workers], stopped)
    test.assertEqual(len({json.dumps(r["params"], sort_keys=True) for r in records}), len(records))
    report = json.loads((folder / "report.json").read_text(encoding="utf-8"))
    test.assertEqual((report["exitCode"], report["summary"]["triesThisStudy"]), (code, tries))
    test.assertEqual(set(report["gate"]["checks"]), set(CHECK_LABELS))  # all four checks were judged
    test.assertEqual(report["gate"]["passed"], code == 0)
    test.assertTrue(any(r["plateau"] for r in records))
    test.assertTrue((folder / "report.html").read_text(encoding="utf-8").startswith("<!DOCTYPE html>"))
    test.assertEqual((folder / "candidate.json").exists(), code == 0)
    test.assertEqual(code == 0, "open the holdout with:" in out)
    test.assertEqual(TryLedger(ledger).count(strategy), len(counted(records)))
    test.assertEqual(report["summary"]["lifetimeTries"], len(counted(records)))


# --- the synthetic world -----------------------------------------------------------------------------------------------
class CliWorld(tr.Runner):
    """The runner tests' synthetic world (holdout pinned at days[560]) with a small momentum_rotation study file in it."""

    def study(self, name: str = "tiny", **fields) -> str:
        data = {"name": name, "strategy": STRATEGY, "params": {"atr_multiplier": {"low": 2.5, "high": 3.5}},
                "goal": "postTax.cagr", "sampler": "grid", "tries": 3, "seed": 1, "workers": 1} | fields
        path = Path("hpo/studies") / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return str(path)


class TestCliOnTheSyntheticWorld(CliWorld):
    def test_check_writes_nothing(self):
        study = self.study()
        before = files(self.root)
        code, out, err = call("--check", study)
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(files(self.root), before)
        self.assertFalse(Path("hpo/data").exists())
        self.assertIn(f"holdout starts {self.hstart}", out)
        self.assertIn(f"to {self.days[559]}", out)
        self.assertIn(f"lifetime tries for {STRATEGY}: 0", out)
        self.assertIn(f"study tiny: engine swing, strategy {STRATEGY}", out)
        self.assertIn("tries: 3", out)

    def test_review_focus_4_busy(self):
        study = self.study()
        lock = Path("hpo/data/tiny/.lock")
        lock.parent.mkdir(parents=True)
        lock.write_text(str(os.getppid()))  # a running process that isn't this one holds the study
        before = files(self.root)
        code, out, err = call("run", study)
        self.assertEqual(code, 2)
        self.assertEqual(err.strip(), "busy: another run holds hpo/data/tiny/.lock")
        self.assertEqual(files(self.root), before)

    def test_run_resume_gate_and_report(self):
        overlay = Path("ledger_overlay.json")
        overlay.write_text(json.dumps({"ledger": {"writeOffShare": 0.0}}), encoding="utf-8")
        study = self.study(overlays=[overlay.as_posix()])
        code, out, err = call("run", study)
        self.assertIn(code, (0, 3), err)
        self.assertEqual(err, "")
        folder = Path("hpo/data/tiny")
        records = TrialStore(folder).records()
        self.assertEqual(len([r for r in records if not r["plateau"]]), 3)
        self.assertTrue(all(r["status"] in ("ok", "infeasible") for r in records), [r["error"] for r in records])
        rep = json.loads((folder / "report.json").read_text(encoding="utf-8"))
        self.assertEqual((rep["exitCode"], rep["summary"]["holdoutOpenings"]), (code, 0))
        self.assertTrue((folder / "report.html").exists())
        self.assertEqual((folder / "candidate.json").exists(), code == 0)
        lifetime = TryLedger(Path("hpo/tries.json")).count(STRATEGY)
        self.assertEqual(lifetime, len({r["tryKey"] for r in records}))
        self.assertEqual(TrialStore(folder).conditions()["inSampleEnd"], self.days[559])
        state = files(folder / "returns")
        again, out, err = call("run", study)
        self.assertEqual(again, 1)
        self.assertIn("resume with: uv run --project hpo python -m hpo.run resume", err)
        self.assertEqual((call("resume", study)[0], call("gate", study)[0], call("report", study)[0]), (code, code, 0))
        self.assertEqual(TrialStore(folder).records(), records)
        self.assertEqual(files(folder / "returns"), state)
        overlay.write_text(json.dumps({"_note": "a note changes nothing", "ledger": {"writeOffShare": 0.0}}), encoding="utf-8")
        self.assertEqual(call("report", study)[0], 0)
        overlay.write_text(json.dumps({"ledger": {"writeOffShare": 0.01}}), encoding="utf-8")
        code, out, err = call("resume", study)
        self.assertEqual(code, 1)
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertIn("the configs, data or code it runs on changed (fingerprint", err)
        self.assertEqual(TrialStore(folder).records(), records)
        overlay.write_text(json.dumps({"ledger": {"writeOffShare": 0.0}}), encoding="utf-8")
        self.assertEqual(call("report", study)[0], 0)
        def edit_close(day: int) -> None:
            rows = self.frames["L1"]
            row = rows[rows.Date == self.days[day]].copy()
            row["Close"] = row.Close * 1.01
            self.market.write(row)

        edit_close(600)  # on or after the holdout start: never read
        self.assertEqual(call("report", study)[0], 0)
        edit_close(300)  # in sample
        again, out, err = call("resume", study)
        self.assertEqual(again, 1)
        self.assertIn("the configs, data or code it runs on changed (fingerprint", err)
        self.assertEqual(TrialStore(folder).records(), records)

    def test_acceptance_e2e(self):
        """A momentum_rotation study on the swing engine with one worker: stopped after the first batch, resumed, finished, gated (with
        a plateau run) and reported; the holdout file is unchanged and the holdout is never opened. Each backtest takes seconds
        here, so the study is the smallest that still does all of that: two tries (two batches), both within the caps (the
        gate needs two), on a box of two points whose best has one neighbour left to run. regime_sma_slow's high limit (400)
        also starts the study later, so each backtest is shorter. The 12-try flow runs on the fake engine in
        test_acceptance_spawn_pool. The goal is postTax.cagr because the synthetic world's span is too short for the yearly
        windows, so windows.medianExcess has no value there."""
        study = self.study("acceptance", params={"regime_sma_slow": {"low": 200, "high": 201}}, goal="postTax.cagr",
                           sampler="tpe", tries=2)
        holdout = self.hfile.read_bytes()
        folder = Path("hpo/data/acceptance")
        check_acceptance(self, folder, Path("hpo/tries.json"), STRATEGY, study, workers=1, tries=2)
        self.assertEqual(TrialStore(folder).conditions()["study"]["engine"], "swing")
        self.assertEqual(self.hfile.read_bytes(), holdout)
        self.assertEqual(json.loads(holdout)["strategies"], {})
        self.assertFalse(Path("backtest/holdout.json").exists())

    def test_check_refuses_an_unknown_setting(self):
        study = self.study(params={"atr_multiplier": {}, "noSuchSetting": {}})
        code, out, err = call("--check", study)
        self.assertEqual((code, out, err), (1, "", "error: unknown settings: noSuchSetting\n"))

    def test_check_without_strategy_home_is_one_line(self):
        study = self.study()
        with patch.dict(os.environ, {"STRATEGY_HOME": ""}):
            code, out, err = call("--check", study)
        self.assertEqual(code, 1)
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertRegex(err, r"^error: .*STRATEGY_HOME")

    def test_check_refuses_overlays_that_give_invalid_settings(self):
        out_of_range = Path("keep99.json")
        out_of_range.write_text(json.dumps({"strategy": {"params": {"keep_rank": 99}}}), encoding="utf-8")
        study = self.study(params={"atr_multiplier": {}}, overlays=[out_of_range.as_posix()])
        code, out, err = call("--check", study)
        self.assertEqual(code, 1)
        self.assertRegex(err, r"^error: momentum_rotation: with the overlays .* the settings are invalid: .*keep_rank")

    def test_a_tri_short_of_the_span_is_refused_before_any_try(self):
        self.tri(last=340)
        study = self.study()
        for argv in (("--check", study), ("run", study)):
            code, out, err = call(*argv)
            self.assertEqual(code, 1)
            self.assertEqual(len(err.strip().splitlines()), 1)
            self.assertIn("TRI", err)
        self.assertFalse(Path("hpo/data").exists())


    def test_hpo_runs_on_new_data(self):
        """A two-try live_rules study on the swing engine finishes on the synthetic market data store (MARKETDATA_HOME, never a
        real one): every try reads its prices through backtest.data, and nothing on or after the holdout start."""
        study = self.study("smoke", tries=2)
        with patch.object(bt_data, "load_pit", wraps=bt_data.load_pit) as load:
            code, out, err = call("run", study)
        self.assertIn(code, (0, 3), err)
        self.assertEqual(err, "")
        records = [r for r in TrialStore(Path("hpo/data/smoke")).records() if not r["plateau"]]
        self.assertEqual(len(records), 2)
        self.assertEqual({r["status"] for r in records}, {"ok"}, [r["error"] for r in records])
        self.assertTrue(load.called)
        self.assertEqual(os.environ["MARKETDATA_HOME"], str(self.market.home))  # the default store is the test's, never a real one
        self.assertTrue(all(r["manifest"]["end"] < self.hstart for r in records))


# --- the fakes ---------------------------------------------------------------------------------------------------------
def _checks(passed: bool) -> GateResult:
    checks = {name: {"value": 1.0, "limit": 0.5, "rule": "at least", "label": label, "passed": True, "reason": None}
              for name, label in CHECK_LABELS.items()}
    if not passed:
        checks["plateau"] = {"value": 0.1, "limit": 0.8, "rule": "at least", "label": "plateau share", "passed": False,
                             "reason": "plateau share 0.1 is below 0.8"}
    return GateResult(checks, passed)


class _Gate:
    passed = True

    def judge(self, **_):
        return _checks(self.passed)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """The CLI over the fakes, run from tmp_path (so the default ledger, hpo/tries.json, is tmp_path's): a fresh fake engine
    registered as "fake", a study file naming it and --data-dir in tmp_path."""
    engine = fakes.FakeEngine()
    monkeypatch.setattr(fakes, "ENGINE", engine)
    monkeypatch.setitem(engines.ENGINES, "fake", "tests.hpo.fakes:ENGINE")
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "fake_study.json"
    study = {"name": "fake_study", "strategy": "fake", "params": {"a": {}, "b": {}}, "tries": 6, "seed": 1, "engine": "fake"}
    path.write_text(json.dumps(study))
    options = ("--data-dir", str(tmp_path / "data"))

    class Fake:
        folder = tmp_path / "data/fake_study"
        ledger = tmp_path / "hpo/tries.json"
        study = str(path)

        @staticmethod
        def call(command: str, *more: str) -> tuple[int, str, str]:
            return call(command, str(path), *options, *more)

        @staticmethod
        def edit(**fields) -> None:
            """Rewrite the study file with these fields; a field given as None is left out."""
            path.write_text(json.dumps({key: value for key, value in (study | fields).items() if value is not None}))

    Fake.engine = engine
    return Fake


def test_an_unknown_engine_is_refused_naming_the_known_ones(fake):
    fake.edit(engine="nope")
    for command in ("--check", "run"):
        code, out, err = fake.call(command)
        assert (code, err) == (1, "error: engine: unknown engine 'nope' (known: fake, swing)\n"), command
    assert fake.engine.specs == []
    assert not fake.folder.exists()


def test_a_second_engine_runs_a_study_end_to_end(fake, monkeypatch):
    monkeypatch.setattr(cli, "overfitting", _Gate)  # the Evaluator's checks, as the CLI asks for them
    monkeypatch.setitem(engines.ENGINES, "swing", "tests.hpo.nowhere:ENGINE")  # the CLI path must not touch the swing engine
    code, out, err = fake.call("run")
    assert (code, err) == (0, ""), err
    assert TrialStore(fake.folder).conditions()["study"]["engine"] == "fake"
    assert [spec.engine for spec in fake.engine.specs] == ["fake"]
    assert len([r for r in TrialStore(fake.folder).records() if not r["plateau"]]) == 6
    assert (fake.folder / "candidate.json").exists()
    command = f"fake-backtest --overlay {engines.shell_arg((fake.folder / 'candidate.json').as_posix())} --strategy fake --open-holdout"
    assert out.splitlines()[-1] == command
    assert json.loads((fake.folder / "report.json").read_text(encoding="utf-8"))["holdoutCommand"] == command
    assert (fake.call("gate")[0], fake.call("report")[0]) == (0, 0)


def test_an_engine_without_a_holdout_prints_no_command(fake, monkeypatch):
    monkeypatch.setattr(cli, "overfitting", _Gate)  # the Evaluator's checks, as the CLI asks for them
    monkeypatch.setattr(fake.engine, "holdout_command", lambda spec, candidate, openings: None)
    code, out, err = fake.call("run")
    assert (code, err) == (0, "")
    assert "open the holdout" not in out
    assert json.loads((fake.folder / "report.json").read_text(encoding="utf-8"))["holdoutCommand"] is None
    assert (fake.folder / "candidate.json").exists()


def test_a_study_without_an_engine_runs_on_the_default(fake, monkeypatch):
    monkeypatch.setitem(engines.ENGINES, engines.DEFAULT, "tests.hpo.fakes:ENGINE")
    fake.edit(engine=None)
    assert fake.call("run")[0] in (0, 3)
    assert [spec.engine for spec in fake.engine.specs] == [engines.DEFAULT]
    assert TrialStore(fake.folder).conditions()["study"]["engine"] == engines.DEFAULT
    fake.edit(engine=engines.DEFAULT)  # naming the default is the same study
    assert fake.call("gate")[0] in (0, 3)


def test_resume_refuses_another_engine(fake, monkeypatch):
    assert fake.call("run")[0] in (0, 3)
    records = TrialStore(fake.folder).records()
    monkeypatch.setitem(engines.ENGINES, "fake_two", "tests.hpo.fakes:ENGINE")
    fake.edit(engine="fake_two")
    code, out, err = fake.call("resume")
    assert code == 1
    assert len(err.strip().splitlines()) == 1 and "the study's engine changed from fake to fake_two" in err
    assert TrialStore(fake.folder).records() == records


def test_an_engine_refusal_is_one_line(fake, monkeypatch):
    class NoData(Exception):
        pass

    def refuse(spec):
        raise NoData("no index under app/data/market")

    monkeypatch.setattr(fake.engine, "errors", (NoData,))
    monkeypatch.setattr(fake.engine, "build_setup", refuse)
    for command in ("--check", "run"):
        assert fake.call(command)[1:] == ("", "error: no index under app/data/market\n"), command
    assert fake.call("run")[0] == 1


def test_a_missing_upstream_input_exits_3_in_one_line(fake, monkeypatch):
    """B (review round 5): hpo.run turned the swing engine's MissingInput (one of the engine's gates: here no market data store) into a refusal,
    exit 1, where backtest.run exits 3 for the same missing input (CLAUDE.md row 3)."""
    def missing(spec):
        raise bt_data.MissingInput("no market data store at x/marketdata.duckdb: run python -m marketdata backfill first")

    monkeypatch.setattr(fake.engine, "errors", SWING.errors)
    monkeypatch.setattr(fake.engine, "gates", SWING.gates)
    monkeypatch.setattr(fake.engine, "build_setup", missing)
    for command in ("--check", "run"):
        assert fake.call(command) == (3, "", "gate not met: no market data store at x/marketdata.duckdb: run python -m marketdata backfill first\n"), command
    assert not fake.folder.exists()


def test_holdout_command():
    spec = load_study(STUDIES / f"{MONTHLY_STUDY}.json")
    candidate = Path(f"hpo/data/{MONTHLY_STUDY}/candidate.json")
    first = SWING.holdout_command(spec, candidate, openings=0)
    assert first == ("uv run --project backtest python -m backtest.run --overlay backtest/config/vol_adjusted_monthly.json "
                     f"--overlay hpo/data/{MONTHLY_STUDY}/candidate.json --open-holdout")
    again = SWING.holdout_command(spec, candidate, openings=1)
    assert again == first + f' --reopen-holdout "hpo study {MONTHLY_STUDY}"'


@pytest.mark.parametrize("opened", [0, 1])
def test_a_pass_writes_the_candidate_and_prints_the_holdout_command(fake, monkeypatch, opened):
    monkeypatch.setattr(cli, "overfitting", _Gate)  # the Evaluator's checks, as the CLI asks for them
    fake.engine.guard = FakeGuard(opened=opened)
    code, out, err = fake.call("run")
    assert (code, err) == (0, "")
    best = runner_best(fake.folder)
    candidate = json.loads((fake.folder / "candidate.json").read_text(encoding="utf-8"))
    assert candidate["overrides"] == {"risk": {"a": best["params"]["a"]}, "analyst": {}}
    assert "fake_study" in candidate["_note"]
    command = [line for line in out.splitlines() if line.startswith("fake-backtest")]
    assert len(command) == 1
    assert command[0].endswith("--strategy fake --open-holdout" + (' --reopen-holdout "hpo study fake_study"' if opened else ""))
    assert (fake.folder / "candidate.json").as_posix() in command[0]
    rep = json.loads((fake.folder / "report.json").read_text(encoding="utf-8"))
    assert rep["holdoutCommand"] == command[0]
    assert rep["summary"]["holdoutOpenings"] == opened


def runner_best(folder: Path) -> dict:
    search = [r for r in TrialStore(folder).records() if not r["plateau"] and r["status"] == "ok"]
    return max(search, key=lambda r: (r["value"], -r["number"]))


def test_a_side_ledger_yields_no_candidate(fake, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "overfitting", _Gate)  # the Evaluator's checks, as the CLI asks for them
    side = tmp_path / "side-tries.json"
    fake.folder.mkdir(parents=True)
    (fake.folder / "candidate.json").write_text("{}")  # a stale one
    for command in ("run", "resume", "gate", "report"):
        code, out, err = fake.call(command, "--ledger", str(side))
        assert code == 0, (command, err)
        assert not (fake.folder / "candidate.json").exists(), command
        assert "fake-backtest" not in out and "candidate:" not in out, command
        assert f"{side.as_posix()} is not the lifetime ledger" in err and "no candidate" in err, command
        rep = json.loads((fake.folder / "report.json").read_text(encoding="utf-8"))
        assert rep["holdoutCommand"] is None and side.as_posix() in rep["summary"]["ledgerWarning"], command
        assert "not the lifetime ledger" in (fake.folder / "report.html").read_text(encoding="utf-8"), command
    assert TryLedger(side).count("fake") > 0 and not fake.ledger.exists()
    code, out, err = fake.call("--check", "--ledger", str(side))
    assert code == 0 and "no candidate" in out


def test_gate_not_met_exits_3_and_removes_an_old_candidate(fake, monkeypatch):
    monkeypatch.setattr(cli, "overfitting", _Gate)  # the Evaluator's checks, as the CLI asks for them
    assert fake.call("run")[0] == 0
    assert (fake.folder / "candidate.json").exists()
    monkeypatch.setattr(_Gate, "passed", False)
    code, out, err = fake.call("gate")
    assert code == 3
    assert "plateau share" in out
    assert not (fake.folder / "candidate.json").exists()
    assert "fake-backtest" not in out


def test_no_setting_qualified_exits_3(fake):
    class Boom(FakeEvaluator):
        def evaluate(self, params, start, end):
            raise ValueError("rejected")

    fake.engine.factory = Boom
    code, out, err = fake.call("run")
    assert code == 3
    assert "no setting qualified" in out
    assert not (fake.folder / "candidate.json").exists()
    assert (fake.folder / "report.json").exists()


def test_ctrl_c_stops_after_the_running_try_and_resume_finishes(fake):
    calls = []

    class CtrlC(FakeEvaluator):
        def evaluate(self, params, start, end):
            calls.append(params)
            if len(calls) == 2:
                signal.raise_signal(signal.SIGINT)
            return super().evaluate(params, start, end)

    fake.engine.factory = CtrlC
    before = signal.getsignal(signal.SIGINT)
    code, out, err = fake.call("run")
    assert code == 1
    assert "stopped; resume with: uv run --project hpo python -m hpo.run resume" in err
    assert signal.getsignal(signal.SIGINT) is before
    assert [r["status"] for r in TrialStore(fake.folder).records()] == ["ok", "ok"]
    fake.engine.factory = FakeEvaluator
    code, out, err = fake.call("resume")
    assert code in (0, 3)
    assert len([r for r in TrialStore(fake.folder).records() if not r["plateau"]]) == 6


def test_a_second_ctrl_c_stops_now(fake):
    class Twice(FakeEvaluator):
        def evaluate(self, params, start, end):
            signal.raise_signal(signal.SIGINT)
            signal.raise_signal(signal.SIGINT)
            return super().evaluate(params, start, end)

    fake.engine.factory = Twice
    code, out, err = fake.call("run")
    assert code == 1
    assert "interrupted; resume with" in err
    assert [r["status"] for r in TrialStore(fake.folder).records()] == ["asked"]
    assert not (fake.folder / ".lock").exists()


def test_run_and_resume_refuse_the_wrong_store(fake):
    code, out, err = fake.call("resume")
    assert code == 1 and "start it with: uv run --project hpo python -m hpo.run run" in err
    for command in ("gate", "report"):
        assert fake.call(command)[0] == 1
    assert not fake.folder.exists()
    assert fake.call("run")[0] in (0, 3)
    code, out, err = fake.call("run")
    assert code == 1 and "already holds" in err


def test_a_busy_started_study_is_busy_first(fake):
    assert fake.call("run")[0] in (0, 3)
    TrialStore(fake.folder).asked_batch([(99, {"a": 1, "b": 0.1})], batch=50, want=1)
    fake.edit(goal="postTax.cagr")  # conditions that would be refused, were the store judged
    (fake.folder / ".lock").write_text(str(os.getppid()))  # a running process that isn't this one holds the study
    before = files(fake.folder)
    busy = f"busy: another run holds {(fake.folder / '.lock').as_posix()}"
    for command in ("run", "resume", "gate", "report"):
        code, out, err = fake.call(command)
        assert (code, err.splitlines()) == (2, [busy]), command
    assert files(fake.folder) == before
    (fake.folder / ".lock").write_text("abc")  # no process id: no run holds it, so the message says what to remove (S1-HPO-044)
    code, out, err = fake.call("resume")
    assert code == 2 and "holds no process id; remove it if no run is going" in err


def _edit(**fields):
    return lambda fake: fake.edit(**fields)


def _set(name: str, value):
    return lambda fake: setattr(fake.engine, name, value)


@pytest.mark.parametrize(("change", "more", "named"), [
    (_edit(goal="postTax.cagr"), (), "the study's goal changed"),
    (_edit(sampler="random", seed=2), (), "the study's sampler changed from tpe to random; the study's seed changed from 1 to 2"),
    (_edit(params={"a": {"low": 3}, "b": {}}), (), "the study's params changed"),
    (_set("guard", FakeGuard("2025-07-01")), (), "in-sample end moved from 2025-12-31 to 2025-06-30"),
    (_set("fingerprint", "b" * 64), (), f"the configs, data or code it runs on changed (fingerprint {'a' * 12} to {'b' * 12})"),
    (lambda fake: None, ("--ledger", "side-tries.json"), "the lifetime ledger changed from"),
], ids=["goal", "sampler and seed", "params", "holdout", "fingerprint", "ledger"])
def test_resume_gate_and_report_refuse_a_changed_study_in_one_line(fake, change, more, named):
    """The runner names each change (tests/hpo/test_runner.py); the CLI exits 1 with that one line and leaves the store."""
    assert fake.call("run")[0] in (0, 3)
    records = TrialStore(fake.folder).records()
    change(fake)
    for command in ("resume", "gate", "report"):
        code, out, err = fake.call(command, *more)
        assert code == 1 and len(err.splitlines()) == 1 and err.startswith("error: ") and named in err, (command, err)
    assert TrialStore(fake.folder).records() == records


def test_resume_takes_more_tries_and_other_workers(fake, monkeypatch):
    monkeypatch.setattr(runner, "_pool", lambda workers, make_evaluator: ThreadPoolExecutor(
        max_workers=workers, initializer=runner._start_worker, initargs=(make_evaluator,)))
    monkeypatch.setattr(runner, "_WORKER", {})
    assert fake.call("run")[0] in (0, 3)
    fake.edit(tries=9, workers=2)
    code, out, err = fake.call("resume")
    assert code in (0, 3) and err == ""
    assert len([r for r in TrialStore(fake.folder).records() if not r["plateau"]]) == 9


def test_the_candidate_is_written_before_the_report(fake, monkeypatch):
    monkeypatch.setattr(cli, "overfitting", _Gate)  # the Evaluator's checks, as the CLI asks for them

    def fail(*_):
        raise OSError("disk full")

    monkeypatch.setattr(cli.report, "write_json", fail)
    code, out, err = fake.call("run")
    assert code == 1 and "disk full" in err
    assert (fake.folder / "candidate.json").exists()
    assert not (fake.folder / "report.json").exists()


def test_report_drops_the_candidate_once_the_gate_fails(fake, monkeypatch):
    """A passed study whose ledger grows so the deflated Sharpe now fails loses its candidate on report."""
    class Deflated(_Gate):
        def judge(self, **kw):
            return _checks(kw["n"] < 100)

    monkeypatch.setattr(cli, "overfitting", Deflated)  # the Evaluator's checks, as the CLI asks for them
    assert fake.call("run")[0] == 0
    assert (fake.folder / "candidate.json").exists()
    TryLedger(fake.ledger).add("fake", [f"other{i}" for i in range(100)])
    code, out, err = fake.call("report")
    assert (code, err) == (0, "")
    assert not (fake.folder / "candidate.json").exists()
    assert "candidate:" not in out and "fake-backtest" not in out
    rep = json.loads((fake.folder / "report.json").read_text(encoding="utf-8"))
    assert rep["gate"]["passed"] is False and rep["holdoutCommand"] is None


def test_report_and_candidate_are_written_under_the_study_lock(fake, monkeypatch):
    monkeypatch.setattr(cli, "overfitting", _Gate)  # the Evaluator's checks, as the CLI asks for them
    held = []

    def watched(real):
        def write(*args, **kwargs):
            held.append((fake.folder / ".lock").exists())
            return real(*args, **kwargs)
        return write

    for name, module in (("write_text_atomic", cli), ("write_json", cli.report), ("write_html", cli.report)):
        monkeypatch.setattr(module, name, watched(getattr(module, name)))
    for command in ("run", "gate", "report"):
        held.clear()
        assert fake.call(command)[0] == 0, command
        assert held == [True, True, True], command
        assert (fake.folder / "candidate.json").exists()


@pytest.mark.parametrize("where", ["setup", "finish"])
def test_ctrl_c_outside_the_runner_is_one_line(fake, monkeypatch, where):
    def interrupt(*_, **__):
        raise KeyboardInterrupt

    if where == "setup":
        monkeypatch.setattr(fake.engine, "build_setup", interrupt)
    else:
        monkeypatch.setattr(cli.report, "write_json", interrupt)
    code, out, err = fake.call("run")
    assert code == 1
    resume = f"uv run --project hpo python -m hpo.run resume {engines.shell_arg(str(fake.study))} --data-dir {engines.shell_arg(str(fake.folder.parent))}"
    assert err.splitlines() == [f"interrupted; resume with: {resume}"]


def test_gate_warns_about_unfinished_tries(fake):
    assert fake.call("run")[0] in (0, 3)
    TrialStore(fake.folder).asked_batch([(99, {"a": 1, "b": 0.1})], batch=50, want=1)
    code, out, err = fake.call("gate")
    assert code in (0, 3)
    assert "1 try was asked but never finished" in err


def test_report_runs_nothing(fake):
    assert fake.call("run")[0] in (0, 3)
    records = TrialStore(fake.folder).records()
    (fake.folder / "report.json").unlink()

    class Refuse(FakeEvaluator):
        def evaluate(self, params, start, end):
            raise AssertionError("report ran a try")

    fake.engine.factory = Refuse
    assert fake.call("report")[0] == 0
    assert (fake.folder / "report.json").exists()
    assert TrialStore(fake.folder).records() == records


def test_help_returns_0():
    code, out, err = call("--help")
    assert (code, err) == (0, "")
    assert "seed-ledger" in out


def test_arguments_are_quoted_for_a_shell(tmp_path):
    spec = load_study(STUDIES / f"{MONTHLY_STUDY}.json")
    for odd in ("a b", "a&b", "a^b", "a|b", "100%", "a<b", "a>b", "(a)", "a;b"):
        command = SWING.holdout_command(replace(spec, overlays=(f"cfg/{odd}.json",)), Path("hpo/data/x/candidate.json"), openings=0)
        assert f'--overlay "cfg/{odd}.json" ' in command, odd
    assert "--overlay hpo/data/x/candidate.json " in command


def test_a_double_quote_in_an_overlay_or_the_data_dir_is_refused(fake, tmp_path):
    fake.edit(overlays=['say"hi.json'])
    for command in ("--check", "run"):
        code, out, err = call(command, fake.study, "--data-dir", str(tmp_path / "data"), "--ledger", str(tmp_path / "tries.json"))
        assert code == 1 and "double quote" in err, (command, err)
    fake.edit()
    code, out, err = call("run", fake.study, "--data-dir", str(tmp_path / 'da"ta'), "--ledger", str(tmp_path / "tries.json"))
    assert code == 1 and "double quote" in err
    assert not (tmp_path / "data").exists() and not (tmp_path / 'da"ta').exists()
    code, out, err = call("run", fake.study, "--data-dir", str(tmp_path / "data"), "--ledger", str(tmp_path / "t%ries.json"))
    assert code == 1 and "ledger" in err and not (tmp_path / "data").exists()
    fake.edit(overlays=["100%.json"])  # cmd expands %VAR% even inside quotes
    code, out, err = call("run", fake.study, "--data-dir", str(tmp_path / "data"), "--ledger", str(tmp_path / "tries.json"))
    assert code == 1 and "%" in err
    fake.edit()


def test_errors_are_one_line(fake, tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"name": "bad", "strategy": "fake", "params": {}, "tries": 6}))
    for argv in (("run", str(bad)), ("--check", str(tmp_path / "missing.json")), ("run",)):
        code, out, err = call(*argv)
        assert code == 1, argv
        assert len(err.strip().splitlines()) == 1 and "Traceback" not in err, argv
    code, out, err = call("dance", str(bad))  # a usage error: the usage, then one error line (app.cli.parser)
    assert code == 1
    assert err.startswith("usage: python -m hpo.run") and "Traceback" not in err
    assert err.strip().splitlines()[-1].startswith("python -m hpo.run: error: argument command: invalid choice: 'dance'")


# --- the shipped files -------------------------------------------------------------------------------------------------
def test_examples_valid():
    """The shipped studies: simple_core_v1 renamed for momentum_rotation's vol_adjusted_monthly settings, its topN and lookback
    each a tie over the twelve settings (regime x size group) they set before. live_rules_sizing_v1 (the two minimum orders) is
    retired: minimum orders are account.json's."""
    assert sorted(path.name for path in STUDIES.glob("*.json")) == [f"{MONTHLY_STUDY}.json"]
    monthly = load_study(STUDIES / f"{MONTHLY_STUDY}.json")
    assert (monthly.strategy, monthly.overlays, list(monthly.params)) == (
        STRATEGY, ("backtest/config/vol_adjusted_monthly.json",), ["top_n", "lookback", "keep_rank", "vol_adjust_days"])
    assert (monthly.params["top_n"]["settings"], monthly.params["lookback"]["settings"]) == (TOP_N, LOOKBACK)
    assert {"exposure.investedShare", "exposure.longestCashSessions"} <= set(monthly.caps)  # the default caps are kept
    for spec in (monthly,):
        assert (spec.goal, spec.sampler, spec.tries, spec.seed, spec.workers) == ("windows.medianExcess", "tpe", 120, 1, 8)
        tunable = SwingTunable({name: tuple(e["settings"]) for name, e in spec.params.items() if e.get("settings")})
        check_overlays(spec.strategy, list(spec.overlays), tunable)
        limits, space = study_spaces(spec, tunable)
        assert space.names() == limits.names()


def test_seed_ledger_carries_the_old_names_tries_and_is_idempotent(tmp_path):
    ledger = tmp_path / "tries.json"
    old = TryLedger(ledger)
    old.add("live_rules", ["a" * 64, "b" * 64])
    old.add("simple", ["b" * 64, "c" * 64])
    code, out, err = call("seed-ledger", "--ledger", str(ledger))
    assert (code, err) == (0, "")
    first = ledger.read_bytes()
    assert call("seed-ledger", "--ledger", str(ledger))[0] == 0
    assert ledger.read_bytes() == first
    assert first.endswith(b"\n") and b"\r" not in first
    data = json.loads(first)["strategies"]
    assert data[STRATEGY] == sorted({"a" * 64, "b" * 64, "c" * 64})  # one count for the strategy: a design tried twice counts once
    assert (len(data["live_rules"]), len(data["simple"])) == (2, 2)  # the old names keep their tries
    assert "momentum_rotation carries live_rules: 2 tries" in out and "momentum_rotation carries simple: 2 tries" in out


def test_the_committed_ledger_keeps_every_past_try_under_momentum_rotation():
    committed = {k: set(v) for k, v in json.loads((REPO / "hpo/tries.json").read_text(encoding="utf-8"))["strategies"].items()}
    past = committed["live_rules"] | committed["simple"]
    assert len(past) == 74 and committed[STRATEGY] >= past  # it only grows: a new study adds to it


def test_acceptance_spawn_pool(fake, tmp_path):
    """The same flow with two workers in the spawn pool, on the fake engine (its factory pickles): each batch runs in worker
    processes, the stop lets the running batch finish, and resume runs the rest."""
    fake.engine.factory = fakes.fake_factory()
    fake.edit(tries=12, workers=2)
    check_acceptance(_Asserts(), fake.folder, fake.ledger, "fake", fake.study, workers=2, tries=12, more=("--data-dir", str(tmp_path / "data")))
    pids = {r["manifest"]["pid"] for r in TrialStore(fake.folder).records()}
    assert os.getpid() not in pids and len(pids) >= 2


class _Asserts:
    """unittest's assert names over plain asserts, so check_acceptance serves a pytest function too."""

    def assertEqual(self, first, second, msg=None):
        assert first == second, msg

    def assertIn(self, member, container, msg=None):
        assert member in container, msg

    def assertTrue(self, value, msg=None):
        assert value, msg

    def assertFalse(self, value, msg=None):
        assert not value, msg


@pytest.mark.parametrize("code", [None, "stopped"])
def test_an_exit_from_inside_a_command_is_a_failure(monkeypatch, code):
    """--help's SystemExit returns its code; a sys.exit() without an int code from inside a command exits 1, not 0."""

    def leave(args):
        raise SystemExit(code)

    monkeypatch.setattr(cli, "_dispatch", leave)
    assert cli.main(["run", "x.json"]) == 1


@pytest.mark.parametrize(("argv", "message"), [
    (["--check", "a", "run"], "--check takes a study and no command"),
    ([], "name a command"),
    (["seed-ledger", "a"], "seed-ledger takes no study"),
])
def test_a_command_line_that_doesnt_fit_is_refused_naming_why(argv, message, capsys):
    assert cli.main(argv) == 1
    assert message in capsys.readouterr().err
