"""The engine's session clock: by default the NSE calendar's trading days, stopping on one with no benchmark row; with
compat=True the benchmark's own dates, as backtest/replay.py simulate picks them today."""

import json
import tempfile
import unittest
from pathlib import Path

from app.market.tradingcal import Calendar
from backtest.engine.clock import sessions
from backtest.engine.feed import Feed
from backtest.pit import PitData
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
    return Calendar(path)


def make_feed(bench_days: list[str]) -> Feed:
    return Feed.from_pit(PitData({"AAA": bars("AAA", DAYS)}, bars("^NSEI", bench_days, 10000.0), {"LargeCap": ["AAA"]}))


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

    def test_missing_bench_row_stops_the_run_naming_the_date(self):
        missing = "2026-03-12"
        feed = make_feed([d for d in calendar_days() if d != missing])
        with self.assertRaisesRegex(ValueError, f"^no benchmark row for {missing}$"):
            sessions(self.cal, feed, DAYS[0], None, compat=False)
        with self.assertRaisesRegex(ValueError, f"^no benchmark row for {missing}$"):
            sessions(self.cal, feed, "2026-03-11", "2026-03-13", compat=False)
        self.assertEqual(sessions(self.cal, feed, DAYS[0], "2026-03-11", compat=False),
                         [d for d in calendar_days() if d <= "2026-03-11"])  # a range that stops before the gap runs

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
        """compat=True is replay.simulate's choice: the benchmark's dates d with start <= d <= end, the end None meaning all;
        a calendar day with no bench row is skipped and a bench row on a holiday is a session."""
        bench = [d for d in calendar_days() if d != "2026-03-12"] + [HOLIDAY]
        feed = make_feed(sorted(bench))
        self.assertEqual(sessions(self.cal, feed, DAYS[0], None, compat=True), sorted(bench))
        self.assertEqual(sessions(self.cal, feed, "2026-03-09", "2026-03-13", compat=True),
                         ["2026-03-09", HOLIDAY, "2026-03-11", "2026-03-13"])
        self.assertEqual(sessions(self.cal, feed, "2026-03-21", None, compat=True), [])


if __name__ == "__main__":
    unittest.main()
