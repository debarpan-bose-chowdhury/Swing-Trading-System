import contextlib
import copy
import io
import json
import re
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from backtest import config, run

REPO = Path(__file__).resolve().parents[2]
CONFIGS = REPO / "backtest/config"


def cfg() -> dict:
    return copy.deepcopy(config.load())


class ConfigTests(unittest.TestCase):
    def bad(self, edit):
        c = cfg()
        edit(c)
        with self.assertRaises(ValueError):
            config.validate(c)

    def test_shipped_config_is_valid(self):
        config.validate(cfg())

    def test_each_section_names_what_it_refuses(self):
        """One refusal per rule, each with the words that name it, so a wrong overlay is fixed from the message alone."""
        cases = [
            (lambda c: c.pop("capital"), "capital: the block is missing"),
            (lambda c: c.update(window=5), "window: the block is missing"),
            (lambda c: c["execution"].update(slippage={"model": "curve"}), "execution.slippage: {model: fixed or sqrt"),
            (lambda c: c["strategy"].update(settings=None), "strategy: name a strategy folder in STRATEGY_HOME"),
            (lambda c: c["strategy"].update(name="Momentum Rotation"), "strategy.name: lower case letters, digits and _"),
            (lambda c: c["strategy"].update(settings="Weekly!"), "strategy.settings: a settings file's name"),
            (lambda c: c["capital"].update(inr=0), "capital: inr greater than 0"),
            (lambda c: c["fill"].update(carryOverDays=-1), "fill: carryOverDays an integer of 0 or more"),
            (lambda c: c["fill"].update(carryOverDays=None), "fill: carryOverDays an integer"),  # no null meaning since 28 Dec 2026
            (lambda c: c["drawdownRestart"].update(afterSessions=0), "drawdownRestart: enabled true/false and afterSessions"),
            (lambda c: c.update(account=""), "account: the path of an account.json"),
            (lambda c: c["surv"]["circuit"].update(movePct="high"), "surv: thresholds are null or numbers"),
            (lambda c: c["surv"].update(circuit="high"), "surv: a key is missing or has the wrong shape (AttributeError"),
            (lambda c: c["capital"].pop("inr"), "capital: a key is missing or has the wrong shape (KeyError"),
            (lambda c: c.update(costs=[1]), "costs: an object of cost model keys"),
            (lambda c: c["capital"].update(inr=float("inf")), "capital: inr greater than 0"),
            (lambda c: c["drawdownRestart"].update(afterSessions=True), "drawdownRestart: enabled true/false and afterSessions"),
            (lambda c: c["surv"].update(proxy="false"), "surv.proxy: true or false, got 'false'"),
            (lambda c: c["universe"].update(excludePattern="("), "universe: "),
            (lambda c: c["universe"].update(scopeTop=True), "universe: "),
            (lambda c: c["universe"].update(groups=["Largecap"]), "groups the size groups (LargeCap, MidCap, SmallCap), each once"),
            (lambda c: c["compute"].update(workers=True), "compute: workers an integer from 1 to 8"),
        ]
        for edit, message in cases:
            c = cfg()
            edit(c)
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, re.escape(message)):
                config.validate(c)
        with self.assertRaisesRegex(ValueError, r"unknown config sections \['nope'\]"):
            config.validate(cfg(), sections=("nope",))

    def test_a_label_that_wouldnt_be_a_file_name_needs_its_own(self):
        c = cfg()
        c["strategy"]["settings"] = "some dir/Odd Name.json"
        with self.assertRaisesRegex(ValueError, "would not be a safe file name; set strategy.label"):
            config.strategy_label(c)
        c["strategy"]["label"] = "odd"
        self.assertEqual(config.strategy_label(c), "odd")

    def test_an_account_file_that_is_missing_unreadable_or_not_text_is_named(self):
        with tempfile.TemporaryDirectory(dir=REPO / "backtest") as d:  # a tracked folder: backtest/data is absent on a fresh checkout
            latin = Path(d) / "latin.json"
            latin.write_bytes(b'{"a": "\xe9"}')
            for path, message in ((Path(d) / "none.json", "no such file"), (latin, "not UTF-8 text")):
                c = cfg()
                c["account"] = str(path.relative_to(REPO))
                with self.subTest(message=message), self.assertRaisesRegex(OSError if message == "no such file" else ValueError, message):
                    config.load_account(c)

    def test_the_config_has_no_keys_of_the_old_bhavcopy_tooling(self):
        c = cfg()
        self.assertNotIn("bhav", c)
        self.assertEqual(set(c["universe"]), {"mode", "rankWindow", "rankMinObs", "scopeTop", "excludePattern", "groups"})
        self.assertEqual(set(c["prep"]), {"bigMovePct", "dividendStepMin", "dividendTolerance"})
        self.bad(lambda c: c["universe"].update(excludePattern=None))
        self.bad(lambda c: c["prep"].update(bigMovePct=2))

    def test_the_backtest_keeps_its_own_carry_over_and_no_evaluator_settings(self):
        """fill.carryOverDays is its own value (7, Deba 28 Dec 2026), not engine.json's; the tax schedule and the pass rule are the
        Evaluator's (evaluator/config.json), so backtest.json has no tax block and evaluation holds only the holdout's lock."""
        c = cfg()
        self.assertEqual(config.carry_over_days(c), 7)
        self.assertNotIn("tax", c)
        self.assertEqual(set(c["evaluation"]), {"holdoutDays", "holdoutFile"})
        self.bad(lambda c: c["evaluation"].update(holdoutDays=0))

    def test_window(self):
        for start in ("2008-13-01", "20080101", "2008-W01-1"):  # days compare as YYYY-MM-DD text
            self.bad(lambda c, start=start: c["window"].update(start=start))

    def test_stress_windows_and_compute(self):
        self.bad(lambda c: c["stress"].update(x=[["2020-02-01", "2019-01-01"]]))
        self.bad(lambda c: c["compute"].update(workers=9))

    def test_circuit_band_pct_is_off_by_default_and_a_per_bucket_band(self):
        self.assertIsNone(cfg()["execution"]["circuitBandPct"])  # off: the default run has no circuit locks
        for bad in (0, 20, {}, {"LargeCap": 0}, {"LargeCap": -5}, {"LargeCap": 120}, {"LargeCap": True}, {"LargeCap": "20"}):
            self.bad(lambda c, bad=bad: c["execution"].update(circuitBandPct=bad))
        with self.assertRaisesRegex(ValueError, "unknown"):
            c = cfg()
            c["execution"]["circuitBandPct"] = {"Mega": 20}
            config.validate(c, buckets=["LargeCap", "MidCap", "SmallCap"])
        for good in (None, {"LargeCap": 20}, {"LargeCap": 20, "MidCap": 20, "SmallCap": 10}, {"SmallCap": 2.5}):
            c = cfg()
            c["execution"]["circuitBandPct"] = good
            config.validate(c, buckets=["LargeCap", "MidCap", "SmallCap"])  # a bucket left out has no band (no lock)

    def test_write_off_share_is_a_ledger_setting(self):
        c = cfg()
        self.assertEqual(c["ledger"]["writeOffShare"], 0.0)  # the default run writes nothing off (spec 16.2)
        for v in (-0.1, 1.5, True, "0.5", None):
            self.bad(lambda c, v=v: c["ledger"].update(writeOffShare=v))
        self.bad(lambda c: c["ledger"].pop("writeOffShare"))
        for v in (0, 0.5, 1):
            ok = cfg()
            ok["ledger"]["writeOffShare"] = v
            config.validate(ok)


class UnknownKeys(unittest.TestCase):
    """An overlay or --set key that backtest.json (under overrides: the live config) does not have is refused, naming the file
    and the key (D-4); the old keys that had a hint are now refused the same way."""

    def refused(self, over: dict, key: str, base: dict | None = None) -> None:
        with tempfile.TemporaryDirectory(dir=".") as tmp:  # an overlay must be inside the working directory (the repository)
            path = Path(tmp, "over.json")
            path.write_text(json.dumps(over))
            with self.assertRaisesRegex(ValueError, f"^{re.escape(f'{path}: {key}: unknown key')}$"):
                config.apply_overlay(base or cfg(), str(path))

    def test_an_unknown_overlay_key_at_any_depth_is_refused(self):
        self.refused({"capitl": {"inr": 5}}, "capitl")
        self.refused({"execution": {"slippage": {"modle": "sqrt"}}}, "execution.slippage.modle")
        self.refused({"costs": {"noSuchCost": 3}}, "costs.noSuchCost")
        self.refused({"overrides": {"risk": {"sizing": {"noSuchKey": 3}}}}, "overrides")  # the old strategy's overrides are gone
        self.refused({"strategy": {"lookback": 5}}, "strategy.lookback")  # a setting goes under strategy.params
        for old, key in (({"broker": {}}, "broker"), ({"fill": {"mode": "vwap"}}, "fill.mode"), ({"fill": {"realism": {}}}, "fill.realism"),
                         ({"capital": {"composition": {}}}, "capital.composition"), ({"execution": {"circuitLocks": False}}, "execution.circuitLocks"),
                         ({"universe": {"vanishHaircuts": [0.5]}}, "universe.vanishHaircuts"), ({"strategy": {"singlePath": True}}, "strategy.singlePath")):
            self.refused(old, key)

    def test_known_keys_names_and_values_below_a_null_pass(self):
        with tempfile.TemporaryDirectory(dir=".") as tmp:
            path = Path(tmp, "over.json")
            path.write_text(json.dumps({"_note": "x", "ledger": {"_note": "y"}, "strategy": {"label": "x", "params": {"anything": 1}},
                                        "stress": {"2030 crash": [["2030-01-01", "2030-02-01"]]}, "execution": {"volumeCapPct": {"LargeCap": 1}},
                                        "costs": {"slippageBpsPerSide": {"LargeCap": 1}}}))
            config.validate(config.apply_overlay(cfg(), str(path)))  # a setting the strategy lacks is refused when it loads

    def test_an_overlay_that_holds_a_list_is_refused(self):
        with tempfile.TemporaryDirectory(dir=".") as tmp:
            path = Path(tmp, "list.json")
            path.write_text("[]", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "list.json: must hold an object of settings, got a list"):
                config.apply_overlay(cfg(), str(path))

    def test_an_overlay_outside_the_working_directory_and_the_repository_is_refused(self):
        with tempfile.TemporaryDirectory() as elsewhere:
            path = Path(elsewhere, "over.json")
            path.write_text("{}")
            with self.assertRaisesRegex(ValueError, "over.json: outside the working directory and the repository"):
                config.apply_overlay(cfg(), str(path))
            with self.assertRaisesRegex(ValueError, "outside the working directory and the repository"):
                config.apply_overlay(cfg(), "../../../../../../../../.." + str(path))
        with tempfile.TemporaryDirectory(dir=".") as tmp:
            Path(tmp, "ok.json").write_text("{}")
            config.apply_overlay(cfg(), str(Path(tmp, "ok.json")))

    def test_an_unknown_set_path_is_refused(self):
        for item in ("costs.noSuchCost=3", "costs.slippageBpsPerSide.Mega=1"):
            key = item.split("=")[0]
            with self.assertRaisesRegex(ValueError, f"^{re.escape(f'--set: {key}: unknown key')}$"):
                config.apply_set(cfg(), [item])
        for item in ("risk.sizing.noSuchKey=3", "analyst.selector.nosuch=1", "params.a.b=1", "params.keep_rank", "costs=1"):
            with self.assertRaisesRegex(ValueError, "--set expects params.<setting>=value or costs.<path>=value"):
                config.apply_set(cfg(), [item])

def _subset(over, merged) -> bool:
    """Every key of `over` is in `merged` with the same value (dicts compared key by key; lists and scalars as a whole)."""
    if isinstance(over, dict):
        return isinstance(merged, dict) and all(k in merged and _subset(v, merged[k]) for k, v in over.items())
    return over == merged


class OverlayFiles(unittest.TestCase):
    """The shipped overlays hold only the keys that differ and are stacked (--overlay A --overlay B; --compare FILE ...)."""

    def test_every_ablate_overlay_validates_and_stacks(self):
        files = sorted((CONFIGS / "ablate").glob("*.json"))
        self.assertEqual({f.stem for f in files}, {"shipped", "no_drawdown", "no_stops", "no_drawdown_no_stops", "cash_in_bear", "no_heat_cap",
                                                   "half_slippage", "same_strategy_12_1"})
        base = config.setup(cfg())
        base_account = config.load_account(cfg())
        for f in files:
            with self.subTest(f.stem):
                over = json.loads(f.read_text(encoding="utf-8"))
                stacked = run.load_config([str(f)])
                config.validate(stacked)
                setup = config.setup(stacked)  # the strategy built with the settings: every value checked by the SDK
                self.assertTrue(_subset(over.get("strategy", {}).get("params", {}), setup.params))
                self.assertTrue(_subset(over.get("costs", {}), setup.costs))
                account = config.load_account(stacked)  # an ablation of an account limit runs on an account copy
                if f.stem != "shipped":
                    self.assertNotEqual((setup.params, setup.costs, account[1]), (base.params, base.costs, base_account[1]))
                layer = run.load_config([str(CONFIGS / "vol_adjusted_monthly.json"), str(f)])  # stacks after another design too
                config.validate(layer)
                config.setup(layer)
        half = config.setup(run.load_config([str(CONFIGS / "ablate/half_slippage.json")])).costs["slippageBpsPerSide"]
        self.assertEqual(half, {b: v / 2 for b, v in base.costs["slippageBpsPerSide"].items()})  # today's bps, halved

    def test_every_shipped_overlay_loads(self):
        """No shipped overlay sets a key the config does not have (the unknown-key refusal, D-4); backtest/config/accounts holds
        account.json copies, not overlays, and each parses."""
        accounts_dir = CONFIGS / "accounts"
        files = [f for f in sorted(CONFIGS.rglob("*.json")) if f.name != "backtest.json" and not f.is_relative_to(accounts_dir)]
        self.assertGreaterEqual(len(files), 15)  # not vacuous: every shipped overlay is read
        for f in files:
            with self.subTest(f.relative_to(CONFIGS).as_posix()):
                config.validate(run.load_config([str(f)]))
        accounts = sorted(accounts_dir.rglob("*.json"))
        self.assertIn("default.json", [f.name for f in accounts])
        for f in accounts:
            with self.subTest(f.relative_to(accounts_dir).as_posix()):
                config.load_account({"account": str(f)})

    def test_an_account_hashes_the_same_with_crlf_line_endings(self):
        """A Windows checkout (core.autocrlf) must give the HPO try keys and config hash a Linux checkout gives."""
        default = Path("backtest/config/accounts/default.json")
        lf = default.read_bytes().replace(b"\r\n", b"\n")
        with tempfile.TemporaryDirectory(dir=".") as tmp:  # load_account reads only inside the working directory or the repo
            paths = {}
            for name, raw in (("lf", lf), ("crlf", lf.replace(b"\n", b"\r\n")), ("bom", b"\xef\xbb\xbf" + lf)):
                paths[name] = Path(tmp) / f"{name}.json"
                paths[name].write_bytes(raw)
            _, sha_lf = config.load_account({"account": str(paths["lf"])})
            _, sha_crlf = config.load_account({"account": str(paths["crlf"])})
            _, sha_bom = config.load_account({"account": str(paths["bom"])})
        self.assertEqual(sha_lf, sha_crlf)
        self.assertEqual(sha_lf, sha_bom)

    def test_ablation_accounts_differ_from_the_default_only_where_meant(self):
        """Each account copy is default.json with its ablated keys replaced and nothing else, so a change to the default reaches the
        copies' runs too (a copy that drifts fails here): no_drawdown makes the cushion bind only near a 99% drawdown, no_heat_cap
        lifts the heat cap to 100%, and the combined file does both."""
        never_binds = {"maxDrawdownPct": 0.99, "multiplier": 100.0}
        meant = {"no_drawdown.json": {"drawdown": never_binds}, "no_heat_cap.json": {"heatCapPct": 1.0},
                 "no_drawdown_no_heat_cap.json": {"drawdown": never_binds, "heatCapPct": 1.0}}
        folder = CONFIGS / "accounts"
        self.assertEqual({f.name for f in folder.glob("*.json")} - {"default.json"}, set(meant))
        default = json.loads((folder / "default.json").read_text(encoding="utf-8"))
        for name, changes in meant.items():
            with self.subTest(name):
                self.assertEqual(json.loads((folder / name).read_text(encoding="utf-8")), config.deep_merge(default, changes))

    def test_drawdown_comparison_accounts_differ_from_the_default_only_in_their_rule(self):
        """backtest/config/accounts/compare_drawdown (the Beast comparison that picks the drawdown numbers, guide §5): none never
        binds (as no_drawdown), steps is Deba's draft ladder (10/15/20/25% drawdown -> 75/50/25/0% invested, a rung back up every
        week after two weeks), cushion is the default rule itself, cushion_m5 the same with multiplier 5 (100% invested until about a
        12.5% drawdown), cushion_vol20 adds the volatility cap at 20% over 60 days. Each
        is default.json with only those keys replaced (steps replaces the whole drawdown block: the cushion keys are unknown there)."""
        folder = CONFIGS / "accounts"
        default = json.loads((folder / "default.json").read_text(encoding="utf-8"))
        steps = {"kind": "steps", "levels": [{"drawdownPct": dd, "maxInvestedPct": inv} for dd, inv in
                                             ((0.10, 0.75), (0.15, 0.50), (0.20, 0.25), (0.25, 0.0))],
                 "reRiskAfterWeeks": 2, "rungsPerWeek": 1, "restartFrom": None}
        meant = {"none.json": config.deep_merge(default, {"drawdown": {"maxDrawdownPct": 0.99, "multiplier": 100.0}}),
                 "steps.json": {**copy.deepcopy(default), "drawdown": steps},
                 "cushion.json": default,
                 "cushion_m5.json": config.deep_merge(default, {"drawdown": {"multiplier": 5.0}}),
                 "cushion_vol20.json": config.deep_merge(default, {"volatilityCap": {"targetPct": 0.20, "windowDays": 60}})}
        self.assertEqual(default["drawdown"], {"kind": "cushion", "maxDrawdownPct": 0.30, "multiplier": 3.33, "restartFrom": None})
        self.assertIsNone(default["volatilityCap"]["targetPct"])  # the vol cap is off in every file but cushion_vol20
        compare = folder / "compare_drawdown"
        self.assertEqual({f.name for f in compare.glob("*.json")}, set(meant))
        self.assertEqual(json.loads((compare / "none.json").read_text(encoding="utf-8")),
                         json.loads((folder / "no_drawdown.json").read_text(encoding="utf-8")))
        for name, expected in meant.items():
            with self.subTest(name):
                self.assertEqual(json.loads((compare / name).read_text(encoding="utf-8")), expected)
                config.load_account({"account": str(compare / name)})


class SetTests(unittest.TestCase):
    def test_set_edits_a_setting_or_a_cost_in_memory(self):
        base = cfg()
        bt = config.apply_set(base, ["params.risk_per_position=0.02", "params.schedule=monthly", "costs.slippageBpsPerSide.LargeCap=7"])
        self.assertEqual(bt["strategy"]["params"], {"risk_per_position": 0.02, "schedule": "monthly"})  # not JSON: kept as text
        self.assertEqual(bt["costs"], {"slippageBpsPerSide": {"LargeCap": 7}})
        self.assertEqual(base["strategy"]["params"], {})  # the input is not changed
        self.assertEqual(config.setup(bt).params["risk_per_position"], 0.02)
        for bad in ("risk_per_position=0.02", "params.risk_per_position=", "params=1"):
            with self.assertRaises(ValueError, msg=bad):
                config.apply_set(base, [bad])

class CheckTests(unittest.TestCase):
    def test_check_without_stored_data_exits_3_and_writes_nothing(self):
        """--check runs a run's own validate(): a tree with the shipped configs and no market data store passes the config checks
        and fails on the data as the run would (exit 3, D-12), writing nothing. The conftest points MARKETDATA_HOME at an empty
        folder."""
        with tempfile.TemporaryDirectory() as tmp:
            for folder in ("app/config", "backtest/config"):
                shutil.copytree(REPO / folder, Path(tmp, folder))
            shutil.copy(REPO / "backtest/holdout.json", Path(tmp, "backtest/holdout.json"))
            before = sorted(Path(tmp).rglob("*"))
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err), contextlib.chdir(tmp):
                code = run.main(["--check"])
            self.assertEqual(code, 3, err.getvalue())
            self.assertIn("no market data store at ", err.getvalue())
            self.assertEqual(sorted(Path(tmp).rglob("*")), before)
