"""The command line (hpo/run.py): engines chosen by name (the fake engine runs a study end to end, an unknown one is
refused); --check writes nothing; a second run of a busy study exits 2 and writes nothing (Review
Focus 4); run, resume, gate and report on the synthetic world and on the fakes; the holdout command, with --reopen-holdout
only for a strategy already opened; the candidate overlay; Ctrl-C; exit codes and one-line errors; the shipped study files;
the seeded ledger."""

import contextlib
import io
import json
import os
import signal
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pandas as pd
import pytest

from backtest import run as backtest_run
from hpo import engines
from hpo import run as cli
from hpo.adapters.swing import ENGINE as SWING
from hpo.adapters.swing import SwingTunable, check_overlays, overlay_try_key
from hpo.core import runner
from hpo.core.gate import CHECK_LABELS, GateResult
from hpo.core.runner import study_spaces
from hpo.core.store import TrialStore
from hpo.core.study import load_study
from hpo.core.tries import TryLedger
from tests.backtest.engine import test_runner as tr
from tests.hpo import fakes
from tests.hpo.fakes import FakeEvaluator, FakeGuard

REPO = Path(__file__).resolve().parents[2]
STUDIES = REPO / "hpo/studies"


def call(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def files(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


# --- the synthetic world -----------------------------------------------------------------------------------------------
class CliWorld(tr.Runner):
    """The runner tests' synthetic world (holdout pinned at days[560]) with a small live_rules study file in it."""

    def study(self, name: str = "tiny", **fields) -> str:
        data = {"name": name, "strategy": "live_rules", "params": {"sizing.minNewOrderInr": {"low": 2000, "high": 4000}},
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
        self.assertIn("lifetime tries for live_rules: 0", out)
        self.assertIn("study tiny: engine swing, strategy live_rules", out)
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
        lifetime = TryLedger(Path("hpo/tries.json")).count("live_rules")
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
        self.assertIn("the configs it runs on changed (fingerprint", err)
        self.assertEqual(TrialStore(folder).records(), records)

    def test_a_tri_short_of_the_span_is_refused_before_any_try(self):
        index = backtest_run.index_frame(backtest_run.load_config([]))
        index = index[index.Date <= self.days[340]]
        path = Path("backtest/data/benchmark/nifty50_tri.parquet")
        path.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"Date": index.Date, "Close": index.Close * 1.5}).to_parquet(path, index=False)
        study = self.study()
        for argv in (("--check", study), ("run", study)):
            code, out, err = call(*argv)
            self.assertEqual(code, 1)
            self.assertEqual(len(err.strip().splitlines()), 1)
            self.assertIn("TRI", err)
        self.assertFalse(Path("hpo/data").exists())


# --- the fakes ---------------------------------------------------------------------------------------------------------
def _checks(passed: bool) -> GateResult:
    checks = {name: {"value": 1.0, "limit": 0.5, "passed": True, "reason": None} for name in CHECK_LABELS}
    if not passed:
        checks["plateau"] = {"value": 0.1, "limit": 0.8, "passed": False, "reason": "plateau share 0.1 is below 0.8"}
    return GateResult(checks, passed)


class _Gate:
    passed = True

    def judge(self, **_):
        return _checks(self.passed)


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """The CLI over the fakes: a fresh fake engine registered as "fake", a study file naming it, --data-dir and --ledger in
    tmp_path."""
    engine = fakes.FakeEngine()
    monkeypatch.setattr(fakes, "ENGINE", engine)
    monkeypatch.setitem(engines.ENGINES, "fake", "tests.hpo.fakes:ENGINE")
    path = tmp_path / "fake_study.json"
    study = {"name": "fake_study", "strategy": "fake", "params": {"a": {}, "b": {}}, "tries": 6, "seed": 1, "engine": "fake"}
    path.write_text(json.dumps(study))
    options = ("--data-dir", str(tmp_path / "data"), "--ledger", str(tmp_path / "tries.json"))

    class Fake:
        folder = tmp_path / "data/fake_study"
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
    monkeypatch.setattr(runner, "Gate", _Gate)
    monkeypatch.setitem(engines.ENGINES, "swing", "tests.hpo.nowhere:ENGINE")  # the CLI path must not touch the swing engine
    code, out, err = fake.call("run")
    assert (code, err) == (0, ""), err
    assert TrialStore(fake.folder).conditions()["study"]["engine"] == "fake"
    assert [spec.engine for spec in fake.engine.specs] == ["fake"]
    assert len([r for r in TrialStore(fake.folder).records() if not r["plateau"]]) == 6
    assert (fake.folder / "candidate.json").exists()
    command = f"fake-backtest --overlay {(fake.folder / 'candidate.json').as_posix()} --strategy fake --open-holdout"
    assert out.splitlines()[-1] == command
    assert json.loads((fake.folder / "report.json").read_text(encoding="utf-8"))["holdoutCommand"] == command
    assert (fake.call("gate")[0], fake.call("report")[0]) == (0, 0)


def test_an_engine_without_a_holdout_prints_no_command(fake, monkeypatch):
    monkeypatch.setattr(runner, "Gate", _Gate)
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


def test_holdout_command():
    spec = load_study(STUDIES / "live_rules_sizing_v1.json")
    candidate = Path("hpo/data/live_rules_sizing_v1/candidate.json")
    first = SWING.holdout_command(spec, candidate, openings=0)
    assert first == ("uv run --project backtest python -m backtest.run --overlay backtest/config/compare/pit_0.json "
                     "--overlay hpo/data/live_rules_sizing_v1/candidate.json --strategy live_rules --open-holdout")
    again = SWING.holdout_command(spec, candidate, openings=1)
    assert again == first + ' --reopen-holdout "hpo study live_rules_sizing_v1"'


@pytest.mark.parametrize("opened", [0, 1])
def test_a_pass_writes_the_candidate_and_prints_the_holdout_command(fake, monkeypatch, opened):
    monkeypatch.setattr(runner, "Gate", _Gate)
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


def test_gate_not_met_exits_3_and_removes_an_old_candidate(fake, monkeypatch):
    monkeypatch.setattr(runner, "Gate", _Gate)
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


def test_resume_refuses_a_moved_holdout(fake):
    assert fake.call("run")[0] in (0, 3)
    fake.engine.guard = FakeGuard("2025-07-01")
    code, out, err = fake.call("resume")
    assert code == 1
    assert "in-sample end moved from 2025-12-31 to 2025-06-30" in err
    assert len(err.strip().splitlines()) == 1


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


@pytest.mark.parametrize(("fields", "named"), [
    ({"goal": "postTax.cagr"}, "the study's goal changed from windows.medianExcess to postTax.cagr"),
    ({"sampler": "random", "seed": 2}, "the study's sampler changed from tpe to random; the study's seed changed from 1 to 2"),
    ({"params": {"a": {"low": 3}, "b": {}}}, "the study's params changed from"),
])
def test_resume_refuses_an_edited_study(fake, fields, named):
    assert fake.call("run")[0] in (0, 3)
    records = TrialStore(fake.folder).records()
    fake.edit(**fields)
    for command in ("resume", "gate", "report"):
        code, out, err = fake.call(command)
        assert code == 1, command
        assert len(err.strip().splitlines()) == 1 and named in err, (command, err)
    assert TrialStore(fake.folder).records() == records


def test_resume_refuses_edited_configs(fake):
    assert fake.call("run")[0] in (0, 3)
    fake.engine.fingerprint = "b" * 64
    code, out, err = fake.call("resume")
    assert code == 1
    assert f"the configs it runs on changed (fingerprint {'a' * 12} to {'b' * 12})" in err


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
    monkeypatch.setattr(runner, "Gate", _Gate)

    def fail(*_):
        raise OSError("disk full")

    monkeypatch.setattr(cli.report, "write_json", fail)
    code, out, err = fake.call("run")
    assert code == 1 and "disk full" in err
    assert (fake.folder / "candidate.json").exists()
    assert not (fake.folder / "report.json").exists()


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
    spec = load_study(STUDIES / "live_rules_sizing_v1.json")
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
    for argv in (("run", str(bad)), ("--check", str(tmp_path / "missing.json")), ("dance", str(bad)), ("run",)):
        code, out, err = call(*argv)
        assert code == 1, argv
        assert len(err.strip().splitlines()) == 1 and "Traceback" not in err, argv


# --- the shipped files -------------------------------------------------------------------------------------------------
def test_examples_valid():
    sizing = load_study(STUDIES / "live_rules_sizing_v1.json")
    assert (sizing.strategy, sizing.overlays, list(sizing.params)) == (
        "live_rules", ("backtest/config/compare/pit_0.json",), ["sizing.minNewOrderInr", "sizing.minAdjustmentInr"])
    assert sizing.caps["postTax.maxDrawdown"] == {"min": -0.35}
    assert {"exposure.investedShare", "exposure.longestCashSessions"} <= set(sizing.caps)  # the default caps are kept
    simple = load_study(STUDIES / "simple_core_v1.json")
    assert (simple.strategy, simple.overlays, list(simple.params)) == (
        "simple", ("backtest/config/simple.json",), ["topN", "lookback", "keepRank", "volAdjustDays"])
    for spec in (sizing, simple):
        assert (spec.goal, spec.sampler, spec.tries, spec.seed, spec.workers) == ("windows.medianExcess", "tpe", 120, 1, 8)
        check_overlays(spec.strategy, list(spec.overlays), list(spec.params))
        limits, space = study_spaces(spec, SwingTunable())
        assert space.names() == limits.names()


def test_seed_ledger_idempotent(tmp_path):
    ledger = tmp_path / "tries.json"
    code, out, err = call("seed-ledger", "--ledger", str(ledger))
    assert (code, err) == (0, "")
    first = ledger.read_bytes()
    assert call("seed-ledger", "--ledger", str(ledger))[0] == 0
    assert ledger.read_bytes() == first
    assert first.endswith(b"\n") and b"\r" not in first
    data = json.loads(first)
    assert set(data["strategies"]) == {"live_rules", "simple"}
    assert len(data["strategies"]["simple"]) == 3
    assert len(data["strategies"]["live_rules"]) == 8  # no overlay and ablate/shipped.json are one design
    assert overlay_try_key("live_rules", ["backtest/config/ablate/shipped.json"]) == overlay_try_key("live_rules", [])
    assert data["strategies"]["live_rules"] == sorted(data["strategies"]["live_rules"])
    assert "live_rules" in out and "simple" in out


def test_the_committed_ledger_holds_the_seeds(tmp_path):
    ledger = tmp_path / "tries.json"
    call("seed-ledger", "--ledger", str(ledger))
    committed = json.loads((REPO / "hpo/tries.json").read_text(encoding="utf-8"))["strategies"]
    for strategy, keys in json.loads(ledger.read_text(encoding="utf-8"))["strategies"].items():
        assert set(keys) <= set(committed[strategy])
