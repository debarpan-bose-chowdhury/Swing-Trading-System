"""The engine's point-in-time feed: nothing after asof is visible, and the live history helper reads it unchanged."""

import unittest
from datetime import date, timedelta

import numpy as np
import pandas as pd

from app.risk import stops
from app.risk.common import history
from backtest.engine.feed import Feed
from backtest.pit import PitData, PitStore
from tests.backtest.helpers import bars, weekdays

NUMERIC = ["Open", "High", "Low", "Close", "AdjClose", "Volume"]
K, LO, HI, PERIOD = 3.5, 0.18, 0.28, 20  # the stop parameters tests/app/test_risk_stops.py uses


def back(day: str, days: int) -> str:
    return (date.fromisoformat(day) - timedelta(days=days)).isoformat()


def make_data() -> PitData:
    """About seven years of weekdays (t = row 1701): AAA trades throughout, BBB lists ~280 days before t, DDD lists ~980
    days before t (inside 6 years), EEE trades only rows 1000-1299 (stale: no row in the 400 days up to t); the index
    has every day. DDD and EEE swing, so their true ranges (and ATRs) vary."""
    days = weekdays("2018-01-01", 1850)
    swing = 100 + 10 * np.sin(np.arange(len(days)) / 7) + np.linspace(0, 40, len(days))
    eee = bars("EEE", days[1000:1300], swing[1000:1300])
    eee["High"] = eee.Close + 1 + (np.arange(300) % 5)
    series = {
        "AAA": bars("AAA", days, np.linspace(100, 300, len(days)), volume=np.arange(len(days)) + 1000),
        "BBB": bars("BBB", days[1500:], np.linspace(50, 80, len(days) - 1500)),
        "DDD": bars("DDD", days[1000:], swing[1000:], adj_factor=0.5),
        "EEE": eee,
    }
    index = bars("^NSEI", days, np.linspace(10000, 20000, len(days)))
    return PitData(series, index, {"LargeCap": ["AAA", "BBB", "CCC"]})


def poison_after(data: PitData, t: str) -> PitData:
    """The same data with every numeric value dated after t replaced by NaN (rows and dates kept)."""
    def cut(df: pd.DataFrame) -> pd.DataFrame:
        df = df.copy()
        df[NUMERIC] = df[NUMERIC].astype(float)
        df.loc[df.Date > t, NUMERIC] = np.nan
        return df
    return PitData({k: cut(df) for k, df in data.series.items()}, cut(data.index), data.buckets)


class FeedTests(unittest.TestCase):
    def setUp(self):
        self.data = make_data()
        self.feed = Feed.from_pit(self.data)
        self.days = list(self.data.index.Date)
        self.t = self.days[1701]  # a Tuesday: t - 400 days is a Monday with a row, so the seam is pinned

    def reads(self, feed: Feed, t: str) -> dict:
        a = feed.at(t)
        adj, value = a.panels()
        out = {"adj": adj, "value": value, "index": a.index_closes(), "bench": a.bench_close(), "members": a.members()}
        for k in ("AAA", "BBB", "CCC", "DDD", "EEE"):
            out[f"fresh_{k}"], out[f"archive_{k}"] = a.store.read_fresh(k), a.store.read_archive(k)
        return out

    def test_no_row_after_asof_is_visible(self):
        clean, poisoned = self.reads(self.feed, self.t), self.reads(Feed.from_pit(poison_after(self.data, self.t)), self.t)
        self.assertEqual(clean.keys(), poisoned.keys())
        for name, value in clean.items():
            with self.subTest(read=name):
                if isinstance(value, pd.DataFrame):
                    pd.testing.assert_frame_equal(value, poisoned[name], check_dtype=False)
                elif isinstance(value, pd.Series):
                    pd.testing.assert_series_equal(value, poisoned[name], check_dtype=False)
                else:
                    self.assertEqual(value, poisoned[name])
        self.assertEqual(clean["adj"].index[-1], pd.Timestamp(self.t))
        self.assertEqual(clean["index"].index[-1], pd.Timestamp(self.t))
        self.assertEqual(clean["fresh_AAA"].Date.iloc[-1], self.t)

    def test_fresh_holds_the_last_400_days_and_archive_the_rest(self):
        store = self.feed.at(self.t).store
        fresh, archive = store.read_fresh("AAA"), store.read_archive("AAA")
        self.assertGreater(fresh.Date.min(), back(self.t, 400))
        self.assertLessEqual(archive.Date.max(), back(self.t, 400))
        self.assertEqual(list(archive.Date) + list(fresh.Date), [d for d in self.days if d <= self.t])
        seam = back(self.t, 400)  # the fresh window is (t - 400d, t]: a row dated exactly t - 400d is archive
        self.assertIn(seam, self.days)
        self.assertEqual(archive.Date.iloc[-1], seam)
        self.assertGreater(fresh.Date.iloc[0], seam)
        self.assertEqual(fresh.Date.iloc[0], self.days[self.days.index(seam) + 1])
        self.assertTrue(store.read_fresh("CCC").empty and store.read_archive("CCC").empty)
        self.assertTrue(store.read_fresh("EEE").empty and not store.read_archive("EEE").empty)
        self.assertTrue(self.feed.at("2000-01-01").store.read_fresh("AAA").empty)

    def test_reads_are_slices_of_the_stored_frame_not_copies(self):
        store, stored = self.feed.at(self.t).store, self.data.series["AAA"].Close.to_numpy()
        self.assertTrue(np.shares_memory(store.read_fresh("AAA").Close.to_numpy(), stored))
        self.assertTrue(np.shares_memory(store.read_archive("AAA").Close.to_numpy(), stored))

    def test_a_caller_writing_to_a_read_cannot_change_the_stored_frame(self):
        """pandas 3 copy-on-write: a write to a slice copies it first, so the slices need no defensive copy."""
        a, before = self.feed.at(self.t), self.data.series["AAA"].copy()
        fresh = a.store.read_fresh("AAA")
        fresh.loc[fresh.index[-1], "Close"] = -1.0
        archive = a.store.read_archive("AAA")
        archive.iloc[0, 5] = -1.0
        adj, _ = a.panels()
        adj.iloc[-1, 0] = -1.0
        pd.testing.assert_frame_equal(self.data.series["AAA"], before)
        self.assertNotEqual(self.data.panels()[0].iloc[len(adj) - 1, 0], -1.0)

    def test_history_through_store_equals_full_history(self):
        """A long `since` reads the archive and gets PitStore's whole result; a short one stops at the 400-day fresh tier,
        so it gets the newest rows of PitStore's result (same rows, values and dtypes), reaching back past `since`.

        dtypes for since = 6y: PitStore's fresh tier is the whole history and its archive the untyped empty frame, so a
        ticker whose first row is after `since` comes back object there. The Feed's archive is a typed slice whenever it
        has rows, so DDD (listed between 400 days and 6 years back) and EEE (stale) stay typed, as with the live parquet
        archive; the values are equal, and ATR and the stop path are identical on both.
        """
        old = PitStore(self.data)
        old.asof = self.t
        store = self.feed.at(self.t).store
        for years, since in (("120d", back(self.t, 120)), ("6y", back(self.t, 6 * 365))):
            for k in ("AAA", "BBB", "CCC", "DDD", "EEE"):
                with self.subTest(since=years, ticker=k):
                    new, today = history(store, k, since, self.t), history(old, k, since, self.t)
                    typed_only = years == "6y" and k in ("DDD", "EEE")
                    pd.testing.assert_frame_equal(new, today.iloc[len(today) - len(new):].reset_index(drop=True), check_dtype=not typed_only)
                    recent = new[new.Date >= since].reset_index(drop=True), today[today.Date >= since].reset_index(drop=True)
                    pd.testing.assert_frame_equal(*recent, check_dtype=not typed_only)
                    if len(today):
                        self.assertLessEqual(new.Date.iloc[0], max(since, today.Date.iloc[0]))
                    if years == "6y":
                        pd.testing.assert_frame_equal(new, today, check_dtype=not typed_only)
                    if typed_only:
                        self.assertEqual(new.Close.dtype, np.float64)
                        self.assertEqual(today.Close.dtype, object)  # the mismatch is PitStore's, values aside
        self.assertGreater(len(history(store, "AAA", back(self.t, 6 * 365), self.t)), len(store.read_fresh("AAA")))

    def test_atr_and_stop_path_agree_on_typed_and_object_history(self):
        """For NaN-free frames the dtype difference above changes nothing the risk code computes."""
        old = PitStore(self.data)
        old.asof = self.t
        store, since = self.feed.at(self.t).store, back(self.t, 6 * 365)
        for k in ("DDD", "EEE"):
            with self.subTest(ticker=k):
                new, today = history(store, k, since, self.t), history(old, k, since, self.t)
                self.assertFalse(new[NUMERIC].isna().any().any())
                np.testing.assert_array_equal(stops.atr(stops.adjusted(new), PERIOD).to_numpy(float),
                                              stops.atr(stops.adjusted(today), PERIOD).to_numpy(float))
                self.assertTrue(np.isfinite(stops.atr(stops.adjusted(new), PERIOD).iloc[-1]))
                start = new.Date.iloc[30]
                a, b = stops.stop_path(new, start, K, LO, HI, PERIOD), stops.stop_path(today, start, K, LO, HI, PERIOD)
                for field in stops.StopPath._fields:
                    np.testing.assert_array_equal(getattr(a, field), getattr(b, field), err_msg=field)
                self.assertGreater(len(a.dates), 200)

    def test_bench_close_is_a_dict_lookup(self):
        day = self.days[42]
        self.assertEqual(self.feed.bench_close(day), float(self.data.index.Close.iloc[42]))
        self.assertIsNone(self.feed.bench_close("2000-01-01"))
        self.assertIsNone(self.feed.bench_close("2018-01-06"))  # a Saturday: no row
        self.assertIsInstance(self.feed._bench, dict)
        self.assertEqual(self.feed.at(day).bench_close(), self.feed.bench_close(day))

    def test_sessions_with_bench_skip_a_missing_close(self):
        index = self.data.index.copy()
        index.loc[5, "Close"] = np.nan
        feed = Feed.from_pit(PitData(self.data.series, index, self.data.buckets))
        sessions = feed.sessions_with_bench()
        self.assertIsInstance(sessions, np.ndarray)
        self.assertEqual(list(sessions), self.days[:5] + self.days[6:])
        self.assertIsNone(feed.bench_close(self.days[5]))

    def test_per_ticker_lookups_match_pit_data(self):
        d = self.data
        self.assertEqual(self.feed.open("AAA", self.days[10]), d.open_price("AAA", self.days[10]))
        self.assertIsNone(self.feed.open("BBB", self.days[10]))
        self.assertIsNone(self.feed.open("CCC", self.days[10]))
        self.assertEqual(self.feed.last_date("BBB"), self.days[-1])
        self.assertIsNone(self.feed.last_date("CCC"))
        self.assertEqual(self.feed.last_close("AAA"), d.last_close("AAA"))
        self.assertEqual(self.feed.at(self.t).members(), d.members(self.t))
        self.assertEqual(self.feed.at(self.t).asof, self.t)

    def test_bar_is_the_raw_row_of_that_day(self):
        day, row = self.days[10], self.data.series["AAA"].iloc[10]
        self.assertEqual(self.feed.bar("AAA", day), {c: float(row[c]) for c in ("Open", "High", "Low", "Close", "Volume")})
        self.assertEqual(self.feed.bar("AAA", day)["Open"], self.feed.open("AAA", day))
        self.assertIsNone(self.feed.bar("BBB", day))  # before its listing
        self.assertIsNone(self.feed.bar("CCC", day))  # no series
        self.assertIsNone(self.feed.bar("AAA", "2018-01-06"))  # a Saturday

    def test_has_row_is_whether_the_ticker_traded_that_day(self):
        self.assertTrue(self.feed.has_row("AAA", self.days[10]))
        self.assertFalse(self.feed.has_row("AAA", "2018-01-06"))  # a Saturday
        self.assertFalse(self.feed.has_row("BBB", self.days[10]))  # before its listing
        self.assertTrue(self.feed.has_row("BBB", self.days[1500]))  # its first row
        self.assertFalse(self.feed.has_row("CCC", self.days[10]))  # no series
        self.assertTrue(self.feed.has_row("EEE", self.days[1299]))
        self.assertFalse(self.feed.has_row("EEE", self.days[1300]))  # after its last row
        gap = PitData({"G": self.data.series["AAA"].drop(index=10).reset_index(drop=True)}, self.data.index, self.data.buckets)
        feed = Feed.from_pit(gap)
        self.assertEqual([feed.has_row("G", d) for d in self.days[9:12]], [True, False, True])  # a mid-series gap

    def test_prev_close_is_the_last_close_strictly_before_the_day(self):
        closes = self.data.series["AAA"].Close
        self.assertEqual(self.feed.prev_close("AAA", self.days[10]), float(closes.iloc[9]))
        self.assertEqual(self.feed.prev_close("AAA", "2018-01-06"), float(closes.iloc[4]))  # Saturday: Friday's close
        self.assertIsNone(self.feed.prev_close("AAA", self.days[0]))
        self.assertIsNone(self.feed.prev_close("CCC", self.days[10]))
        eee = self.data.series["EEE"]
        self.assertEqual(self.feed.prev_close("EEE", self.t), float(eee.Close.iloc[-1]))  # stale: its last row, long before

    def test_adv_value_uses_only_the_rows_before_the_day(self):
        aaa = self.data.series["AAA"]
        value = (aaa.Close * aaa.Volume).to_numpy(float)
        self.assertAlmostEqual(self.feed.adv_value("AAA", self.t), value[1681:1701].mean(), places=6)  # t is row 1701
        self.assertAlmostEqual(self.feed.adv_value("AAA", self.t, n=5), value[1696:1701].mean(), places=6)
        self.assertAlmostEqual(self.feed.adv_value("AAA", self.days[3]), value[:3].mean(), places=6)  # fewer rows than n
        self.assertTrue(np.isnan(self.feed.adv_value("AAA", self.days[0])))
        self.assertTrue(np.isnan(self.feed.adv_value("CCC", self.t)))
        # no look-ahead: every value on or after t poisoned (NaN) leaves the ADV, prev_close and earlier bars unchanged
        day_before = self.days[1700]
        poisoned = Feed.from_pit(poison_after(self.data, day_before))
        for k in ("AAA", "BBB", "DDD"):
            self.assertEqual(poisoned.adv_value(k, self.t), self.feed.adv_value(k, self.t), k)
            self.assertEqual(poisoned.prev_close(k, self.t), self.feed.prev_close(k, self.t), k)
            self.assertEqual(poisoned.bar(k, day_before), self.feed.bar(k, day_before), k)
        self.assertTrue(np.isnan(poisoned.bar("AAA", self.t)["Open"]))  # the poisoning reached t itself

    def test_data_hash_is_pit_data_hash(self):
        self.assertEqual(self.feed.data_hash(), self.data.data_hash())


if __name__ == "__main__":
    unittest.main()
