"""The daily run's market port (app.adapters.market_port.LiveMarket) gives a strategy what a backtest's port gives it
(backtest.engine.sdk_strategy.PitMarket over the same store, design 6.7), so the sample decides alike live and in a backtest: on
the backtest world's store (a halted stock, a late start, an early end, an illiquid name), on days before, inside and after
those, every field's panel, each stock's bars, the index's closes and the cap buckets match, and the sample's session on an empty
book makes the same orders and stops through either port.

The store has no corporate actions, so the backtest's prices (adjusted as known today) and the live run's (adjusted as known on the
run day) are the same numbers; with actions after the run day they differ by a scale that the sample's ratios do not see."""

import json
from pathlib import Path

import pandas as pd

from app.adapters import market
from app.adapters.market_port import FIELDS, INDEX_NAME, LiveMarket
from backtest.engine.feed import Feed
from backtest.engine.sdk_strategy import PitMarket
from strategy_sdk import api as sdk
from tests.backtest.helpers import World
from tests.strategy_home import SAMPLE, home_with_sample

DAYS = (300, 560, 699, 720, 899)  # S2 halted on 300, the market's turn, S4's last day and after it, the last day
HISTORY = 300  # sessions of history compared (the sample reads at most this many)


class SamePorts(World):
    def ports(self, i: int) -> tuple[str, LiveMarket, PitMarket]:
        day = self.days[i]
        rules = json.loads(Path("config/config.json").read_text(encoding="utf-8"))["filter"]
        buckets = market.bucket_symbols(self.md, rules, day)
        live = LiveMarket(self.md, day, {b: sorted(ts) for b, ts in buckets.items()}, market.calendar(self.md))
        return day, live, PitMarket(Feed(self.data).at(day), self.data)

    def test_every_read_is_the_same(self):
        for i in DAYS:
            day, live, pit = self.ports(i)
            start = self.days[max(0, i - HISTORY)]
            with self.subTest(day=day):
                groups = pit.universe("cap_buckets", {}, day)
                self.assertEqual(live.universe("cap_buckets", {}, day), groups)
                names = sorted(t for ts in groups.values() for t in ts)
                for field in (*FIELDS, "value"):
                    pd.testing.assert_frame_equal(live.panel(field, names, start, day), pit.panel(field, names, start, day),
                                                  check_dtype=False, check_index_type=False, check_names=False, obj=f"{field} {day}")
                for t in names:
                    got, want = live.bars(t, start, day), pit.bars(t, start, day)
                    pd.testing.assert_frame_equal(got, want.reindex(columns=got.columns), check_dtype=False, check_index_type=False, check_names=False,
                                                  obj=f"bars {t} {day}")
                pd.testing.assert_series_equal(live.index_closes(INDEX_NAME, start, day), pit.index_closes(INDEX_NAME, start, day),
                                               check_dtype=False, check_index_type=False, check_names=False, obj=f"index {day}")

    def test_the_sample_decides_alike_through_either_port(self):
        home = home_with_sample(self.root)
        cal = market.calendar(self.md)
        decided = 0
        for file in sorted((SAMPLE / "settings").glob("*.json")):
            doc = json.loads(file.read_text(encoding="utf-8"))
            for i in DAYS:
                day, live, pit = self.ports(i)
                got = []
                for port in (live, pit):
                    runner = sdk.daily_runner(sdk.load_document("momentum_rotation", home, doc, file.name).strategy, "same", "paper",
                                              sdk.Saved())
                    d = runner.session(runner.context(day, cal, port, [], 700000.0, 700000.0))
                    got.append(([(o.ticker, o.side, o.qty, o.stop) for o in d.orders], dict(d.stops), d.plan.rebalance))
                with self.subTest(settings=file.stem, day=day):
                    self.assertEqual(got[0], got[1])
                decided += bool(got[0][0])
        self.assertGreater(decided, 0)  # some of these sessions bought: the comparison is not of empty decisions
