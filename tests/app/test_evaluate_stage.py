"""The Engine's evaluate stage (app/services/evaluate.py): the NAV rows checked, the position rows written, and on the week's last
session the Evaluator's statistics and tax estimate written to ENGINE_HOME/reports."""

import argparse
import json
import shutil
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

import numpy as np
import pandas as pd

from app.cli import Gate
from app.core.clock import IST
from app.services import evaluate
from app.services.common import Report, write_status
from marketdata.errors import Busy
from portfolio.core.events import Event
from portfolio.core.ports import RunRecord
from portfolio.store import sqlite as pstore
from tests.app.daily_helpers import DailyEnv, settings
from tests.app.live_helpers import FRIDAY, LOG, THURSDAY, Env
from tests.app.store_helpers import status_sessions


class PositionRowTests(Env):
    def test_positions_rows_value_day_pl_and_drawdown_from_the_high(self):
        self.price("XYZ", closes=[100.0] * 397 + [120.0, 110.0, 108.0])
        held = [{"ticker": "XYZ", "qty": 10, "trackStart": self.days[-3], "avgCostInr": 100.0}]
        from app.adapters.market import history
        row, = evaluate.positions_rows(FRIDAY, held, self.md, history)
        self.assertEqual((row["value"], row["day_pl"], row["close"]), (1080.0, -20.0, 108.0))
        self.assertAlmostEqual(row["drawdown"], 108 / 120 - 1, places=5)
        self.assertEqual(evaluate.positions_rows(FRIDAY, [{**held[0], "ticker": "NONE"}], self.md, history), [])


class EvaluateStageTests(DailyEnv):
    """After a daily run on the Strategy SDK (tests.app.daily_helpers' tester, holding XYZ and picking it again)."""

    def setUp(self):
        super().setUp()
        self.now = datetime(2026, 9, 25, 22, 30, tzinfo=IST)
        self.buckets(SmallCap=["XYZ"])
        self.price("XYZ")
        self.book([("XYZ", 40, 200.0, "2026-01-05")])
        self.surveillance()
        self.assertEqual(self.run_risk().status(), "ok")
        self.nav_history()

    def nav_history(self, n=70):
        """Pad the record's NAV histories with earlier days so the statistics have something to chew on."""
        (self.risk / "nav").mkdir(parents=True, exist_ok=True)
        for name in ("actual", "shadow"):
            path = self.risk / "nav" / f"nav_{name}.csv"
            days = [d.date().isoformat() for d in pd.bdate_range(end="2026-09-24", periods=n)]
            rng = np.random.default_rng(7)
            twr = np.cumprod(1 + rng.normal(0.001, 0.01, n))
            old = pd.DataFrame(
                {
                    "date": days,
                    "positions_value": 10000.0,
                    "cash": 690000.0,
                    "nav": 700000 * twr,
                    "flow": 0.0,
                    "twr_index": twr,
                    "bench_close": 20000 * np.cumprod(1 + rng.normal(0.0005, 0.01, n)),
                    "active_regime": ["BULL"] * 40 + ["BEAR"] * (n - 40),
                    "rung": 0,
                }
            )
            old.to_csv(path, index=False)
        self.mark_nav_history()  # the rows become the record's Valued events

    def go(self, now=None, force=False):
        report = Report("evaluate")
        evaluate.run(self.cfg, now or self.now, LOG, report, argparse.Namespace(force=force), self.md)
        return report

    def test_writes_position_rows_and_friday_statistics_and_tax(self):
        report = self.go()
        self.assertEqual(report.status(), "ok")
        pos = pd.read_csv(self.risk / "nav/positions_daily.csv")
        self.assertEqual((list(pos.date), list(pos.ticker)), ([FRIDAY], ["XYZ"]))
        stats = json.loads((self.risk / "reports/stats_2026-09-25.json").read_text())
        self.assertEqual(set(stats), {"asOf", "benchmark", "riskFreeRatePct", "windows", "perSymbol", "trades", "rules"})
        self.assertIn("inception", stats["windows"])
        self.assertIn("fy:2026-27", stats["windows"])
        self.assertEqual(stats["benchmark"], "NIFTY 50")  # the Evaluator's, compared on its total return index
        self.assertTrue((self.risk / "reports/tax_2026-27.json").exists())
        self.assertEqual(report.block["statsFile"], "reports/stats_2026-09-25.json")

    def test_statistics_only_on_the_weeks_last_session(self):
        shutil.rmtree(self.strategy_home() / "_state")  # setUp ran Friday: a run of Thursday after it would start from later memory
        self.set_day(THURSDAY)
        self.price("XYZ", days=self.days_to(THURSDAY))
        self.surveillance(day=THURSDAY)
        self.assertEqual(self.run_risk(datetime(2026, 9, 24, 21, 45, tzinfo=IST)).status(), "ok")
        self.nav_history()
        report = self.go(datetime(2026, 9, 24, 22, 30, tzinfo=IST))
        self.assertEqual(report.status(), "ok")
        # the live run writes the day's HTML page into reports/; the statistics and tax files come only on the week's last session
        self.assertEqual(sorted(p.name for p in (self.risk / "reports").glob("*.json")), [])
        self.assertTrue(all(p.name.startswith("report_") and p.suffix == ".html" for p in (self.risk / "reports").iterdir()))

    def test_rerun_for_the_same_asof_is_a_no_op_and_positions_are_not_duplicated(self):
        self.go()
        write_status(self.cfg, self.go(force=True), self.now)
        self.assertEqual(len(pd.read_csv(self.risk / "nav/positions_daily.csv")), 1)
        self.assertTrue(self.go().quiet)

    def test_a_day_whose_strategy_check_failed_is_evaluated_and_named(self):
        """The run writes the day with status check_failed (no strategy orders, positions valued): the evaluation takes it."""
        self.account(values={"values/tester_daily.json": settings(fail=True)})
        self.assertEqual(self.run_risk(force=True).status(), "partial")
        self.assertEqual(json.loads((self.risk / "signals/signals_2026-09-25.json").read_text())["status"], "check_failed")
        report = self.go()
        self.assertEqual(report.status(), "ok", report.error)
        self.assertEqual(list(pd.read_csv(self.risk / "nav/positions_daily.csv").ticker), ["XYZ"])
        self.assertIn("The live strategy's check failed on 2026-09-25 (SECTION_ERROR): no strategy orders that day", report.lines)

    def test_waits_until_run_has_written_signals(self):
        (self.risk / "signals/signals_2026-09-25.json").unlink()
        with self.assertRaises(Gate):
            self.go()

    def test_final_attempt_without_run_signals_is_a_failed_evaluation(self):
        (self.risk / "signals/signals_2026-09-25.json").unlink()
        report = self.go(datetime(2026, 9, 28, 7, 45, tzinfo=IST))
        self.assertEqual(report.status(), "failed")
        self.assertIn("no NAV rows", report.error)

    def test_an_update_still_running_is_a_gate_and_on_the_final_attempt_a_failed_evaluation(self):
        """Position rows read the store's prices: never while a market data update or backfill is writing it (review C1)."""
        self.running = self.now - timedelta(minutes=10)
        self.changed()
        with self.assertRaisesRegex(Gate, "a market data update or backfill is still running"):
            self.go()
        self.assertFalse((self.risk / "nav/positions_daily.csv").exists())
        final = datetime(2026, 9, 28, 7, 45, tzinfo=IST)
        self.running = final - timedelta(minutes=10)
        self.changed()
        self.assertIn("a market data update or backfill is still running", self.go(final).error)

    def test_the_running_check_reads_the_status_in_the_snapshot_of_the_position_rows(self):
        """No update can start between the "no run in progress" check and the position rows' reads: one reading() session (review 2
        I-B)."""
        with status_sessions(self.md) as seen:
            self.assertEqual(self.go().status(), "ok")
        self.assertTrue(seen and all(seen), seen)

    def test_a_store_held_by_the_update_is_a_gate_and_on_the_final_attempt_a_failed_evaluation(self):
        """Busy reading the positions' prices goes through the final-attempt rule (review I5)."""
        with patch.object(type(self.md), "reading", side_effect=Busy("held")):
            with self.assertRaisesRegex(Gate, "the market data update is still writing the store"):
                self.go()
            report = self.go(datetime(2026, 9, 28, 7, 45, tzinfo=IST))
        self.assertEqual(report.status(), "failed")
        self.assertIn("the market data update is still writing the store", report.error)

    def test_a_missing_nav_row_fails_the_evaluation(self):
        with pstore.SqliteStore.open(self.home) as store:
            key = next(e.key for _, e in store.events("shadow") if e.kind == "Valued" and e.day == FRIDAY)
            store.append([Event("shadow", "strategy", FRIDAY, "Reverse", "REV-test", {"keys": [key]}, "MANUAL")],
                         RunRecord("test-reverse", "risk", FRIDAY, FRIDAY, "ok", {"day": FRIDAY}))
        report = self.go()
        self.assertEqual(report.status(), "failed")
        self.assertIn("missing in: shadow", report.error)

    def test_evaluate_never_touches_signals_or_state(self):
        before = {p: p.read_bytes() for folder in (self.risk / "signals", self.strategy_home() / "_state") for p in folder.iterdir()}
        self.go()
        after = {p: p.read_bytes() for p in before}
        self.assertEqual(before, after)

    def test_positions_near_12_months_are_listed_in_the_digest(self):
        self.book([("XYZ", 40, 200.0, "2025-10-10")])  # anniversary 2026-10-10: 15 days after Friday
        (self.risk / "signals/signals_2026-09-25.json").write_text(
            json.dumps(
                {
                    **json.loads((self.risk / "signals/signals_2026-09-25.json").read_text()),
                    "positions": [{"ticker": "XYZ", "bucket": "SmallCap", "qty": 40, "avgCostInr": 200.0, "closeInr": 250.0, "trackStart": "2025-10-10"}],
                }
            )
        )
        report = self.go()
        self.assertTrue(any("Near 12 months: XYZ (15 days, 25%)" in line for line in report.lines))

    def test_the_benchmark_is_the_stored_total_return_index(self):
        """The weekly stats compare against the Evaluator's benchmark TRI as the store has it through the day (Deba, 28 Dec 2026),
        not the price index the NAV row records."""
        days = [d.date().isoformat() for d in pd.bdate_range(end=FRIDAY, periods=80)]
        tri = pd.Series(30000 * np.cumprod(np.full(80, 1.001)), index=days)
        with patch.object(evaluate.market, "tri", return_value=tri) as read:
            self.go()
        self.assertEqual(read.call_args.args[1:], ("NIFTY 50", FRIDAY))
        bench = json.loads((self.risk / "reports/stats_2026-09-25.json").read_text())["windows"]["inception"]["benchmark"]
        self.assertGreater(bench["totalReturn"], 0)
        self.assertLessEqual(bench["volatility"], 1e-6)  # a steady TRI: the price index's noise is not what was compared

    def test_no_tri_in_the_store_is_named_in_the_digest(self):
        with patch.object(evaluate.market, "tri", return_value=pd.Series(dtype=float)):
            report = self.go()
        self.assertEqual(report.status(), "ok")
        self.assertTrue(any("No NIFTY 50 total return index in the store" in line for line in report.lines))

    def test_tax_estimate_reads_the_records_lot_pieces(self):
        from portfolio.core.events import Event
        from portfolio.core.ports import RunRecord
        from portfolio.store.sqlite import SqliteStore

        buy = {"ticker": "A", "qty": 1000, "price": 100.0, "charges": 5.0, "cashDelta": -100005.0}
        sell = {"ticker": "A", "qty": 1000, "price": 200.0, "charges": 5.0, "cashDelta": 199995.0}
        trades = [Event("live", "strategy", "2026-04-10", "Buy", "TB", buy, "FILL"), Event("live", "strategy", "2026-05-10", "Sell", "TS", sell, "FILL")]
        with SqliteStore.open(self.home) as store:
            store.append(trades, RunRecord("trades", "test", "t", "t", "ok", {}))
        self.go()
        tax_file = json.loads((self.risk / "reports/tax_2026-27.json").read_text())
        self.assertAlmostEqual(tax_file["netShortTermGainInr"], 99990.0 + 0.001 * 300000)  # STT is not deducted
        near = json.loads((self.risk / "reports/tax_2026-27.json").read_text())["nearTwelveMonth"]
        self.assertEqual(near, [])


class WeekEnds(unittest.TestCase):
    """The weekly stats run on the week's last trading session (Deba, 28 Dec 2026): a Friday holiday moves it to the Thursday."""

    class Cal:
        def __init__(self, holidays=()):
            self.holidays = set(holidays)

        def add_sessions(self, day, n):
            while n:
                day += timedelta(1)
                n -= day.weekday() < 5 and day.isoformat() not in self.holidays
            return day

    def test_the_last_session_of_each_week(self):
        cal = self.Cal()
        self.assertTrue(evaluate.week_ends(cal, date(2026, 9, 25)))  # a Friday
        self.assertFalse(evaluate.week_ends(cal, date(2026, 9, 24)))
        holiday = self.Cal({"2026-10-02"})  # Gandhi Jayanti, a Friday
        self.assertTrue(evaluate.week_ends(holiday, date(2026, 10, 1)))
        self.assertFalse(evaluate.week_ends(holiday, date(2026, 9, 30)))


if __name__ == "__main__":
    unittest.main()
