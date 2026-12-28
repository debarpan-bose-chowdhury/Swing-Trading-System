"""Trading calendar: ported from tests/app (tradingcal cases), plus IST cut-off, UTC input and sessions_between."""

import unittest
from datetime import UTC, date, datetime, timedelta

import pandas as pd

from marketdata.core.calendar import IST, Calendar, rebalance_dates

NOW = datetime(2026, 9, 29, 21, 14, tzinfo=IST)  # Tuesday, after the 20:00 session cut-off


def cal(holidays=(), special=()) -> Calendar:
    return Calendar({**dict.fromkeys(holidays, "holiday"), **dict.fromkeys(special, "special")})


class CalendarTests(unittest.TestCase):
    def test_weekend_holiday_special(self):
        c = cal(holidays=["2026-09-28"], special=["2026-10-03"])
        self.assertTrue(c.is_trading_day("2026-09-29"))
        self.assertFalse(c.is_trading_day("2026-09-27"))
        self.assertFalse(c.is_trading_day("2026-09-28"))
        self.assertTrue(c.is_trading_day("2026-10-03"))

    def test_a_special_session_day_is_named(self):
        """The portfolio's sync keeps such a day open until its last run (a Muhurat session is in the evening)."""
        c = cal(holidays=["2026-11-09"], special=["2026-11-08", "2026-10-03"])
        self.assertTrue(c.is_special_day("2026-11-08") and c.is_special_day(date(2026, 10, 3)))
        self.assertFalse(c.is_special_day("2026-11-09") or c.is_special_day("2026-09-29"))

    def test_days_range(self):
        days = cal().days(date(2026, 9, 25), date(2026, 9, 29))
        self.assertEqual([d.isoformat() for d in days], ["2026-09-25", "2026-09-28", "2026-09-29"])

    def test_final_session_today_after_cutoff(self):
        self.assertEqual(cal().last_final_session(NOW, "20:00"), date(2026, 9, 29))

    def test_final_session_today_before_cutoff_uses_previous_day(self):
        early = datetime(2026, 9, 29, 19, 59, tzinfo=IST)
        self.assertEqual(cal().last_final_session(early, "20:00"), date(2026, 9, 28))

    def test_final_session_skips_weekend_and_holiday(self):
        monday_morning = datetime(2026, 9, 28, 9, 0, tzinfo=IST)
        self.assertEqual(cal(holidays=["2026-09-25"]).last_final_session(monday_morning, "20:00"), date(2026, 9, 24))

    def test_final_session_on_holiday_evening(self):
        self.assertEqual(cal(holidays=["2026-09-29"]).last_final_session(NOW, "20:00"), date(2026, 9, 28))

    def test_execution_date_skips_weekends_and_holidays(self):
        c = cal(holidays=["2026-09-28"], special=["2026-09-26"])  # Monday holiday, Saturday special session
        self.assertEqual(c.execution_date(date(2026, 9, 25)), date(2026, 9, 29))

    def test_live_date_uses_the_calendar_and_the_whole_week_on_a_weekend(self):
        c = cal(holidays=["2026-10-02"], special=["2026-10-03"])  # holiday Friday, special Saturday session
        for today in (date(2026, 10, 1), date(2026, 10, 2), date(2026, 10, 4)):
            self.assertEqual(c.live_rebalance_date(today), date(2026, 10, 1))
        c = cal(holidays=[f"2026-10-0{d}" for d in range(5, 10)])
        self.assertIsNone(c.live_rebalance_date(date(2026, 10, 7)))


class CutoffTests(unittest.TestCase):
    def test_last_final_session_before_cutoff(self):
        c = cal()  # 2026-12-12 and 13 are a Saturday and Sunday
        self.assertEqual(c.last_final_session(datetime(2026, 12, 14, 19, 59, tzinfo=IST)), date(2026, 12, 11))
        self.assertEqual(c.last_final_session(datetime(2026, 12, 14, 20, 0, tzinfo=IST)), date(2026, 12, 14))

    def test_now_in_utc_converted(self):
        now = datetime(2026, 12, 14, 14, 45, tzinfo=UTC)  # 20:15 IST
        self.assertEqual(cal().last_final_session(now), date(2026, 12, 14))

    def test_utc_just_before_ist_midnight_rolls_to_the_next_ist_day(self):
        now = datetime(2026, 12, 14, 19, 0, tzinfo=UTC)  # 00:30 IST on Tuesday 15th
        self.assertEqual(cal().last_final_session(now), date(2026, 12, 14))

    def test_naive_now_is_refused(self):
        with self.assertRaises(ValueError):
            cal().last_final_session(datetime(2026, 12, 14, 21, 0))

    def test_ist_is_fixed_five_thirty(self):
        self.assertEqual(IST.utcoffset(None), timedelta(hours=5, minutes=30))


class SpecialSessionTests(unittest.TestCase):
    def test_special_saturday_session(self):
        c = cal(special=["2026-12-12"])
        self.assertTrue(c.is_trading_day("2026-12-12"))
        self.assertEqual(c.sessions_between("2026-12-10", "2026-12-14"), ["2026-12-11", "2026-12-12", "2026-12-14"])
        self.assertEqual(c.last_final_session(datetime(2026, 12, 13, 12, 0, tzinfo=IST)), date(2026, 12, 12))

    def test_sessions_between_is_exclusive_then_inclusive(self):
        c = cal(holidays=["2026-12-09"])
        self.assertEqual(c.sessions_between("2026-12-07", "2026-12-10"), ["2026-12-08", "2026-12-10"])
        self.assertEqual(c.sessions_between("2026-12-10", "2026-12-10"), [])
        self.assertEqual(c.sessions_between("2026-12-11", "2026-12-10"), [])

    def test_add_sessions_skips_holidays_and_weekends(self):
        """Moved from the Engine's trading-day helpers: next_trading_day is add_sessions(day, 1), trading_days_between is
        len(sessions_between)."""
        c = cal(holidays=["2026-10-02"])
        self.assertEqual(c.add_sessions(date(2026, 10, 1), 1), date(2026, 10, 5))  # 2 Oct holiday, then the weekend
        self.assertEqual(c.add_sessions(date(2026, 9, 24), 10), date(2026, 10, 9))
        self.assertEqual(c.add_sessions(date(2026, 9, 24), 0), date(2026, 9, 24))
        self.assertEqual(len(c.sessions_between("2026-09-21", "2026-09-25")), 4)

    def test_sessions_between_refuses_an_empty_store(self):
        with self.assertRaisesRegex(ValueError, "run backfill first"):
            Calendar({}).sessions_between(None, "2026-12-10")

    def test_bad_status_message_counts_and_samples(self):
        days = {f"2026-01-{n:02d}": "closed" for n in range(1, 31)}
        with self.assertRaisesRegex(ValueError, "30 bad entries") as caught:
            Calendar(days)
        self.assertLess(len(str(caught.exception)), 200)

    def test_listed_trading_day_is_open_and_unknown_status_refused(self):
        c = Calendar({"2026-12-08": "trading", "2026-12-09": "holiday"})
        self.assertTrue(c.is_trading_day(date(2026, 12, 8)))
        self.assertFalse(c.is_trading_day(date(2026, 12, 9)))
        with self.assertRaises(ValueError):
            Calendar({"2026-12-08": "closed"})


class RebalanceDateTests(unittest.TestCase):
    def test_last_weekday_row_of_each_iso_week(self):
        idx = pd.DatetimeIndex(["2026-09-28", "2026-09-29", "2026-10-01", "2026-10-05", "2026-10-06"])  # Fri 10-02 holiday
        self.assertEqual([d.date().isoformat() for d in rebalance_dates(idx)], ["2026-10-01", "2026-10-06"])

    def test_weekend_sessions_are_ignored(self):
        idx = pd.DatetimeIndex(["2026-11-02", "2026-11-06", "2026-11-08"])  # Sunday Muhurat session
        self.assertEqual([d.date().isoformat() for d in rebalance_dates(idx)], ["2026-11-06"])

    def test_year_boundary_week_is_one_week(self):
        idx = pd.DatetimeIndex(["2025-12-29", "2025-12-31", "2026-01-01", "2026-01-02"])  # ISO week 1 of 2026
        self.assertEqual([d.date().isoformat() for d in rebalance_dates(idx)], ["2026-01-02"])


class ScheduleTests(unittest.TestCase):
    c = cal(holidays=["2026-05-01", "2026-12-25"])

    def test_weekly_is_every_week_and_monthly_the_last_week_of_the_month(self):
        self.assertTrue(self.c.scheduled("2026-10-23", "weekly"))
        self.assertFalse(self.c.scheduled("2026-10-23", "monthly"))
        self.assertTrue(self.c.scheduled("2026-10-30", "monthly"))
        self.assertFalse(self.c.scheduled("2026-12-18", "monthly"))
        self.assertTrue(self.c.scheduled(date(2026, 12, 24), "monthly"))  # a Thursday before the 25 Dec holiday; the next is 1 Jan 2027
        self.assertFalse(self.c.scheduled("2026-04-24", "monthly"))  # 1 May is a holiday, so Thursday 30 Apr is April's last
        self.assertTrue(self.c.scheduled("2026-04-30", "monthly"))

    def test_monthly_is_once_a_month_the_months_last_rebalance_date(self):
        """B-2 (refactor-layers e994b36): a holiday moves a week's rebalance date off Friday, and the old rule (the date a week later
        falls in the next month) gave some months none and some two."""
        mondays = [date(2026, 1, 5).toordinal() + 7 * i for i in range(52)]
        months: dict[int, list[date]] = {}
        for d in (self.c.live_rebalance_date(date.fromordinal(o)) for o in mondays):
            if d and d.year == 2026:
                months.setdefault(d.month, []).append(d)
        self.assertEqual(len(months), 12)
        self.assertEqual({m: [d for d in ds if self.c.scheduled(d, "monthly")] for m, ds in months.items()}, {m: [ds[-1]] for m, ds in months.items()})


if __name__ == "__main__":
    unittest.main()
