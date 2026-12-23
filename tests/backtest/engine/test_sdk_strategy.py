"""An SDK strategy in the backtest loop: examples/momentum_rotation, run by the engine through backtest.engine.sdk_strategy,
gives the same run as today's strategy (live_rules on the same window) in every golden case: the same NAV rows, fills, sells'
reasons, dividends, write-offs and restarts."""

from collections import Counter
from types import SimpleNamespace

import pandas as pd
import pytest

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


# --- the engine's contract with an SDK strategy -------------------------------------------------------------------------
def _index(n: int) -> pd.DataFrame:
    days = [d.date().isoformat() for d in pd.bdate_range("2020-01-01", periods=n)]
    return pd.DataFrame({"Date": days, "Close": [100.0] * n})


class _Runner:
    """A runner whose plan is ready from row `first` of the index (None: never); counts the plans asked."""

    def __init__(self, first):
        self.first, self.asked = first, 0

    def context(self, day, *a):
        return day

    def plan(self, day):
        from strategy_sdk import RunPlan  # noqa: PLC0415

        self.asked += 1
        return RunPlan(True, False, day, ready=self.first is not None and day >= self.days[self.first])


def _first_ready(first, n=300):
    from backtest import run  # noqa: PLC0415
    from marketdata.core.calendar import Calendar  # noqa: PLC0415

    index, runner = _index(n), _Runner(first)
    runner.days = list(index.Date)
    return run.first_ready(index, SimpleNamespace(runner=runner), Calendar({}), 1e5), runner, index


def test_first_ready_finds_the_first_ready_row_by_bisection():
    for first in (0, 1, 150, 298, 299):
        day, runner, index = _first_ready(first)
        assert day == index.Date.iloc[first], first
        assert runner.asked <= 10  # about log2(300) plans, not one per row


def test_first_ready_refuses_a_strategy_never_ready_and_an_empty_index():
    from backtest import run  # noqa: PLC0415

    with pytest.raises(run.Refused, match="never ready on the index \\(300 rows"):
        _first_ready(None)
    with pytest.raises(run.Refused, match="never ready on the index \\(0 rows to none\\)"):
        _first_ready(None, n=0)


def test_a_backtest_market_gives_only_the_index_and_universe_it_loaded():
    from backtest import data as bt_data  # noqa: PLC0415
    from backtest.engine.sdk_strategy import INDEX_NAME, UNIVERSE_KIND, PitMarket  # noqa: PLC0415

    assert INDEX_NAME == bt_data.INDEX_NAME
    view = SimpleNamespace(members=lambda: {"LargeCap": {"B", "A"}}, panels=lambda: (pd.DataFrame(), pd.DataFrame()))
    market = PitMarket(view, SimpleNamespace(series={}))
    with pytest.raises(ValueError, match="a backtest has only 'NIFTY 50'"):
        market.index_closes("NIFTY BANK", None, "2024-01-01")
    with pytest.raises(ValueError, match="builds only 'cap_buckets'"):
        market.universe("custom_list", {}, "2024-01-01")
    with pytest.raises(ValueError, match="builds only 'cap_buckets'"):
        market.universe(UNIVERSE_KIND, {"top": 5}, "2024-01-01")
    assert market.universe(UNIVERSE_KIND, {}, "2024-01-01") == {"LargeCap": ["A", "B"]}


def test_a_session_after_the_start_that_is_not_ready_is_warned():
    """RunPlan.ready must stay true once reached: an engine session whose plan says otherwise carries NOT_READY."""
    from strategy_sdk import Decision, RunPlan  # noqa: PLC0415

    class Once:
        strategy = SimpleNamespace(name="s", version="1.0.0")

        def session(self, ctx):
            return Decision(RunPlan(True, False, "2024-01-02", ready=False))

    sdk = SdkStrategy(Once(), {})
    sdk.context = lambda view: (SimpleNamespace(holdings=()), {"nav": 1.0, "date": view.asof})
    view = SimpleNamespace(asof="2024-01-01", cal=None)
    got = sdk.on_session(view)
    assert got.warnings == ["NOT_READY:2024-01-01"]
    assert got.signal["warnings"] == ["NOT_READY:2024-01-01"]
