import unittest

import numpy as np

from backtest import pit
from tests.backtest.helpers import TreeCase, bars, weekdays


class PitTests(TreeCase):
    def setUp(self):
        super().setUp()
        self.days = weekdays("2024-11-01", 80)  # crosses the archive cutoff 2025-01-01
        self.bucket("LargeCap", ["AAA", "BBB"])
        self.bucket("MidCap", ["CCC"])
        self.put("AAA", bars("AAA", self.days, np.linspace(100, 180, 80)))
        self.put("BBB", bars("BBB", self.days[10:], 50.0))
        self.put("^NSEI", bars("^NSEI", self.days, 10000.0), index=True)

    def load(self):
        return pit.PitData.load("app/data", ["LargeCap", "MidCap", "SmallCap"])

    def test_both_tiers_merge_in_order_and_symbols_without_history_are_reported(self):
        d = self.load()
        self.assertEqual(list(d.series["AAA"].Date), self.days)  # archive + fresh, no duplicates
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

    def test_a_clean_store_reads_whole_and_warns_nothing(self):
        with self.assertNoLogs("backtest.pit"):
            df = pit.read_series(self.eq, "AAA")
        self.assertEqual((len(df), df.Volume.dtype), (80, "int64"))
        pit.check_files("app/data", ["LargeCap", "MidCap", "SmallCap"])

    def test_bad_rows_are_dropped_and_counted_naming_the_ticker(self):
        """D-9: an empty Volume, a negative open, an empty close, a non-numeric high and a last row cut short are dropped."""
        path = self.eq.fresh("AAA")
        rows = [line.split(",") for line in path.read_text().splitlines()]
        for i, col, value in ((3, 7, ""), (5, 2, "-5"), (7, 5, ""), (9, 3, "abc")):
            rows[i][col] = value
        rows.append(rows[-1][:6])  # cut after Close, as a file written halfway ends
        path.write_text("\n".join(",".join(r) for r in rows) + "\n")
        with self.assertLogs("backtest.pit", "WARNING") as logs:
            df = pit.read_series(self.eq, "AAA")
        self.assertEqual(len(logs.output), 1)
        self.assertIn(f"AAA: dropped 5 row(s) of {path}", logs.output[0])
        self.assertEqual(len(df), 76)  # the cut row's date is kept from its whole copy
        self.assertEqual((df.High.dtype, df.Volume.dtype), ("float64", "int64"))
        pit.check_files("app/data", ["LargeCap"])  # rows are dropped, not refused

    def test_a_file_without_the_columns_or_with_a_bad_date_is_refused_by_name(self):
        path = self.eq.fresh("AAA")
        good = path.read_text()
        for text, why in (("Ticker,Date,Open\nAAA,notadate,abc\n", "not a price file: no High, Low, Close, AdjClose, Volume column"),
                          (good.replace(f"AAA,{self.days[-1]},", f"AAA,{self.days[-1].replace('-', '/')},"), "is not YYYY-MM-DD")):
            path.write_text(text)
            for call in (lambda: pit.read_series(self.eq, "AAA"), lambda: pit.check_files("app/data", ["LargeCap"])):
                with self.assertRaisesRegex(ValueError, why) as e:
                    call()
                self.assertIn(str(path), str(e.exception))


if __name__ == "__main__":
    unittest.main()
