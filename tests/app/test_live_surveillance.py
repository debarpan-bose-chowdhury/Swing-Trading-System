"""NSE surveillance: the store's lists as the rules read them, entry/exit rules, stale lists and gaps, and the stage."""

import argparse
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import pandas as pd

from app.adapters import market
from app.cli import Gate
from app.core.clock import IST
from app.services import surveillance
from app.services.common import Report, write_status
from marketdata.api import surveillance_lists
from tests.app.live_helpers import FRIDAY, LOG, THURSDAY, Env
from tests.app.store_helpers import status_sessions

ROWS = pd.DataFrame([("ASM", "XYZ", "2"), ("ASM", "ABC", "1"), ("GSM", "QRS", "3"), ("T2T", "LMN", "BE"), ("T2T", "ZZZ", "BZ"), ("BAND", "BND", "5"),
                     ("BAND", "WIDE", "20")], columns=["list", "symbol", "stage"])  # fmt: skip


class ListTests(unittest.TestCase):
    def test_counts_of_one_days_lists(self):
        """The lists as marketdata.api.surveillance_lists reads them (tests/marketdata/test_surveillance_lists.py), counted for the digest."""
        self.assertEqual(surveillance.counts(surveillance_lists(ROWS, "2026-09-25")), {"asm": 2, "gsm": 1, "t2t": 2, "bands": 2})


class LoadTests(Env):
    def load(self):
        return surveillance.load(self.md, self.cfg, market.calendar(self.md), self.asof)

    def test_todays_lists_serve_entries_and_exits(self):
        self.surveillance(gsm=["QRS"])
        s = self.load()
        self.assertEqual((s["status"], s["entries"], s["asOf"], s["gaps"]), ("ok", True, self.asof, []))
        self.assertEqual(s["exits"]["gsm"], {"QRS": 1})

    def test_missing_lists_block_entries_and_have_no_exits(self):
        s = self.load()
        self.assertEqual((s["status"], s["entries"], s["exits"]), ("missing", False, None))

    def test_older_lists_are_stale_and_serve_no_warnings(self):
        """A list's age is the risk manager's to judge (account.json surveillance.maxListAgeDays); the strategy warns on today's only."""
        self.surveillance(day="2026-09-22")  # Tue; asOf Fri
        s = self.load()
        self.assertEqual((s["status"], s["entries"], s["asOf"], s["exits"]), ("stale", False, "2026-09-22", None))

    def test_a_gap_on_asof_is_stale_and_names_the_gaps(self):
        self.surveillance(day=THURSDAY, gsm=["QRS"])
        self.surv_gaps = ["2026-09-23", FRIDAY]  # NSE no longer serves Friday's lists
        self.changed()
        s = self.load()
        self.assertEqual((s["status"], s["entries"], s["asOf"], s["gaps"]), ("stale", False, THURSDAY, ["2026-09-23", FRIDAY]))
        self.assertEqual(s["data"]["gsm"], {"QRS": 1})

    def test_only_the_newest_days_rows_count_and_later_days_are_ignored(self):
        self.surveillance(day="2026-09-22", gsm=["OLDGSM"], t2t=["OLDT2T"])
        self.surveillance(day=THURSDAY, gsm=["QRS"])  # OLDT2T left the T2T list on Thursday
        self.surveillance(day="2026-09-28", gsm=["LATER"])
        s = self.load()
        self.assertEqual((s["asOf"], s["data"]["gsm"], s["data"]["t2t"]), (THURSDAY, {"QRS": 1}, []))


class StageTests(Env):
    def setUp(self):
        super().setUp()
        self.now = datetime(2026, 9, 25, 21, 15, tzinfo=IST)

    def go(self, force=False, now=None):
        report = Report("surveillance")
        surveillance.run(self.cfg, now or self.now, LOG, report, argparse.Namespace(force=force), self.md)
        if not report.quiet:
            write_status(self.cfg, report, now or self.now)
        return report

    def test_reports_the_days_counts_from_the_store_and_downloads_nothing(self):
        self.surveillance(gsm=["QRS"], t2t=["LMN"], asm={"XYZ": 2}, bands={"XYZ": 5.0})
        with patch("socket.socket", side_effect=AssertionError("no network")):
            report = self.go()
        self.assertEqual(report.status(), "ok")
        self.assertIn("Counts: asm 1, gsm 1, t2t 1, bands 1", report.lines)
        self.assertFalse((self.risk / "surveillance").exists())  # no raw or normalised files any more

    def test_lists_not_in_the_store_yet_are_a_gate_retried_later(self):
        self.surveillance(day=THURSDAY)
        with self.assertRaisesRegex(Gate, f"no surveillance lists for {FRIDAY} yet \\(newest {THURSDAY}\\)"):
            self.go()
        self.surveillance()
        self.assertEqual(self.go().status(), "ok")

    def test_an_update_still_running_is_a_gate(self):
        """The store is read only once no market data update or backfill is writing it (review C1)."""
        self.surveillance()
        self.running = self.now - timedelta(minutes=10)
        self.changed()
        with self.assertRaisesRegex(Gate, "a market data update or backfill is still running"):
            self.go()
        self.running = None
        self.changed()
        self.assertEqual(self.go().status(), "ok")

    def test_the_running_check_reads_the_status_in_the_snapshot_of_the_lists(self):
        """The "no run in progress" check and the lists' reads share one reading() session (review 2 I-B, for uniformity)."""
        self.surveillance()
        with status_sessions(self.md) as seen:
            self.assertEqual(self.go().status(), "ok")
        self.assertTrue(seen and all(seen), seen)

    def test_a_gap_is_named_in_the_gate(self):
        self.surveillance(day=THURSDAY)
        self.surv_gaps = [FRIDAY]
        self.changed()
        with self.assertRaisesRegex(Gate, f"NSE no longer serves {FRIDAY}"):
            self.go()

    def test_reported_lists_make_later_attempts_a_no_op(self):
        self.surveillance()
        self.go()
        self.assertTrue(self.go().quiet)
        self.assertFalse(self.go(force=True).quiet)

    def test_non_trading_day_is_skipped(self):
        self.assertTrue(self.go(now=datetime(2026, 9, 26, 21, 15, tzinfo=IST)).quiet)  # Saturday
        self.set_calendar(["2026-09-25"])
        self.assertTrue(self.go().quiet)  # holiday


if __name__ == "__main__":
    unittest.main()
