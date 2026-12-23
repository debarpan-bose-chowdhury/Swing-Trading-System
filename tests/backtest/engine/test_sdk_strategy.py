"""An SDK strategy in the backtest loop: examples/momentum_rotation, run by the engine through backtest.engine.sdk_strategy,
gives the same run as today's strategy (live_rules on the same window) in every golden case: the same NAV rows, fills, sells'
reasons, dividends, write-offs and restarts."""

from collections import Counter

import pandas as pd

from app.strategy.live_rules import LiveRules
from backtest.engine.sdk_strategy import SdkStrategy
from strategy_sdk import api
from tests.backtest.engine.test_golden import CASES, GOLDEN
from tests.backtest.helpers import Engine
from tests.examples.parity import home_with_sample, load_sample, params_from_configs

SDK_ONLY = ("NO_PRICE:", "NO_STOP:", "CHECK_FAILED:", "TWO_GROUPS:")  # warnings only the SDK gives


class SameRun(Engine):
    make = None  # set per run: builds the strategy the cases run

    def new(self, data=None, *, single_path: bool = False, **kw):
        kw.setdefault("strategy", self.make())
        return super().new(data, single_path=True, **kw)

    def runs(self, case: str):
        inputs = GOLDEN[case].get("inputs")
        self.make = lambda: LiveRules(self.risk, self.cfg, single_path=True)
        old, old_ledger = CASES[case](self, inputs)
        home = home_with_sample(self.root)
        sdk = []

        def build():
            sdk.append(SdkStrategy(api.backtest_runner(load_sample(home, params_from_configs(self.risk, self.cfg))), self.risk["costs"]))
            return sdk[-1]

        self.make = build
        new, new_ledger = CASES[case](self, inputs)
        return old, old_ledger, new, new_ledger, sdk[-1]

    def check(self, case: str):
        old, old_ledger, new, new_ledger, sdk = self.runs(case)
        pd.testing.assert_frame_equal(new.nav, old.nav)
        pd.testing.assert_frame_equal(new.fills, old.fills)
        self.assertEqual(new.reasons, old.reasons)
        self.assertEqual(new_ledger.cash, old_ledger.cash)
        self.assertEqual((new.dividends, new.delisted, new.restarts), (old.dividends, old.delisted, old.restarts))
        self.assertEqual(sdk.checks_failed, 0)
        ours = Counter({w: n for w, n in new.warnings.items() if not w.startswith(SDK_ONLY)})
        self.assertEqual(ours, old.warnings, case)
        self.assertGreater(len(new.fills), 0)

    def test_static(self):
        self.check("static")

    def test_pit_static(self):
        self.check("pitStatic")

    def test_pit_changing(self):
        self.check("pitChanging")

    def test_dividends_vanish(self):
        self.check("dividendsVanish")

    def test_owner_restart(self):
        self.check("ownerRestart")

    def test_grace_zero_gap(self):
        self.check("graceZeroGap")
