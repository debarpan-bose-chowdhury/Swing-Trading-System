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

    def test_the_config_has_no_keys_of_the_old_bhavcopy_tooling(self):
        c = cfg()
        self.assertNotIn("bhav", c)
        self.assertEqual(set(c["universe"]), {"mode", "rankWindow", "rankMinObs", "scopeTop", "excludePattern"})
        self.assertEqual(set(c["prep"]), {"bigMovePct", "dividendStepMin", "dividendTolerance"})
        self.bad(lambda c: c["universe"].update(excludePattern=None))
        self.bad(lambda c: c["prep"].update(bigMovePct=2))

    def test_tax_schedule_must_ascend(self):
        self.bad(lambda c: c["tax"]["schedule"].reverse())

    def test_window(self):
        self.bad(lambda c: c["window"].update(start="2008-13-01"))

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
        self.refused({"overrides": {"risk": {"sizing": {"noSuchKey": 3}}}}, "overrides.risk.sizing.noSuchKey")
        self.refused({"overrides": {"analyst": {"strategies": {"BULL": {"LargeCap": {"topN": 3}}}}}},
                     "overrides.analyst.strategies.BULL.LargeCap.topN")
        self.refused({"strategy": {"lookback": 5}}, "strategy.lookback")  # nothing passes other strategy keys on
        for old, key in (({"broker": {}}, "broker"), ({"fill": {"mode": "vwap"}}, "fill.mode"), ({"fill": {"realism": {}}}, "fill.realism"),
                         ({"capital": {"composition": {}}}, "capital.composition"), ({"execution": {"circuitLocks": False}}, "execution.circuitLocks"),
                         ({"universe": {"vanishHaircuts": [0.5]}}, "universe.vanishHaircuts")):
            self.refused(old, key)

    def test_known_keys_names_and_values_below_a_null_pass(self):
        with tempfile.TemporaryDirectory(dir=".") as tmp:
            path = Path(tmp, "over.json")
            path.write_text(json.dumps({"_note": "x", "ledger": {"_note": "y"}, "strategy": {"label": "x"},
                                        "stress": {"2030 crash": [["2030-01-01", "2030-02-01"]]}, "execution": {"volumeCapPct": {"LargeCap": 1}},
                                        "overrides": {"analyst": {"selector": {"trendBuffer": 0, "keepRank": 20}}}}))
            config.validate(config.apply_overlay(cfg(), str(path)))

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
        for item, key in (("risk.sizing.noSuchKey=3", "risk.sizing.noSuchKey"), ("analyst.selector.nosuch=1", "analyst.selector.nosuch"),
                          ("analyst.composition={\"Mega\": 1}", "analyst.composition.Mega")):
            with self.assertRaisesRegex(ValueError, f"^{re.escape(f'--set: {key}: unknown key')}$"):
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
        base_risk, base_analyst = config.app_configs(cfg())
        base_account = config.load_account(cfg())
        for f in files:
            with self.subTest(f.stem):
                over = json.loads(f.read_text(encoding="utf-8"))
                stacked = run.load_config([str(f)])
                config.validate(stacked)
                risk, analyst = config.app_configs(stacked)  # the live configs with the overrides applied, validated by the app
                ov = over.get("overrides", {})
                self.assertTrue(_subset(ov.get("risk", {}), risk) and _subset(ov.get("analyst", {}), analyst))
                account = config.load_account(stacked)  # an ablation of an account limit runs on an account copy
                if f.stem != "shipped":
                    self.assertNotEqual((risk, analyst, account[1]), (base_risk, base_analyst, base_account[1]))
                layer = run.load_config([str(CONFIGS / "simple.json"), str(f)])  # stacks after another design too
                config.validate(layer)
                config.app_configs(layer)
        with self.assertRaisesRegex(ValueError, "overrides.analyst.costs"):  # the risk config would overwrite it with the file's costs
            config.app_configs(config.deep_merge(cfg(), {"overrides": {"risk": {"costs": {"slippageBpsPerSide": {"LargeCap": 1}}}}}))
        half = config.app_configs(run.load_config([str(CONFIGS / "ablate/half_slippage.json")]))[0]["costs"]["slippageBpsPerSide"]
        self.assertEqual(half, {b: v / 2 for b, v in base_risk["costs"]["slippageBpsPerSide"].items()})  # today's bps, halved


    def test_every_shipped_overlay_loads(self):
        """No shipped overlay sets a key the config does not have (the unknown-key refusal, D-4); backtest/config/accounts holds
        account.json copies, not overlays, and each parses."""
        accounts_dir = CONFIGS / "accounts"
        files = [f for f in sorted(CONFIGS.rglob("*.json")) if f.name != "backtest.json" and not f.is_relative_to(accounts_dir)]
        self.assertGreater(len(files), 15)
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
    def test_set_edits_a_live_key_in_memory(self):
        base = cfg()
        base["overrides"]["risk"] = {}
        bt = config.apply_set(base, ["risk.sizing.riskPerPositionPct=0.02", "risk.cooldown.stopTradingDays=5", "analyst.selector.momentumSkipDays=5",
                                     "analyst.regime.index=NIFTY"])
        self.assertEqual(bt["overrides"]["risk"], {"sizing": {"riskPerPositionPct": 0.02}, "cooldown": {"stopTradingDays": 5}})
        self.assertEqual(bt["overrides"]["analyst"]["selector"], {"momentumSkipDays": 5})
        self.assertEqual(bt["overrides"]["analyst"]["regime"], {"index": "NIFTY"})  # not JSON: kept as text
        self.assertEqual(base["overrides"]["risk"], {})  # the input is not changed
        for bad in ("sizing.riskPerPositionPct=0.02", "risk.sizing.riskPerPositionPct=", "risk=1",
                    "risk.sizing.minNewOrderInr=3000", "risk.heat.capPct=1"):  # an account limit is account.json's, not a --set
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
