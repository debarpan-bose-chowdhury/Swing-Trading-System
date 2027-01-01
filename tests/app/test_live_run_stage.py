"""The daily run end to end (app.services.run on the Strategy SDK, with tests.app.daily_helpers' tester): gate conditions, idempotence,
--force, the status file, the files written, the strategy's memory, housekeeping and the digest."""

import argparse
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from app.adapters import record
from app.cli import Gate
from app.core.clock import IST
from app.services import run
from app.services.common import Report, write_status
from marketdata.errors import Busy
from portfolio.api import Event, RunRecord, open_portfolio
from risk.store.sqlite import RiskStore
from tests.app.daily_helpers import DailyEnv, settings
from tests.app.live_helpers import FRIDAY, LOG, NOW, THURSDAY, bars
from tests.app.store_helpers import status_sessions

SATURDAY = datetime(2026, 9, 26, 10, 0, tzinfo=IST)
NOW_FRI_LATE = datetime(2026, 9, 25, 23, 0, tzinfo=IST)


class RunEnv(DailyEnv):
    """tester picks the top 2 of the SmallCap bucket by close (ABC and DEF, tied, by name) and buys them."""

    def setUp(self):
        super().setUp()
        for t in ("ABC", "DEF"):
            self.price(t)
        self.buckets(SmallCap=["ABC", "DEF", "XYZ"])
        self.surveillance()

    def ok(self, **kw):
        report = self.run_risk(**kw)
        self.assertEqual(report.status(), "ok", report.error)
        return report


class GateTests(RunEnv):
    def gate(self, **kw):
        with self.assertRaises(Gate) as cm:
            self.run_risk(**kw)
        return str(cm.exception)

    def test_happy_path_writes_everything(self):
        report = self.ok()
        self.assertEqual(report.block["signals"], 2)
        for f in ("signals/signals_2026-09-25.json", "shadow/signals/signals_2026-09-25.json", "backup/2026-09-25/strategy_state/live.json",
                  "backup/2026-09-25/strategy_state/shadow.json"):
            self.assertTrue((self.risk / f).exists(), f)
        self.assertFalse((self.risk / "state").exists())  # the strategy's memory is the SDK's (STRATEGY_HOME/_state), the cap the risk manager's
        self.assertEqual((self.memory()["day"], self.memory()["after"], self.memory("shadow")["after"]), (FRIDAY, {"runs": 1}, {"runs": 1}))
        with record.open_record(record.SHADOW) as shadow_record:
            self.assertEqual(shadow_record.book().cash, 700000.0)  # the shadow starts as a copy of the actual account
        self.assertEqual((len(self.nav_rows()), len(self.nav_rows("shadow"))), (1, 1))  # the NAV history is the record's
        self.assertFalse((self.risk / "nav/nav_actual.csv").exists())

    def test_run_records_intents_and_valuation(self):
        self.ok()
        sig = self.signals()
        with record.open_record() as live:
            book = live.book()
        self.assertEqual(sorted((e.get("ticker"), e.get("side"), e.get("qty")) for e in book.intents.values()),
                         sorted((a["ticker"], a["side"], a["qty"]) for a in sig["actions"]))
        self.assertEqual({e.get("executionDate") for e in book.intents.values()}, {sig["executionDate"]})
        (valued,) = book.valuations.values()
        self.assertEqual((valued.day, valued.get("nav"), valued.get("twrIndex")), (FRIDAY, sig["nav"]["navInr"], sig["nav"]["twrIndex"]))
        self.assertIs(valued.get("rebalance"), True)  # the session rebalanced: the portfolio's buy window counts it
        with record.open_record(record.SHADOW) as shadow_record:
            self.assertIs(next(iter(shadow_record.book().valuations.values())).get("rebalance"), True)

    def test_forced_rerun_reverses_the_days_earlier_orders(self):
        self.ok()
        self.account(values={"values/tester_daily.json": settings(top_n=1)})
        self.run_risk(force=True)
        with record.open_record() as live:
            book = live.book()
        self.assertEqual(sorted(e.get("ticker") for e in book.intents.values()), [a["ticker"] for a in self.signals()["actions"]])
        self.assertEqual(len(book.valuations), 1)

    def test_an_old_nav_file_is_not_read_on_the_first_run(self):
        (self.risk / "nav").mkdir(parents=True)
        (self.risk / "nav/nav_actual.csv").write_text("date,positions_value,cash,nav,flow,twr_index,bench_close,active_regime,rung\n"
                                                     "2026-09-24,0,1,1,0,1.2,1,BULL,0\n", encoding="utf-8")
        report = Report("run")
        run.run(self.cfg, NOW, LOG, report, argparse.Namespace(force=False, check=False), self.md)
        self.assertEqual(self.signals()["nav"]["twrIndex"], 1.0)  # the record's history starts fresh, not at the old file's 1.2

    def test_an_old_ladder_state_without_a_nav_row_in_the_record_is_refused(self):
        """Review of the NAV move: with the old NAV file gone, an old ladder state (peak, rung, flat lock) is what would carry over."""
        (self.risk / "state").mkdir(parents=True)
        (self.risk / "state/ladder_state.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "ladder_state.json"):
            run.run(self.cfg, NOW, LOG, Report("run"), argparse.Namespace(force=False, check=False), self.md)

    def test_a_shadow_start_whose_run_then_failed_is_not_started_again(self):
        """Review of the record move, finding 1: the shadow is started once, from the record, whatever the state file says."""
        with patch.object(run.record, "record_signal", side_effect=OSError("held")), self.assertRaises(OSError):
            self.run_risk()
        self.ok()
        with record.open_record(record.SHADOW) as r:
            self.assertEqual([e.day for e in r.events() if e.key == "OPEN"], [FRIDAY])

    def test_old_shadow_state_without_a_shadow_in_the_record_is_refused_after_a_run(self):
        """Finding 3: a shadow the record does not hold never continues an old shadow's ladder state, even once the live record has
        NAV rows; with that file gone the run goes on, and the shadow's start stays the record's one OPEN."""
        self.ok()
        (self.risk / "shadow/state").mkdir(parents=True)  # the old shadow's folder: the run itself writes none
        (self.risk / "shadow/state/ladder_state.json").write_text("{}", encoding="utf-8")
        with patch.object(run.shadow, "start_day", return_value=None), self.assertRaisesRegex(ValueError, "ladder_state.json"):
            self.run_risk(force=True)
        (self.risk / "shadow/state/ladder_state.json").unlink()
        self.ok(force=True)
        with record.open_record(record.SHADOW) as r:
            self.assertEqual([e.day for e in r.events() if e.key == "OPEN"], [FRIDAY])

    def test_an_old_shadow_state_without_a_shadow_in_the_record_is_refused(self):
        """Review of Task 14, finding 3: an old shadow's ladder state would continue its peak and rung on a fresh shadow."""
        folder = self.risk / "shadow/state"
        folder.mkdir(parents=True)
        (folder / "ladder_state.json").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "ladder_state.json"):
            self.run_risk()
        self.assertFalse((self.risk / "signals").exists())

    def test_a_rerun_does_not_count_cash_recorded_for_a_later_day(self):
        """Finding 2: the run's book is the record as of asof, so a deposit dated after it waits for its own day."""
        first = self.ok() and self.signals()["nav"]
        self.flows([("2026-01-01", "OPENING", 700000), ("2026-09-26", "DEPOSIT", 50000)])
        self.run_risk(force=True)
        again = self.signals()["nav"]
        self.assertEqual((again["cashInr"], again["navInr"]), (first["cashInr"], first["navInr"]))

    def test_a_store_behind_asof_is_a_gate_naming_the_missing_sessions(self):
        for t, f in list(self.prices.items()):
            self.prices[t] = f[f.Date < FRIDAY]
        self.changed()
        self.assertIn(f"market data is missing 1 final session(s): {FRIDAY}; run python -m marketdata update", self.gate())

    def test_an_update_still_writing_the_store_is_a_gate(self):
        with patch.object(type(self.md), "status", side_effect=Busy("held")):
            self.assertIn("still writing", self.gate())
        with patch.object(type(self.md), "reading", side_effect=Busy("held")):
            self.assertIn("still writing", self.gate())

    def test_the_gate_reads_the_status_in_the_snapshot_of_the_run(self):
        """The running check and every read of the run share one reading() session (review C1; pinned with signals and evaluate in
        review 2 I-B)."""
        with status_sessions(self.md) as seen:
            self.ok()
        self.assertTrue(seen and all(seen), seen)

    def test_a_store_mid_update_is_a_gate(self):
        """Bars and the benchmark for asof are in, the day's lists not yet, and the update still runs (its steps commit one by one):
        wait, write nothing (review C1, I6)."""
        self.no_surveillance()
        self.running = NOW - timedelta(minutes=10)
        self.changed()
        self.assertIn("a market data update or backfill is still running (run 2", self.gate())
        for sub in ("signals", "state", "nav", "risk_status.json"):
            self.assertFalse((self.risk / sub).exists(), sub)
        self.surveillance()
        self.running = None
        self.changed()
        self.ok()

    def test_a_surveillance_gap_on_an_earlier_day_does_not_hold_the_gate(self):
        self.surv_gaps = [THURSDAY]
        self.changed()
        self.ok()

    def test_history_a_backfill_must_fix_is_not_ready(self):
        for t in ("ABC", "DEF"):
            self.price(t, days=[d for d in self.days if d != "2026-09-16"])  # no stock has a bar that session
        self.assertIn("history: 1 session(s) in 2026-09-16 have no stock bars", self.gate())

    def test_benchmark_row_for_asof_is_required(self):
        self.index(days=self.days[:-1])
        self.assertIn(f"missing 1 final session(s): {FRIDAY}", self.gate())  # the NIFTY 50 benchmark is part of the freshness guard
        self.index()
        self.cfg["gate"]["index"] = "^NSEBANK"  # another benchmark: its own row check stands behind the guard
        self.prices["^NSEBANK"] = bars("^NSEBANK", self.days[:-1], rng=0.0, base=40000.0)
        self.changed()
        self.assertIn("^NSEBANK series has no row", self.gate())

    def test_ledger_must_have_succeeded_on_asof(self):
        self.ledger_status(status="failed")
        self.assertIn("portfolio sync has not succeeded", self.gate())
        self.ledger_status(good="2026-09-24")
        self.assertIn("portfolio sync has not succeeded", self.gate())
        self.cfg["gate"]["maxLedgerLagTradingDays"] = 1
        self.ok()

    def test_partial_ledger_run_warns_that_the_book_is_unreconciled(self):
        self.ledger_status(status="partial")
        self.run_risk()
        self.assertIn("LEDGER_PARTIAL", self.signals()["warnings"])

    def test_missing_ticker_share_above_10_percent_waits(self):
        for t in [f"T{i}" for i in range(10)]:
            self.price(t)
        self.book([(f"T{i}", 1, 250.0, "2026-01-05") for i in range(10)])
        self.price("T0", days=self.days[:-1])  # 1 of 10 held has no row today: exactly 10%, fine
        self.ok()
        self.price("T1", days=self.days[:-1])  # 2 of 10
        self.assertIn("2 of 10 held tickers have no row", self.gate(force=True))

    def test_a_held_ticker_without_a_row_is_valued_at_its_last_close_with_a_warning(self):
        for t in [f"T{i}" for i in range(9)]:
            self.price(t)
        self.price("NOROW", closes=[200.0] * (len(self.days) - 1), days=self.days[:-1])
        self.book([*[(f"T{i}", 1, 250.0, "2026-01-05") for i in range(9)], ("NOROW", 10, 180.0, "2026-01-05")])
        self.ok()
        pos = {p["ticker"]: p for p in self.signals()["positions"]}
        self.assertEqual(pos["NOROW"]["closeInr"], 200.0)
        self.assertIn("NO_ROW:NOROW", self.signals()["warnings"])  # the risk manager never prices a sale on it

    def test_empty_holiday_list_for_the_year_fails_the_run(self):
        self.set_calendar([])
        with self.assertRaisesRegex(ValueError, "no holidays for 2026"):
            self.run_risk()

    def test_gate_waits_for_the_first_portfolio_sync(self):
        for f in self.home.glob("portfolio.sqlite*"):
            f.unlink()
        self.assertIn("portfolio sync has not succeeded", self.gate())
        self.assertFalse((self.risk / "signals").exists())

    def test_nothing_is_written_when_the_gate_waits(self):
        self.ledger_status(status="failed")
        self.gate()
        for sub in ("signals", "state", "nav", "shadow", "risk_status.json"):
            self.assertFalse((self.risk / sub).exists(), sub)


class MemoryTests(RunEnv):
    def test_the_next_day_starts_from_the_memory_the_day_before_left(self):
        self.now = self.set_day(THURSDAY)
        self.surveillance(day=THURSDAY)
        self.ok(now=self.now)
        self.now = self.set_day(FRIDAY)
        self.ok(now=self.now)
        m = self.memory()
        self.assertEqual((m["day"], m["before"], m["after"]), (FRIDAY, {"runs": 1}, {"runs": 2}))
        self.assertEqual(set(m["stopsBefore"]), {"ABC", "DEF"})  # Thursday's buys and their stops: Friday's room counted them

    def test_a_forced_rerun_starts_from_the_memory_before_the_day(self):
        self.ok()
        self.run_risk(force=True)
        self.assertEqual((self.memory()["before"], self.memory()["after"]), ({}, {"runs": 1}))

    def test_a_memory_saved_for_a_later_day_stops_the_run_naming_it(self):
        self.ok()
        self.now = self.set_day(THURSDAY)
        self.surveillance(day=THURSDAY)
        with self.assertRaisesRegex(Exception, "saved for 2026-09-25, after 2026-09-24"):
            self.run_risk(self.now, force=True)

    def test_a_new_live_strategy_starts_with_empty_memory_and_says_so(self):
        self.ok()
        memory = self.strategy_home() / "_state" / "live.json"
        doc = json.loads(memory.read_text(encoding="utf-8")) | {"strategy": "older", "label": "older.weekly"}
        memory.write_text(json.dumps(doc), encoding="utf-8")
        self.run_risk(force=True)
        self.assertIn("STATE_RESET:older.weekly", self.signals()["warnings"])
        self.assertEqual(self.memory()["after"], {"runs": 1})


class IdempotenceTests(RunEnv):
    def test_second_run_for_the_same_asof_is_a_no_op(self):
        self.ok()
        before = (self.risk / "signals/signals_2026-09-25.json").read_text()
        report = self.run_risk()
        self.assertTrue(report.quiet)
        self.assertEqual((self.risk / "signals/signals_2026-09-25.json").read_text(), before)

    def test_saturday_retry_after_a_good_friday_run_is_no_new_bar(self):
        self.ok()
        self.assertTrue(self.run_risk(SATURDAY).quiet)

    def test_saturday_retry_still_produces_fridays_signals_when_missing(self):
        self.assertEqual(self.run_risk(SATURDAY).status(), "ok")
        self.assertEqual(self.signals()["asOf"], FRIDAY)

    def test_force_renames_the_old_file_and_writes_a_new_one(self):
        self.ok()
        self.run_risk(force=True)
        names = sorted(p.name for p in (self.risk / "signals").iterdir())
        self.assertEqual(len(names), 3)  # the signal file, the one it superseded, and the finished file
        self.assertTrue(any(n.startswith("signals_2026-09-25.superseded_") for n in names))
        self.assertIn("finished_2026-09-25.json", names)
        self.assertEqual(self.signals()["status"], "ok")

    def test_a_forced_rerun_does_not_duplicate_nav_rows_or_shadow_fills(self):
        self.ok()
        self.run_risk(force=True)
        self.assertEqual((len(self.nav_rows()), len(self.nav_rows("shadow"))), (1, 1))

    def test_a_record_put_back_from_before_the_run_gets_the_days_orders_again(self):
        """S11-AGN-053: the finished file said the day was done, so the evening's orders and NAV row stayed lost."""
        record_file = self.home / "portfolio.sqlite"
        backup = record_file.read_bytes()
        self.ok()
        sent = sorted((a["ticker"], a["side"], a["qty"]) for a in self.signals()["actions"])
        for f in self.home.glob("portfolio.sqlite-*"):
            f.unlink()
        record_file.write_bytes(backup)
        report = self.ok()
        self.assertFalse(report.quiet)
        self.assertTrue(any("does not hold this day's run" in line for line in report.lines))
        with record.open_record() as live:
            book = live.book()
        self.assertEqual((sorted((e.get("ticker"), e.get("side"), e.get("qty")) for e in book.intents.values()), len(book.valuations)), (sent, 1))
        self.assertTrue(self.run_risk().quiet)  # and the day is done again

    def test_a_finished_day_whose_report_page_is_missing_writes_the_page_only(self):
        """S11-FUL-070: a full disk kept the page from being written, and no later run of the day wrote it."""
        self.ok()
        page = self.risk / "reports/report_2026-09-25.html"
        page.unlink()
        before = (self.risk / "signals/signals_2026-09-25.json").read_bytes()
        self.assertTrue(self.run_risk().quiet)
        self.assertTrue(page.exists())
        self.assertEqual((self.risk / "signals/signals_2026-09-25.json").read_bytes(), before)

    def test_a_failed_signal_file_does_not_block_a_rerun(self):
        folder = self.risk / "signals"
        folder.mkdir(parents=True)
        (folder / "signals_2026-09-25.json").write_text(json.dumps({"status": "failed"}))
        self.assertFalse(self.run_risk().quiet)


class FinalAttemptTests(RunEnv):
    def test_final_attempt_turns_an_unmet_gate_into_a_failed_run(self):
        self.ledger_status(status="failed")
        now = datetime(2026, 9, 28, 7, 45, tzinfo=IST)  # Friday's last attempt: Monday 07:45
        report = self.run_risk(now)
        self.assertEqual(report.status(), "failed")
        self.assertIn("no signals for 2026-09-25", report.error)

    def test_a_store_held_by_the_update_on_the_final_attempt_is_a_failed_run(self):
        """Busy goes through the final-attempt rule: the "no signals" failure mail, not a silent exit 3 (review I4)."""
        now = datetime(2026, 9, 28, 7, 45, tzinfo=IST)
        with patch.object(type(self.md), "reading", side_effect=Busy("held")):
            report = self.run_risk(now)
        self.assertEqual(report.status(), "failed")
        self.assertEqual(report.error, "no signals for 2026-09-25: the market data update is still writing the store")
        with patch.object(type(self.md), "reading", side_effect=Busy("held")), self.assertRaisesRegex(Gate, "still writing"):
            self.run_risk(datetime(2026, 9, 28, 6, 45, tzinfo=IST))  # an earlier attempt waits

    def test_an_update_still_running_on_the_final_attempt_is_a_failed_run(self):
        now = datetime(2026, 9, 28, 7, 45, tzinfo=IST)
        self.running = now - timedelta(minutes=10)
        self.changed()
        report = self.run_risk(now)
        self.assertTrue(report.error.startswith("no signals for 2026-09-25: a market data update or backfill is still running"), report.error)

    def test_earlier_attempts_just_wait(self):
        self.ledger_status(status="failed")
        with self.assertRaises(Gate):
            self.run_risk(datetime(2026, 9, 28, 6, 45, tzinfo=IST))

    def test_final_attempt_times(self):
        cfg = self.cfg
        fri, thu = datetime(2026, 9, 25).date(), datetime(2026, 9, 24).date()
        self.assertTrue(run.final_attempt(cfg, datetime(2026, 9, 28, 7, 0, tzinfo=IST), fri))
        self.assertFalse(run.final_attempt(cfg, datetime(2026, 9, 28, 6, 59, tzinfo=IST), fri))
        sat = datetime(2026, 9, 26).date()  # a Saturday session: Friday's task repeats until Monday
        self.assertFalse(run.final_attempt(cfg, datetime(2026, 9, 27, 7, 30, tzinfo=IST), sat))
        self.assertTrue(run.final_attempt(cfg, datetime(2026, 9, 28, 7, 0, tzinfo=IST), sat))
        self.assertTrue(run.final_attempt(cfg, datetime(2026, 9, 25, 7, 30, tzinfo=IST), thu))
        self.assertFalse(run.final_attempt(cfg, datetime(2026, 9, 24, 23, 45, tzinfo=IST), thu))

    def test_failed_run_writes_status_but_keeps_the_last_good_asof(self):
        report = Report("run", keep=("lastGoodAsOf",))
        report.error = "boom"
        self.risk.mkdir(parents=True, exist_ok=True)
        (self.risk / "risk_status.json").write_text(json.dumps({"run": {"status": "ok", "lastGoodAsOf": "2026-09-24"}}))
        write_status(self.cfg, report, NOW_FRI_LATE)
        block = json.loads((self.risk / "risk_status.json").read_text())["run"]
        self.assertEqual((block["status"], block["lastGoodAsOf"]), ("failed", "2026-09-24"))


class StatusAndOutputTests(RunEnv):
    def test_status_block_fields(self):
        report = self.ok()
        write_status(self.cfg, report, NOW_FRI_LATE)
        block = json.loads((self.risk / "risk_status.json").read_text())["run"]
        self.assertEqual(
            {k: block[k] for k in ("status", "asOf", "lastGoodAsOf", "signals", "rebalance", "signalsFile", "strategy")},
            {"status": "ok", "asOf": FRIDAY, "lastGoodAsOf": FRIDAY, "signals": 2, "rebalance": True, "signalsFile": "signals/signals_2026-09-25.json",
             "strategy": "tester.tester_daily 1.0.0"},
        )

    def test_signal_file_follows_the_schema(self):
        self.ok()
        sig = self.signals()
        self.assertEqual(list(sig), ["schemaVersion", "runId", "generatedAt", "status", "asOf", "portfolio", "mode", "strategy", "executionDate",
                                     "executionAt", "plan", "strategyCheck", "checks", "trail", "durations", "facts", "cashReason", "nav",
                                     "ladder", "exposure", "surveillance", "actions", "positions", "untracked", "warnings", "verdicts",
                                     "riskSells", "limits", "account"])  # schema 3: the session's own parts, then the review's four
        self.assertEqual((sig["schemaVersion"], sig["executionAt"], sig["runId"], sig["portfolio"], sig["mode"]),
                         (3, "open", "risk-2026-09-25T21:45:00+05:30", "live", "live"))
        self.assertEqual(sig["strategy"] | {"fingerprint": None}, {"name": "tester", "version": "1.0.0", "label": "tester.tester_daily",
                                                                    "settingsFile": "values/tester_daily.json", "fingerprint": None})
        self.assertEqual(len(sig["strategy"]["fingerprint"]), 64)
        self.assertEqual(sig["plan"], {"runs": True, "rebalance": True, "ready": True, "reason": "daily schedule"})
        self.assertIsNone(sig["strategyCheck"])
        self.assertTrue(all(c["passed"] for c in sig["checks"]) and {"DATA_NOT_READY", "CLOSE_NOT_LIVE"} <= {c["code"] for c in sig["checks"]})
        self.assertEqual({r["ticker"] for r in sig["trail"]}, {"ABC", "DEF", "XYZ"} & {r["ticker"] for r in sig["trail"]})
        self.assertIn("total", sig["durations"])
        self.assertEqual(sig["facts"], {"regime": {"raw": "BULL", "active": "BULL"}})
        self.assertEqual(
            set(sig["actions"][0]), {"ticker", "bucket", "side", "kind", "qty", "refPriceInr", "notionalInr", "reason", "estChargesInr", "priority",
                                     "stop", "detail"}
        )
        self.assertEqual(set(sig["nav"]), {"navInr", "cashInr", "positionsValueInr", "investedPct", "twrIndex", "peakIndex", "drawdownPct"})
        self.assertEqual(set(sig["exposure"]), {"ladderCap", "finalCap", "heatPct", "heatCapPct"})
        # the drawdown, ladder and heat figures are the risk manager's review's (a fresh book: at its peak, nothing at risk)
        self.assertEqual((sig["ladder"]["rung"], sig["ladder"]["flatLocked"], sig["nav"]["peakIndex"], sig["nav"]["drawdownPct"]), (None, False, 1.0, 0.0))
        self.assertEqual((sig["exposure"]["heatPct"], sig["exposure"]["heatCapPct"]), (0.0, 0.12))
        self.assertEqual(set(sig["verdicts"][0]), {"ticker", "side", "status", "rule", "qtyIn", "qtyOut", "reason"})
        self.assertEqual((sig["riskSells"], sig["limits"]["tradingState"], sig["limits"]["baseInr"]), ([], "active", 700000.0))
        with RiskStore.open(self.risk_home) as store:
            last = store.accepted()
        self.assertEqual(sig["account"], {"version": last.version_no, "sha256": last.sha256})
        self.assertNotIn("orderType", json.dumps(sig))  # signals only: no order types, limit prices or broker fields

    def test_nav_row_is_complete(self):
        self.ok()
        row = self.nav_rows().iloc[0]
        self.assertEqual(list(row.index), ["date", "positions_value", "cash", "nav", "flow", "twr_index", "bench_close", "active_regime", "rung"])
        self.assertEqual((row.nav, row.twr_index, row.bench_close, row.active_regime), (700000.0, 1.0, 20000.0, "BULL"))
        self.assertTrue(pd.isna(row.rung))  # the drawdown rung is the risk manager's

    def test_untracked_holdings_come_from_the_ledger_status(self):
        self.ledger_status(untracked=["ABCD"])
        self.ok()
        self.assertEqual(self.signals()["untracked"], ["ABCD"])

    def test_nav_jump_warns_and_never_blocks(self):
        self.ladder = None
        nav_dir = self.risk / "nav"
        nav_dir.mkdir(parents=True)
        pd.DataFrame(
            [
                {
                    "date": "2026-09-24",
                    "positions_value": 0,
                    "cash": 500000,
                    "nav": 500000,
                    "flow": 0,
                    "twr_index": 1.0,
                    "bench_close": 1,
                    "active_regime": "BULL",
                    "rung": 0,
                }
            ]
        ).to_csv(nav_dir / "nav_actual.csv", index=False)
        self.ok()
        self.assertIn("NAV_JUMP", self.signals()["warnings"])

    def test_digest_summarises_the_run(self):
        report = self.ok()
        text = "\n".join(report.digest(NOW_FRI_LATE))
        for s in ("Gate: passed", "NAV Rs 700,000", "Exposure cap: 100% (the risk manager's)",
                  "Strategy tester.tester_daily 1.0.0: rebalanced (daily schedule); session", "Signals: PICK 2"):
            self.assertIn(s, text)
        self.assertIn("[Risk] run OK", report.digest(NOW_FRI_LATE)[0])

    def test_digest_names_missing_surveillance(self):
        self.no_surveillance(FRIDAY)
        report = self.ok()
        self.assertIn("Surveillance list missing", "\n".join(report.lines))  # a missing list is the risk manager's entry block

    def test_sell_signals_come_before_buy_signals(self):
        self.price("XYZ", closes=[300.0] * 399 + [245.0])
        self.book([("XYZ", 40, 280.0, "2026-01-05")])
        self.account(values={"values/tester_daily.json": settings(sell_all=True, top_n=2)})
        self.ok()
        acts = self.signals()["actions"]
        self.assertEqual([(a["side"], a["ticker"]) for a in acts], [("SELL", "XYZ"), ("BUY", "ABC"), ("BUY", "DEF")])
        self.assertEqual(acts[0]["kind"], "EXIT")

    def test_an_empty_strategy_part_has_no_positions(self):
        self.book([])
        self.ok()
        self.assertEqual(self.signals()["positions"], [])


class HousekeepingTests(RunEnv):
    def touch(self, rel, days_old):
        path = self.risk / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")
        return path

    def test_old_files_are_purged_and_recent_ones_kept(self):
        today = NOW.date()
        d = lambda n: str(today - timedelta(days=n))
        old = [
            self.touch(f"backup/{d(31)}/nav/x.json", 0),
            self.touch("signals/signals_2024-01-05.json", 0),
            self.touch("shadow/signals/signals_2024-01-05.json", 0),
        ]
        new = [
            self.touch(f"backup/{d(29)}/nav/x.json", 0),
            self.touch("signals/signals_2026-09-18.json", 0),
        ]
        self.ok()
        self.assertFalse(any(p.exists() for p in old), [p for p in old if p.exists()])
        self.assertTrue(all(p.exists() for p in new), [p for p in new if not p.exists()])
        self.assertTrue((self.risk / "signals/signals_2026-09-25.json").exists())

    def test_a_housekeeping_failure_is_reported_but_does_not_fail_the_run(self):
        from unittest.mock import patch
        with patch("app.services.run.shutil.copytree", side_effect=OSError("disk full")):
            report = self.run_risk()
        self.assertEqual(report.status(), "ok")
        self.assertTrue(any("Backup/purge failed" in line for line in report.lines))
        self.assertTrue((self.risk / "signals/signals_2026-09-25.json").exists())

    def test_backup_copies_the_strategies_memory_and_the_shadow(self):
        self.ok()
        backup = self.risk / "backup" / "2026-09-25"
        for sub in ("strategy_state/live.json", "strategy_state/shadow.json", "shadow/signals/signals_2026-09-25.json"):
            self.assertTrue((backup / sub).exists(), sub)


class RecordSignalTests(unittest.TestCase):
    def live(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        p = open_portfolio("live", Path(tmp.name) / "home", readonly=False)
        self.addCleanup(p.close)
        return p

    def test_fills_as_of_a_day_leave_out_later_fills(self):
        """Review of Task 14, finding 2: the weekly job's turnover counts no fill dated after its day."""
        p = self.live()
        buy = {"ticker": "A", "qty": 1, "price": 10.0, "charges": 0.0, "cashDelta": -10.0}
        p.record([Event("live", "strategy", d, "Buy", f"B-{d}", buy, "FILL") for d in (THURSDAY, "2026-09-28")], RunRecord("r", "sync", "t", "t", "ok", {}))
        self.assertEqual(list(record.fills_frame(p, p.book(FRIDAY), upto=FRIDAY).trade_date), [THURSDAY])
        self.assertEqual(len(record.fills_frame(p, p.book())), 2)

    def test_a_signal_naming_a_ticker_and_side_twice_is_refused(self):
        """Review finding 10: an Intent's key is the ticker and side, so a signal must name each pair once."""
        p = self.live()
        sig = {"executionDate": "2026-09-28", "actions": [{"ticker": "A", "side": "BUY", "qty": 1}, {"ticker": "A", "side": "BUY", "qty": 2}]}
        nav_row = {"positions_value": 0.0, "nav": 1.0, "flow": 0.0, "twr_index": 1.0}
        with self.assertRaisesRegex(ValueError, "twice"):
            record.record_signal(p, FRIDAY, sig, nav_row, {}, "risk-x", 7, "t", "t")
        self.assertEqual(p.events(), [])


if __name__ == "__main__":
    unittest.main()
