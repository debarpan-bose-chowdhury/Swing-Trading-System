"""A strategy's configs built in one place (app.strategy.configs): a values file holds exactly its class's STRATEGY_KEYS (one shape
check for the live run, the Analyst, the backtest and the HPO), the default values files fit their classes, and build joins the
values with analyst.json and the cap buckets. The Analyst's live values: tests/app/test_analyst_common.py."""

import copy
import re
import unittest

from app.analyst import common as analyst_common
from app.strategy import configs, registry
from app.strategy.live_rules import LiveRules
from app.strategy.simple import Simple
from tests.app.strategy_helpers import live_configs


class ShapeTests(unittest.TestCase):
    def test_every_registered_class_has_a_default_values_file_that_fits(self):
        for cls in registry.CLASSES.values():
            got = configs.default_values(cls)
            configs.check_shape(got, cls, "x")
            self.assertEqual({path for _, path in cls.STRATEGY_KEYS} >= {"stops", "strategies"}, True)
        self.assertEqual(Simple.DEFAULT_VALUES, LiveRules.DEFAULT_VALUES)  # simple is live_rules' rules on its overlay's values

    def test_a_missing_or_foreign_setting_or_part_is_refused_by_its_path(self):
        good = configs.default_values(LiveRules)
        missing = copy.deepcopy(good)
        del missing["risk"]["cooldown"]
        with self.assertRaisesRegex(ValueError, r"^where: risk\.cooldown: missing"):
            configs.check_shape(missing, LiveRules, "where")
        foreign = copy.deepcopy(good)
        foreign["risk"]["heatCapPct"] = 0.5  # an account limit
        with self.assertRaisesRegex(ValueError, r"^where: values\.risk\.heatCapPct is not a setting of live_rules"):
            configs.check_shape(foreign, LiveRules, "where")
        deeper = copy.deepcopy(good)
        deeper["risk"]["sizing"]["nameCapPct"] = 0.1  # a sibling of an owned key inside an owned parent
        with self.assertRaisesRegex(ValueError, re.escape("values.risk.sizing.nameCapPct")):
            configs.check_shape(deeper, LiveRules, "where")
        with self.assertRaisesRegex(ValueError, "unknown part account"):
            configs.check_shape({**good, "account": {}}, LiveRules, "where")
        with self.assertRaisesRegex(ValueError, "one JSON object"):
            configs.check_shape([], LiveRules, "where")

    def test_a_class_without_a_default_values_file_is_named(self):
        class Bare:
            name, STRATEGY_KEYS = "bare", LiveRules.STRATEGY_KEYS

        with self.assertRaisesRegex(ValueError, "^bare: no default values file"):
            configs.default_values(Bare)


class BuildTests(unittest.TestCase):
    def test_build_joins_values_analyst_json_and_buckets(self):
        values = configs.default_values(LiveRules)
        risk, analyst = configs.build(values)
        base = analyst_common.load_base()
        self.assertEqual(risk["buckets"], ["LargeCap", "MidCap", "SmallCap"])
        self.assertEqual(risk["costs"], base["costs"])
        self.assertEqual({k: risk[k] for k in values["risk"]}, values["risk"])
        self.assertEqual(set(analyst), set(base) | set(values["analyst"]))
        self.assertEqual((risk, analyst), live_configs())

    def test_overrides_merge_and_risk_costs_are_refused(self):
        values = configs.default_values(LiveRules)
        risk, analyst = configs.build(values, {"risk": {"stops": {"atrPeriod": 14}}, "analyst": {"costs": {"sttPct": 0.002}}})
        self.assertEqual((risk["stops"]["atrPeriod"], risk["costs"]["sttPct"], analyst["costs"]["sttPct"]), (14, 0.002, 0.002))
        with self.assertRaisesRegex(ValueError, "overrides.risk.costs"):
            configs.build(values, {"risk": {"costs": {}}})

    def test_a_values_key_analyst_json_holds_too_is_refused(self):
        values = configs.default_values(LiveRules)
        with self.assertRaisesRegex(ValueError, re.escape("analyst.costs.sttPct: set in both")):
            configs.build({**values, "analyst": {**values["analyst"], "costs": {"sttPct": 0.5}}})

    def test_the_risk_settings_are_checked(self):
        values = configs.default_values(LiveRules)
        for path, bad, message in ((("stops", "atrPeriod"), 1, "stops: atrPeriod"), (("exposure", "regimeCap"), {"CRASH": 0.5}, "regimeCap"),
                                   (("tax", "deferral", "windowDays"), 0, "tax.deferral"), (("sizing", "riskPerPositionPct"), 0, "sizing")):
            broken = copy.deepcopy(values)
            node = broken["risk"]
            for key in path[:-1]:
                node = node[key]
            node[path[-1]] = bad
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, re.escape(message)):
                configs.build(broken)


if __name__ == "__main__":
    unittest.main()
