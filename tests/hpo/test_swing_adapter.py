"""The swing adapter on the backtest's synthetic world: the strategies' spaces, one evaluation of live_rules (returns before
the holdout, every goal key, the exposure metrics), the lifetime try key, the holdout guard (read-only), the overlay checks,
the in-sample start, the picklable factory and the hash of the code a study runs on."""

import contextlib
import copy
import inspect
import io
import json
import pickle
import tempfile
from pathlib import Path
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
    candidate_overrides,
    changed_overrides,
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
from tests.backtest.engine import test_runner as tr

GOAL_KEYS = set(GOALS)
EXPOSURE_KEYS = {"exposure.investedShare", "exposure.longestCashSessions"}


def test_space_live_rules():
    items, constraints = SwingTunable().space("live_rules")
    assert len(items) == 29  # 43 before the risk manager: the 14 account limits (name caps, heat, cash buffer, min orders, ladder) are account.json's
    assert len(constraints) == 0  # the one constraint was between the two minimum orders
    assert items[0] == {"name": "selector.lookback.BULL", "kind": "int", "low": 63, "high": 189, "step": 21}
    space_from_plain(items, constraints)


def test_space_simple():
    items, constraints = SwingTunable().space("simple")
    assert len(items) == 7  # nameCap left: the name caps are account.json's
    assert len(constraints) == 2
    space_from_plain(items, constraints)


def test_factory_pickles():
    factory = SwingFactory("live_rules", ())
    back = pickle.loads(pickle.dumps(factory))
    assert (back.strategy, back.overlays) == ("live_rules", ())


def test_changed_overrides_keeps_only_the_leaves_that_differ():
    base_risk = {"sizing": {"a": 1, "b": 2}, "ladder": {"levels": [{"x": 1}, {"x": 2}]}, "costs": {"c": 1}}
    base_analyst = {"regime": {"smaSlow": 200, "minRows": 210}, "x": 1}
    risk = copy.deepcopy(base_risk) | {"sizing": {"a": 1, "b": 3}}
    risk["ladder"]["levels"][1]["x"] = 5
    analyst = copy.deepcopy(base_analyst)
    analyst["regime"].update(smaSlow=250, minRows=260)
    assert changed_overrides(base_risk, base_analyst, risk, analyst) == {
        "risk": {"sizing": {"b": 3}, "ladder": {"levels": [{"x": 1}, {"x": 5}]}},
        "analyst": {"regime": {"smaSlow": 250, "minRows": 260}},
    }
    assert changed_overrides(base_risk, base_analyst, base_risk, base_analyst) == {"risk": {}, "analyst": {}}


ACCOUNT = "a" * 64  # an account file's SHA-256


def test_try_key_is_canonical():
    risk = {"sizing": {"cash": 0.0}, "paths": {"p": "a"}, "costs": {"x": 1}}
    analyst = {"regime": {"smaSlow": 200}, "paths": {"p": "a"}}
    key = try_key("live_rules", risk, analyst, ACCOUNT)
    assert key == try_key("live_rules", {"costs": {"x": 2}, "sizing": {"cash": 0}, "paths": {"p": "b"}}, {"paths": {}, "regime": {"smaSlow": 200}},
                          ACCOUNT)
    assert key != try_key("simple", risk, analyst, ACCOUNT)
    assert key != try_key("live_rules", risk, {"regime": {"smaSlow": 225}}, ACCOUNT)
    assert key != try_key("live_rules", risk, analyst, "b" * 64)  # the same settings under another account are another try
    assert len(key) == 64
    for bad in ("", None, "a" * 63):
        with pytest.raises(ValueError, match="SHA-256"):
            try_key("live_rules", risk, analyst, bad)


def test_the_try_key_of_a_hand_run_design_sees_its_account():
    """The ablations that only swap the account (no_heat_cap, no_drawdown) are designs of their own."""
    plain = swing.overlay_try_key("live_rules", [])
    assert swing.overlay_try_key("live_rules", ["backtest/config/ablate/no_heat_cap.json"]) != plain
    assert swing.overlay_try_key("live_rules", ["backtest/config/ablate/no_drawdown.json"]) != plain



@pytest.fixture
def here_tmp():
    """A temp folder inside the working directory: backtest.run reads an overlay only from there or the repository."""
    with tempfile.TemporaryDirectory(dir=".") as tmp:
        yield Path(tmp)


def test_config_fingerprint_sees_an_overlay_s_contents_not_its_notes_or_paths(here_tmp):
    overlay = here_tmp / "overlay.json"
    overlay.write_text(json.dumps({"ledger": {"writeOffShare": 0.0}}), encoding="utf-8")
    first = config_fingerprint(backtest_run.load_config([str(overlay)], strategy="live_rules"))
    assert len(first) == 64 and first == config_fingerprint(backtest_run.load_config([str(overlay)], strategy="live_rules"))
    overlay.write_text(json.dumps({"_note": "why", "ledger": {"_note": "why", "writeOffShare": 0}, "paths": {"data": "elsewhere"}}), encoding="utf-8")
    assert config_fingerprint(backtest_run.load_config([str(overlay)], strategy="live_rules")) == first
    overlay.write_text(json.dumps({"ledger": {"writeOffShare": 0.01}}), encoding="utf-8")
    assert config_fingerprint(backtest_run.load_config([str(overlay)], strategy="live_rules")) != first
    assert config_fingerprint(backtest_run.load_config([], strategy="simple")) != config_fingerprint(backtest_run.load_config([], strategy="live_rules"))


def test_config_fingerprint_sees_the_account_file_s_bytes(here_tmp):
    """A study's account is part of what it runs on: another account file, or an edit of the same one, refuses a resume."""
    account = here_tmp / "account.json"
    default = Path("backtest/config/accounts/default.json").read_bytes()
    account.write_bytes(default)
    cfg = backtest_run.load_config([], strategy="live_rules", account=account.as_posix())
    first = config_fingerprint(cfg)
    assert first != config_fingerprint(backtest_run.load_config([], strategy="live_rules", account="backtest/config/accounts/no_heat_cap.json"))
    account.write_bytes(default.replace(b'"heatCapPct": 0.12', b'"heatCapPct": 0.1'))
    assert config_fingerprint(cfg) != first


def test_config_fingerprint_sees_the_app_configs(monkeypatch):
    """An edit to app/config between a run and its resume changes the fingerprint."""
    first = config_fingerprint(backtest_run.load_config([], strategy="live_rules"))
    real = swing.app_configs

    def edited(cfg):
        risk, analyst = real(cfg)
        return {**risk, "edited": True}, analyst

    monkeypatch.setattr(swing, "app_configs", edited)
    assert config_fingerprint(backtest_run.load_config([], strategy="live_rules")) != first


@pytest.mark.parametrize(("strategy", "overlays", "params"), [
    ("live_rules", ["backtest/config/compare/pit_0.json"], {"sizing.riskPerPositionPct": 0.015, "stops.atrMultiplier": 3.0}),
    ("simple", ["backtest/config/simple.json"], {"topN": 12, "keepRank": 30, "volAdjustDays": 63}),
])
def test_candidate_overrides_stack_on_the_study_overlays(here_tmp, strategy, overlays, params):
    """The candidate holds only what the settings change; stacked after the study's overlays it reads back as the settings."""
    overrides = candidate_overrides(strategy, overlays, params)
    candidate = here_tmp / "candidate.json"
    candidate.write_text(json.dumps({"_note": "test", "overrides": overrides}), encoding="utf-8")
    cls = swing.strategy_class(strategy)
    read = cls.read_params(*backtest_config.app_configs(backtest_run.load_config([*overlays, str(candidate)], strategy=strategy)))
    assert {key: read[key] for key in params} == params
    base = cls.read_params(*backtest_config.app_configs(backtest_run.load_config(overlays, strategy=strategy)))
    assert {key: value for key, value in read.items() if key not in params} == {key: value for key, value in base.items() if key not in params}
    assert candidate_overrides(strategy, overlays, {}) == {"risk": {}, "analyst": {}}


class _Leaky:
    """A strategy class whose apply_params writes outside its own values (STRATEGY_KEYS) and checks nothing itself: the adapter's
    guard must still refuse its try, whatever a future strategy's apply_params forgets."""

    name, version = "leaky", "0.0.1"
    STRATEGY_KEYS = (("risk", "stops"), ("analyst", "selector"))

    @classmethod
    def apply_params(cls, values, risk, analyst):
        risk, analyst = copy.deepcopy(risk), copy.deepcopy(analyst)
        risk["stops"]["atrPeriod"] = values.get("atrPeriod", risk["stops"]["atrPeriod"])  # its own value: allowed
        if values.get("leak"):
            analyst["costs"]["sttPct"] = 0.0  # analyst.json's cost model: not the strategy's
        return risk, analyst


def test_every_strategy_s_try_is_held_to_its_own_values():
    """owned_only/apply_owned: a try that changed nothing outside the class's STRATEGY_KEYS passes and gives apply_params' configs;
    one that changed another key is refused naming the class, for any class (here one that does not check it itself)."""
    risk = {"stops": {"atrPeriod": 20}, "costs": {"sttPct": 0.001}}
    analyst = {"selector": {"keepRank": 0}, "costs": {"sttPct": 0.001}}
    new_risk, new_analyst = swing.apply_owned(_Leaky, {"atrPeriod": 14}, risk, analyst)
    assert (new_risk["stops"]["atrPeriod"], risk["stops"]["atrPeriod"]) == (14, 20)
    with pytest.raises(ValueError, match="^leaky: the settings changed a config key outside the strategy's values"):
        swing.apply_owned(_Leaky, {"leak": True}, risk, analyst)


def test_the_evaluator_and_the_candidate_use_the_guard(monkeypatch):
    """SwingEvaluator.evaluate and candidate_overrides both go through apply_owned (a refused try never runs or becomes a candidate);
    the evaluator's call is read from its source, as building one needs a market data store (the slow tests run it)."""
    assert "apply_owned(self.cls, params" in inspect.getsource(SwingEvaluator.evaluate)
    seen = []
    real = swing.apply_owned
    monkeypatch.setattr(swing, "apply_owned", lambda cls, *a: seen.append(cls.name) or real(cls, *a))
    candidate_overrides("live_rules", [], {"stops.atrMultiplier": 3.0})
    assert seen == ["live_rules"]
    monkeypatch.setattr(swing.strategy_class("live_rules"), "apply_params", classmethod(
        lambda cls, values, risk, analyst: (risk, {**analyst, "signals": {**analyst["signals"], "retryEveryMinutes": 1}})))
    with pytest.raises(ValueError, match="outside the strategy's values"):
        candidate_overrides("live_rules", [], {})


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
    assert {"hpo/adapters/swing.py", "backtest/run.py", "backtest/tax.py", "backtest/dividends.py", "backtest/data.py", "marketdata/api.py",
            "app/strategy/live_rules/strategy.py", "app/strategy/live_rules/sizing.py"} <= set(files)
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
    with (root / "backtest/tax.py").open("a", encoding="utf-8") as f:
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
        evaluator = SwingFactory("live_rules", ())()
        self.assertIsInstance(evaluator, SwingEvaluator)
        result = evaluator.evaluate({"sizing.riskPerPositionPct": 0.015}, self.days[400], self.days[559])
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
        cfg = backtest_run.load_config([], strategy="live_rules")
        risk, analyst = swing.strategy_class("live_rules").apply_params({"sizing.riskPerPositionPct": 0.015}, *backtest_config.app_configs(cfg))
        account_sha = backtest_config.load_account(cfg)[1]
        self.assertEqual(result.manifest["account"]["sha256"], account_sha)
        self.assertEqual(result.try_key, try_key("live_rules", risk, analyst, account_sha))
        sel = analyst["selector"]
        longest = max([s["lookback"] + sel["momentumSkipDays"] for b in analyst["strategies"].values() for s in b.values()]
                      + [s["stock_trend_ma"] for b in analyst["strategies"].values() for s in b.values()]
                      + [analyst["regime"]["smaSlow"], analyst["regime"]["momentumDays"]])
        self.assertEqual(result.lookback_sessions, max(longest, analyst["regime"]["minRows"]))  # the purge covers the regime's data need too
        self.assertEqual(result.manifest["strategy"], "live_rules")
        self.assertGreater(result.trades, 0)
        with self.assertRaisesRegex(ValueError, "holdout"):
            evaluator.evaluate({}, self.days[400], self.hstart)

    def test_evaluate_refuses_a_tri_that_does_not_cover_the_span(self):
        self.tri(last=340)
        evaluator = SwingEvaluator("live_rules", [])
        with pytest.raises(backtest_run.Refused, match="TRI"):
            evaluator.evaluate({}, self.days[400], self.days[559])
        self.assertIsNotNone(evaluator.evaluate({}, self.days[230], self.days[330]).metrics["postTax.cagr"])

    def test_evaluate_simple(self):
        overlays = ["backtest/config/simple.json"]
        result = SwingFactory("simple", tuple(overlays))().evaluate({"keepRank": 25, "topN": 6}, self.days[400], self.days[559])
        self.assertLessEqual(GOAL_KEYS | EXPOSURE_KEYS, set(result.metrics))
        self.assertEqual(list(result.returns.index), self.days[401:560])
        self.assertEqual(result.manifest["strategy"], "simple")
        self.assertGreater(result.trades, 0)
        cfg = backtest_run.load_config(overlays, strategy="simple")
        risk, analyst = swing.strategy_class("simple").apply_params({"keepRank": 25, "topN": 6}, *backtest_config.app_configs(cfg))
        self.assertEqual(analyst["selector"]["keepRank"], 25)
        self.assertEqual(result.try_key, try_key("simple", risk, analyst, backtest_config.load_account(cfg)[1]))

    def test_evaluate_applies_the_params(self):
        evaluator = SwingEvaluator("live_rules", [])
        low = evaluator.evaluate({"sizing.riskPerPositionPct": 0.005}, self.days[400], self.days[480])
        high = evaluator.evaluate({"sizing.riskPerPositionPct": 0.025}, self.days[400], self.days[480])
        self.assertNotEqual(low.try_key, high.try_key)
        self.assertLess(low.metrics["exposure.investedShare"], high.metrics["exposure.investedShare"])
        with self.assertRaisesRegex(ValueError, "selector.topN.BULL"):
            evaluator.evaluate({"selector.topN.BULL": 9}, self.days[400], self.days[480])

    def test_try_key_ignores_universe(self):
        params = {"sizing.riskPerPositionPct": 0.01}

        def key(overlay: str, values: dict) -> str:
            cfg = backtest_run.load_config([f"backtest/config/compare/{overlay}.json"], strategy="live_rules")
            return try_key("live_rules", *swing.strategy_class("live_rules").apply_params(values, *backtest_config.app_configs(cfg)),
                           backtest_config.load_account(cfg)[1])

        self.assertEqual(key("pit_0", params), key("pit_100", params))
        self.assertNotEqual(key("pit_0", params), key("pit_0", {"sizing.riskPerPositionPct": 0.015}))

    def test_guard_does_not_pin(self):
        self.pin(self.hfile, None)
        before = self.hfile.read_bytes()
        guard = SwingGuard([])
        expected = (pd.Timestamp(self.days[-1]) - pd.Timedelta(days=730)).date().isoformat()
        self.assertEqual(guard.first_locked_day(), expected)
        self.assertEqual(guard.openings("live_rules"), 0)
        evaluator = SwingEvaluator("live_rules", [])
        result = evaluator.evaluate({}, self.days[300], self.days[340])
        self.assertLess(result.returns.index[-1], expected)
        self.assertEqual(self.hfile.read_bytes(), before)
        self.hfile.write_text(json.dumps({"start": self.hstart, "strategies": {"live_rules": [{"date": "2026-12-12"}]}}))
        before = self.hfile.read_bytes()
        self.assertEqual((guard.first_locked_day(), guard.openings("live_rules"), guard.openings("simple")), (self.hstart, 1, 0))
        self.assertEqual(self.hfile.read_bytes(), before)

    def test_defaults_read_the_overlaid_configs(self):
        tunable = SwingTunable()
        defaults = tunable.defaults("live_rules", [])
        self.assertEqual((defaults["sizing.riskPerPositionPct"], defaults["regime.smaSlow"]), (0.0125, 200))
        over = self.overlay("risk", {"overrides": {"risk": {"sizing": {"riskPerPositionPct": 0.02}}}})
        self.assertEqual(tunable.defaults("live_rules", [over])["sizing.riskPerPositionPct"], 0.02)
        simple = tunable.defaults("simple", ["backtest/config/simple.json"])
        self.assertEqual((simple["topN"], simple["keepRank"], simple["lookback"]), (10, 20, 231))

    def test_overlay_escape_refused(self):
        escape = self.overlay("keep50", {"overrides": {"analyst": {"selector": {"keepRank": 50}}}})
        check_overlays("simple", ["backtest/config/simple.json"])
        with pytest.raises(ValueError, match="leave keepRank=50 outside its limits"):
            check_overlays("simple", ["backtest/config/simple.json", escape])

    def test_an_overlay_cannot_undo_a_fixed_setting(self):
        """simple's design fixes settings it doesn't tune (here the monthly rebalance); every try would fail on them."""
        weekly = self.overlay("weekly", {"overrides": {"analyst": {"rebalance": {"schedule": "weekly"}}}})
        with pytest.raises(ValueError, match=r"simple: .*analyst\.rebalance\.schedule must be 'monthly'"):
            check_overlays("simple", ["backtest/config/simple.json", weekly])
        study = load_study_text({"name": "undone", "strategy": "simple", "params": {"topN": {}}, "tries": 1,
                                 "overlays": ["backtest/config/simple.json", weekly]})
        with pytest.raises(ValueError, match="analyst.rebalance.schedule must be 'monthly' \\(got 'weekly'\\)"):
            ENGINE.build_setup(study)

    def test_overlay_may_set_a_tuned_setting_inside_its_limits(self):
        """simple.json sets every setting simple tunes: it is the study's starting point, not an escape."""
        check_overlays("simple", ["backtest/config/simple.json"])
        sizing = self.overlay("sizing", {"overrides": {"risk": {"sizing": {"riskPerPositionPct": 0.02}}}})
        check_overlays("live_rules", [sizing])
        over = self.overlay("over", {"overrides": {"risk": {"sizing": {"riskPerPositionPct": 0.05}}}})
        with pytest.raises(ValueError, match="leave sizing.riskPerPositionPct=0.05 outside its limits"):
            check_overlays("live_rules", [over])

    def test_an_invalid_config_is_named_as_such(self):
        band = self.overlay("band", {"overrides": {"risk": {"sizing": {"noTradeBand": {"relative": 5}}}}})
        with pytest.raises(ValueError, match="can't be read or the config is invalid: sizing: riskPerPositionPct and noTradeBand percentages must be in"):
            check_overlays("live_rules", [band])

    def test_an_overlay_cannot_move_the_holdout(self):
        """backtest.run.load_config refuses an overlay that moves the holdout, so neither the guard nor check_overlays sees one."""
        moved = self.overlay("moved", {"overrides": {}, "evaluation": {"holdoutFile": "elsewhere.json", "holdoutDays": 5}})
        for refused in (lambda: SwingGuard([moved]), lambda: check_overlays("live_rules", [moved])):
            with pytest.raises(ValueError, match="moved.json: evaluation.holdoutFile: an overlay can't move the holdout"):
                refused()

    def test_an_overlay_cannot_relabel_the_strategy(self):
        """The backtest keys holdout openings by strategy.label; the HPO counts them by the strategy's name, so a label is refused."""
        labelled = self.overlay("labelled", {"overrides": {}, "strategy": {"label": "renamed"}})
        with pytest.raises(ValueError, match="strategy.label"):
            check_overlays("live_rules", [labelled])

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
        study = load_study_text({"name": "fp", "strategy": "live_rules", "params": {"stops.atrMultiplier": {}}, "tries": 1})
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
                    stack.enter_context(patch.object(swing.strategy_class("live_rules"), "version", "2"))
                now = ENGINE.build_setup(study).fingerprint
            self.assertNotIn(now, seen, change)
            seen.add(now)

    def test_a_split_or_dividend_on_or_after_the_holdout_start_changes_no_in_sample_input(self):
        """In-sample prices and dividends are adjusted with the actions known on the day before the holdout start (backtest.data):
        a split on the holdout start and a dividend after it leave the data hash, the in-sample dividends (their share basis
        included), the study's fingerprint and a try as they were, though the uncut series (an opened run's) moves with them."""
        cfg = backtest_run.load_config([], strategy="live_rules")
        study = load_study_text({"name": "later", "strategy": "live_rules", "params": {"stops.atrMultiplier": {}}, "tries": 1})
        self.market.write(actions=[Action("L1", self.days[300], "dividend", None, 2.0, "test")])  # in sample: a later split must not rescale it
        inputs, fingerprint = swing.in_sample_inputs("live_rules", cfg, self.hstart), ENGINE.build_setup(study).fingerprint
        tried = SwingEvaluator("live_rules", []).evaluate({}, self.days[400], self.days[559])
        uncut = bt_data.load_pit(self.market.open(), cfg, None).series["L1"]
        self.market.write(actions=[Action("L1", self.hstart, "split", 2.0, None, "test"), Action("L1", self.days[700], "dividend", None, 3.0, "test")])
        self.assertEqual(swing.in_sample_inputs("live_rules", cfg, self.hstart), inputs)
        self.assertEqual(ENGINE.build_setup(study).fingerprint, fingerprint)
        again = SwingEvaluator("live_rules", []).evaluate({}, self.days[400], self.days[559])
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
        study.write_text(json.dumps({"name": "tiny", "strategy": "live_rules", "params": {"stops.atrMultiplier": {"low": 2.5, "high": 3.5}},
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
            with (root / "backtest/tax.py").open("a", encoding="utf-8") as f:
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
        study.write_text(json.dumps({"name": "acct", "strategy": "live_rules", "overlays": [overlay],
                                     "params": {"stops.atrMultiplier": {"low": 2.5, "high": 3.5}},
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

    def test_in_sample_start_takes_the_longest_look_backs(self):
        items, constraints = SwingTunable().space("live_rules")
        limits = space_from_plain(items, constraints)
        index = backtest_run.index_frame(self.market.open())
        index = index[index.Date < self.hstart]
        cfg = backtest_run.load_config([], strategy="live_rules")
        risk, analyst = backtest_config.app_configs(cfg)

        def first(values: dict) -> str:
            applied = swing.strategy_class("live_rules").apply_params(values, risk, analyst)[1]
            return max(backtest_run.first_known_regime(index, applied), index.Date.iloc[applied["regime"]["minRows"] - 1])

        slow = limits.subset(["regime.smaSlow", "stops.atrMultiplier"])
        self.assertEqual(in_sample_start("live_rules", cfg, self.hstart, slow), first({"regime.smaSlow": 250}))
        narrowed = slow.narrow({"regime.smaSlow": {"high": 175}})
        self.assertEqual(in_sample_start("live_rules", cfg, self.hstart, narrowed), first({"regime.smaSlow": 175}))
        self.assertLess(in_sample_start("live_rules", cfg, self.hstart, narrowed), in_sample_start("live_rules", cfg, self.hstart, slow))
        both = limits.subset(["regime.smaSlow", "regime.persistenceWeeks"])
        self.assertEqual(in_sample_start("live_rules", cfg, self.hstart, both), first({"regime.smaSlow": 250, "regime.persistenceWeeks": 6}))
        self.assertGreater(in_sample_start("live_rules", cfg, self.hstart, both), in_sample_start("live_rules", cfg, self.hstart, slow))


class TestSetup(SwingWorld):
    def test_the_start_comes_from_the_strategy_s_limits_not_the_narrowed_box(self):
        """Plateau neighbours one step outside the study's box must start after their own first known regime too."""
        study = {"name": "slow", "strategy": "live_rules", "params": {"regime.smaSlow": {}, "stops.atrMultiplier": {}}, "tries": 1}
        wide = ENGINE.build_setup(load_study_text(study)).start
        narrowed = ENGINE.build_setup(load_study_text(study | {"params": {"regime.smaSlow": {"high": 175}, "stops.atrMultiplier": {}}})).start
        self.assertEqual(narrowed, wide)
        limits = space_from_plain(*SwingTunable().space("live_rules")).subset(["regime.smaSlow", "stops.atrMultiplier"])
        cfg = backtest_run.load_config([], strategy="live_rules")
        self.assertEqual(wide, in_sample_start("live_rules", cfg, self.hstart, limits))
        self.assertGreater(wide, in_sample_start("live_rules", cfg, self.hstart, limits.narrow({"regime.smaSlow": {"high": 175}})))


def test_exposure_counts_the_longest_cash_spell():
    nav = pd.DataFrame({"nav": [100.0, 100.0, 100.0, 100.0, 100.0, 0.0], "positions_value": [80.0, 4.0, 0.0, 50.0, 1.0, 0.0]})
    assert swing._exposure(nav) == {"exposure.investedShare": pytest.approx((0.8 + 0.04 + 0.5 + 0.01) / 6), "exposure.longestCashSessions": 2.0}
