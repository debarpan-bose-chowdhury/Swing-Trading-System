"""Run end to end: gate conditions, targets wait, idempotence, --force, status file, files written, housekeeping, digest."""

import argparse
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from app.cli import Gate
from app.live import run
from app.live.common import Report, write_status
from app.shared import record
from app.shared.clock import IST
from marketdata.errors import Busy
from portfolio.api import Event, RunRecord, open_portfolio
from risk.store.sqlite import RiskStore
from tests.app.live_helpers import FRIDAY, LOG, NOW, THURSDAY, Env, bars
from tests.app.store_helpers import status_sessions

SUNDAY_LATE = datetime(2026, 9, 27, 22, 30, tzinfo=IST)
SATURDAY = datetime(2026, 9, 26, 10, 0, tzinfo=IST)


class RunEnv(Env):
    def setUp(self):
        super().setUp()
        for t in ("ABC", "DEF"):
            self.price(t)
        self.buckets(SmallCap=["ABC", "DEF", "XYZ"])
        self.targets({"SmallCap": ["ABC", "DEF"]})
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
        for f in ("signals/signals_2026-09-25.json", "state/positions.csv", "state/cooldown.csv", "state/deferred_drops.csv",
                  "shadow/signals/signals_2026-09-25.json", "shadow/state/positions.csv", "backup/2026-09-25/state/positions.csv"):
            self.assertTrue((self.risk / f).exists(), f)
        self.assertFalse((self.risk / "state/ladder_state.json").exists())  # the drawdown cap is the risk manager's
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
        self.assertIs(valued.get("rebalance"), True)  # the day published a buy list: the portfolio's buy window counts it
        with record.open_record(record.SHADOW) as shadow_record:
            self.assertIs(next(iter(shadow_record.book().valuations.values())).get("rebalance"), True)

    def test_forced_rerun_reverses_the_days_earlier_orders(self):
        self.ok()
        self.targets({"SmallCap": ["ABC"]})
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
        self.cfg["evaluator"]["benchmark"] = "^NSEBANK"  # another benchmark: its own row check stands behind the guard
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
        for t in [f"T{i}" for i in range(8)]:
            self.price(t)
        self.targets({"SmallCap": ["ABC", "DEF"]}, top_n=10)
        self.book([(f"T{i}", 1, 250.0, "2026-01-05") for i in range(8)])
        self.price("T0", days=self.days[:-1])  # 1 of 10 needed (8 held + 2 selected) is exactly 10%: fine
        self.ok()
        self.price("T1", days=self.days[:-1])  # 2 of 10
        self.assertIn("2 of 10 tickers have no row", self.gate(force=True))

    def test_tickers_without_a_row_are_skipped_with_a_warning(self):
        extra = [f"T{i}" for i in range(9)]
        for t in extra:
            self.price(t)
        self.targets({"SmallCap": ["ABC", "DEF", "NOROW", *extra]}, top_n=20)  # 1 of 12 selected names has no row
        self.ok()
        self.assertIn("NO_ROW:NOROW", self.signals()["warnings"])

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


class TargetsTests(RunEnv):
    def test_rebalance_day_waits_for_targets_until_sunday_22_00(self):
        (self.analyst / "targets" / f"targets_{FRIDAY}.json").unlink()
        for now in (NOW_FRI_LATE, SATURDAY, datetime(2026, 9, 27, 21, 59, tzinfo=IST)):
            with self.assertRaises(Gate):
                self.run_risk(now)

    def test_first_attempt_after_the_deadline_continues_without_targets(self):
        (self.analyst / "targets" / f"targets_{FRIDAY}.json").unlink()
        self.book([("XYZ", 40, 280.0, "2026-01-05")])
        self.price("XYZ", closes=[300.0] * 399 + [245.0])
        report = self.run_risk(SUNDAY_LATE)
        self.assertEqual(report.status(), "ok")
        sig = self.signals()
        self.assertEqual(sig["weekly"], {"included": False, "targetsFile": None})
        self.assertEqual([a["reason"] for a in sig["actions"]], ["STOP"])  # stop-outs are never held back
        self.assertTrue(any("no targets for week of 2026-09-25; exits only" in line for line in report.lines))
        self.assertFalse(report.block["weekly"])
        with record.open_record() as live:  # exits only: no buy list, so no rebalance for the portfolio's buy window
            self.assertIs(next(iter(live.book().valuations.values())).get("rebalance"), False)

    def test_without_targets_the_sizer_does_not_run(self):
        (self.analyst / "targets" / f"targets_{FRIDAY}.json").unlink()
        self.run_risk(SUNDAY_LATE)
        self.assertEqual(self.signals()["actions"], [])  # no ENTRY for the names a list would have selected

    def test_bad_targets_files_count_as_missing(self):
        for kw in ({"status": "failed"}, {"schema": 2}):
            self.targets({"SmallCap": ["ABC"]}, **kw)
            with self.assertRaises(Gate):
                self.run_risk()
        (self.analyst / "targets" / f"targets_{FRIDAY}.json").write_text("{not json")
        with self.assertRaises(Gate):
            self.run_risk()

    def test_a_non_rebalance_day_needs_no_targets(self):
        now = self.set_day(THURSDAY)
        (self.analyst / "targets" / f"targets_{FRIDAY}.json").unlink()
        self.surveillance(day=THURSDAY)
        self.price("ABC", days=self.days_to(THURSDAY))
        self.price("DEF", days=self.days_to(THURSDAY))
        report = self.run_risk(now)
        self.assertEqual(report.status(), "ok")
        self.assertEqual(self.signals()["weekly"], {"included": False, "targetsFile": None})

    def test_a_week_with_a_friday_holiday_rebalances_on_thursday(self):
        self.set_calendar(["2026-09-25"])  # Friday holiday: Thursday is the last trading day of the week
        now = self.set_day(THURSDAY)
        self.targets({"SmallCap": ["ABC"]}, day=THURSDAY)
        self.surveillance(day=THURSDAY)
        for t in ("ABC", "DEF"):
            self.price(t, days=self.days_to(THURSDAY))
        self.run_risk(now)
        sig = self.signals()
        self.assertEqual((sig["weekly"]["included"], [a["ticker"] for a in sig["actions"]]), (True, ["ABC"]))
        self.assertEqual(sig["executionDate"], "2026-09-28")  # the holiday is skipped

    def test_targets_regime_wins_on_the_rebalance_day_and_history_otherwise(self):
        self.targets({"SmallCap": ["ABC"]}, regime=("TREND", "WEAK"))
        self.run_risk()
        self.assertEqual(self.signals()["regime"], {"raw": "TREND", "active": "WEAK"})
        now = self.set_day(THURSDAY)
        self.regimes([("2026-09-18", "BEAR", "BEAR"), (FRIDAY, "BULL", "BULL")])
        self.surveillance(day=THURSDAY)
        for t in ("ABC", "DEF"):
            self.price(t, days=self.days_to(THURSDAY))
        self.run_risk(now)
        self.assertEqual(self.signals(THURSDAY)["regime"], {"raw": "BEAR", "active": "BEAR"})  # newest row on or before asOf

    def test_missing_regime_history_is_unknown(self):
        (self.analyst / "regime/regime_history.csv").unlink()
        self.targets({}, regime=("BULL", "BULL"))
        now = self.set_day(THURSDAY)
        self.surveillance(day=THURSDAY)
        for t in ("ABC", "DEF"):
            self.price(t, days=self.days_to(THURSDAY))
        self.run_risk(now)
        self.assertEqual(self.signals(THURSDAY)["regime"], {"raw": "Unknown", "active": "Unknown"})


NOW_FRI_LATE = datetime(2026, 9, 25, 23, 45, tzinfo=IST)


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
        self.assertEqual(len(names), 2)
        self.assertTrue(any(n.startswith("signals_2026-09-25.superseded_") for n in names))
        self.assertEqual(self.signals()["status"], "ok")

    def test_a_forced_rerun_does_not_duplicate_nav_rows_or_shadow_fills(self):
        self.ok()
        self.run_risk(force=True)
        self.assertEqual((len(self.nav_rows()), len(self.nav_rows("shadow"))), (1, 1))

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
        self.assertTrue(run.final_attempt(cfg, datetime(2026, 9, 25, 7, 30, tzinfo=IST), thu))
        self.assertFalse(run.final_attempt(cfg, datetime(2026, 9, 24, 23, 45, tzinfo=IST), thu))

    def test_targets_deadline_is_sunday_of_the_asof_week(self):
        self.assertEqual(run.targets_deadline(self.cfg, datetime(2026, 9, 25).date()), datetime(2026, 9, 27, 22, 0, tzinfo=IST))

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
            {k: block[k] for k in ("status", "asOf", "lastGoodAsOf", "signals", "weekly", "signalsFile")},
            {"status": "ok", "asOf": FRIDAY, "lastGoodAsOf": FRIDAY, "signals": 2, "weekly": True, "signalsFile": "signals/signals_2026-09-25.json"},
        )

    def test_signal_file_follows_the_schema(self):
        self.ok()
        sig = self.signals()
        self.assertEqual(list(sig), ["schemaVersion", "runId", "generatedAt", "status", "asOf", "executionDate", "executionAt", "weekly", "regime",
                                     "nav", "ladder", "exposure", "surveillance", "actions", "holds", "blocked", "positions", "untracked",
                                     "warnings", "verdicts", "riskSells", "limits", "account"])  # schema 2 = schema 1 + the review's four
        self.assertEqual((sig["schemaVersion"], sig["executionAt"], sig["runId"]), (2, "open", "risk-2026-09-25T21:45:00+05:30"))
        self.assertEqual(
            set(sig["actions"][0]), {"ticker", "bucket", "side", "kind", "qty", "refPriceInr", "notionalInr", "reason", "estChargesInr", "priority", "detail"}
        )
        self.assertEqual(set(sig["nav"]), {"navInr", "cashInr", "positionsValueInr", "investedPct", "twrIndex", "peakIndex", "drawdownPct"})
        self.assertEqual(set(sig["exposure"]), {"regimeCap", "ladderCap", "finalCap", "heatPct", "heatCapPct"})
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
        for s in ("Gate: passed", "NAV Rs 700,000", "Exposure cap: regime 100%", "Signals: ENTRY 2"):
            self.assertIn(s, text)
        self.assertIn("[Risk] run OK", report.digest(NOW_FRI_LATE)[0])

    def test_digest_lists_blocked_entries_and_missing_surveillance(self):
        self.no_surveillance(FRIDAY)
        (self.risk / "state").mkdir(parents=True)
        pd.DataFrame([{"ticker": "ABC", "trigger_date": "2026-09-21", "release_after": "2026-10-05"}]).to_csv(
            self.risk / "state/cooldown.csv", index=False)
        report = self.ok()
        text = "\n".join(report.lines)
        self.assertIn("Blocked: ABC ENTRY COOLDOWN", text)  # a missing list is the risk manager's entry block, not the strategy's
        self.assertIn("Surveillance list missing", text)

    def test_cooldown_row_is_removed_after_the_reentry_signal(self):
        self.price("ABC", closes=[200.0 if d == "2026-08-03" else 250.0 for d in self.days])  # the stop day's close is below today's
        (self.risk / "state").mkdir(parents=True)
        pd.DataFrame([{"ticker": "ABC", "trigger_date": "2026-08-03", "trigger_adj_close": 999.0, "release_after": "2026-08-17"}]).to_csv(
            self.risk / "state/cooldown.csv", index=False
        )  # a file written before B-8: its stored price is not read, and the rewrite drops the column
        self.ok()
        self.assertEqual(list(pd.read_csv(self.risk / "state/cooldown.csv").columns), ["ticker", "trigger_date", "release_after"])
        self.assertEqual(len(pd.read_csv(self.risk / "state/cooldown.csv")), 0)
        self.assertIn("ABC", self.actions())

    def test_cooldown_blocks_a_reselected_name_until_released(self):
        (self.risk / "state").mkdir(parents=True)
        pd.DataFrame([{"ticker": "ABC", "trigger_date": "2026-09-20", "release_after": "2026-10-04"}]).to_csv(
            self.risk / "state/cooldown.csv", index=False
        )
        self.ok()
        self.assertEqual(self.signals()["blocked"], [{"ticker": "ABC", "intent": "ENTRY", "reason": "COOLDOWN"}])
        self.assertEqual(len(pd.read_csv(self.risk / "state/cooldown.csv")), 1)

    def test_cooldown_rows_expire_after_52_weeks(self):
        (self.risk / "state").mkdir(parents=True)
        pd.DataFrame([{"ticker": "OLD", "trigger_date": "2025-08-01", "release_after": "2025-08-15"}]).to_csv(
            self.risk / "state/cooldown.csv", index=False
        )
        self.ok()
        self.assertEqual(len(pd.read_csv(self.risk / "state/cooldown.csv")), 0)

    def test_sell_signals_come_before_buy_signals(self):
        self.price("XYZ", closes=[300.0] * 399 + [245.0])
        self.book([("XYZ", 40, 280.0, "2026-01-05")])
        self.ok()
        acts = self.signals()["actions"]
        self.assertEqual([a["side"] for a in acts], ["SELL", "BUY", "BUY"])
        self.assertEqual(acts[0]["ticker"], "XYZ")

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
            self.touch(f"backup/{d(31)}/state/x.json", 0),
            self.touch("signals/signals_2024-01-05.json", 0),
            self.touch("shadow/signals/signals_2024-01-05.json", 0),
        ]
        new = [
            self.touch(f"backup/{d(29)}/state/x.json", 0),
            self.touch("signals/signals_2026-09-18.json", 0),
        ]
        self.ok()
        self.assertFalse(any(p.exists() for p in old), [p for p in old if p.exists()])
        self.assertTrue(all(p.exists() for p in new), [p for p in new if not p.exists()])
        self.assertTrue((self.risk / "signals/signals_2026-09-25.json").exists())

    def test_a_housekeeping_failure_is_reported_but_does_not_fail_the_run(self):
        from unittest.mock import patch
        with patch("app.live.run.shutil.copytree", side_effect=OSError("disk full")):
            report = self.run_risk()
        self.assertEqual(report.status(), "ok")
        self.assertTrue(any("Backup/purge failed" in line for line in report.lines))
        self.assertTrue((self.risk / "signals/signals_2026-09-25.json").exists())

    def test_backup_copies_state_and_shadow(self):
        self.ok()
        backup = self.risk / "backup" / "2026-09-25"
        for sub in ("state/positions.csv", "shadow/state/positions.csv"):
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
