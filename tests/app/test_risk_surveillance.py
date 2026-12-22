"""NSE surveillance: the store's lists as the rules read them, entry/exit rules, stale lists and gaps, the stage and the probe (NSE always
faked)."""

import argparse
import contextlib
import io
import json
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import pandas as pd

from app.risk import common, probe, surveillance
from app.risk.common import Gate, Report
from app.shared.clock import IST
from app.strategy.live_rules import surveil
from tests.app.risk_helpers import FRIDAY, LOG, THURSDAY, Env
from tests.app.store_helpers import status_sessions

ROWS = pd.DataFrame([("ASM", "XYZ", "2"), ("ASM", "ABC", "1"), ("GSM", "QRS", "3"), ("T2T", "LMN", "BE"), ("T2T", "ZZZ", "BZ"), ("BAND", "BND", "5"),
                     ("BAND", "WIDE", "20")], columns=["list", "symbol", "stage"])  # fmt: skip


class ListTests(unittest.TestCase):
    def test_one_days_stored_rows_as_the_rules_read_them(self):
        d = surveillance.lists(ROWS, "2026-09-25")
        self.assertEqual(d["asOf"], "2026-09-25")
        self.assertEqual(d["asm"], {"LT": {"XYZ": 2, "ABC": 1}, "ST": {}})  # the store keeps no ASM term
        self.assertEqual(d["gsm"], {"QRS": 3})
        self.assertEqual(d["t2t"], ["LMN", "ZZZ"])
        self.assertEqual(d["bandPct"], {"BND": 5.0, "WIDE": 20.0})
        self.assertEqual(surveil.counts(d), {"asm": 2, "gsm": 1, "t2t": 2, "bands": 2})

    def test_a_list_without_rows_that_day_is_empty(self):
        d = surveillance.lists(ROWS[ROWS.list == "BAND"], "2026-09-25")
        self.assertEqual((d["asm"], d["gsm"], d["t2t"]), ({"LT": {}, "ST": {}}, {}, []))


class RuleTests(Env):
    def setUp(self):
        super().setUp()
        self.s = surveillance.lists(ROWS, self.asof)

    def test_entry_blocks(self):
        for t in ("XYZ", "ABC", "QRS", "LMN", "BND"):  # ASM stage 2, ASM stage 1, GSM, T2T, band 5%
            self.assertTrue(surveil.entry_block(self.s, t, self.cfg), t)
        self.assertFalse(surveil.entry_block(self.s, "WIDE", self.cfg))
        self.assertFalse(surveil.entry_block(self.s, "FINE", self.cfg))
        self.assertFalse(surveil.entry_block(surveillance.lists(pd.DataFrame([("ASM", "ZERO", "0")], columns=ROWS.columns), self.asof), "ZERO",
                                             self.cfg))  # an ASM row without a readable stage stores 0: not a block  # fmt: skip

    def test_exits_only_on_gsm_or_t2t(self):
        self.assertEqual(surveil.exit_flag(self.s, "QRS", self.cfg), "GSM")
        self.assertEqual(surveil.exit_flag(self.s, "LMN", self.cfg), "T2T")
        for t in ("XYZ", "ABC", "BND", "FINE"):  # ASM and tight bands only warn
            self.assertIsNone(surveil.exit_flag(self.s, t, self.cfg), t)
        self.assertIsNone(surveil.exit_flag(None, "QRS", self.cfg))

    def test_exit_on_follows_config(self):
        self.cfg["surveillance"]["exitOn"] = ["GSM"]
        self.assertIsNone(surveil.exit_flag(self.s, "LMN", self.cfg))

    def test_warnings_for_held_names(self):
        self.assertEqual(surveil.warn_flags(self.s, "XYZ", self.cfg), ["ASM:XYZ"])
        self.assertEqual(surveil.warn_flags(self.s, "BND", self.cfg), ["TIGHT_BAND:BND"])
        self.assertEqual(surveil.warn_flags(None, "XYZ", self.cfg), [])


class LoadTests(Env):
    def load(self):
        return surveillance.load(self.md, self.cfg, self.context().cal, self.asof)

    def test_todays_lists_serve_entries_and_exits(self):
        self.surveillance(gsm=["QRS"])
        s = self.load()
        self.assertEqual((s["status"], s["entries"], s["asOf"], s["gaps"]), ("ok", True, self.asof, []))
        self.assertEqual(s["exits"]["gsm"], {"QRS": 1})

    def test_missing_lists_block_entries_and_have_no_exits(self):
        s = self.load()
        self.assertEqual((s["status"], s["entries"], s["exits"]), ("missing", False, None))

    def test_lists_up_to_3_trading_days_old_still_serve_exits_but_not_entries(self):
        self.surveillance(day="2026-09-22")  # Tue; asOf Fri = 3 trading days later
        s = self.load()
        self.assertEqual((s["status"], s["entries"], s["asOf"]), ("stale", False, "2026-09-22"))
        self.assertIsNotNone(s["exits"])

    def test_lists_older_than_3_trading_days_are_not_used_for_exits(self):
        self.surveillance(day="2026-09-21")  # Mon: 4 trading days
        self.assertIsNone(self.load()["exits"])

    def test_a_gap_on_asof_blocks_entries_and_the_last_known_lists_serve_exits(self):
        self.surveillance(day=THURSDAY, gsm=["QRS"])
        self.surv_gaps = ["2026-09-23", FRIDAY]  # NSE no longer serves Friday's lists
        self.changed()
        s = self.load()
        self.assertEqual((s["status"], s["entries"], s["asOf"], s["gaps"]), ("stale", False, THURSDAY, ["2026-09-23", FRIDAY]))
        self.assertEqual(s["exits"]["gsm"], {"QRS": 1})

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
            common.write_status(self.cfg, report, now or self.now)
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


class ProbeTests(unittest.TestCase):
    def test_describe_json_csv_and_html(self):
        self.assertIn("columns: symbol, stage", "\n".join(probe.describe("gsm", json.dumps({"data": [{"symbol": "A", "stage": 1}]}).encode())))
        self.assertIn("CSV columns: Symbol, Stage", "\n".join(probe.describe("asm", b"Symbol, Stage\nA,1\n")))
        html = b'<a href="/files/asm_list.csv">x</a><script>load("/api/gsm.json")</script>'
        out = "\n".join(probe.describe("gsm", html))
        self.assertIn("/files/asm_list.csv", out)
        self.assertIn("/api/gsm.json", out)

    def test_probe_prints_findings_and_never_cookies(self):
        class Client:
            def __init__(self, *a, **k):
                pass

            def get(self, url):
                if "gsm" in url.lower():
                    raise OSError("blocked")
                return b"Symbol,Stage\nA,1\n"

        out = io.StringIO()
        with patch.object(probe, "NseClient", Client), contextlib.redirect_stdout(out):
            code = probe.run(["--check-nse", "--url", "https://x.test/extra.csv"])
        text = out.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("asm: CSV columns: Symbol, Stage", text)
        self.assertIn("gsm: failed", text)
        self.assertIn("url1: CSV columns", text)
        self.assertNotIn("cookie", text.lower())

    def test_probe_stops_when_the_home_page_is_unreachable(self):
        class Down:
            def __init__(self, *a, **k):
                pass

            def get(self, url):
                raise OSError("blocked")

        out = io.StringIO()
        with patch.object(probe, "NseClient", Down), contextlib.redirect_stdout(out):
            self.assertEqual(probe.run(["--check-nse"]), 1)
        self.assertIn("not reachable", out.getvalue())

    def test_describe_unparseable_json_falls_back_to_a_csv_header(self):
        self.assertIn("CSV columns", "\n".join(probe.describe("x", b"{not json")))

    def test_probe_check_flag(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(probe.run(["--check-nse", "--check"]), 0)
        self.assertIn("probe: check ok", out.getvalue())


if __name__ == "__main__":
    unittest.main()
