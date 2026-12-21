"""Signals end to end on a synthetic data tree and a temp market data store: gates, regime, selection, delta, target file, replay."""

import argparse
import copy
import json
import logging
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import pandas as pd

from app.analyst import common, signals
from app.analyst.common import Report
from app.cli import Gate
from app.shared.clock import IST
from app.shared.market import COLS, Calendar
from marketdata.errors import Busy
from tests.app.store_helpers import make_store, status_sessions

LOG = logging.getLogger("test.signals")
CFG = common.load_config()  # read before the tests change the working directory
CAPS = {"LargeCap": 3e12, "MidCap": 1e12, "SmallCap": 2e11}  # a market cap in each of config.json's buckets
META = Path("app/config/config.json").read_text(encoding="utf-8")
FRIDAY = "2026-09-25"
NOW = datetime(2026, 9, 25, 21, 30, tzinfo=IST)
SUNDAY = datetime(2026, 9, 27, 21, 30, tzinfo=IST)


def args(**kw):
    return argparse.Namespace(force=kw.get("force", False), as_of=kw.get("as_of"), check=False)


def rows(ticker: str, days, start: float, step: float, volume: float = 1e7) -> pd.DataFrame:
    price = [start + step * i for i in range(len(days))]
    return pd.DataFrame({"Ticker": ticker, "Date": days, "Open": price, "High": price, "Low": price, "Close": price,
                         "AdjClose": price, "Volume": int(volume)})[COLS]


class Env(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        self.cfg = copy.deepcopy(CFG)
        self.cfg["placeholders"] = False
        self.cfg["composition"] = {"LargeCap": 0, "MidCap": 0, "SmallCap": 1}  # pinned: tests must not follow the live config
        self.cfg["paths"] = {k: str(self.root / v) for k, v in {
            "analyst": "data/analyst", "market": "data/market", "upstreamStorage": "data/storage",
            "metadataConfig": "config/config.json", "calendar": "config/cal.json", "seed": "config/seed.csv", "logs": "data/logs"}.items()}
        (self.root / "config").mkdir()
        (self.root / "config/config.json").write_text(META, encoding="utf-8")
        self.analyst = self.root / "data/analyst"
        self.holidays = ["2026-10-02"]
        self.frames: dict[str, pd.DataFrame] = {}
        self.caps: dict[str, str] = {}  # symbol -> bucket
        self.gaps: list[str] = []
        self.running: datetime | None = None  # an update still writing, its last write then (make_store's running)
        self.days = [d.date().isoformat() for d in pd.bdate_range(end=FRIDAY, periods=400)]
        self.index(self.days)

    def set_calendar(self, holidays):
        self.holidays = holidays

    def index(self, days, close=None):
        self.frames["^NSEI"] = rows("^NSEI", days, 10000, 10) if close is None else rows("^NSEI", days, 10000, 0).assign(Close=close)

    def stored(self, ticker, days, step, volume=1e7):
        self.frames[ticker] = rows(ticker, days, 100, step, volume)

    def small_cap(self, specs: dict):
        """specs: ticker -> (step, volume, last_day). Writes prices and the day's market caps: the specs in SmallCap, LAX and MIX in
        LargeCap and MidCap."""
        self.caps = {"LAX": "LargeCap", "MIX": "MidCap", **dict.fromkeys(specs, "SmallCap")}
        for t in [t for t in self.frames if not t.startswith("^")]:
            del self.frames[t]
        for t, (step, volume, last_day) in specs.items():
            self.stored(t, [d for d in self.days[-220:] if d <= last_day], step, volume)

    def store(self):
        caps = pd.DataFrame({"symbol": list(self.caps), "date": FRIDAY, "market_cap": [CAPS[b] for b in self.caps.values()]})
        md = make_store(self.root, list(self.frames.values()), holidays=self.holidays, caps=caps, gaps=self.gaps, running=self.running)
        self.addCleanup(md.close)
        return md

    def run_signals(self, now=NOW, **kw):
        report = Report("signals")
        signals.run(self.cfg, now, LOG, report, args(**kw), self.store())
        return report

    def targets(self) -> dict:
        return json.loads((self.analyst / "targets" / f"targets_{FRIDAY}.json").read_text(encoding="utf-8"))

    def ledger(self, positions: list[tuple], ltp: dict, good="2026-09-25", untracked=()):
        (self.analyst / "ledger").mkdir(parents=True, exist_ok=True)
        pd.DataFrame(positions, columns=["ticker", "qty", "avg_price"]).to_csv(self.analyst / "ledger/book.csv", index=False)
        (self.analyst / "snapshots").mkdir(exist_ok=True)
        snap = {"fetchedAt": good, "endpoint": "holdings", "rows": [{"tradingsymbol": f"{t}-EQ", "ltp": p} for t, p in ltp.items()]}
        (self.analyst / f"snapshots/holdings_{good}.json").write_text(json.dumps(snap), encoding="utf-8")
        (self.analyst / "analyst_status.json").write_text(json.dumps({"ledger": {"lastGoodRunDate": good, "untracked": list(untracked)}}), encoding="utf-8")


class TargetsTests(Env):
    SPECS = {"FAST": (3.0, 1e7, FRIDAY), "MID": (2.0, 1e7, FRIDAY), "SLOW": (1.0, 1e7, FRIDAY), "OLD": (2.5, 1e7, "2026-09-24"),
             "GONE": (2.0, 1e7, "2026-09-17"), "THIN": (2.2, 1e3, FRIDAY)}  # GONE: no bar in the last 5 sessions, so inactive

    def setUp(self):
        super().setUp()
        self.cfg["selector"]["maxMissingShare"] = 0.2  # OLD has no row on the date: 1 of 6
        for b in self.cfg["strategies"]["BULL"].values():
            b["top_n"] = 2  # these tests are about the file, not the shipped top_n
        self.small_cap(self.SPECS)

    def test_writes_the_target_file_with_the_agreed_schema(self):
        report = self.run_signals()
        t = self.targets()
        self.assertEqual((t["schemaVersion"], t["status"], t["rebalanceDate"], t["executionDate"]), (1, "ok", FRIDAY, "2026-09-28"))
        self.assertEqual(t["regime"]["active"], "BULL")
        self.assertEqual(t["regime"]["persistenceWeeks"], 4)
        small = t["buckets"]["SmallCap"]
        self.assertEqual([p["ticker"] for p in small["selected"]], ["FAST", "MID"])  # top_n 2 in BULL
        self.assertEqual([p["rank"] for p in small["selected"]], [1, 2])
        self.assertEqual(small["excluded"], {"inactive": 1, "noRowOnRebalanceDate": 1, "insufficientHistory": 0, "noPriceData": 0, "illiquid": 1})
        self.assertEqual(small["universe"], 6)
        self.assertEqual((small["universeFile"], small["universeSymbols"]), (FRIDAY, sorted(self.SPECS)))  # what a replay falls back on
        self.assertEqual((t["buckets"]["LargeCap"]["universeFile"], t["buckets"]["LargeCap"]["universeSymbols"]), (FRIDAY, ["LAX"]))
        self.assertEqual(t["buckets"]["LargeCap"]["selected"], [])  # composition weight 0: no selection
        self.assertEqual(t["composition"], {"LargeCap": 0, "MidCap": 0, "SmallCap": 1})
        self.assertEqual(t["limits"], {"maxPositionDrawdownPct": 0.17, "maxPortfolioDrawdownPct": 0.5})
        self.assertEqual(t["delta"], {"available": False, "drop": []})  # the Ledger has not run
        self.assertIsNone(small["selected"][0]["status"])
        self.assertGreater(small["selected"][0]["estRoundTripCostInr"], 0)
        self.assertEqual(small["selected"][0]["refNotionalInr"], 20000)
        self.assertTrue((self.analyst / "regime/regime_history.csv").exists())
        self.assertEqual((report.block["selectedCount"], report.block["targetsFile"]), (2, f"targets/targets_{FRIDAY}.json"))
        self.assertTrue(any("holdings unavailable" in line for line in report.lines))

    def test_a_malformed_seed_file_is_a_warning_not_a_failure(self):
        """Before the ledger's first run, signals reads the seed rows to know what is tracked; a seed file it can't read (empty, or no
        ticker column) is a digest warning naming it, and the targets are still written (review 3 m3)."""
        for text in ("", "symbol,qty\nFAST,10\n"):
            with self.subTest(text=text):
                (self.root / "config/seed.csv").write_text(text, encoding="utf-8")
                report = self.run_signals(force=True)
                self.assertEqual((report.error, self.targets()["status"]), (None, "ok"))
                self.assertEqual(len([line for line in report.lines if "seed file" in line]), 1)

    def test_delta_keep_add_drop_capital_and_costs(self):
        self.ledger([("FAST", 10, 300.0), ("OLDHOLD", 20, 50.0), ("LAX", 5, 400.0)], {"FAST": 320.0, "OLDHOLD": 40.0, "LAX": 410.0}, untracked=["ABCD"])
        self.caps["OLDHOLD"] = "LargeCap"  # OLDHOLD gets a bucket from the market caps; LAX sits in the weight-0 LargeCap bucket
        self.run_signals()
        t = self.targets()
        statuses = {p["ticker"]: p["status"] for p in t["buckets"]["SmallCap"]["selected"]}
        self.assertEqual(statuses, {"FAST": "KEEP", "MID": "ADD"})
        keep = t["buckets"]["SmallCap"]["selected"][0]
        self.assertEqual(keep["refNotionalInr"], 3200.0)  # 10 shares at the snapshot ltp
        drops = {d["ticker"]: d for d in t["delta"]["drop"]}
        self.assertEqual(set(drops), {"OLDHOLD", "LAX"})
        self.assertEqual((drops["LAX"]["bucket"], drops["LAX"]["reason"]), ("LargeCap", "NO_ALLOCATION"))
        self.assertEqual(drops["OLDHOLD"]["reason"], "NO_ALLOCATION")  # it too is listed in the weight-0 LargeCap file
        self.assertEqual((drops["LAX"]["qty"], drops["LAX"]["avgCost"], drops["LAX"]["ltp"]), (5, 400.0, 410.0))
        self.assertGreater(drops["LAX"]["estExitCostInr"], 0)
        cap = t["capital"]
        self.assertEqual((cap["investedCostInr"], cap["investedMarketValueInr"], cap["holdingsAsOf"]), (3000 + 1000 + 2000, 3200 + 800 + 2050, "2026-09-25"))
        self.assertEqual(cap["totalInr"], cap["floatingInr"] + cap["investedCostInr"])
        self.assertEqual(t["untracked"], ["ABCD"])

    def test_held_ticker_in_no_bucket_is_dropped_as_not_selected_with_null_bucket(self):
        self.ledger([("ORPHAN", 1, 10.0)], {"ORPHAN": 11.0})
        self.run_signals()
        d = self.targets()["delta"]["drop"][0]
        self.assertEqual((d["ticker"], d["bucket"], d["reason"]), ("ORPHAN", None, "NOT_SELECTED"))

    def test_stale_holdings_snapshot_omits_delta_even_with_a_fresh_ledger_date(self):
        self.ledger([("FAST", 10, 300.0)], {"FAST": 320.0})
        (self.analyst / "snapshots/holdings_2026-09-25.json").rename(self.analyst / "snapshots/holdings_2026-09-10.json")
        self.run_signals()
        self.assertFalse(self.targets()["delta"]["available"])

    def test_stale_ledger_omits_delta(self):
        self.ledger([("FAST", 10, 300.0)], {"FAST": 320.0}, good="2026-09-20")
        report = self.run_signals()
        t = self.targets()
        self.assertEqual(t["delta"], {"available": False, "drop": []})
        self.assertTrue(any("holdings unavailable" in line for line in report.lines))

    def test_unknown_regime_drops_every_holding(self):
        self.index(self.days[-215:])  # 215 rows: raw regime exists but is never activated
        self.ledger([("FAST", 10, 300.0)], {"FAST": 320.0})
        self.cfg["regime"]["persistenceWeeks"] = 40
        self.run_signals()
        t = self.targets()
        self.assertEqual(t["regime"]["active"], "Unknown")
        self.assertEqual(t["buckets"]["SmallCap"]["selected"], [])
        self.assertEqual(t["delta"]["drop"][0]["reason"], "UNKNOWN_REGIME")

    def test_bear_regime_uses_the_composite_ranking(self):
        self.index(self.days, [10000 - 10 * i for i in range(400)])  # steady decline: raw BEAR, activates at once
        self.run_signals()
        t = self.targets()
        self.assertEqual(t["regime"]["active"], "BEAR")
        picks = t["buckets"]["SmallCap"]["selected"]
        self.assertEqual({p["ticker"] for p in picks}, {"FAST", "MID", "SLOW"})  # the only qualifiers; top_n is 8
        self.assertTrue(all("score" in p for p in picks))


    def test_keep_rank_writes_the_reserve_after_the_selected_names(self):
        self.cfg["selector"]["keepRank"] = 3
        self.run_signals()
        small = self.targets()["buckets"]["SmallCap"]
        self.assertEqual(([p["ticker"] for p in small["selected"]], [p["ticker"] for p in small["reserve"]]), (["FAST", "MID"], ["SLOW"]))
        self.assertEqual(small["reserve"][0]["rank"], 3)

    def test_monthly_schedule_writes_targets_only_on_the_last_week_of_the_month(self):
        self.cfg["rebalance"]["schedule"] = "monthly"  # FRIDAY 2026-09-25 is the last Friday of September
        self.run_signals()
        self.assertTrue((self.analyst / "targets" / f"targets_{FRIDAY}.json").exists())
        (self.analyst / "targets" / f"targets_{FRIDAY}.json").unlink()
        (self.analyst / "regime" / "regime_history.csv").unlink()
        with mock.patch.object(signals.Calendar, "scheduled", return_value=False):
            report = self.run_signals()
        self.assertFalse((self.analyst / "targets" / f"targets_{FRIDAY}.json").exists())
        self.assertTrue((self.analyst / "regime" / "regime_history.csv").exists())  # the Risk Manager still reads the weekly regime
        self.assertTrue(report.quiet)


class GateTests(Env):
    def setUp(self):
        super().setUp()
        self.small_cap({"FAST": (3.0, 1e7, FRIDAY), "MID": (2.0, 1e7, FRIDAY)})

    def test_placeholders_and_empty_calendar_fail_the_run(self):
        self.cfg["placeholders"] = True
        with self.assertRaisesRegex(ValueError, "placeholders"):
            self.run_signals()
        self.cfg["placeholders"] = False
        self.set_calendar([])
        with self.assertRaisesRegex(ValueError, "no holidays"):
            self.run_signals()

    def test_market_data_not_ready_is_a_gate_not_a_failure(self):
        md = self.store()
        with mock.patch.object(type(md), "status", side_effect=Busy("held")), self.assertRaisesRegex(Gate, "still writing"):
            signals.run(self.cfg, NOW, LOG, Report("signals"), args(), md)
        for t, f in self.frames.items():
            self.frames[t] = f[f.Date < FRIDAY]
        with self.assertRaisesRegex(Gate, f"missing 1 final session\\(s\\): {FRIDAY}"):
            self.run_signals()
        with self.assertRaisesRegex(Gate, f"stock bars through 2026-09-24, not {FRIDAY} yet"):
            self.run_signals(now=datetime(2026, 9, 25, 19, 30, tzinfo=IST))  # before 20:00 Friday is not final, so nothing is missing

    def test_a_store_mid_update_is_a_gate(self):
        """The rebalance day's bars and index are in while the update still runs (actions, caps not yet): wait (review C1, I6)."""
        self.running = NOW - timedelta(minutes=10)
        with self.assertRaisesRegex(Gate, "a market data update or backfill is still running \\(run 2"):
            self.run_signals()
        self.assertFalse((self.analyst / "targets" / f"targets_{FRIDAY}.json").exists())
        self.running = SUNDAY - timedelta(minutes=10)
        report = self.run_signals(now=SUNDAY)  # the week's last attempt: the "no targets" failure
        self.assertIn(f"no targets for week of {FRIDAY}: a market data update or backfill is still running", report.error)

    def test_the_gate_reads_the_status_in_the_snapshot_of_the_reads_it_guards(self):
        """No update can start between the "no run in progress" check and the reads it guards: one reading() session (review 2 I-B)."""
        md = self.store()
        with status_sessions(md) as seen:
            signals.run(self.cfg, NOW, LOG, Report("signals"), args(), md)
        self.assertTrue((self.analyst / "targets" / f"targets_{FRIDAY}.json").exists())
        self.assertTrue(seen and all(seen), seen)

    def test_a_store_held_by_the_update_on_any_read_is_a_gate(self):
        """Busy on the calendar, the regime index or the price panel is a gate (exit 3), never a failure; on the last attempt it is the
        "no targets" failure (review I5)."""
        md = self.store()
        for method in ("calendar", "index", "panel"):
            with self.subTest(method), mock.patch.object(type(md), method, side_effect=Busy("held")):
                with self.assertRaisesRegex(Gate, "the market data update is still writing the store"):
                    signals.run(self.cfg, NOW, LOG, Report("signals"), args(), md)
                report = Report("signals")
                signals.run(self.cfg, SUNDAY, LOG, report, args(), md)
                self.assertIn("no targets for week of", report.error)
                self.assertIn("the market data update is still writing the store", report.error)

    def test_a_stock_without_the_days_row_and_a_surveillance_gap_do_not_hold_the_gate(self):
        self.frames["MID"] = self.frames["MID"][self.frames["MID"].Date < FRIDAY]
        self.cfg["selector"]["maxMissingShare"] = 0.5
        self.gaps = ["2026-09-24"]
        self.run_signals()
        self.assertTrue((self.analyst / "targets" / f"targets_{FRIDAY}.json").exists())

    def test_the_regime_index_row_check_stands_behind_the_gate(self):
        self.cfg["regime"]["index"] = "^NSEBANK"  # the gate checks the NIFTY 50 benchmark; the regime may read another index
        self.frames["^NSEBANK"] = rows("^NSEBANK", self.days[:-1], 10000, 10)
        with self.assertRaisesRegex(Gate, "no row"):
            self.run_signals()

    def test_stale_caps_fail_a_bucket_selected_from_and_only_warn_for_one_that_is_not(self):
        with mock.patch.object(signals.selector, "bucket_universe", side_effect=lambda md, cfg, rules, b, day: (FRIDAY, ["FAST", "MID"])
                               if b == "SmallCap" else (_ for _ in ()).throw(ValueError("the market caps of 2026-01-02 are older than 7 days"))):
            report = self.run_signals()
        self.assertTrue((self.analyst / "targets" / f"targets_{FRIDAY}.json").exists())
        self.assertTrue(any(line.startswith("WARNING LargeCap") and "older than" in line for line in report.lines))
        self.caps = {}  # no caps at all: every bucket fails, and SmallCap is selected from
        with self.assertRaisesRegex(ValueError, "no market caps"):
            self.run_signals(force=True)

    def test_bear_with_short_windows_counts_unscorable_tickers_instead_of_crashing(self):
        self.frames["^NSEI"] = rows("^NSEI", self.days, 10000, -10)
        for regime_ in self.cfg["strategies"].values():
            regime_["SmallCap"].update(lookback=20, stock_trend_ma=20)
        self.small_cap({"FAST": (3.0, 1e7, FRIDAY)})
        self.stored("FAST", self.days[-40:], 3.0)  # 40 rows: enough for MA 20, short of 70
        self.run_signals()
        t = self.targets()["buckets"]["SmallCap"]
        self.assertEqual((t["selected"], t["excluded"]["insufficientHistory"]), ([], 1))

    def test_missing_benchmark_row_for_the_rebalance_date_is_a_gate(self):
        self.index(self.days[:-1])
        with self.assertRaisesRegex(Gate, f"missing 1 final session\\(s\\): {FRIDAY}"):
            self.run_signals()

    def test_a_selected_bucket_with_no_symbols_is_a_gate(self):
        """B-5: an empty bucket file used to select nothing with status ok, and Risk then sold every holding in the bucket."""
        self.caps = {"LAX": "LargeCap", "MIX": "MidCap"}  # the day's caps put no name in SmallCap, the bucket selected from
        with self.assertRaisesRegex(Gate, f"SmallCap: the live cap bucket holds no symbols on {FRIDAY}"):
            self.run_signals()

    def test_too_many_tickers_missing_on_the_date_is_a_gate(self):
        self.stored("MID", [d for d in self.days[-220:] if d <= "2026-09-24"], 2.0)
        with self.assertRaisesRegex(Gate, "no row"):
            self.run_signals()

    def test_final_sunday_attempt_turns_a_gate_into_a_no_targets_failure(self):
        for t, f in self.frames.items():
            self.frames[t] = f[f.Date < FRIDAY]
        report = self.run_signals(now=SUNDAY)
        self.assertIn(f"no targets for week of {FRIDAY}", report.error)
        with self.assertRaises(Gate):  # an earlier attempt just retries
            self.run_signals(now=datetime(2026, 9, 26, 21, 30, tzinfo=IST))

    def test_week_without_a_trading_day_does_nothing(self):
        self.set_calendar([f"2026-09-2{d}" for d in range(1, 6)])
        report = self.run_signals(now=datetime(2026, 9, 24, 21, 30, tzinfo=IST))
        self.assertTrue(report.quiet)


class RerunAndReplayTests(Env):
    def setUp(self):
        super().setUp()
        self.small_cap({"FAST": (3.0, 1e7, FRIDAY), "MID": (2.0, 1e7, FRIDAY)})

    def test_rerun_is_a_no_op_until_forced_then_supersedes(self):
        self.run_signals()
        path = self.analyst / "targets" / f"targets_{FRIDAY}.json"
        before = path.read_text(encoding="utf-8")
        self.assertTrue(self.run_signals().quiet)
        self.assertEqual(path.read_text(encoding="utf-8"), before)
        self.run_signals(force=True)
        self.assertEqual(len(list((self.analyst / "targets").glob("targets_*.superseded_*.json"))), 1)

    def test_replay_prints_and_writes_nothing(self):
        import contextlib
        import io

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            report = self.run_signals(now=datetime(2026, 11, 20, 12, 0, tzinfo=IST), as_of="2026-09-26")
        self.assertTrue(report.quiet)
        self.assertEqual(json.loads(out.getvalue())["rebalanceDate"], FRIDAY)
        self.assertFalse(self.analyst.exists())

    def test_replay_rejects_a_bad_or_too_early_date(self):
        with self.assertRaises(ValueError):
            self.run_signals(as_of="26-09-2026")
        with self.assertRaisesRegex(ValueError, "before the first rebalance"):
            self.run_signals(as_of="2000-01-01")

    def test_force_never_overwrites_a_previous_superseded_copy(self):
        for _ in range(3):
            self.run_signals(force=True)
        self.assertEqual(len(list((self.analyst / "targets").glob("targets_*.superseded_*.json"))), 2)

    def test_replay_gives_the_same_regime_as_the_live_run(self):
        import contextlib
        import io

        self.run_signals()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.run_signals(as_of=FRIDAY)
        self.assertEqual(json.loads(out.getvalue())["regime"], self.targets()["regime"])

    def replay(self, as_of: str) -> dict:
        import contextlib
        import io

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.run_signals(as_of=as_of)
        return json.loads(out.getvalue())

    def test_replay_uses_the_recorded_universe_when_the_store_has_no_market_caps_for_it(self):
        """A replay of a past rebalance whose market caps the store no longer holds (a rebuilt store) takes the universe the
        rebalance's own targets file recorded, and still writes nothing."""
        self.run_signals()
        stored = self.targets()
        self.caps = {}
        before = sorted((p.name, p.stat().st_mtime_ns) for p in self.analyst.rglob("*"))
        replayed = self.replay(FRIDAY)
        for b, e in stored["buckets"].items():
            got = replayed["buckets"][b]
            self.assertEqual((got["universeFile"], got["universeSymbols"], got["universe"]), (FRIDAY, e["universeSymbols"], e["universe"]), b)
            self.assertEqual([p["ticker"] for p in got["selected"]], [p["ticker"] for p in e["selected"]], b)
        self.assertEqual(sorted((p.name, p.stat().st_mtime_ns) for p in self.analyst.rglob("*")), before)

    def test_replay_without_market_caps_or_a_recorded_universe_fails_naming_both(self):
        self.run_signals()
        t = self.targets()
        for e in t["buckets"].values():  # a targets file written before the universe was recorded
            del e["universeFile"], e["universeSymbols"]
        (self.analyst / "targets" / f"targets_{FRIDAY}.json").write_text(json.dumps(t), encoding="utf-8")
        self.caps = {}
        want = f"no market caps on or before {FRIDAY}, and no stored targets_{FRIDAY}.json records the SmallCap universe"
        with self.assertRaisesRegex(ValueError, want):
            self.replay(FRIDAY)
        (self.analyst / "targets" / f"targets_{FRIDAY}.json").unlink()
        with self.assertRaisesRegex(ValueError, want):
            self.replay(FRIDAY)

    def test_replay_prefers_the_store_market_caps_to_the_recorded_universe(self):
        self.run_signals()
        t = self.targets()
        live = t["buckets"]["SmallCap"]["universeSymbols"]
        t["buckets"]["SmallCap"]["universeSymbols"] = ["FAST"]
        (self.analyst / "targets" / f"targets_{FRIDAY}.json").write_text(json.dumps(t), encoding="utf-8")
        self.assertNotEqual(live, ["FAST"])
        self.assertEqual(self.replay(FRIDAY)["buckets"]["SmallCap"]["universeSymbols"], live)

    def test_old_target_files_are_deleted_by_retention(self):
        folder = self.analyst / "targets"
        folder.mkdir(parents=True)
        for name in ("targets_2020-01-03.json", "targets_2020-01-10.superseded_101010.json", "targets_2026-09-18.json"):
            (folder / name).write_text("{}")
        self.run_signals()
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["targets_2026-09-18.json", f"targets_{FRIDAY}.json"])


class HelperTests(unittest.TestCase):
    def test_execution_date_skips_weekends_and_holidays(self):
        from datetime import date

        cal = Calendar({"2026-09-28": "holiday", "2026-09-26": "special"})  # Monday holiday, Saturday special session
        self.assertEqual(cal.execution_date(date(2026, 9, 25)), date(2026, 9, 29))

    def test_last_attempt_is_the_one_before_the_retry_window_closes(self):
        self.assertTrue(signals.is_last_attempt(SUNDAY, CFG))
        self.assertFalse(signals.is_last_attempt(datetime(2026, 9, 27, 20, 30, tzinfo=IST), CFG))
        self.assertFalse(signals.is_last_attempt(NOW, CFG))

    def test_tracked_symbol_strips_series_only_for_known_tickers(self):
        known = {"TATASTEEL", "BAJAJ-AUTO", "M&M"}
        self.assertEqual(common.tracked_symbol("TATASTEEL-EQ", known), "TATASTEEL")
        self.assertEqual(common.tracked_symbol("BAJAJ-AUTO-EQ", known), "BAJAJ-AUTO")
        self.assertEqual(common.tracked_symbol("BAJAJ-AUTO", known), "BAJAJ-AUTO")
        self.assertEqual(common.tracked_symbol("M&M-BE", known), "M&M")
        self.assertIsNone(common.tracked_symbol("UNKNOWN-EQ", known))


if __name__ == "__main__":
    unittest.main()
