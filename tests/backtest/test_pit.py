import copy
import unittest

import numpy as np
import pandas as pd

from backtest import pit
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
    """The engine in point-in-time mode, on the synthetic world: with a membership that equals the static buckets it reproduces
    today-mode results exactly; with a different membership only members are bought. (The membership is marketdata's, as load_pit
    attaches it.)"""

    def membership(self, drop=(), move=None) -> Membership:
        rows = []
        for d in self.days:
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

    @staticmethod
    def bought(r) -> set[str]:
        return set(r.fills.ticker[r.fills.side == "BUY"])

    def test_static_equivalent_membership_reproduces_the_static_engine(self):
        self.end = self.days[470]
        s1, _ = self.new(self.data)
        s2, _ = self.new(self.pit_data(self.membership()))
        pd.testing.assert_frame_equal(s1.nav, s2.nav)
        pd.testing.assert_frame_equal(s1.fills, s2.fills)
        self.assertGreater(len(s1.fills), 0)

    def test_only_members_can_be_picked_and_labels_can_change_over_time(self):
        static, _ = self.new(self.data)
        drop = sorted(self.bought(static))[:2]
        moved, _ = self.new(self.pit_data(self.membership(drop=drop)))
        self.assertTrue(self.bought(moved))
        self.assertFalse(self.bought(moved) & set(drop))
        later = self.membership(move=("S1", "LargeCap", self.days[500]))
        self.assertIn("S1", later.at(self.days[600])["LargeCap"])
        self.assertNotIn("S1", later.at(self.days[400])["LargeCap"])


if __name__ == "__main__":
    unittest.main()
