"""The swing adapter on the backtest's synthetic world and the sample strategy (examples/momentum_rotation, copied into
STRATEGY_HOME by conftest): the space of its declared settings and a study's ties, one evaluation (returns before the holdout,
every goal key, the exposure metrics), the lifetime try key, the holdout guard (read-only), the overlay checks, the in-sample start,
the candidate overlay, the picklable factory and the hash of the code a study runs on."""

import contextlib
import io
import json
import pickle
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

from backtest import config as backtest_config
from backtest import data as bt_data
from backtest import run as backtest_run
from hpo import run as hpo_run
from hpo.adapters import swing
from hpo.adapters.swing import (
    ENGINE,
    SwingEvaluator,
    SwingFactory,
    SwingGuard,
    SwingTunable,
    candidate_overlay,
    check_overlays,
    code_files,
    code_hash,
    config_fingerprint,
    in_sample_start,
    try_key,
)
from hpo.core.objectives import DEFAULT_CAPS, GOALS, score
from hpo.core.ports import TrialResult
from hpo.core.space import space_from_plain
from hpo.core.store import TrialStore
from hpo.core.study import load_study
from marketdata.core.models import Action
from marketdata.core.universe import Membership
from strategy_sdk import api as sdk
from tests.backtest.engine import test_runner as tr

GOAL_KEYS = set(GOALS)
EXPOSURE_KEYS = {"exposure.investedShare", "exposure.longestCashSessions"}
WEEKLY = "momentum_rotation.regime_weekly"  # backtest.json's strategy and settings, as a study names them (the run's label)
MONTHLY = "momentum_rotation.vol_adjusted_monthly"
STRATEGY = "momentum_rotation"  # as a study names it: its lifetime tries are counted per strategy
MONTHLY_OVERLAY = "backtest/config/vol_adjusted_monthly.json"
REGIMES, GROUPS = ("bull", "trend", "weak", "bear"), ("largecap", "midcap", "smallcap")
TOP_N = tuple(f"{r}_{g}_top_n" for r in REGIMES for g in GROUPS)
TIES = {"top_n": TOP_N}
ACCOUNT = "a" * 64  # an account file's SHA-256


def test_the_space_is_every_declared_setting():
    items, constraints = SwingTunable({}).space(STRATEGY)
    declared = sdk.settings_space(sdk.load("momentum_rotation", sdk.home()).cls)
    assert [i["name"] for i in items] == list(declared) and constraints == []
    by = {i["name"]: i for i in items}
    assert by["keep_rank"] == {"name": "keep_rank", "kind": "int", "low": 0, "high": 60, "step": 1}
    assert by["atr_multiplier"] == {"name": "atr_multiplier", "kind": "float", "low": 0.5, "high": 10.0, "step": 0.25, "log": False}
    assert by["schedule"] == {"name": "schedule", "kind": "choice", "choices": ["weekly", "monthly"]}
    assert next(i for i in items if i["kind"] == "choice" and i["choices"] == [False, True])  # a bool is a choice of both
    space_from_plain(items, constraints)


def test_a_tie_takes_the_place_of_its_settings():
    items, _ = SwingTunable(TIES).space(STRATEGY)
    names = [i["name"] for i in items]
    assert "top_n" in names and not set(TOP_N) & set(names)
    assert next(i for i in items if i["name"] == "top_n") == {"name": "top_n", "kind": "int", "low": 0, "high": 30, "step": 1}
    assert SwingTunable(TIES).expand({"top_n": 7, "keep_rank": 3}) == dict.fromkeys(TOP_N, 7) | {"keep_rank": 3}


@pytest.mark.parametrize(("ties", "message"), [
    ({"x": ("keep_rank", "nope")}, "doesn't declare: nope"),
    ({"x": ("keep_rank",)}, "two or more different settings"),
    ({"x": ("keep_rank", "keep_rank")}, "two or more different settings"),
    ({"x": ("keep_rank", "atr_multiplier")}, "differ in kind, step or options"),
    ({"keep_rank": ("bull_largecap_top_n", "bull_midcap_top_n")}, "can't be a setting the strategy declares"),
])
def test_a_tie_the_settings_cannot_take_is_refused(ties, message):
    with pytest.raises(ValueError, match=message):
        SwingTunable(ties).space(STRATEGY)


def test_a_tie_s_range_is_what_all_its_settings_allow():
    space = {"a": sdk.Param.int(0, 10, default=0), "b": sdk.Param.int(4, 20, default=4), "c": sdk.Param.int(30, 40, default=30),
             "d": sdk.Param.int(5, 20, step=2, default=5), "e": sdk.Param.int(6, 20, step=2, default=6)}
    assert swing._tied_param("t", ("a", "b"), space) == {"name": "t", "kind": "int", "low": 4, "high": 10, "step": 1}
    with pytest.raises(ValueError, match="ranges don't overlap"):
        swing._tied_param("t", ("a", "c"), space)
    with pytest.raises(ValueError, match="different step grids"):
        swing._tied_param("t", ("d", "e"), space)


def test_a_float_tie_on_a_binary_fraction_grid_is_accepted():
    space = {"a": sdk.Param.float(0.1, 0.9, step=0.1, default=0.1), "b": sdk.Param.float(0.3, 0.9, step=0.1, default=0.3)}
    assert swing._tied_param("t", ("a", "b"), space)["low"] == 0.3  # (0.3 - 0.1) % 0.1 is not 0 in binary floating point


def test_a_setting_in_two_ties_or_tuned_alone_too_is_refused():
    def spec(params):
        return SimpleNamespace(params=params)

    two = {"a": {"settings": ["bull_largecap_top_n", "bull_midcap_top_n"]}, "b": {"settings": ["bull_midcap_top_n", "trend_midcap_top_n"]}}
    with pytest.raises(ValueError, match="bull_midcap_top_n: in the ties a and b"):
        swing.ties_of(spec(two))
    alone = {"a": {"settings": ["bull_largecap_top_n", "bull_midcap_top_n"]}, "bull_midcap_top_n": {}}
    with pytest.raises(ValueError, match="bull_midcap_top_n: tuned on its own and in the tie a"):
        swing.ties_of(spec(alone))
    assert swing.ties_of(spec({"a": {"settings": ["x", "y"]}, "keep_rank": {"low": 1}})) == {"a": ("x", "y")}


def test_defaults_are_the_study_s_overlays():
    with pytest.raises(ValueError, match="the space is the study's"):
        SwingTunable({}, (MONTHLY_OVERLAY,)).defaults(STRATEGY, [])


def test_factory_pickles():
    factory = SwingFactory(STRATEGY, ("o.json",), tuple(TIES.items()))
    back = pickle.loads(pickle.dumps(factory))
    assert (back.strategy, back.overlays, dict(back.ties)) == (STRATEGY, ("o.json",), TIES)


def test_try_key_is_canonical():
    settings, costs = {"keep_rank": 0.0, "schedule": "weekly"}, {"brokerage": 20}
    key = try_key(WEEKLY, settings, costs, ACCOUNT)
    assert key == try_key(WEEKLY, {"schedule": "weekly", "keep_rank": 0}, {"brokerage": 20.0}, ACCOUNT)
    assert key != try_key(MONTHLY, settings, costs, ACCOUNT)
    assert key != try_key(WEEKLY, settings | {"keep_rank": 1}, costs, ACCOUNT)
    assert key != try_key(WEEKLY, settings, {"brokerage": 0}, ACCOUNT)
    assert key != try_key(WEEKLY, settings, costs, "b" * 64)  # the same settings under another account are another try
    assert len(key) == 64
    for bad in ("", None, "a" * 63):
        with pytest.raises(ValueError, match="SHA-256"):
            try_key(WEEKLY, settings, costs, bad)


def test_momentum_rotation_carries_the_old_names_tries_and_is_not_seeded_twice():
    """momentum_rotation counts the tries of live_rules and simple (the names it replaced); its hand-run designs are among them,
    so seeds() gives none for it."""
    assert ENGINE.carried_over()[STRATEGY] == ["live_rules", "simple"]
    assert ENGINE.seeds() == []


def test_the_search_s_strategies_carry_momentum_rotation_s_tries_and_each_other_s():
    """Every attempt of the Jan 2027 search counts in every later one's deflated Sharpe (Deba, Jan 2: count all tries)."""
    new = {"dual_horizon_momentum", "residual_momentum", "trend_breakout", "lowvol_momentum"}
    carried = ENGINE.carried_over()
    assert set(carried) == new | {STRATEGY}
    for name in new:
        assert set(carried[name]) == (new | {STRATEGY}) - {name} and len(carried[name]) == len(new)


@pytest.fixture
def here_tmp():
    """A temp folder inside the working directory: backtest.run reads an overlay only from there or the repository."""
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        yield Path(tmp)


def test_config_fingerprint_sees_an_overlay_s_contents_not_its_notes_or_paths(here_tmp):
    overlay = here_tmp / "overlay.json"
    overlay.write_text(json.dumps({"ledger": {"writeOffShare": 0.0}}), encoding="utf-8")
    first = config_fingerprint(backtest_run.load_config([str(overlay)]))
    assert len(first) == 64 and first == config_fingerprint(backtest_run.load_config([str(overlay)]))
    overlay.write_text(json.dumps({"_note": "why", "ledger": {"_note": "why", "writeOffShare": 0}, "paths": {"data": "elsewhere"}}), encoding="utf-8")
    assert config_fingerprint(backtest_run.load_config([str(overlay)])) == first
    overlay.write_text(json.dumps({"ledger": {"writeOffShare": 0.01}}), encoding="utf-8")
    assert config_fingerprint(backtest_run.load_config([str(overlay)])) != first
    assert config_fingerprint(backtest_run.load_config([MONTHLY_OVERLAY])) != config_fingerprint(backtest_run.load_config([]))


def test_config_fingerprint_sees_the_account_file_s_bytes(here_tmp):
    """A study's account is part of what it runs on: another account file, or an edit of the same one, refuses a resume."""
    account = here_tmp / "account.json"
    default = Path("backtest/config/accounts/default.json").read_bytes()
    account.write_bytes(default)
    cfg = backtest_run.load_config([], account=account.as_posix())
    first = config_fingerprint(cfg)
    assert first != config_fingerprint(backtest_run.load_config([], account="backtest/config/accounts/no_heat_cap.json"))
    account.write_bytes(default.replace(b'"heatCapPct": 0.12', b'"heatCapPct": 0.1'))
    assert config_fingerprint(cfg) != first


def test_config_fingerprint_sees_the_strategy_s_files(monkeypatch):
    """An edit to the strategy's folder (its code or a settings file) between a run and its resume changes the fingerprint."""
    cfg = backtest_run.load_config([])
    first = config_fingerprint(cfg)
    settings = Path(sdk.home()) / "momentum_rotation" / "settings" / "regime_weekly.json"
    code = Path(sdk.home()) / "momentum_rotation" / "book.py"
    original, original_code = settings.read_bytes(), code.read_bytes()
    try:
        settings.write_bytes(original.replace(b'"keep_rank": 0', b'"keep_rank": 1'))
        assert config_fingerprint(cfg) != first
        settings.write_bytes(original)
        with code.open("a", encoding="utf-8") as f:
            f.write("# a comment\n")
        assert config_fingerprint(cfg) != first
    finally:
        settings.write_bytes(original)
        code.write_bytes(original_code)


def test_the_candidate_stacks_on_the_study_overlays(here_tmp):
    """The candidate overlay holds the try's settings (ties written out); stacked after the study's overlays the run reads them."""
    tunable = SwingTunable(TIES)
    params = {"top_n": 12, "keep_rank": 30, "vol_adjust_days": 63}
    candidate = here_tmp / "candidate.json"
    candidate.write_text(json.dumps({"_note": "test", **candidate_overlay(params, tunable)}), encoding="utf-8")
    read = backtest_config.setup(backtest_run.load_config([MONTHLY_OVERLAY, str(candidate)])).params
    base = backtest_config.setup(backtest_run.load_config([MONTHLY_OVERLAY])).params
    assert {n: read[n] for n in TOP_N} == dict.fromkeys(TOP_N, 12) and (read["keep_rank"], read["vol_adjust_days"]) == (30, 63)
    changed = set(TOP_N) | {"keep_rank", "vol_adjust_days"}
    assert {k: v for k, v in read.items() if k not in changed} == {k: v for k, v in base.items() if k not in changed}
    assert backtest_config.strategy_label(backtest_run.load_config([MONTHLY_OVERLAY, str(candidate)])) == MONTHLY


def copy_code(to: Path, crlf: bool = False) -> Path:
    """The files code_hash reads in this checkout, copied under to (with CRLF line ends when crlf): another checkout."""
    for name in code_files(swing.REPO):
        target = to / name
        target.parent.mkdir(parents=True, exist_ok=True)
        data = (swing.REPO / name).read_bytes()
        lf = data.replace(b"\r\n", b"\n")  # a Windows checkout already holds CRLF
        target.write_bytes(lf.replace(b"\n", b"\r\n") if crlf else lf)
    return to


def test_code_hash_covers_what_scores_a_try_and_not_the_report():
    files = code_files(swing.REPO)
    assert {"hpo/adapters/swing.py", "backtest/run.py", "evaluator/core/tax.py", "evaluator/core/overfitting.py", "backtest/dividends.py",
            "backtest/data.py", "marketdata/api.py",
            "backtest/engine/sdk_strategy.py", "strategy_sdk/runner.py", "strategy_sdk/core/pipeline.py"} <= set(files)
    assert not [name for name in files if name.startswith("examples/")]  # the strategy is outside: its folder fingerprint
    assert "hpo/core/report.py" not in files and "hpo/run.py" not in files
    assert files == sorted(files) and all(name.endswith(".py") and "\\" not in name for name in files)


def test_code_hash_is_the_same_in_another_checkout_and_with_crlf(tmp_path):
    """Two checkouts at different roots, one with CRLF line ends (git on Windows), hash alike."""
    first = code_hash(swing.REPO)
    assert len(first) == 64
    assert code_hash(copy_code(tmp_path / "a" / "deeper")) == first
    assert code_hash(copy_code(tmp_path / "b", crlf=True)) == first


def test_code_hash_sees_a_comment_edit(tmp_path):
    root = copy_code(tmp_path)
    with (root / "evaluator/core/tax.py").open("a", encoding="utf-8") as f:
        f.write("# a comment\n")
    assert code_hash(root) != code_hash(swing.REPO)


def load_study_text(data: dict):
    """The study held in data, written to a study file and loaded."""
    path = Path("studies") / f"{data['name']}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")
    return load_study(path)


class SwingWorld(tr.Runner):
    """The runner tests' synthetic world (holdout pinned at days[560]), with the overlays written where a study names them."""

    def overlay(self, name: str, data: dict) -> str:
        path = Path("overlays") / f"{name}.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return str(path)


class TestSwingAdapter(SwingWorld):
    def test_evaluate_synthetic(self):
        evaluator = SwingFactory(STRATEGY, ())()
        self.assertIsInstance(evaluator, SwingEvaluator)
        result = evaluator.evaluate({"risk_per_position": 0.015}, self.days[400], self.days[559])
        self.assertIsInstance(result, TrialResult)
        self.assertLessEqual(GOAL_KEYS | EXPOSURE_KEYS, set(result.metrics))
        self.assertTrue(all(v is None or isinstance(v, float) for v in result.metrics.values()))
        self.assertEqual(list(result.returns.index), self.days[401:560])
        self.assertLess(result.returns.index[-1], self.hstart)
        self.assertTrue(result.returns.notna().all())
        self.assertIsNotNone(result.metrics["postTax.cagr"])
        self.assertEqual(result.metrics["exposure.longestCashSessions"], result.metrics["exposure.longestCashSessions"] // 1)
        self.assertGreaterEqual(result.metrics["exposure.investedShare"], 0.2)
        self.assertTrue(score(GOALS["postTax.cagr"], result.metrics, DEFAULT_CAPS)[1])  # stays invested: the default caps pass
        cfg = backtest_run.load_config([])
        run = backtest_config.setup(swing.with_settings(cfg, {"risk_per_position": 0.015}))
        account_sha = backtest_config.load_account(cfg)[1]
        self.assertEqual(result.manifest["account"]["sha256"], account_sha)
        self.assertEqual(result.try_key, try_key(WEEKLY, run.params, run.costs, account_sha))
        self.assertEqual(result.lookback_sessions, sdk.history_sessions(run.strategy))  # the purge covers the settings' reach
        far = evaluator.evaluate({"regime_sma_slow": 400}, self.days[480], self.days[500])
        self.assertGreater(far.lookback_sessions, 400)
        self.assertEqual(result.manifest["strategy"], WEEKLY)
        self.assertGreater(result.trades, 0)
        with self.assertRaisesRegex(ValueError, "holdout"):
            evaluator.evaluate({}, self.days[400], self.hstart)

    def test_evaluate_refuses_a_tri_that_does_not_cover_the_span(self):
        self.tri(last=340)
        evaluator = SwingEvaluator(STRATEGY, [], {})
        with pytest.raises(backtest_run.Refused, match="TRI"):
            evaluator.evaluate({}, self.days[400], self.days[559])
        self.assertIsNotNone(evaluator.evaluate({}, self.days[230], self.days[330]).metrics["postTax.cagr"])

    def test_evaluate_monthly_with_a_tie(self):
        overlays = [MONTHLY_OVERLAY]
        result = SwingFactory(STRATEGY, tuple(overlays), tuple(TIES.items()))().evaluate({"keep_rank": 25, "top_n": 6}, self.days[400], self.days[559])
        self.assertLessEqual(GOAL_KEYS | EXPOSURE_KEYS, set(result.metrics))
        self.assertEqual(list(result.returns.index), self.days[401:560])
        self.assertEqual(result.manifest["strategy"], MONTHLY)
        self.assertGreater(result.trades, 0)
        cfg = backtest_run.load_config(overlays)
        run = backtest_config.setup(swing.with_settings(cfg, dict.fromkeys(TOP_N, 6) | {"keep_rank": 25}))
        self.assertEqual(result.try_key, try_key(MONTHLY, run.params, run.costs, backtest_config.load_account(cfg)[1]))

    def test_evaluate_applies_the_params(self):
        evaluator = SwingEvaluator(STRATEGY, [], {})
        low = evaluator.evaluate({"risk_per_position": 0.005}, self.days[400], self.days[480])
        high = evaluator.evaluate({"risk_per_position": 0.025}, self.days[400], self.days[480])
        self.assertNotEqual(low.try_key, high.try_key)
        self.assertLess(low.metrics["exposure.investedShare"], high.metrics["exposure.investedShare"])
        with self.assertRaisesRegex(Exception, "no_such_setting"):
            evaluator.evaluate({"no_such_setting": 9}, self.days[400], self.days[480])
        with self.assertRaisesRegex(Exception, "share"):  # a combination the strategy refuses is a failed try
            evaluator.evaluate({"share_largecap": 0.9}, self.days[400], self.days[480])

    def test_try_key_ignores_universe(self):
        def key(overlay: str, values: dict) -> str:
            cfg = backtest_run.load_config([f"backtest/config/compare/{overlay}.json"])
            run = backtest_config.setup(swing.with_settings(cfg, values))
            return try_key(WEEKLY, run.params, run.costs, backtest_config.load_account(cfg)[1])

        self.assertEqual(key("pit_0", {"risk_per_position": 0.01}), key("pit_100", {"risk_per_position": 0.01}))
        self.assertNotEqual(key("pit_0", {"risk_per_position": 0.01}), key("pit_0", {"risk_per_position": 0.015}))

    def test_guard_does_not_pin(self):
        self.pin(self.hfile, None)
        before = self.hfile.read_bytes()
        guard = SwingGuard([])
        expected = (pd.Timestamp(self.days[-1]) - pd.Timedelta(days=730)).date().isoformat()
        self.assertEqual(guard.first_locked_day(), expected)
        self.assertEqual(guard.openings(STRATEGY), 0)
        evaluator = SwingEvaluator(STRATEGY, [], {})
        result = evaluator.evaluate({}, self.days[300], self.days[340])
        self.assertLess(result.returns.index[-1], expected)
        self.assertEqual(self.hfile.read_bytes(), before)
        self.hfile.write_text(json.dumps({"start": self.hstart, "strategies": {WEEKLY: [{"date": "2026-12-12"}]}}))
        before = self.hfile.read_bytes()
        self.assertEqual((guard.first_locked_day(), guard.openings(STRATEGY)), (self.hstart, 1))  # keyed by the run's label
        self.assertEqual(SwingGuard([MONTHLY_OVERLAY]).openings(STRATEGY), 0)
        self.assertEqual(self.hfile.read_bytes(), before)

    def test_defaults_read_the_overlaid_settings(self):
        tunable = SwingTunable({})
        defaults = tunable.defaults(STRATEGY, [])
        self.assertEqual((defaults["risk_per_position"], defaults["regime_sma_slow"]), (0.0125, 200))
        over = self.overlay("risk", {"strategy": {"params": {"risk_per_position": 0.02}}})
        self.assertEqual(tunable.defaults(STRATEGY, [over])["risk_per_position"], 0.02)
        monthly = SwingTunable(TIES).defaults(STRATEGY, [MONTHLY_OVERLAY])
        self.assertEqual((monthly["top_n"], monthly["keep_rank"], monthly["vol_adjust_days"]), (10, 20, 126))

    def test_a_tie_whose_settings_differ_is_refused(self):
        """regime_weekly holds a different top_n per regime and group: a tie over them has no one starting value."""
        with pytest.raises(ValueError, match="the tie top_n's settings differ"):
            check_overlays(STRATEGY, [], SwingTunable(TIES))
        check_overlays(STRATEGY, [MONTHLY_OVERLAY], SwingTunable(TIES))

    def test_invalid_settings_are_named_as_such(self):
        out = self.overlay("out", {"strategy": {"params": {"keep_rank": 99}}})
        with pytest.raises(ValueError, match="the settings are invalid: .*keep_rank"):
            check_overlays(STRATEGY, [out], SwingTunable({}))
        shares = self.overlay("shares", {"strategy": {"params": {"share_largecap": 0.9}}})
        with pytest.raises(ValueError, match="the settings are invalid: .*share"):
            check_overlays(STRATEGY, [shares], SwingTunable({}))
        inside = self.overlay("inside", {"strategy": {"params": {"risk_per_position": 0.02}}})
        check_overlays(STRATEGY, [inside], SwingTunable({}))  # an overlay may set a tuned setting: the study's starting point

    def test_an_overlay_cannot_move_the_holdout(self):
        """backtest.run.load_config refuses an overlay that moves the holdout, so neither the guard nor check_overlays sees one."""
        moved = self.overlay("moved", {"evaluation": {"holdoutFile": "elsewhere.json", "holdoutDays": 5}})
        for refused in (lambda: SwingGuard([moved]), lambda: check_overlays(STRATEGY, [moved], SwingTunable({}))):
            with pytest.raises(ValueError, match="moved.json: evaluation.holdoutFile: an overlay can't move the holdout"):
                refused()

    def test_an_overlay_cannot_set_the_window(self):
        """N12: window.start and window.end were dropped without a word, and the study ran from the first ready day all the same."""
        for window, named in (({"start": "2021-01-01"}, "window.start 2021-01-01"), ({"end": "2022-01-03"}, "window.end 2022-01-03"),
                              ({"start": "2021-01-01", "end": "2022-01-03"}, "window.start 2021-01-01 and window.end 2022-01-03")):
            with self.subTest(window), pytest.raises(ValueError, match=f"{STRATEGY}: {named}: a study can't use a window"):
                check_overlays(STRATEGY, [MONTHLY_OVERLAY, self.overlay("w", {"window": window})], SwingTunable({}))
        check_overlays(STRATEGY, [self.overlay("w", {"window": {"start": None}})], SwingTunable({}))

    def test_the_study_s_strategy_is_the_strategy_its_overlays_run(self):
        """A study counts its tries under the strategy's name; overlays that run another strategy are refused, a label is not."""
        other = self.overlay("other", {"strategy": {"name": "other"}})
        with pytest.raises(ValueError, match="the overlays run the strategy 'other'"):
            check_overlays(STRATEGY, [other], SwingTunable({}))
        labelled = self.overlay("labelled", {"strategy": {"label": "renamed"}})
        check_overlays(STRATEGY, [labelled], SwingTunable({}, (labelled,)))
        self.assertIn("keep_rank", [i["name"] for i in SwingTunable({}, (labelled,)).space(STRATEGY)[0]])

    def edit_close(self, day: int, ticker: str = "L1") -> None:
        """Change one stored close of ticker on days[day]."""
        rows = self.frames[ticker]
        row = rows[rows.Date == self.days[day]].copy()
        row["Close"] = row.Close * 1.01
        self.market.write(row)

    def edit_tri(self, day: int, factor: float) -> None:
        """Scale the stored TRI's value on days[day]."""
        tri = bt_data.load_tri(self.market.open(), None)
        self.market.write(tri=tri[tri.Date == self.days[day]].assign(Close=lambda d: d.Close * factor))

    def test_the_fingerprint_sees_in_sample_data_dividends_tri_and_code_not_later_rows(self):
        study = load_study_text({"name": "fp", "strategy": STRATEGY, "params": {"atr_multiplier": {}}, "tries": 1})
        self.tri()
        self.market.write(actions=[Action("L1", self.days[300], "dividend", None, 2.0, "test")])
        first = ENGINE.build_setup(study).fingerprint
        self.assertEqual(ENGINE.build_setup(study).fingerprint, first)
        self.edit_close(600)  # on or after the holdout start: never read
        self.edit_tri(650, 2.0)
        self.calendar(["2999-01-01"])
        self.assertEqual(ENGINE.build_setup(study).fingerprint, first)
        seen = {first}
        for change in ("data", "dividends", "tri", "calendar", "engine", "strategy"):
            with contextlib.ExitStack() as stack:
                if change == "data":
                    self.edit_close(300)
                elif change == "dividends":
                    self.market.write(actions=[Action("L1", self.days[300], "dividend", None, 2.5, "test")])
                elif change == "tri":
                    self.edit_tri(450, 2.0)
                elif change == "calendar":
                    self.calendar(["2999-01-01", "1990-01-01"])
                elif change == "engine":
                    stack.enter_context(patch.object(backtest_run, "ENGINE_VERSION", "2"))
                else:
                    code = Path(sdk.home()) / "momentum_rotation" / "book.py"
                    original = code.read_bytes()
                    stack.callback(code.write_bytes, original)
                    code.write_bytes(original + b"# a comment\n")
                now = ENGINE.build_setup(study).fingerprint
            self.assertNotIn(now, seen, change)
            seen.add(now)

    def test_a_split_or_dividend_on_or_after_the_holdout_start_changes_no_in_sample_input(self):
        """In-sample prices and dividends are adjusted with the actions known on the day before the holdout start (backtest.data):
        a split on the holdout start and a dividend after it leave the data hash, the in-sample dividends (their share basis
        included), the study's fingerprint and a try as they were, though the uncut series (an opened run's) moves with them."""
        cfg = backtest_run.load_config([])
        study = load_study_text({"name": "later", "strategy": STRATEGY, "params": {"atr_multiplier": {}}, "tries": 1})
        self.market.write(actions=[Action("L1", self.days[300], "dividend", None, 2.0, "test")])  # in sample: a later split must not rescale it
        inputs, fingerprint = swing.in_sample_inputs(cfg, self.hstart), ENGINE.build_setup(study).fingerprint
        tried = SwingEvaluator(STRATEGY, [], {}).evaluate({}, self.days[400], self.days[559])
        uncut = bt_data.load_pit(self.market.open(), cfg, None).series["L1"]
        self.market.write(actions=[Action("L1", self.hstart, "split", 2.0, None, "test"), Action("L1", self.days[700], "dividend", None, 3.0, "test")])
        self.assertEqual(swing.in_sample_inputs(cfg, self.hstart), inputs)
        self.assertEqual(ENGINE.build_setup(study).fingerprint, fingerprint)
        again = SwingEvaluator(STRATEGY, [], {}).evaluate({}, self.days[400], self.days[559])
        self.assertEqual(again.manifest["dataHash"], tried.manifest["dataHash"])
        self.assertEqual((again.trades, again.metrics), (tried.trades, tried.metrics))
        pd.testing.assert_series_equal(again.returns, tried.returns, check_exact=True)
        moved = bt_data.load_pit(self.market.open(), cfg, None).series["L1"]
        self.assertFalse((moved.Close.iloc[:300].to_numpy() == uncut.Close.iloc[:300].to_numpy()).any())  # not vacuous

    @pytest.mark.slow
    def test_code_hash_change_refuses_a_resume(self):
        """A study run on this checkout won't resume on one whose backtest/tax.py differs by a comment."""
        study = Path("hpo/studies/tiny.json")
        study.parent.mkdir(parents=True)
        study.write_text(json.dumps({"name": "tiny", "strategy": STRATEGY, "params": {"atr_multiplier": {"low": 2.5, "high": 3.5}},
                                     "goal": "postTax.cagr", "sampler": "grid", "tries": 1, "seed": 1, "workers": 1}), encoding="utf-8")

        def call(command: str) -> tuple[int, str]:
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                return hpo_run.main([command, str(study)]), err.getvalue()

        self.assertIn(call("run")[0], (0, 3))
        records = TrialStore(Path("hpo/data/tiny")).records()
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        root = copy_code(Path(other.name))
        with patch.object(swing, "REPO", root):
            self.assertEqual(call("report")[0], 0)  # the same code elsewhere
            with (root / "evaluator/core/tax.py").open("a", encoding="utf-8") as f:
                f.write("# a comment\n")
            code, err = call("resume")
        self.assertEqual(code, 1)
        self.assertIn("the configs, data or code it runs on changed (fingerprint", err)
        self.assertEqual(TrialStore(Path("hpo/data/tiny")).records(), records)

    @pytest.mark.slow
    def test_an_account_edit_refuses_a_resume(self):
        """A study's tries are reviewed against its account.json: an edit of that file between a run and its resume changes the
        fingerprint and the resume is refused with its message (so is a study started before the risk manager: its fingerprint
        held no account), and no try is run again."""
        account = Path("account.json")
        account.write_bytes(Path(swing.REPO / "backtest/config/accounts/default.json").read_bytes())
        overlay = self.overlay("acct", {"account": account.as_posix()})
        study = Path("hpo/studies/acct.json")
        study.parent.mkdir(parents=True)
        study.write_text(json.dumps({"name": "acct", "strategy": STRATEGY, "overlays": [overlay],
                                     "params": {"atr_multiplier": {"low": 2.5, "high": 3.5}},
                                     "goal": "postTax.cagr", "sampler": "grid", "tries": 1, "seed": 1, "workers": 1}), encoding="utf-8")

        def call(command: str) -> tuple[int, str]:
            err = io.StringIO()
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                return hpo_run.main([command, str(study)]), err.getvalue()

        self.assertIn(call("run")[0], (0, 3))
        records = TrialStore(Path("hpo/data/acct")).records()
        self.assertEqual(call("report")[0], 0)
        account.write_bytes(account.read_bytes().replace(b'"heatCapPct": 0.12', b'"heatCapPct": 0.1'))
        code, err = call("resume")
        self.assertEqual(code, 1)
        self.assertIn("the configs, data or code it runs on changed (fingerprint", err)
        self.assertEqual(TrialStore(Path("hpo/data/acct")).records(), records)

    def test_the_data_hash_cuts_the_point_in_time_membership_at_the_holdout(self):
        """Membership rows on or after the holdout start (a store that grows past it) change nothing; an earlier row does."""
        data = backtest_run.cut_data(bt_data.load_pit(self.market.open(), backtest_run.load_config([]), None), self.hstart)
        table = pd.DataFrame({"date": [self.days[100], self.days[400]], "bucket": ["L", "L"], "symbol": ["L1", "L2"], "rank": [1, 1]})

        def hashed(rows: pd.DataFrame) -> str:
            data.membership = Membership(rows, ["L"])
            return swing.in_sample_data_hash(data, self.hstart)

        first = hashed(table)
        later = pd.concat([table, pd.DataFrame({"date": [self.days[700]], "bucket": ["L"], "symbol": ["L3"], "rank": [1]})])
        self.assertEqual(hashed(later), first)
        earlier = table.assign(symbol=["L1", "L3"])
        self.assertNotEqual(hashed(earlier), first)

    def test_in_sample_start_takes_the_latest_first_ready_day(self):
        """The start is the latest first ready day over the probes: a slower regime average starts later."""
        tunable = SwingTunable({})
        limits = space_from_plain(*tunable.space(STRATEGY))
        index = backtest_run.index_frame(self.market.open())
        index = index[index.Date < self.hstart]
        cfg, cal = backtest_run.load_config([]), self.market.open().calendar()

        def first(values: dict) -> str:
            run = backtest_config.setup(swing.with_settings(cfg, values))
            return backtest_run.first_ready(index, backtest_run.build_strategy(run), cal, cfg["capital"]["inr"])

        slow = limits.subset(["regime_sma_slow", "atr_multiplier"])
        self.assertEqual(in_sample_start(STRATEGY, [], self.hstart, slow, tunable, {"regime_sma_slow", "atr_multiplier"}),
                         max(first({}), first({"regime_sma_slow": 400})))
        narrowed = slow.narrow({"regime_sma_slow": {"high": 175}})
        self.assertLess(in_sample_start(STRATEGY, [], self.hstart, narrowed, tunable, {"regime_sma_slow"}),
                        in_sample_start(STRATEGY, [], self.hstart, slow, tunable, {"regime_sma_slow"}))
        self.assertEqual(in_sample_start(STRATEGY, [], self.hstart, slow, tunable, set()), first({}))  # nothing tuned: the defaults
        self.assertEqual(list(swing._probes(slow, {"regime_sma_slow"})), [{}, {"regime_sma_slow": 50}, {"regime_sma_slow": 400},
                                                                          {"regime_sma_slow": 50}, {"regime_sma_slow": 400}])


class TestSetup(SwingWorld):
    def test_the_start_comes_from_the_strategy_s_limits_not_the_narrowed_box(self):
        """Plateau neighbours one step outside the study's box must start after their own first ready day too."""
        study = {"name": "slow", "strategy": STRATEGY, "params": {"regime_sma_slow": {}, "atr_multiplier": {}}, "tries": 1}
        wide = ENGINE.build_setup(load_study_text(study)).start
        narrowed = ENGINE.build_setup(load_study_text(study | {"params": {"regime_sma_slow": {"high": 175}, "atr_multiplier": {}}})).start
        self.assertEqual(narrowed, wide)

    def test_a_study_with_a_tie_builds_and_its_candidate_writes_the_tie_out(self):
        study = load_study_text({"name": "tied", "strategy": STRATEGY, "overlays": [MONTHLY_OVERLAY], "tries": 1,
                                 "params": {"top_n": {"settings": list(TOP_N), "low": 5, "high": 15}, "keep_rank": {}}})
        setup = ENGINE.build_setup(study)
        self.assertEqual(setup.candidate({"top_n": 8, "keep_rank": 4}), {"strategy": {"params": dict.fromkeys(TOP_N, 8) | {"keep_rank": 4}}})
        self.assertEqual(setup.factory.ties, (("top_n", TOP_N),))
        self.assertEqual(setup.tunable.defaults(STRATEGY, [MONTHLY_OVERLAY])["top_n"], 10)
        command = ENGINE.holdout_command(study, Path("hpo/data/tied/candidate.json"), 0)
        self.assertEqual(command, f"uv run --project backtest python -m backtest.run --overlay {MONTHLY_OVERLAY} "
                                  "--overlay hpo/data/tied/candidate.json --open-holdout")


def test_exposure_counts_the_longest_cash_spell():
    nav = pd.DataFrame({"nav": [100.0, 100.0, 100.0, 100.0, 100.0, 0.0], "positions_value": [80.0, 4.0, 0.0, 50.0, 1.0, 0.0]})
    assert swing._exposure(nav) == {"exposure.investedShare": pytest.approx((0.8 + 0.04 + 0.5 + 0.01) / 6), "exposure.longestCashSessions": 2.0}
