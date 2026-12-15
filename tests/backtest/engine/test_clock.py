"""The engine's session clock: by default the NSE calendar's trading days, carrying the previous index close over a day with no
benchmark row, warm-up included (more than BENCHMARK_MAX_GAP such days in a row that reach the run stop it); with compat=True the
benchmark's own dates, as the old engine picked them."""

import json
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from backtest.data import calendar_file
from backtest.engine.clock import sessions
from backtest.engine.feed import Feed
from backtest.pit import PitData
from backtest.prep import BENCHMARK_MAX_GAP
from marketdata.core.calendar import Calendar
from tests.backtest.helpers import bars, weekdays

DAYS = weekdays("2026-03-02", 15)  # Mon 2026-03-02 .. Fri 2026-03-20
HOLIDAY = "2026-03-10"  # a Tuesday the calendar closes; the benchmark has no row for it either
SPECIAL = "2026-03-07"  # a Saturday special session; the benchmark has a row for it


def make_calendar(test: unittest.TestCase) -> Calendar:
    """A Calendar read from an nse_calendar.json, as the tests that build one from a config path do."""
    tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
    test.addCleanup(tmp.cleanup)
    path = Path(tmp.name) / "nse_calendar.json"
    path.write_text(json.dumps({"holidays": [HOLIDAY], "specialSessions": [SPECIAL]}), encoding="utf-8")
    return calendar_file(path)


def make_feed(bench_days: list[str], closes=10000.0) -> Feed:
    return Feed(PitData({"AAA": bars("AAA", DAYS)}, bars("^NSEI", bench_days, closes), {"LargeCap": ["AAA"]}))


def calendar_days() -> list[str]:
    """The calendar's trading days over DAYS: weekdays less the holiday, plus the special Saturday."""
    return sorted([d for d in DAYS if d != HOLIDAY] + [SPECIAL])


class ClockTest(unittest.TestCase):
    def setUp(self):
        self.cal = make_calendar(self)

    def test_default_lists_the_calendar_trading_days(self):
        feed = make_feed(calendar_days())
        self.assertEqual(sessions(self.cal, feed, DAYS[0], None, compat=False), calendar_days())
        self.assertEqual(sessions(self.cal, feed, "2026-03-05", "2026-03-11", compat=False),
                         ["2026-03-05", "2026-03-06", SPECIAL, "2026-03-09", "2026-03-11"])

    def test_isolated_missing_bench_rows_are_carried_forward(self):
        """A trading day with no benchmark row is a session; its index close is the previous available close, in every reader of
        the index (bench_close, the strategy's index_closes, the run's index frame), and the feed remembers it for BENCH_GAP."""
        missing = ["2026-03-05", "2026-03-12"]
        bench = [d for d in calendar_days() if d not in missing]
        closes = [10000.0 + i for i in range(len(bench))]
        feed = make_feed(bench, closes)
        prev = {m: closes[max(i for i, d in enumerate(bench) if d < m)] for m in missing}
        self.assertEqual(sessions(self.cal, feed, DAYS[0], None, compat=False), calendar_days())
        self.assertEqual(feed.carried, set(missing))
        for m in missing:
            self.assertEqual(feed.bench_close(m), prev[m])
            a = feed.at(m)
            self.assertEqual(a.bench_close(), prev[m])
            self.assertEqual(a.index_closes().index[-1], pd.Timestamp(m))
            self.assertEqual(float(a.index_closes().iloc[-1]), prev[m])
            row = feed.data.index[feed.data.index.Date == m].iloc[0]
            self.assertEqual((row.Open, row.High, row.Low, row.Close, row.Volume), (prev[m], prev[m], prev[m], prev[m], 0))
        self.assertEqual(list(feed.data.index.Date), calendar_days())  # still ascending, one row a day
        self.assertEqual(list(feed.sessions_with_bench()), calendar_days())
        self.assertEqual(sessions(self.cal, feed, DAYS[0], None, compat=False), calendar_days())  # a second call carries nothing more
        part = make_feed(bench, closes)
        self.assertEqual(sessions(self.cal, part, "2026-03-11", "2026-03-13", compat=False), ["2026-03-11", "2026-03-12", "2026-03-13"])
        self.assertEqual(part.carried, set(missing))  # the warm-up gap (03-05) too; nothing after the range's end
        early = make_feed(bench, closes)
        self.assertEqual(sessions(self.cal, early, DAYS[0], "2026-03-09", compat=False)[-1], "2026-03-09")
        self.assertEqual(early.carried, {"2026-03-05"})  # the gap after the range's end (03-12) is not touched

    def test_a_sessions_index_view_does_not_depend_on_the_start(self):
        """A gap in the warm-up is carried as one inside the range is, so the regime's input on a later session is the same frame
        for a start before the gap and a start after it; only the range's own gap days are BENCH_GAP sessions."""
        cal = calendar_days()
        gap, day = cal[4], cal[10]
        bench = [d for d in cal if d != gap]
        closes = [10000.0 + 7 * i for i in range(len(bench))]
        views = {}
        for start in (cal[2], cal[6]):
            feed = make_feed(bench, closes)
            run = sessions(self.cal, feed, start, None, compat=False)
            self.assertEqual(feed.carried, {gap})
            self.assertEqual(gap in run, start < gap)  # a BENCH_GAP session only when the gap is in the range
            views[start] = (feed.at(day).index_closes(), feed.at(day).bench_close(), feed.data.index[feed.data.index.Date <= day])
        (a_closes, a_bench, a_rows), (b_closes, b_bench, b_rows) = views.values()
        pd.testing.assert_series_equal(a_closes, b_closes)
        self.assertEqual(a_bench, b_bench)
        pd.testing.assert_frame_equal(a_rows.reset_index(drop=True), b_rows.reset_index(drop=True))
        self.assertIn(pd.Timestamp(gap), a_closes.index)
        self.assertEqual(float(a_closes[pd.Timestamp(gap)]), float(a_closes[pd.Timestamp(cal[3])]))  # the previous close, carried

    def test_separated_short_gaps_are_carried_even_when_their_total_exceeds_the_max(self):
        """BENCHMARK_MAX_GAP limits one run of consecutive missing days: two full-length runs with one row between them are both
        carried."""
        cal = calendar_days()
        n = BENCHMARK_MAX_GAP
        first, second = cal[1:1 + n], cal[2 + n:2 + 2 * n]
        self.assertLess(2 + 2 * n, len(cal))  # a row after the second run too
        feed = make_feed([d for d in cal if d not in first + second])
        self.assertEqual(sessions(self.cal, feed, DAYS[0], None, compat=False), cal)
        self.assertEqual(feed.carried, set(first + second))

    def test_more_than_benchmark_max_gap_missing_rows_in_a_row_stop_the_run(self):
        cal = calendar_days()
        run = cal[3:3 + BENCHMARK_MAX_GAP + 1]
        feed = make_feed([d for d in cal if d not in run])
        msg = f"^no benchmark row for {run[0]} to {run[-1]}: {len(run)} consecutive trading days, more than BENCHMARK_MAX_GAP"
        with self.assertRaisesRegex(ValueError, msg):
            sessions(self.cal, feed, DAYS[0], None, compat=False)
        with self.assertRaisesRegex(ValueError, msg):  # a range that starts inside the gap counts it whole
            sessions(self.cal, feed, run[-1], None, compat=False)
        self.assertEqual(sessions(self.cal, feed, DAYS[0], cal[2], compat=False), cal[:3])  # a range that stops before the gap runs
        self.assertEqual(feed.carried, set())
        self.assertEqual(sessions(self.cal, feed, cal[4 + BENCHMARK_MAX_GAP], None, compat=False),  # a range after the long gap runs
                         cal[4 + BENCHMARK_MAX_GAP:])
        self.assertEqual(feed.carried, set())  # the long gap before it is left as stored, whatever the later start
        ok = cal[3:3 + BENCHMARK_MAX_GAP]
        feed = make_feed([d for d in cal if d not in ok])
        self.assertEqual(sessions(self.cal, feed, DAYS[0], None, compat=False), cal)  # exactly BENCHMARK_MAX_GAP in a row is carried
        self.assertEqual(feed.carried, set(ok))

    def test_of_two_long_gaps_the_earliest_is_named(self):
        cal = calendar_days()
        n = BENCHMARK_MAX_GAP + 1
        first, second = cal[1:1 + n], cal[2 + n:2 + 2 * n]
        self.assertLess(2 + 2 * n, len(cal))  # a row after the second run too
        feed = make_feed([d for d in cal if d not in first + second])
        with self.assertRaisesRegex(ValueError, f"^no benchmark row for {first[0]} to {first[-1]}: "):
            sessions(self.cal, feed, DAYS[0], None, compat=False)

    def test_a_bench_row_without_a_close_is_a_missing_row(self):
        """A stored row whose Close is NaN counts as no row: the day is carried with the previous close, as a missing row is."""
        cal = calendar_days()
        closes = [10000.0 + i for i in range(len(cal))]
        closes[4] = float("nan")
        feed = make_feed(cal, closes)
        self.assertEqual(sessions(self.cal, feed, DAYS[0], None, compat=False), cal)
        self.assertEqual(feed.carried, {cal[4]})
        self.assertEqual(feed.bench_close(cal[4]), closes[3])
        self.assertEqual(list(feed.data.index.Date), cal)  # the NaN row is replaced, not doubled

    def test_start_and_end_must_be_iso_dates(self):
        feed = make_feed(calendar_days())
        for start, end in (("2026-3-2", None), ("20260302", None), (DAYS[0], "2026/03/20")):
            with self.assertRaisesRegex(ValueError, "not an ISO date"):
                sessions(self.cal, feed, start, end, compat=False)
            with self.assertRaisesRegex(ValueError, "not an ISO date"):
                sessions(self.cal, feed, start, end, compat=True)

    def test_range_is_clamped_to_the_bench_span(self):
        """Calendar days before the first or after the last bench date are not errors: the range is cut to the bench data."""
        bench = [d for d in calendar_days() if "2026-03-04" <= d <= "2026-03-16"]
        feed = make_feed(bench)
        self.assertEqual(sessions(self.cal, feed, DAYS[0], None, compat=False), bench)
        self.assertEqual(sessions(self.cal, feed, DAYS[0], DAYS[-1], compat=False), bench)
        self.assertEqual(sessions(self.cal, feed, "2026-01-01", "2026-12-31", compat=False), bench)
        self.assertEqual(sessions(self.cal, feed, "2026-03-17", None, compat=False), [])
        self.assertEqual(sessions(self.cal, feed, DAYS[0], "2026-03-03", compat=False), [])

    def test_bench_row_on_a_non_trading_day_is_not_a_session(self):
        feed = make_feed(sorted(calendar_days() + [HOLIDAY, "2026-03-08"]))  # a holiday and a plain Sunday
        self.assertEqual(sessions(self.cal, feed, DAYS[0], None, compat=False), calendar_days())

    def test_compat_uses_bench_dates(self):
        """compat=True is the old engine's choice: the benchmark's dates d with start <= d <= end, the end None meaning all;
        a calendar day with no bench row is skipped and a bench row on a holiday is a session."""
        bench = [d for d in calendar_days() if d != "2026-03-12"] + [HOLIDAY]
        feed = make_feed(sorted(bench))
        index = feed.data.index.copy()
        self.assertEqual(sessions(self.cal, feed, DAYS[0], None, compat=True), sorted(bench))
        self.assertEqual(feed.carried, set())  # compat carries nothing: the index is left as stored
        pd.testing.assert_frame_equal(feed.data.index, index)
        self.assertIsNone(feed.bench_close("2026-03-12"))
        self.assertEqual(sessions(self.cal, feed, "2026-03-09", "2026-03-13", compat=True),
                         ["2026-03-09", HOLIDAY, "2026-03-11", "2026-03-13"])
        self.assertEqual(sessions(self.cal, feed, "2026-03-21", None, compat=True), [])


if __name__ == "__main__":
    unittest.main()
