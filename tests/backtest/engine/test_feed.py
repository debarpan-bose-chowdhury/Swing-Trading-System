"""The engine's point-in-time feed: nothing after asof is visible, and the live history helper reads it unchanged."""

import unittest
from datetime import date, timedelta

import numpy as np
import pandas as pd

from app.risk.common import history
from backtest.engine.feed import Feed
from backtest.pit import PitData, PitStore
from tests.backtest.helpers import bars, weekdays

NUMERIC = ["Open", "High", "Low", "Close", "AdjClose", "Volume"]


def back(day: str, days: int) -> str:
    return (date.fromisoformat(day) - timedelta(days=days)).isoformat()


def make_data() -> PitData:
    """About seven years of weekdays: AAA trades throughout, BBB lists late, the index has every day."""
    days = weekdays("2018-01-01", 1850)
    series = {
        "AAA": bars("AAA", days, np.linspace(100, 300, len(days)), volume=np.arange(len(days)) + 1000),
        "BBB": bars("BBB", days[1500:], np.linspace(50, 80, len(days) - 1500)),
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
        self.t = self.days[1700]

    def reads(self, feed: Feed, t: str) -> dict:
        a = feed.at(t)
        adj, value = a.panels()
        out = {"adj": adj, "value": value, "index": a.index_closes(), "bench": a.bench_close(), "members": a.members()}
        for k in ("AAA", "BBB", "CCC"):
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
        self.assertTrue(store.read_fresh("CCC").empty and store.read_archive("CCC").empty)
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
        so it gets the newest rows of PitStore's result (same rows, values and dtypes), reaching back past `since`."""
        old = PitStore(self.data)
        old.asof = self.t
        store = self.feed.at(self.t).store
        for years, since in (("120d", back(self.t, 120)), ("6y", back(self.t, 6 * 365))):
            for k in ("AAA", "BBB", "CCC"):
                with self.subTest(since=years, ticker=k):
                    new, today = history(store, k, since, self.t), history(old, k, since, self.t)
                    pd.testing.assert_frame_equal(new, today.iloc[len(today) - len(new):].reset_index(drop=True))
                    pd.testing.assert_frame_equal(new[new.Date >= since].reset_index(drop=True), today[today.Date >= since].reset_index(drop=True))
                    if len(today):
                        self.assertLessEqual(new.Date.iloc[0], max(since, today.Date.iloc[0]))
                    if years == "6y":
                        pd.testing.assert_frame_equal(new, today)
        self.assertGreater(len(history(store, "AAA", back(self.t, 6 * 365), self.t)), len(store.read_fresh("AAA")))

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

    def test_data_hash_is_pit_data_hash(self):
        self.assertEqual(self.feed.data_hash(), self.data.data_hash())


if __name__ == "__main__":
    unittest.main()
