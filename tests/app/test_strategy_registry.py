"""Strategy registry: an unknown strategy name fails loudly and names the strategies that are registered."""

import unittest
from unittest.mock import patch

from app.strategy import registry


class RegistryTest(unittest.TestCase):
    def test_unknown_strategy_names_the_known_ones(self):
        with patch.dict(registry.STRATEGIES, {"throwaway": lambda cfg: None}):
            with self.assertRaises(ValueError) as ctx:
                registry.strategy_for({"strategy": {"name": "no_such_strategy"}})
        message = str(ctx.exception)
        self.assertIn("no_such_strategy", message)
        self.assertIn("throwaway", message)


if __name__ == "__main__":
    unittest.main()
