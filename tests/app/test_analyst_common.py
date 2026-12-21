"""Analyst config validation, cost model (TDD worked example), run lock, status file, --check."""

import argparse
import contextlib
import io
import json
import logging
import os
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from app.analyst import common, costs, ledger, signals
from app.cli import Gate
from app.shared import market
from app.shared.clock import IST
from marketdata.errors import Busy
from tests.app.store_helpers import bars, make_store, weekdays
from tests.pids import dead_pid

LOG = logging.getLogger("test.analyst")
NOW = datetime(2026, 10, 2, 21, 30, tzinfo=IST)
META = Path("app/config/config.json").read_text(encoding="utf-8")  # read before the tests change the working directory


def cfg() -> dict:
    return common.load_config()


class ValidationTests(unittest.TestCase):
    def bad(self, mutate):
        c = cfg()
        mutate(c)
        with self.assertRaises(ValueError):
            common.validate(c)

    def test_shipped_config_is_valid(self):
        common.validate(cfg())

    def test_composition_rules(self):
        self.bad(lambda c: c["composition"].update(LargeCap=0.9))
        self.bad(lambda c: c["composition"].update(Mystery=0.0))

    def test_limits_regime_and_strategies(self):
        self.bad(lambda c: c["limits"].update(maxPositionDrawdownPct=0))
        self.bad(lambda c: c["limits"].update(maxPortfolioDrawdownPct=1.5))
        self.bad(lambda c: c["regime"].update(persistenceWeeks=0))
        self.bad(lambda c: c["strategies"].pop("BEAR"))
        self.bad(lambda c: c["strategies"]["BULL"].pop("MidCap"))
        self.bad(lambda c: c["strategies"]["BULL"]["MidCap"].update(top_n=-1))
        self.bad(lambda c: c["strategies"]["BULL"]["MidCap"].update(lookback=0))

    def test_signals_selector_and_regime_numbers_are_checked_at_load(self):
        self.bad(lambda c: c["selector"].update(maxMissingShare="0.1"))
        self.bad(lambda c: c["selector"].update(maxMissingShare=1.5))
        self.bad(lambda c: c["selector"].update(maxBucketFileAgeDays=-1))
        self.bad(lambda c: c["selector"].update(maxStaleTradingDays=1))
        self.bad(lambda c: c["selector"].update(momentumSkipDays=-1))
        self.bad(lambda c: c["selector"]["liquidity"].update(statistic="max"))
        self.bad(lambda c: c["selector"]["bearScore"].pop("dd63"))
        self.bad(lambda c: c["regime"].update(minRows=0))
        self.bad(lambda c: c["regime"].update(smaFast=200))
        self.bad(lambda c: c["regime"].update(momentumDays=0))
        self.bad(lambda c: c["regime"].update(smaSlow=400))  # minRows 210 is too short
        self.bad(lambda c: c["signals"].update(retryEveryMinutes=0))
        self.bad(lambda c: c["signals"].update(retryUntil="Sunday 10pm"))

    def test_rebalance_capital_and_costs(self):
        self.bad(lambda c: c["rebalance"].update(schedule="daily"))
        self.bad(lambda c: c["capital"].update(floatingCapitalInr=-1))
        self.bad(lambda c: c["costs"].update(sttPct=-0.1))
        self.bad(lambda c: c["costs"]["brokerage"].update(pct="x"))


class CostTests(unittest.TestCase):
    def test_worked_example_one_lakh_round_trip(self):
        c = cfg()["costs"]
        self.assertAlmostEqual(costs.buy_charges(c, 100000), 142.34, places=2)
        self.assertAlmostEqual(costs.sell_charges(c, 100000), 150.94, places=2)
        self.assertAlmostEqual(costs.round_trip({**c, "slippageBpsPerSide": {}}, "LargeCap", 100000), 293.28, places=2)

    def test_slippage_is_per_side_and_per_bucket(self):
        c = cfg()["costs"]
        base = costs.round_trip(c, "Other", 100000)
        self.assertAlmostEqual(costs.round_trip(c, "SmallCap", 100000) - base, 2 * 50 / 10000 * 100000)

    def test_brokerage_floor_and_exit_cost(self):
        c = cfg()["costs"]
        self.assertGreater(costs.buy_charges(c, 100), 5)  # minimum brokerage applies on tiny orders
        self.assertAlmostEqual(costs.exit_cost(c, "LargeCap", 10, 10000), costs.sell_charges(c, 100000) + 100.0)
        self.assertAlmostEqual(costs.exit_cost(c, None, 10, 10000), costs.sell_charges(c, 100000))


class RunStageTests(unittest.TestCase):
    def setUp(self):
        self._cwd, self.tmp = os.getcwd(), tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(os.chdir, self._cwd)
        root = Path(self.tmp.name)
        (root / "app/config").mkdir(parents=True)
        for f in ("analyst.json", "config.json"):
            (root / "app/config" / f).write_text((Path(self._cwd) / "app/config" / f).read_text(encoding="utf-8"), encoding="utf-8")
        os.chdir(root)
        self.root = root

    def run_stage(self, run, argv=()):
        with patch("app.stage.datetime") as dt, patch("app.shared.mailer.send") as send:
            dt.now.return_value = NOW
            with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as cm:
                common.run_stage("signals", run, argv=list(argv))
                raise SystemExit(0)
        return cm.exception.code, send

    def status(self) -> dict:
        return json.loads((self.root / "app/data/analyst/analyst_status.json").read_text(encoding="utf-8"))

    def test_check_touches_nothing(self):
        with patch("app.stage._logger", side_effect=AssertionError("no log")), patch.object(
            common, "run_lock", side_effect=AssertionError("no lock")
        ):
            code, _ = self.run_stage(lambda *a: None, ["--check"])
        self.assertEqual(code, 0)
        self.assertFalse((self.root / "app/data").exists())

    def test_check_fails_on_bad_config_naming_the_file(self):
        """D-13: a missing or broken analyst.json is one line that names the file (it used to be a bare FileNotFoundError or
        JSONDecodeError)."""
        with patch.object(common, "CONFIG_PATH", "app/config/missing.json"), contextlib.redirect_stderr(io.StringIO()) as err:
            code, _ = self.run_stage(lambda *a: None, ["--check"])
        self.assertEqual((code, len(err.getvalue().splitlines())), (1, 1))
        self.assertIn("missing.json: no such file", err.getvalue())  # the resolved path: backslashes on Windows
        Path("app/config/analyst.json").write_text('{"placeholders": ', encoding="utf-8")
        with contextlib.redirect_stderr(io.StringIO()) as err:
            code, _ = self.run_stage(lambda *a: None, ["--check"])
        self.assertEqual(code, 1)
        self.assertEqual(len(err.getvalue().splitlines()), 1)
        self.assertIn("analyst.json: invalid JSON: Expecting value (line 1 column 18)", err.getvalue())

    def test_check_fails_on_a_market_data_config_that_does_not_load(self):
        with patch.dict(os.environ, {"MARKETDATA_CONFIG": str(self.root / "missing.json")}):
            code, _ = self.run_stage(lambda *a: None, ["--check"])
        self.assertEqual(code, 1)

    def test_success_writes_status_and_sends_digest(self):
        def run(c, now, log, report, args):
            report.block["selectedCount"] = 3
            report.lines.append("hello")

        code, send = self.run_stage(run)
        self.assertEqual(code, 0)
        block = self.status()["signals"]
        self.assertEqual((block["status"], block["selectedCount"], block["lastGoodRunDate"]), ("ok", 3, "2026-10-02"))
        self.assertIn("hello", send.call_args.args[2])
        self.assertFalse((self.root / "app/data/analyst/.lock").exists())

    def test_failure_exits_1_and_keeps_last_good_date(self):
        self.run_stage(lambda *a: None)
        def boom(*a):
            raise RuntimeError("x")
        code, _ = self.run_stage(boom)
        block = self.status()["signals"]
        self.assertEqual((code, block["status"], block["lastGoodRunDate"]), (1, "failed", "2026-10-02"))

    def test_gate_exits_3_without_status_or_mail(self):
        def gate(*a):
            raise Gate("not yet")
        code, send = self.run_stage(gate)
        self.assertEqual(code, 3)
        send.assert_not_called()
        self.assertFalse((self.root / "app/data/analyst/analyst_status.json").exists())

    def test_quiet_run_writes_nothing(self):
        def run(c, now, log, report, args):
            report.quiet = True
        code, send = self.run_stage(run)
        self.assertEqual(code, 0)
        send.assert_not_called()

    def test_a_store_the_update_holds_is_a_gate_in_every_stage(self):
        """marketdata's Busy on a stage's first read exits 3 (retried) without a status or mail, never 1 (review I5)."""
        md = make_store(self.root, [bars("AAA", weekdays("2026-09-01", "2026-10-01"))], holidays=["2026-10-02"])
        self.addCleanup(md.close)
        stages = (lambda c, now, log, report, a: ledger.run(c, now, log, report, a, broker=object(), md=md),
                  lambda c, now, log, report, a: signals.run(c, now, log, report, argparse.Namespace(as_of=None, force=False), md))  # fmt: skip
        for n, fn in enumerate(stages):
            with self.subTest(n), patch.object(type(md), "calendar", side_effect=Busy("held")):
                code, send = self.run_stage(fn)
            self.assertEqual(code, 3)
            send.assert_not_called()
        self.assertFalse((self.root / "app/data/analyst/analyst_status.json").exists())

    def test_no_store_exits_1_with_one_line_naming_the_path_and_the_backfill(self):
        """A missing store is one plain line in the digest and on the console, still exit 1: no scheduler retry fixes it (review
        I3); the traceback goes to the log file alone (CONVENTIONS §4)."""
        home = self.root / "no-store-yet"
        home.mkdir()
        market.open_market.cache_clear()
        self.addCleanup(market.open_market.cache_clear)
        out = io.StringIO()
        with patch.dict(os.environ, {"MARKETDATA_HOME": str(home)}), patch("app.stage.datetime") as dt, \
                patch("app.shared.mailer.send") as send, contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as cm:  # fmt: skip
            dt.now.return_value = NOW
            common.run_stage("ledger", ledger.run, argv=[])
        line = f"no market data store at {home / 'marketdata.duckdb'}: run python -m marketdata backfill first"
        self.assertEqual(cm.exception.code, 1)
        self.assertIn(f"FATAL: {line}", send.call_args.args[2])
        self.assertIn(line, out.getvalue())
        logs = "".join(f.read_text(encoding="utf-8") for f in (self.root / "app/data/logs").glob("*.log"))
        self.assertIn(line, logs)
        self.assertNotIn("Traceback", out.getvalue())

    def test_busy_exits_2_naming_the_holder_and_a_dead_lock_is_taken_over(self):
        """A live lock is never taken over, even 7 hours old, and exit 2 logs its process id; a lock whose process is gone is
        taken over (P1-1: the age alone used to decide)."""
        lock = self.root / "app/data/analyst/.lock"
        lock.parent.mkdir(parents=True)
        lock.write_text(str(os.getppid()))
        old = time.time() - 7 * 3600
        os.utime(lock, (old, old))
        with patch("app.fileio._boot_time", return_value=time.time() - 30 * 86400), patch("app.fileio._started", return_value=time.time() - 30 * 86400):
            code, _ = self.run_stage(lambda *a: None)
        self.assertEqual(code, 2)
        log = (self.root / "app/data/logs/analyst_signals_2026-10-02.log").read_text(encoding="utf-8")
        self.assertIn(f"is held by process {os.getppid()}, for 7.0 hours (more than staleAfterHours 6)", log)
        lock.write_text(str(dead_pid()))
        code, _ = self.run_stage(lambda *a: None)
        self.assertEqual(code, 0)



class KnownSymbolsTests(unittest.TestCase):
    """The symbols the Stock Analyst tracks: today's live buckets, the ledger's tickers, the kept targets' picks and the seed rows until
    the first ledger run, not every stock the store holds (review I2; review 2 I-A)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "config.json").write_text(META, encoding="utf-8")
        self.cfg = {"paths": {"analyst": str(self.root / "analyst"), "metadataConfig": str(self.root / "config.json"),
                              "seed": str(self.root / "seed.csv")}}  # fmt: skip
        days = weekdays("2026-09-01", "2026-09-25")
        caps = pd.DataFrame({"symbol": ["AAA", "BBB", "OUT"], "date": ["2026-09-01", "2026-09-01", "2026-09-01"],
                             "market_cap": [3e12, 2e11, 2e11]})  # fmt: skip
        later = pd.DataFrame({"symbol": ["AAA", "BBB"], "date": "2026-09-22", "market_cap": [3e12, 2e11]})  # OUT left the buckets
        self.md = make_store(self.root, [bars(t, days) for t in ("AAA", "BBB", "OUT", "HELD", "PERSONAL")], caps=pd.concat([caps, later]))
        self.addCleanup(self.md.close)

    def ledger_files(self, book=(), fills=()):
        folder = self.root / "analyst/ledger"
        folder.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"ticker": list(book), "qty": 1, "avg_price": 1.0}).to_csv(folder / "book.csv", index=False)
        pd.DataFrame({"ticker": list(fills), "side": "BUY"}).to_csv(folder / "fills.csv", index=False)

    def test_todays_live_buckets(self):
        self.assertEqual(common.known_symbols(self.cfg, self.md, "2026-09-21"), {"AAA", "BBB", "OUT"})
        self.assertEqual(common.known_symbols(self.cfg, self.md, "2026-09-25"), {"AAA", "BBB"})  # a stock outside every bucket is not

    def test_the_ledgers_book_and_fills_stay_tracked_after_leaving_the_buckets(self):
        self.ledger_files(book=["OUT"], fills=["HELD"])
        self.assertEqual(common.known_symbols(self.cfg, self.md, "2026-09-25"), {"AAA", "BBB", "OUT", "HELD"})  # PERSONAL: untracked

    def targets(self, day, picks, status="ok", name=None):
        folder = self.root / "analyst/targets"
        folder.mkdir(parents=True, exist_ok=True)
        t = {"status": status, "rebalanceDate": day, "buckets": {b: {"selected": [{"ticker": p} for p in ps]} for b, ps in picks.items()}}
        (folder / (name or f"targets_{day}.json")).write_text(json.dumps(t), encoding="utf-8")

    def test_the_kept_targets_picks_stay_tracked_after_leaving_the_buckets(self):
        """A pick bought on the execution day stays tracked when the ledger first records it on a day its stock has left the daily caps
        buckets (review 2 I-A): every selected ticker of a kept targets file counts, a superseded one too; a file not ok doesn't."""
        self.targets("2026-09-18", {"SmallCap": ["OUT"], "MidCap": ["AAA"]})
        self.targets("2026-09-11", {"SmallCap": ["HELD"]}, name="targets_2026-09-11.superseded_220000.json")
        self.targets("2026-09-04", {"SmallCap": ["PERSONAL"]}, status="failed")
        (self.root / "analyst/targets/targets_2026-08-28.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(common.known_symbols(self.cfg, self.md, "2026-09-25"), {"AAA", "BBB", "OUT", "HELD"})

    def test_seed_rows_are_tracked_until_the_first_ledger_run_is_done(self):
        (self.root / "seed.csv").write_text("ticker,qty,entry_date,entry_price\nOUT ,10,2026-08-01,100\n,1,2026-08-01,1\n", encoding="utf-8")
        self.assertEqual(common.known_symbols(self.cfg, self.md, "2026-09-25"), {"AAA", "BBB", "OUT"})
        (self.root / "analyst").mkdir()
        (self.root / "analyst/seed.done").write_text("2026-09-25", encoding="utf-8")
        self.assertEqual(common.known_symbols(self.cfg, self.md, "2026-09-25"), {"AAA", "BBB"})

    def test_a_seed_row_the_store_does_not_know_is_not_tracked(self):
        """A hand-typed seed row counts only when the store holds its symbol: a typo stays untracked, so the ledger's first run skips
        and names it rather than booking a SEED buy and an ESTIMATED sell for a trade that never happened (review 3 I-C)."""
        (self.root / "seed.csv").write_text("ticker,qty,entry_date,entry_price\nLEFTT,10,2026-08-01,100\nOUT,10,2026-08-01,100\n", encoding="utf-8")
        self.assertEqual(common.known_symbols(self.cfg, self.md, "2026-09-25"), {"AAA", "BBB", "OUT"})

    def test_a_malformed_seed_file_is_a_note_for_signals_and_an_error_for_the_ledger(self):
        """An empty seed file, or one without a ticker column, adds no rows and one note naming it when the caller takes notes (signals);
        without notes (the ledger's first run) it raises a ValueError naming the file (review 3 m3)."""
        for text in ("", "symbol,qty\nOUT,10\n"):
            with self.subTest(text=text):
                (self.root / "seed.csv").write_text(text, encoding="utf-8")
                notes = []
                self.assertEqual(common.known_symbols(self.cfg, self.md, "2026-09-25", notes), {"AAA", "BBB"})
                self.assertEqual(len(notes), 1)
                self.assertIn(str(self.root / "seed.csv"), notes[0])
                with self.assertRaisesRegex(ValueError, "seed file"):
                    common.known_symbols(self.cfg, self.md, "2026-09-25")

    def test_a_seed_file_open_in_another_program_is_a_note_for_signals_and_an_error_for_the_ledger(self):
        """Final review M-3: Excel holding the seed file makes the read raise PermissionError (an OSError), which escaped the
        ValueError handler, so Signals failed instead of warning."""
        (self.root / "seed.csv").write_text("ticker,qty\nOUT,10\n", encoding="utf-8")
        with patch.object(common.pd, "read_csv", side_effect=PermissionError(13, "Permission denied")):
            notes = []
            self.assertEqual(common.known_symbols(self.cfg, self.md, "2026-09-25", notes), {"AAA", "BBB"})
            self.assertEqual(len(notes), 1)
            self.assertIn(f"the seed file {self.root / 'seed.csv'} can't be read (Permission denied)", notes[0])
            with self.assertRaisesRegex(ValueError, "seed file .* can't be read"):
                common.known_symbols(self.cfg, self.md, "2026-09-25")


class ExposedNumberValidation(unittest.TestCase):
    def bad(self, mutate):
        c = cfg()
        mutate(c)
        with self.assertRaises(ValueError):
            common.validate(c)

    def test_shipped_defaults_equal_the_previously_hardcoded_values(self):
        c = cfg()
        self.assertEqual(c["selector"]["bearScore"]["windows"], {"shortDays": 20, "longDays": 63, "hitDays": 20, "volDays": 20, "ddDays": 63})
        self.assertEqual((c["selector"]["minMomentum"], c["selector"]["trendBuffer"], c["selector"]["bearScore"]["confirmThreshold"]), (0.0, 0.0, 0.0))
        self.assertEqual((c["regime"]["momentumThreshold"], c["regime"]["unknownExtra"]), (0.0, 9))

    def test_new_keys_are_range_and_type_checked(self):
        self.bad(lambda c: c["selector"]["bearScore"]["windows"].update(longDays=1))
        self.bad(lambda c: c["selector"]["bearScore"]["windows"].update(hitDays=2.5))
        self.bad(lambda c: c["selector"]["bearScore"]["windows"].update(extraDays=20))
        self.bad(lambda c: c["selector"]["bearScore"].update(confirmThreshold="0"))
        self.bad(lambda c: c["selector"].update(minMomentum=-2))
        self.bad(lambda c: c["selector"].update(trendBuffer="x"))
        self.bad(lambda c: c["regime"].update(unknownExtra=-1))
        self.bad(lambda c: c["regime"].update(unknownExtra=True))
        self.bad(lambda c: c["regime"].update(momentumThreshold=None))

    def test_min_rows_follows_unknown_extra(self):
        self.bad(lambda c: c["regime"].update(unknownExtra=10))  # 200 + 10 + 1 > 210
        c = cfg()
        c["regime"].update(unknownExtra=0, minRows=201)
        common.validate(c)

    def test_a_missing_new_key_is_valid(self):
        c = cfg()
        for k in ("minMomentum", "trendBuffer"):
            c["selector"].pop(k)
        for k in ("windows", "confirmThreshold"):
            c["selector"]["bearScore"].pop(k)
        for k in ("momentumThreshold", "unknownExtra"):
            c["regime"].pop(k)
        common.validate(c)


if __name__ == "__main__":
    unittest.main()
