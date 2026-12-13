import copy
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from backtest import config, run

REPO = Path(__file__).resolve().parents[2]
CONFIGS = REPO / "backtest/config"
FIXTURES = Path(__file__).resolve().parent / "fixtures"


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

    def test_tax_schedule_must_ascend(self):
        self.bad(lambda c: c["tax"]["schedule"].reverse())

    def test_composition_and_window(self):
        self.bad(lambda c: c["capital"].update(composition={"LargeCap": 1.0}))  # removed: the analyst composition is the only one
        self.bad(lambda c: c["window"].update(start="2008-13-01"))

    def test_stress_windows_and_compute(self):
        self.bad(lambda c: c["stress"].update(x=[["2020-02-01", "2019-01-01"]]))
        self.bad(lambda c: c["compute"].update(workers=9))

    def test_old_realism_switches_are_refused(self):
        self.bad(lambda c: c["fill"].update(realism={"bands": False}))  # removed: the realism models are the execution block
        self.bad(lambda c: c["execution"].update(circuitLocks=True))  # replaced by execution.circuitBandPct

    def test_circuit_band_pct_is_off_by_default_and_a_per_bucket_band(self):
        self.assertIsNone(cfg()["execution"]["circuitBandPct"])  # off: the default run has no circuit locks
        with self.assertRaisesRegex(ValueError, "circuitBandPct"):
            c = cfg()
            c["execution"]["circuitLocks"] = True
            config.validate(c)  # the refusal points to the new key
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
        c = cfg()
        c["execution"]["circuitLocks"] = False  # the old switch set false is accepted: it changes nothing
        config.validate(c)

    def test_write_off_share_is_a_ledger_setting(self):
        c = cfg()
        self.assertEqual(c["ledger"]["writeOffShare"], 0.0)  # the default run writes nothing off (spec 16.2)
        self.assertNotIn("vanishHaircuts", c["universe"])  # the old engine's compare levels: removed
        old = cfg()
        old["universe"]["vanishHaircuts"] = [0.5, 1.0]
        config.validate(old)  # an old overlay that still sets the key is ignored, not refused
        for v in (-0.1, 1.5, True, "0.5", None):
            self.bad(lambda c, v=v: c["ledger"].update(writeOffShare=v))
        self.bad(lambda c: c["ledger"].pop("writeOffShare"))
        for v in (0, 0.5, 1):
            ok = cfg()
            ok["ledger"]["writeOffShare"] = v
            config.validate(ok)

    def test_unsupported_fill_mode(self):
        self.bad(lambda c: c["fill"].update(mode="vwap"))


def _subset(over, merged) -> bool:
    """Every key of `over` is in `merged` with the same value (dicts compared key by key; lists and scalars as a whole)."""
    if isinstance(over, dict):
        return isinstance(merged, dict) and all(k in merged and _subset(v, merged[k]) for k, v in over.items())
    return over == merged


class OverlayFiles(unittest.TestCase):
    """The shipped overlays hold only the keys that differ and are stacked (--overlay A --overlay B; --compare FILE ...)."""

    def test_variant_overlay_equals_old_full_file(self):
        """simple_keep30 / simple_no_small stacked on simple.json give exactly the old full files (commit 81afd42), apart from the
        _note text, which now says how to stack them, and the strategy block, which the old files lack: it holds only the design's
        own label (the holdout key), the later file's label winning."""
        for name in ("simple_keep30", "simple_no_small"):
            with self.subTest(name):
                stacked = config.apply_overlay({}, [str(CONFIGS / "simple.json"), str(CONFIGS / f"{name}.json")])
                old = json.loads((FIXTURES / f"{name}_full.json").read_text(encoding="utf-8"))
                stacked.pop("_note"), old.pop("_note")
                self.assertNotIn("strategy", old)
                self.assertEqual(stacked.pop("strategy"), {"label": name})
                self.assertEqual(stacked, old)
                alone = json.loads((CONFIGS / f"{name}.json").read_text(encoding="utf-8"))
                self.assertLess(len(json.dumps(alone)), len(json.dumps(old)) / 3)  # only the differing keys

    def test_every_ablate_overlay_validates_and_stacks(self):
        files = sorted((CONFIGS / "ablate").glob("*.json"))
        self.assertEqual({f.stem for f in files}, {"shipped", "no_ladder", "no_stops", "no_ladder_no_stops", "cash_in_bear", "no_heat_cap",
                                                   "half_slippage", "same_strategy_12_1"})
        base_risk, base_analyst = config.app_configs(cfg())
        for f in files:
            with self.subTest(f.stem):
                over = json.loads(f.read_text(encoding="utf-8"))
                stacked = run.load_config([str(f)])
                config.validate(stacked)
                risk, analyst = config.app_configs(stacked)  # the live configs with the overrides applied, validated by the app
                ov = over.get("overrides", {})
                self.assertTrue(_subset(ov.get("risk", {}), risk) and _subset(ov.get("analyst", {}), analyst))
                if f.stem != "shipped":
                    self.assertNotEqual((risk, analyst), (base_risk, base_analyst))
                layer = run.load_config([str(CONFIGS / "simple.json"), str(f)])  # stacks after another design too
                config.validate(layer)
                config.app_configs(layer)
        with self.assertRaisesRegex(ValueError, "overrides.analyst.costs"):  # the risk config would overwrite it with the file's costs
            config.app_configs(run.load_config(sets=["risk.costs.slippageBpsPerSide.LargeCap=1"]))
        half = config.app_configs(run.load_config([str(CONFIGS / "ablate/half_slippage.json")]))[0]["costs"]["slippageBpsPerSide"]
        self.assertEqual(half, {b: v / 2 for b, v in base_risk["costs"]["slippageBpsPerSide"].items()})  # today's bps, halved


class SetTests(unittest.TestCase):
    def test_set_edits_a_live_key_in_memory(self):
        base = cfg()
        base["overrides"]["risk"] = {}
        bt = config.apply_set(base, ["risk.sizing.minNewOrderInr=3000", "risk.sizing.minAdjustmentInr=1500", "analyst.selector.momentumSkipDays=5",
                                     "analyst.regime.index=NIFTY"])
        self.assertEqual(bt["overrides"]["risk"], {"sizing": {"minNewOrderInr": 3000, "minAdjustmentInr": 1500}})
        self.assertEqual(bt["overrides"]["analyst"]["selector"], {"momentumSkipDays": 5})
        self.assertEqual(bt["overrides"]["analyst"]["regime"], {"index": "NIFTY"})  # not JSON: kept as text
        self.assertEqual(base["overrides"]["risk"], {})  # the input is not changed
        for bad in ("sizing.minNewOrderInr=3000", "risk.sizing.minNewOrderInr=", "risk=1"):
            with self.assertRaises(ValueError, msg=bad):
                config.apply_set(base, [bad])


class CheckTests(unittest.TestCase):
    def test_check_ok_and_writes_nothing(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = run.main(["--check"])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("check ok", out.getvalue())
