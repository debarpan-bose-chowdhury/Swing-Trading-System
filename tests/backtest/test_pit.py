import copy
import unittest
from types import SimpleNamespace

import numpy as np
import pandas as pd

from app.strategy.live_rules import LiveRules
from backtest import pit
from backtest.engine.feed import Feed
from backtest.parity import Backtest
from marketdata.core.universe import Membership
from tests.backtest.helpers import BUCKETS, Engine, TreeCase, bars, weekdays


class PitTests(TreeCase):
    def setUp(self):
        super().setUp()
        self.days = weekdays("2024-11-01", 80)
        self.bucket("LargeCap", ["AAA", "BBB"])
        self.bucket("MidCap", ["CCC"])
        self.put("AAA", bars("AAA", self.days, np.linspace(100, 180, 80)))
        self.put("BBB", bars("BBB", self.days[10:], 50.0))
        self.put("^NSEI", bars("^NSEI", self.days, 10000.0), index=True)

    def test_series_are_in_order_and_symbols_without_history_are_reported(self):
        d = self.load()
        self.assertEqual(list(d.series["AAA"].Date), self.days)
        self.assertEqual(d.missing(), ["CCC"])
        self.assertEqual(d.buckets["SmallCap"], [])

    def test_store_view_hides_the_future(self):
        d = self.load()
        store = pit.PitStore(d)
        store.asof = self.days[30]
        df = store.read_fresh("AAA")
        self.assertEqual(df.Date.iloc[-1], self.days[30])
        self.assertEqual(len(df), 31)
        self.assertTrue(store.read_archive("AAA").empty and store.read_fresh("ZZZ").empty)
        store.asof = "2020-01-01"
        self.assertTrue(store.read_fresh("AAA").empty)

    def test_store_requires_asof(self):
        with self.assertRaises(RuntimeError):
            pit.PitStore(self.load()).read_fresh("AAA")

    def test_works_with_the_apps_history_helper(self):
        from app.risk.common import history
        store = pit.PitStore(self.load())
        store.asof = self.days[40]
        df = history(store, "AAA", self.days[35], self.days[40])
        self.assertEqual(df.Date.iloc[-1], self.days[40])

    def test_panels_align_and_value_is_close_times_volume(self):
        adj, value = self.load().panels()
        self.assertEqual(adj.shape, (80, 2))
        self.assertTrue(np.isnan(adj.BBB.iloc[0]) and adj.BBB.iloc[10] == 50.0)
        self.assertEqual(value.BBB.iloc[10], 50.0 * 1000)

    def test_bench_close(self):
        d = self.load()
        self.assertEqual(d.bench_close(self.days[5]), 10000.0)
        self.assertIsNone(d.bench_close("2000-01-01"))

    def test_hash_is_stable_and_sensitive(self):
        a, b = self.load().data_hash(), self.load().data_hash()
        self.assertEqual(a, b)
        d = self.load()
        d.series["AAA"].loc[3, "Close"] += 0.01
        self.assertNotEqual(a, d.data_hash())


class PitModeEngine(Engine):
    """The engine in point-in-time mode, on the synthetic world: with a membership that equals the static buckets it must reproduce
    today-mode results exactly (each with its compat selection window: the per-bucket one on today's names, the single path on the
    point-in-time universe); with a different membership only members can be picked. (Moved here from the deleted point-in-time
    universe builder's tests; the membership is marketdata's, as load_pit attaches it.)"""

    def membership(self, drop=(), move=None) -> Membership:
        dates = Backtest(self.data, self.cfg, self.md.calendar()).dates
        rows = []
        for d in dates:
            for b, syms in BUCKETS.items():
                for i, s in enumerate(syms):
                    if s in drop:
                        continue
                    bucket = move[1] if move and s == move[0] and d >= move[2] else b
                    rows.append((d, bucket, s, i + 1))
        return Membership(pd.DataFrame(rows, columns=["date", "bucket", "symbol", "rank"]), list(BUCKETS))

    def pit_data(self, mem) -> pit.PitData:
        d = pit.PitData(copy.deepcopy(self.data.series), self.data.index.copy(), self.data.buckets)
        d.add_pit({}, mem)
        return d

    def targets(self, data: pit.PitData, single_path: bool):
        """date -> the default strategy's targets on `data` (LiveRules.targets with the parts of a View it reads)."""
        feed, cal = Feed(data), self.md.calendar()
        rules = LiveRules({"buckets": list(data.buckets)}, self.cfg, None, single_path)

        def build(d: str) -> dict | None:
            a = feed.at(d)
            return rules.targets(SimpleNamespace(asof=d, cal=cal, index_closes=a.index_closes, members=a.members, panels=a.panels))
        return build

    def test_static_equivalent_membership_reproduces_the_static_engine(self):
        d = self.pit_data(self.membership())
        a, b = self.targets(self.data, False), self.targets(d, True)
        for day in [x for x in Backtest(self.data, self.cfg, self.md.calendar()).dates if x >= self.days[300]][::7]:
            self.assertEqual(a(day)["buckets"], b(day)["buckets"], day)
        self.end = self.days[470]
        s1, _ = self.new(self.data, single_path=False)
        s2, _ = self.new(d, single_path=True)
        pd.testing.assert_frame_equal(s1.nav, s2.nav)
        pd.testing.assert_frame_equal(s1.fills, s2.fills)
        self.assertGreater(len(s1.fills), 0)

    def test_only_members_can_be_picked_and_labels_can_change_over_time(self):
        dates = Backtest(self.data, self.cfg, self.md.calendar()).dates[100:140]
        static = self.targets(self.data, False)
        picks_all = {p["ticker"] for day in dates for e in static(day)["buckets"].values() for p in e["selected"]}
        drop = sorted(picks_all)[:2]
        mem = self.membership(drop=drop)
        tg = self.targets(self.pit_data(mem), True)
        got = {p["ticker"] for day in dates for e in tg(day)["buckets"].values() for p in e["selected"]}
        self.assertTrue(got and not (got & set(drop)))
        later = self.membership(move=("S1", "LargeCap", self.days[500]))
        self.assertIn("S1", later.at(self.days[600])["LargeCap"])
        self.assertNotIn("S1", later.at(self.days[400])["LargeCap"])


if __name__ == "__main__":
    unittest.main()
