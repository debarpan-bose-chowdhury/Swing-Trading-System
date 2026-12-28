"""app.shared.market on a temp market data store (make_store): today's COLS for a ticker and an index, the live cap buckets, the
calendar, and whether the store holds a session yet."""

import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from app.shared import market
from app.shared.clock import IST
from marketdata.core.models import Action
from marketdata.errors import Busy
from tests.app.store_helpers import make_store

DAYS = [d.date().isoformat() for d in pd.bdate_range("2026-08-03", "2026-09-25")]
FRIDAY, THURSDAY = "2026-09-25", "2026-09-24"
NOW = datetime(2026, 9, 25, 21, 45, tzinfo=IST)
RULES = {"minInceptionDays": 365, "capBuckets": [{"name": "LargeCap", "minMarketCap": 2e12, "topN": 2}, {"name": "SmallCap", "minMarketCap": 1e11, "topN": 2}]}


def rows(ticker: str, days, close: float = 100.0) -> pd.DataFrame:
    return pd.DataFrame({"Ticker": ticker, "Date": list(days), "Open": close, "High": close + 1, "Low": close - 1, "Close": close,
                         "AdjClose": close, "Volume": 1000})[market.COLS]  # fmt: skip


class Env(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def store(self, frames=None, **kw):
        frames = [rows("AAA", DAYS), rows("^NSEI", DAYS, 20000.0)] if frames is None else frames
        md = make_store(self.tmp, frames, holidays=["2026-10-02"], **kw)
        self.addCleanup(md.close)
        return md


class HistoryTests(Env):
    def test_rows_in_cols_from_since_through_asof(self):
        df = market.history(self.store(), "AAA", "2026-09-01", "2026-09-10")
        self.assertEqual(list(df.columns), market.COLS)
        self.assertEqual((df.Date.iloc[0], df.Date.iloc[-1], len(df)), ("2026-09-01", "2026-09-10", 8))
        self.assertEqual(set(df.Ticker), {"AAA"})
        self.assertEqual(len(market.history(self.store(), "AAA", None, FRIDAY)), len(DAYS))

    def test_close_is_split_adjusted_and_adjclose_also_for_dividends_as_known_on_asof(self):
        raw = rows("AAA", DAYS)
        raw.loc[raw.Date >= "2026-09-14", ["Open", "High", "Low", "Close"]] /= 2  # a 2:1 split on 09-14
        md = self.store([raw], actions=[Action("AAA", "2026-09-14", "split", 2.0, None, "test"), Action("AAA", "2026-09-21", "dividend", None, 1.0, "test")])
        df = market.history(md, "AAA", None, FRIDAY)
        self.assertEqual(df.Close.iloc[0], 50.0)  # restated on the split's basis
        self.assertAlmostEqual(df.AdjClose.iloc[0], 50.0 * (1 - 1.0 / 50.0))  # and for the dividend
        self.assertEqual(df.Volume.iloc[0], 2000)
        before = market.history(md, "AAA", None, "2026-09-11")
        self.assertEqual((before.Close.iloc[0], before.AdjClose.iloc[0]), (100.0, 100.0))  # neither known on 09-11

    def test_an_unknown_ticker_has_no_rows(self):
        self.assertTrue(market.history(self.store(), "NONE", None, FRIDAY).empty)


class IndexTests(Env):
    def test_an_app_key_reads_the_stores_index(self):
        df = market.index_history(self.store(), "^NSEI", "2026-09-21", THURSDAY)
        self.assertEqual(list(df.columns), market.COLS)
        self.assertEqual((list(df.Date), set(df.Ticker), set(df.Close), set(df.AdjClose)), (DAYS[-5:-1], {"^NSEI"}, {20000.0}, {20000.0}))
        self.assertEqual(len(market.index_history(self.store(), "NIFTY 50")), len(DAYS))  # the store's name, whole


class BucketTests(Env):
    def test_live_buckets_from_the_newest_cap_snapshot_on_or_before_asof(self):
        caps = pd.DataFrame({"symbol": ["AAA", "BBB", "CCC"], "date": "2026-09-21", "market_cap": [3e12, 2e11, 5e10]})
        later = pd.DataFrame({"symbol": ["AAA", "BBB"], "date": FRIDAY, "market_cap": [2e11, 3e12]})
        md = self.store(caps=pd.concat([caps, later]))
        self.assertEqual(market.bucket_symbols(md, RULES, THURSDAY), {"LargeCap": ["AAA"], "SmallCap": ["BBB"]})
        self.assertEqual(market.bucket_symbols(md, RULES, FRIDAY), {"LargeCap": ["BBB"], "SmallCap": ["AAA"]})
        self.assertEqual((market.caps_date(md, THURSDAY), market.caps_date(md, FRIDAY), market.caps_date(md, "2026-09-18")), ("2026-09-21", FRIDAY, None))

    def test_no_snapshot_gives_empty_buckets(self):
        self.assertEqual(market.bucket_symbols(self.store(), RULES, FRIDAY), {"LargeCap": [], "SmallCap": []})


class CalendarTests(Env):
    def test_the_stores_calendar(self):
        cal = market.calendar(self.store())
        self.assertIsInstance(cal, market.Calendar)
        self.assertFalse(cal.is_trading_day("2026-10-02"))
        self.assertEqual(cal.last_final_session(NOW).isoformat(), FRIDAY)


class MissingTests(Env):
    def test_a_store_holding_the_day_is_ready(self):
        self.assertEqual(market.missing(self.store(), FRIDAY, NOW), [])

    def test_missing_final_sessions_are_named(self):
        md = self.store([rows("AAA", DAYS[:-2]), rows("^NSEI", DAYS, 20000.0)])
        lines = market.missing(md, FRIDAY, NOW)
        self.assertEqual(len(lines), 1)
        self.assertIn(f"missing 2 final session(s): {THURSDAY} .. {FRIDAY}; run", lines[0])  # first and last, not every one (M-1)

    def test_a_benchmark_behind_is_missing_too(self):
        lines = market.missing(self.store([rows("AAA", DAYS), rows("^NSEI", DAYS[:-1], 20000.0)]), FRIDAY, NOW)
        self.assertIn(f"missing 1 final session(s): {FRIDAY}", lines[0])

    def test_a_day_not_final_yet(self):
        self.assertEqual(market.missing(self.store(), "2026-09-28", NOW), [f"market data holds stock bars through {FRIDAY}, not 2026-09-28 yet"])

    def test_history_a_backfill_must_fix(self):
        md = self.store([rows("AAA", DAYS[:5] + DAYS[6:]), rows("^NSEI", DAYS, 20000.0)])  # a hole on DAYS[5]
        lines = market.missing(md, FRIDAY, NOW)
        self.assertTrue(lines and lines[0].startswith("history:") and DAYS[5] in lines[0], lines)

    def test_a_store_the_update_is_writing(self):
        md = self.store()
        with patch.object(type(md), "status", side_effect=Busy("writer")):
            self.assertEqual(market.missing(md, FRIDAY, NOW), ["the market data update is still writing the store"])


    def test_an_update_still_running_holds_the_day_its_steps_are_not_all_stored(self):
        """Bars and the benchmark for the day are in while the update still runs: actions, caps or lists may not be (review C1)."""
        md = self.store(running=NOW - timedelta(minutes=5))
        lines = market.missing(md, FRIDAY, NOW)
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].startswith("a market data update or backfill is still running (run 2, started 2026-09-25 16:10:00 UTC)"), lines)

    def test_a_running_mark_older_than_stale_after_hours_was_left_by_a_run_that_died(self):
        md = self.store(running=NOW - timedelta(hours=6, minutes=1))  # marketdata config lock.staleAfterHours 6
        self.assertEqual(market.missing(md, FRIDAY, NOW), [])


class RunningTests(Env):
    """market.running: the gate of the stages that need no new session, only a store no run is writing (review C1)."""

    def test_no_run_in_progress(self):
        self.assertEqual(market.running(self.store(), NOW), [])

    def test_a_run_in_progress_or_a_store_held_past_the_wait(self):
        md = self.store(running=NOW - timedelta(minutes=5))
        self.assertTrue(market.running(md, NOW)[0].startswith("a market data update or backfill is still running (run 2"))
        with patch.object(type(md), "status", side_effect=Busy("writer")):
            self.assertEqual(market.running(md, NOW), [market.BUSY])

    def test_busy_is_marketdatas(self):
        self.assertIs(market.Busy, Busy)


class OpenTests(unittest.TestCase):
    def test_no_store_is_one_line_naming_the_path_and_the_backfill(self):
        """A missing store is NoStore with one plain line, not a FileNotFoundError traceback (review I3)."""
        market.open_market.cache_clear()
        self.addCleanup(market.open_market.cache_clear)
        with tempfile.TemporaryDirectory() as home, patch.dict(os.environ, {"MARKETDATA_HOME": home}):
            with self.assertRaises(market.NoStore) as cm:
                market.open_market()
        self.assertEqual(str(cm.exception), f"no market data store at {Path(home) / 'marketdata.duckdb'}: run python -m marketdata backfill first")

    def test_one_marketdata_a_process(self):
        """Every call returns the one MarketData the first call opened: open runs once, and a second open's object never shows."""
        market.open_market.cache_clear()
        self.addCleanup(market.open_market.cache_clear)
        first, second = object(), object()
        with patch.object(market.MarketData, "open", side_effect=[first, second]) as opened:
            self.assertIs(market.open_market(), first)
            self.assertIs(market.open_market(), first)
        self.assertEqual(opened.call_count, 1)


if __name__ == "__main__":
    unittest.main()
