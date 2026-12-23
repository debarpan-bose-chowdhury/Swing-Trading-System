"""Values files: a strategy's own settings (STRATEGY_KEYS) split out of the risk and analyst configs and merged back in, each
setting in one place (a key in both the base config and the values raises, naming it); x.y.z versions that the account's pins
match; the analyst loader taking values."""

import copy
import re
import unittest

from app.analyst import common as analyst_common
from app.strategy import values
from app.strategy.live_rules import LiveRules
from app.strategy.registry import CLASSES
from app.strategy.simple import Simple
from risk.core.account import pin_matches
from tests.app.strategy_helpers import live_configs, overlaid

LIVE_RULES_KEYS = (("risk", "stops"), ("risk", "sizing.riskPerPositionPct"), ("risk", "sizing.noTradeBand"), ("risk", "cooldown"),
                   ("risk", "exposure"), ("risk", "tax.deferral"), ("analyst", "strategies"), ("analyst", "selector"),
                   ("analyst", "regime"), ("analyst", "composition"), ("analyst", "rebalance"))


def merge(base_risk: dict, base_analyst: dict, vals: dict) -> tuple[dict, dict]:
    """(risk, analyst): copies of the base configs with the values file's subtrees inserted (values.merge_part of each)."""
    return values.merge_part(base_risk, vals, "risk"), values.merge_part(base_analyst, vals, "analyst")


def at(cfg: dict, path: str):
    node = cfg
    for part in path.split("."):
        node = node[part]
    return node


class SplitMergeTests(unittest.TestCase):
    def test_strategy_keys_are_the_brief_list_and_simple_shares_them(self):
        self.assertEqual(LiveRules.STRATEGY_KEYS, LIVE_RULES_KEYS)
        self.assertEqual(Simple.STRATEGY_KEYS, LIVE_RULES_KEYS)

    def test_split_holds_exactly_the_strategy_subtrees(self):
        risk, analyst = live_configs()
        got = values.split(risk, analyst, LiveRules)
        self.assertEqual(set(got), {"risk", "analyst"})
        self.assertEqual(set(got["risk"]), {"stops", "sizing", "cooldown", "exposure", "tax"})
        self.assertEqual(set(got["risk"]["sizing"]), {"riskPerPositionPct", "noTradeBand"})
        self.assertEqual(set(got["risk"]["tax"]), {"deferral"})
        self.assertEqual(set(got["analyst"]), {"strategies", "selector", "regime", "composition", "rebalance"})
        cfgs = {"risk": risk, "analyst": analyst}
        for part, path in LIVE_RULES_KEYS:
            self.assertEqual(at(got[part], path), at(cfgs[part], path), path)
        got["risk"]["stops"]["atrPeriod"] = -1  # a copy: the configs are not touched
        self.assertNotEqual(risk["stops"]["atrPeriod"], -1)

    def test_merge_of_the_rest_and_the_split_equals_todays_configs(self):
        for name, (risk, analyst) in (("live", live_configs()), ("simple", overlaid("simple.json"))):
            with self.subTest(name):
                cls = CLASSES["live_rules" if name == "live" else "simple"]
                split = values.split(risk, analyst, cls)
                base_risk, base_analyst = values.remove(risk, analyst, cls)
                # what is left of the risk config is derived (the cap buckets, the Analyst's costs): every risk setting is the strategy's
                self.assertEqual(set(base_risk), {"buckets", "costs"})
                self.assertFalse(set(base_analyst) & {"strategies", "selector", "regime", "composition", "rebalance"})
                self.assertEqual(merge(base_risk, base_analyst, split), (risk, analyst))

    def test_merge_with_no_values_is_a_copy_of_the_base(self):
        risk, analyst = live_configs()
        for empty in ({}, {"risk": {}, "analyst": {}}):
            got_risk, got_analyst = merge(risk, analyst, empty)
            self.assertEqual((got_risk, got_analyst), (risk, analyst))
            self.assertIsNot(got_risk, risk)
            got_risk["sizing"]["riskPerPositionPct"] = 0.5
            self.assertNotEqual(risk["sizing"]["riskPerPositionPct"], 0.5)

    def test_a_key_in_both_the_base_and_the_values_raises_naming_it(self):
        risk, analyst = live_configs()
        cases = (({"risk": {"stops": {"atrPeriod": 14}}}, "risk.stops.atrPeriod"),
                 ({"risk": {"sizing": {"riskPerPositionPct": 0.01}}}, "risk.sizing.riskPerPositionPct"),
                 ({"analyst": {"regime": {"smaFast": 50}}}, "analyst.regime.smaFast"),
                 (values.split(risk, analyst, LiveRules), "risk.stops"))
        for vals, path in cases:
            with self.subTest(path), self.assertRaisesRegex(ValueError, re.escape(path)):
                merge(risk, analyst, vals)

    def test_merge_refuses_a_part_other_than_risk_or_analyst(self):
        risk, analyst = live_configs()
        with self.assertRaisesRegex(ValueError, "live"):
            merge(risk, analyst, {"risk": {}, "live": {}})

    def test_split_names_a_missing_strategy_key(self):
        risk, analyst = live_configs()
        del risk["tax"]["deferral"]
        with self.assertRaisesRegex(ValueError, re.escape("risk.tax.deferral")):
            values.split(risk, analyst, LiveRules)

    def test_merge_does_not_change_its_inputs(self):
        risk, analyst = live_configs()
        split = values.split(risk, analyst, LiveRules)
        base_risk, base_analyst = values.remove(risk, analyst, LiveRules)
        before = copy.deepcopy((base_risk, base_analyst, split))
        merged_risk, _ = merge(base_risk, base_analyst, split)
        merged_risk["stops"]["atrPeriod"] = -1
        self.assertEqual((base_risk, base_analyst, split), before)


class LoaderTests(unittest.TestCase):
    def test_the_analyst_loader_merges_values_and_refuses_a_duplicate(self):
        risk, analyst = live_configs()
        split = values.split(risk, analyst, LiveRules)
        self.assertEqual(analyst_common.load_config(split), analyst)
        self.assertFalse({path.split(".")[0] for part, path in LiveRules.STRATEGY_KEYS if part == "analyst"} & set(analyst_common.load_base()))
        with self.assertRaisesRegex(ValueError, re.escape("analyst.signals")):  # analyst.json's own setting
            analyst_common.load_config({"analyst": {"signals": {"retryEveryMinutes": 5}}})


class VersionTests(unittest.TestCase):
    def test_versions_are_x_y_z_and_match_the_accounts_pins(self):
        self.assertEqual((LiveRules.version, Simple.version), ("1.0.0", "0.3.0"))
        self.assertTrue(pin_matches("1.0.x", LiveRules.version))
        self.assertTrue(pin_matches("1.0.0", LiveRules.version))
        self.assertTrue(pin_matches("0.3.x", Simple.version))
        self.assertFalse(pin_matches("1.0.x", Simple.version))
        self.assertFalse(pin_matches("0.3.x", LiveRules.version))
        self.assertFalse(pin_matches("1.1.x", LiveRules.version))


if __name__ == "__main__":
    unittest.main()
