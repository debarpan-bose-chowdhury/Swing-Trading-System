"""Strategy registry: an unknown strategy name fails loudly and names the strategies that are registered."""

import unittest
from unittest.mock import patch

from app.analyst import common as analyst_common
from app.risk import common as risk_common
from app.strategy import registry


class RegistryTest(unittest.TestCase):
    def test_unknown_strategy_names_the_known_ones(self):
        with patch.dict(registry.STRATEGIES, {"throwaway": lambda cfg: None}):
            with self.assertRaises(ValueError) as ctx:
                registry.strategy_for({"strategy": {"name": "no_such_strategy"}})
        message = str(ctx.exception)
        self.assertIn("no_such_strategy", message)
        self.assertIn("throwaway", message)

    def test_an_empty_registry_says_none(self):
        with patch.dict(registry.STRATEGIES, {}, clear=True), self.assertRaisesRegex(ValueError, r"known: \(none\)$"):
            registry.strategy_for({"strategy": {"name": "live_rules"}})

    def test_registry_builds_live_rules(self):
        from app.strategy.live_rules import LiveRules

        risk, analyst = risk_common.load_config("run"), analyst_common.load_config()
        built = registry.strategy_for({"strategy": {"name": "live_rules", "restartAfter": 126}, "risk": risk, "analyst": analyst})
        self.assertIsInstance(built, LiveRules)
        self.assertEqual((built.name, built.version), ("live_rules", "1.0.0"))
        self.assertIs(built.risk, risk)
        self.assertIs(built.cfg, analyst)
        self.assertEqual((built.restart_after, built.single_path), (126, True))
        compat = registry.strategy_for({"strategy": {"name": "live_rules", "singlePath": False}, "risk": risk, "analyst": analyst})
        self.assertEqual((compat.restart_after, compat.single_path), (None, False))

    def test_registry_simple(self):
        from app.strategy.live_rules import LiveRules
        from app.strategy.simple import Simple
        from tests.app.strategy_helpers import overlaid

        self.assertIn("simple", registry.STRATEGIES)
        self.assertIs(registry.strategy_class("simple"), Simple)
        self.assertIs(registry.strategy_class("live_rules"), LiveRules)
        self.assertEqual(registry.CLASSES, {"live_rules": LiveRules, "simple": Simple})
        risk, analyst = overlaid("simple.json")
        built = registry.strategy_for({"strategy": {"name": "simple", "restartAfter": 126}, "risk": risk, "analyst": analyst})
        self.assertIs(type(built), Simple)
        self.assertEqual((built.name, built.version, built.restart_after, built.single_path), ("simple", "0.3.0", 126, True))
        self.assertIs(built.risk, risk)
        live_risk, live_analyst = risk_common.load_config("run"), analyst_common.load_config()
        with self.assertRaises(ValueError):
            registry.strategy_for({"strategy": {"name": "simple"}, "risk": live_risk, "analyst": live_analyst})

    def test_unknown_strategy_class_has_the_same_message(self):
        with self.assertRaises(ValueError) as by_class:
            registry.strategy_class("no_such_strategy")
        with self.assertRaises(ValueError) as by_config:
            registry.strategy_for({"strategy": {"name": "no_such_strategy"}})
        self.assertEqual(str(by_class.exception), str(by_config.exception))


if __name__ == "__main__":
    unittest.main()
