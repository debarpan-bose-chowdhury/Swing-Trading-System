"""Evaluator statistics, tax estimate and the Evaluate stage."""

import argparse
import json
import math
import shutil
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import numpy as np
import pandas as pd

from app.adapters import market
from app.adapters.record import FILL_COLS, JOURNAL_COLS
from app.cli import Gate
from app.core.clock import IST
from app.report import evaluate, evaluator, tax
from app.services.common import Report, write_status
from marketdata.errors import Busy
from portfolio.core.events import Event
from portfolio.core.ports import RunRecord
from portfolio.store import sqlite as pstore
from tests.app.daily_helpers import DailyEnv, settings
from tests.app.live_helpers import FRIDAY, LOG, THURSDAY, Env
from tests.app.store_helpers import status_sessions


def series(values, start="2026-01-05"):
    days = [d.date().isoformat() for d in pd.bdate_range(start, periods=len(values))]
    return pd.Series(values, index=days, dtype=float)


class PerfTests(unittest.TestCase):
    def test_total_return_volatility_and_drawdown(self):
        r = series([0.10, -0.10, 0.05, 0.0])
        p = evaluator.perf(r, 0.0)
        self.assertAlmostEqual(p["totalReturn"], 1.1 * 0.9 * 1.05 - 1, places=6)
        self.assertAlmostEqual(p["volatility"], r.std(ddof=1) * math.sqrt(252), places=5)
        self.assertAlmostEqual(p["maxDrawdown"], -0.10, places=6)

    def test_drawdown_duration_runs_from_the_peak_to_recovery(self):
        curve = pd.Series([100, 90, 95, 100, 101, 99], index=["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09", "2026-01-12"], dtype=float)
        self.assertEqual(evaluator.drawdown_days(curve), 3)  # 5 Jan peak, recovered on the 8th
        unrecovered = curve.iloc[:3]
        self.assertEqual(evaluator.drawdown_days(unrecovered), 2)  # still under water on the 7th
        self.assertIsNone(evaluator.drawdown_days(curve.iloc[:1]))

    def test_drawdown_duration_uses_the_longest_spell(self):
        idx = [f"2026-01-{d:02d}" for d in (5, 6, 7, 8, 9, 12, 13, 14)]
        curve = pd.Series([100, 99, 101, 100, 99, 98, 99, 102], index=idx, dtype=float)
        self.assertEqual(evaluator.drawdown_days(curve), 7)  # peak 7 Jan, recovered 14 Jan; the 8-9 Jan dip was shorter

    def test_drawdown_duration_known_values(self):
        rising = pd.Series([1.0, 1.1, 1.2], index=["2024-01-01", "2024-02-01", "2024-03-01"])
        self.assertEqual(evaluator.drawdown_days(rising), 0)  # never under a peak
        a = pd.Series([1, 0.9, 1.0, 0.95, 1.05], index=["2024-01-01", "2024-03-01", "2024-04-01", "2024-05-01", "2024-06-10"], dtype=float)
        self.assertEqual(evaluator.drawdown_days(a), 91)  # 1 Jan to 1 Apr; the 1 Apr to 10 Jun spell is 70
        back = pd.Series([1.0, 0.9, 1.0], index=["2024-01-01", "2024-01-02", "2024-01-05"])
        self.assertEqual(evaluator.drawdown_days(back), 4)  # exactly back at the peak ends the spell

    def test_a_fall_on_the_first_day_is_a_drawdown(self):
        """D25: the peak started at the first day's value, so NAV 100, 95, 97 had no drawdown."""
        self.assertAlmostEqual(evaluator.perf(series([-0.05, 97 / 95 - 1]), 0.0)["maxDrawdown"], -0.05, places=6)

    def test_perf_reports_the_drawdown_rule(self):
        self.assertEqual(evaluator.perf(series([0.10, 0.05, 0.02]), 0.0)["drawdownDurationDays"], 0)  # a rising curve
        r = series([0.10, -0.10, 0.05, 0.10])
        self.assertEqual(evaluator.perf(r, 0.0)["drawdownDurationDays"], evaluator.drawdown_days((1 + r).cumprod()))

    def test_sharpe_sortino_cvar_and_ulcer(self):
        rng = np.random.default_rng(1)
        r = series(rng.normal(0.001, 0.01, 300))
        p = evaluator.perf(r, 0.055)
        ex = r - 0.055 / 252
        self.assertAlmostEqual(p["sharpe"], ex.mean() / r.std() * math.sqrt(252), places=5)
        down = math.sqrt((np.minimum(ex, 0) ** 2).mean())
        self.assertAlmostEqual(p["sortino"], ex.mean() / down * math.sqrt(252), places=5)
        self.assertAlmostEqual(p["cvar95"], r[r <= r.quantile(0.05)].mean(), places=6)
        self.assertGreater(p["ulcerIndex"], 0)
        self.assertAlmostEqual(p["calmar"], p["cagr"] / abs(p["maxDrawdown"]), places=4)

    def test_short_series_reports_nothing_instead_of_crashing(self):
        self.assertEqual(evaluator.perf(series([0.01]), 0.05), {})
        self.assertEqual(evaluator.versus(series([0.01, 0.02]), series([0.01, 0.02]), 0.05), {})

    def test_beta_alpha_and_capture(self):
        b = series([0.01, -0.02, 0.015, -0.01, 0.02, -0.005, 0.01, -0.015])
        v = evaluator.versus(b * 2, b, 0.0)
        self.assertAlmostEqual(v["beta"], 2.0, places=5)
        self.assertAlmostEqual(v["alphaAnnual"], 0.0, places=5)
        self.assertAlmostEqual(v["upCapture"], 2.0, places=5)
        self.assertAlmostEqual(v["downCapture"], 2.0, places=5)
        v = evaluator.versus(b + 0.001, b, 0.0)
        self.assertAlmostEqual(v["alphaAnnual"], 0.001 * 252, places=4)

    def test_xirr(self):
        self.assertAlmostEqual(evaluator.xirr([("2025-01-01", -1000.0), ("2026-01-01", 1100.0)]), 0.10, places=4)
        self.assertIsNone(evaluator.xirr([("2025-01-01", -1000.0), ("2026-01-01", -1100.0)]))
        # a deposit mid-way: 1000 grows to 1100, then 1000 more, ends at 2310 after another 10%
        self.assertAlmostEqual(evaluator.xirr([("2025-01-01", -1000.0), ("2026-01-01", -1000.0), ("2027-01-01", 2310.0)]), 0.10, places=2)

    def test_compound_return(self):
        self.assertAlmostEqual(evaluator.compound(series([0.1, 0.1])), 0.21)
        self.assertIsNone(evaluator.compound(series([])))


class WindowTests(Env):
    def frame(self, n=100, bear_from=60):
        idx = [d.date().isoformat() for d in pd.bdate_range("2026-01-05", periods=n)]
        rng = np.random.default_rng(3)
        df = pd.DataFrame({"actual": rng.normal(0.001, 0.01, n), "bench": rng.normal(0.0005, 0.01, n), "shadow": rng.normal(0.001, 0.01, n),
                           "regime": ["BULL"] * min(bear_from, n) + ["BEAR"] * max(n - bear_from, 0)}, index=idx)
        return df

    def navs(self, df):
        return pd.DataFrame({"date": df.index, "nav": 1000.0, "flow": 0.0, "positions_value": 500.0})

    def test_bear_period_statistics(self):
        df = self.frame()
        rep = evaluator.window_report(df, self.navs(df), self.cfg)
        bear = df[df.regime == "BEAR"]
        self.assertEqual(rep["bear"]["bearDays"], 40)
        self.assertAlmostEqual(rep["bear"]["strategyCompound"], round((1 + bear.actual).prod() - 1, 6), places=5)
        self.assertAlmostEqual(rep["bear"]["benchmarkCompound"], round((1 + bear.bench).prod() - 1, 6), places=5)
        self.assertEqual((rep["bear"]["negativeDaysStrategy"], rep["bear"]["negativeDaysBenchmark"]), (int((df.actual < 0).sum()), int((df.bench < 0).sum())))

    def test_regime_table_and_dominant_regime(self):
        rep = evaluator.window_report(self.frame(), self.navs(self.frame()), self.cfg)["regime"]
        self.assertEqual(rep["dominant"], "BULL")
        self.assertEqual((rep["byRegime"]["BULL"]["days"], rep["byRegime"]["BEAR"]["days"]), (60, 40))
        self.assertEqual(set(rep["byRegime"]["BEAR"]), {"days", "return", "volatility", "maxDrawdown"})

    def test_low_sample_flag_under_min_obs(self):
        df = self.frame(n=59)
        self.assertEqual(evaluator.window_report(df, self.navs(df), self.cfg)["flags"], ["LOW_SAMPLE"])
        df = self.frame(n=60)
        self.assertEqual(evaluator.window_report(df, self.navs(df), self.cfg)["flags"], [])

    def test_tracking_gap_is_actual_minus_shadow_total_return(self):
        df = self.frame()
        rep = evaluator.window_report(df, self.navs(df), self.cfg)
        self.assertAlmostEqual(rep["trackingGap"], round(evaluator.compound(df.actual) - evaluator.compound(df.shadow), 6), places=5)

    def test_windows_split_by_financial_and_calendar_year(self):
        idx = ["2026-03-30", "2026-03-31", "2026-04-01", "2026-04-02", "2027-01-04"]
        df = pd.DataFrame({"actual": 0.01, "bench": 0.01, "shadow": 0.01, "regime": "BULL"}, index=idx)
        w = evaluator.windows(df)
        self.assertEqual(set(w), {"inception", "trailing252", "fy:2025-26", "fy:2026-27", "cy:2026", "cy:2027"})
        self.assertEqual((len(w["fy:2025-26"]), len(w["fy:2026-27"]), len(w["cy:2026"])), (2, 3, 4))

    def test_xirr_is_used_when_the_window_has_flows(self):
        df = self.frame(n=70)
        navs = pd.DataFrame({"date": df.index, "nav": np.linspace(1000, 1300, 70), "flow": 0.0, "positions_value": 500.0})
        navs.loc[30, "flow"] = 100.0
        with_flow = evaluator.window_report(df, navs, self.cfg)["actual"]["cagr"]
        without = evaluator.window_report(df, navs.assign(flow=0.0), self.cfg)["actual"]["cagr"]
        self.assertNotEqual(with_flow, without)


class JournalEnv(Env):
    def journal(self, rows):
        out = []
        for i, (ticker, entry, exit_, entry_price, exit_price, qty, source) in enumerate(rows):
            net = (exit_price - entry_price) * qty - 10
            out.append(
                {
                    **dict.fromkeys(JOURNAL_COLS, ""),
                    "trade_id": f"{ticker}-{exit_}-{i}",
                    "ticker": ticker,
                    "qty": qty,
                    "entry_date": entry,
                    "entry_price": entry_price,
                    "exit_date": exit_,
                    "exit_price": exit_price,
                    "net_pl": net,
                    "pl": net + 10,
                    "est_charges": 10,
                    "source": source,
                }
            )
        return pd.DataFrame(out, columns=JOURNAL_COLS).astype(str)


class TaxTests(JournalEnv):
    RATES = {"asOf": "2026-10-02", "stcgPct": 0.20, "ltcgPct": 0.125, "ltcgExemptionInr": 125000, "cessPct": 0.04}
    NAVS = pd.DataFrame({"date": ["2026-05-01", "2026-06-01"], "nav": [100000.0, 200000.0]})

    def est(self, rows, positions=(), asof="2026-10-02"):
        return tax.estimate(self.journal(rows), self.RATES, self.NAVS, list(positions), asof, stt_pct=0.0)

    def test_stt_is_not_deducted_from_the_taxed_gain(self):
        """D26: the estimate taxed the P&L after STT, which section 48 does not allow as a cost, so it came out too low."""
        journal = self.journal([("A", "2026-04-10", "2026-05-10", 100.0, 120.0, 5000, "FILLS")])  # gross 100,000; STT 0.1% of 1,100,000
        journal["net_pl"] = 98900.0
        r = tax.estimate(journal, self.RATES, self.NAVS, [], "2026-10-02", stt_pct=0.001)["2026-27"]
        self.assertAlmostEqual(r["netShortTermGainInr"], 100000.0)
        self.assertAlmostEqual(r["estimatedTaxInr"], 20800.0, places=2)  # 20,571.20 before
        self.assertAlmostEqual(r["postTaxPlInr"], 98900.0 - 20800.0, places=2)  # the P&L stays net of STT

    def test_financial_year_labels(self):
        self.assertEqual([tax.fy(d) for d in ("2026-03-31", "2026-04-01", "2026-12-31", "2027-03-31")], ["2025-26", "2026-27", "2026-27", "2026-27"])

    def test_short_and_long_term_split_at_12_months(self):
        self.assertFalse(tax.holding_is_long("2025-05-01", "2026-05-01"))  # exactly 12 months: still short-term
        self.assertTrue(tax.holding_is_long("2025-05-01", "2026-05-02"))
        self.assertFalse(tax.holding_is_long("2024-02-29", "2025-02-28"))

    def test_short_term_gain_is_taxed_at_20_percent_plus_cess(self):
        r = self.est([("A", "2026-04-10", "2026-05-10", 100.0, 200.0, 1000, "FILLS")])["2026-27"]  # net 99,990
        self.assertAlmostEqual(r["netShortTermGainInr"], 99990.0)
        self.assertAlmostEqual(r["stcgTaxInr"], 19998.0)
        self.assertAlmostEqual(r["cessInr"], 19998.0 * 0.04, places=1)
        self.assertAlmostEqual(r["estimatedTaxInr"], 19998.0 * 1.04, places=1)
        self.assertAlmostEqual(r["postTaxPlInr"], 99990.0 - 19998.0 * 1.04, places=1)
        self.assertAlmostEqual(r["postTaxPctOfAvgNav"], r["postTaxPlInr"] / 150000.0, places=4)
        self.assertTrue(r["estimate"] and "not tax advice" in r["note"])

    def test_long_term_gain_is_taxed_only_above_the_1_25_lakh_exemption(self):
        r = self.est([("A", "2024-04-10", "2026-05-10", 100.0, 400.0, 600, "FILLS")])["2026-27"]  # net 179,990
        self.assertAlmostEqual(r["netLongTermGainInr"], 179990.0)
        self.assertAlmostEqual(r["ltcgTaxInr"], (179990 - 125000) * 0.125, places=2)
        small = self.est([("A", "2024-04-10", "2026-05-10", 100.0, 200.0, 1000, "FILLS")])["2026-27"]  # net 99,990 under the exemption
        self.assertEqual((small["ltcgTaxInr"], small["estimatedTaxInr"]), (0.0, 0.0))

    def test_short_term_loss_offsets_short_and_long_term_gains(self):
        r = self.est([("A", "2026-04-10", "2026-05-10", 100.0, 150.0, 1000, "FILLS"),   # ST +49,990
                      ("B", "2026-04-10", "2026-05-11", 100.0, 70.0, 1000, "FILLS"),    # ST -30,010
                      ("C", "2024-04-10", "2026-05-12", 100.0, 400.0, 600, "FILLS")])["2026-27"]  # LT +179,990
        self.assertAlmostEqual(r["netShortTermGainInr"], 19980.0)
        self.assertAlmostEqual(r["stcgTaxInr"], 3996.0)
        self.assertAlmostEqual(r["ltcgTaxInr"], (179990 - 125000) * 0.125, places=2)

    def test_short_term_loss_beyond_short_gains_reduces_long_term_gain(self):
        r = self.est([("B", "2026-04-10", "2026-05-11", 100.0, 20.0, 1000, "FILLS"),     # ST -80,010
                      ("C", "2024-04-10", "2026-05-12", 100.0, 400.0, 1000, "FILLS")])["2026-27"]  # LT +299,990
        self.assertAlmostEqual(r["netLongTermGainInr"], 299990 - 80010)
        self.assertEqual(r["stcgTaxInr"], 0.0)

    def test_long_term_loss_never_offsets_short_term_gain(self):
        r = self.est([("A", "2026-04-10", "2026-05-10", 100.0, 200.0, 1000, "FILLS"),    # ST +99,990
                      ("C", "2024-04-10", "2026-05-12", 400.0, 100.0, 1000, "FILLS")])["2026-27"]  # LT -300,010
        self.assertAlmostEqual(r["stcgTaxInr"], 99990 * 0.2)
        self.assertEqual(r["ltcgTaxInr"], 0.0)
        self.assertAlmostEqual(r["realisedNetPlInr"], 99990 - 300010)

    def test_unknown_entry_dates_and_unverified_rows_are_excluded_and_listed(self):
        reports = self.est([("A", "UNKNOWN", "2026-05-10", 100.0, 200.0, 1000, "FILLS"), ("B", "2026-04-10", "2026-05-10", 100.0, 200.0, 1000, "ESTIMATED"),
                            ("C", "2026-04-10", "2026-05-10", 100.0, 110.0, 100, "MANUAL_VERIFIED")])
        r = reports["2026-27"]
        self.assertEqual(r["excludedUnknownEntryDate"], ["A-2026-05-10-0"])
        self.assertAlmostEqual(r["netShortTermGainInr"], 990.0)  # only C counts

    def test_each_financial_year_has_its_own_report(self):
        reports = self.est([("A", "2025-12-10", "2026-03-10", 100.0, 150.0, 100, "FILLS"), ("B", "2026-04-10", "2026-05-10", 100.0, 150.0, 100, "FILLS")])
        self.assertEqual(sorted(reports), ["2025-26", "2026-27"])
        self.assertAlmostEqual(reports["2025-26"]["netShortTermGainInr"], 4990.0)

    def test_current_year_report_exists_without_trades_and_lists_positions_near_12_months(self):
        positions = [{"ticker": "NEAR", "entry_date": "2025-11-25", "avg": 100.0, "close": 130.0},   # 54 days to the anniversary
                     {"ticker": "EDGE", "entry_date": "2025-11-27", "avg": 100.0, "close": 90.0},   # exactly 56 days: included
                     {"ticker": "LATE", "entry_date": "2025-11-28", "avg": 100.0, "close": 130.0},  # 57 days: not yet
                     {"ticker": "PAST", "entry_date": "2025-10-01", "avg": 100.0, "close": 130.0},  # already past its anniversary
                     {"ticker": "UNK", "entry_date": "UNKNOWN", "avg": 100.0, "close": 130.0}]
        reports = tax.estimate(self.journal([]), self.RATES, self.NAVS, positions, "2026-10-02", stt_pct=0.0)
        near = reports["2026-27"]["nearTwelveMonth"]
        self.assertEqual([(n["ticker"], n["daysToTwelveMonths"]) for n in near], [("NEAR", 54), ("EDGE", 56)])
        self.assertEqual((near[0]["unrealisedGainPct"], near[1]["unrealisedGainPct"]), (0.3, -0.1))


class TradeStatsTests(JournalEnv):
    def build(self, rows, fills=None):
        navs = pd.DataFrame({"date": ["2026-05-01"], "nav": [100000.0], "positions_value": [50000.0], "flow": [0.0]})
        fills = fills if fills is not None else pd.DataFrame(columns=FILL_COLS).astype({"qty": "int64", "price": "float64"})
        return evaluator.trade_stats(self.cfg, market.calendar(self.md), FRIDAY, navs, self.journal(rows), fills)

    def test_hit_rate_payoff_ratio_and_expectancy(self):
        s = self.build([("A", "2026-01-01", "2026-02-01", 100.0, 120.0, 100, "FILLS"),   # +1,990
                        ("B", "2026-01-01", "2026-02-01", 100.0, 110.0, 100, "FILLS"),   # +990
                        ("C", "2026-01-01", "2026-02-01", 100.0, 90.0, 100, "FILLS"),    # -1,010
                        ("D", "2026-01-01", "2026-02-01", 100.0, 95.0, 100, "ESTIMATED")])["trades"]  # ignored
        wins, loss = [1990.0, 990.0], 1010.0
        p = 2 / 3
        self.assertEqual((s["count"], round(s["hitRate"], 4), round(s["payoffRatio"], 4)), (3, round(p, 4), round(np.mean(wins) / loss, 4)))
        self.assertAlmostEqual(s["expectancyInr"], p * np.mean(wins) - (1 - p) * loss, places=2)

    def test_turnover_and_cost_drag_over_average_nav(self):
        fills = pd.DataFrame([{"fill_key": "a", "trade_date": "2026-02-01", "ticker": "A", "broker_symbol": "A", "side": "BUY", "qty": 100, "price": 200.0,
                               "fill_time": "", "order_id": "", "run_id": "", "kind": "FILL"},
                              {"fill_key": "b", "trade_date": "2026-03-01", "ticker": "A", "broker_symbol": "A", "side": "SELL", "qty": 100, "price": 300.0,
                               "fill_time": "", "order_id": "", "run_id": "", "kind": "FILL"}], columns=FILL_COLS)
        s = self.build([("A", "2026-02-01", "2026-03-01", 200.0, 300.0, 100, "FILLS")], fills)["trades"]
        self.assertAlmostEqual(s["turnover"], (20000 + 30000) / 2 / 100000)  # one-sided
        self.assertAlmostEqual(s["costDrag"], 10 / 100000)

    def stop_file(self, day: str, ticker: str, stop: float | None, positions: bool = True) -> None:
        """A live signal file of the daily run (schema 3) whose STOP sells ticker, its stop in the holding's stopPrice; or, with
        positions False, an older file with the stop in the action's detail."""
        folder = self.risk / "signals"
        folder.mkdir(parents=True, exist_ok=True)
        action = {"ticker": ticker, "bucket": "SmallCap", "side": "SELL", "reason": "STOP", "detail": {} if positions else {"stopPrice": stop}}
        doc = {"schemaVersion": 3 if positions else 1, "actions": [action]}
        if positions:
            doc["positions"] = [{"ticker": ticker, "stopPrice": stop}]
        (folder / f"signals_{day}.json").write_text(json.dumps(doc))

    def buy_file(self, day: str, ticker: str) -> None:
        (self.risk / "signals" / f"signals_{day}.json").write_text(json.dumps({"schemaVersion": 3, "positions": [], "actions": [
            {"ticker": ticker, "bucket": "SmallCap", "side": "BUY", "reason": "PICK", "detail": {}}]}))

    def test_slippage_beyond_the_stop_by_bucket(self):
        self.stop_file("2026-02-02", "A", 100.0)
        s = self.build([("A", "2026-01-05", "2026-02-03", 130.0, 96.0, 100, "FILLS")])["rules"]["slippageBeyondStop"]
        self.assertAlmostEqual(s["all"]["mean"], 0.04)  # sold at 96 against a stop of 100
        self.assertEqual(s["SmallCap"]["count"], 1)
        self.assertEqual(self.build([("A", "2026-01-05", "2026-02-03", 130.0, 96.0, 100, "ESTIMATED")])["rules"]["slippageBeyondStop"]["all"], {"count": 0})

    def test_an_older_signal_file_gives_the_stop_in_its_detail_and_a_stop_with_no_price_is_left_out(self):
        self.stop_file("2026-02-02", "A", 100.0, positions=False)
        self.stop_file("2026-02-03", "B", None)
        s = self.build([("A", "2026-01-05", "2026-02-03", 130.0, 96.0, 100, "FILLS"), ("B", "2026-01-05", "2026-02-04", 130.0, 90.0, 100, "FILLS")])
        self.assertEqual(s["rules"]["slippageBeyondStop"]["all"]["count"], 1)  # B's STOP named no stop
        self.assertAlmostEqual(s["rules"]["slippageBeyondStop"]["all"]["mean"], 0.04)

    def test_whipsaw_rate_counts_stopped_names_bought_again_within_4_weeks(self):
        self.stop_file("2026-02-02", "A", 1.0)
        self.stop_file("2026-02-03", "B", 1.0)
        self.buy_file("2026-02-20", "A")  # A bought again 18 days later
        self.buy_file("2026-04-10", "B")  # B much later
        self.assertEqual(self.build([])["rules"]["whipsawRate"], 0.5)

    def test_signal_adherence_matches_shadow_signals_to_actual_fills(self):
        folder = self.risk / "shadow" / "signals"
        folder.mkdir(parents=True)
        (folder / f"signals_{THURSDAY}.json").write_text(json.dumps({"asOf": THURSDAY, "executionDate": FRIDAY, "actions": [
            {"ticker": "A", "side": "BUY"}, {"ticker": "B", "side": "SELL"}]}))
        (folder / "signals_2026-08-01.json").write_text(
            json.dumps({"asOf": "2026-08-01", "executionDate": "2026-08-03", "actions": [{"ticker": "OLD", "side": "BUY"}]})
        )
        fills = pd.DataFrame([{"fill_key": "a", "trade_date": "2026-09-28", "ticker": "A", "broker_symbol": "A", "side": "BUY", "qty": 1, "price": 1.0,
                               "fill_time": "", "order_id": "", "run_id": "", "kind": "FILL"}], columns=FILL_COLS)
        self.assertEqual(self.build([], fills)["rules"]["signalFollowedRate"], 0.5)  # A followed within 3 trading days, B not, OLD out of the week


class PositionRowTests(Env):
    def test_per_symbol_ranks_by_contribution(self):
        rows = pd.DataFrame([{"date": "d1", "ticker": "A", "qty": 1, "close": 1, "value": 1, "day_pl": 100, "day_return": 0.1, "drawdown": 0.0},
                             {"date": "d2", "ticker": "A", "qty": 1, "close": 1, "value": 1, "day_pl": -20, "day_return": -0.02, "drawdown": -0.02},
                             {"date": "d1", "ticker": "B", "qty": 1, "close": 1, "value": 1, "day_pl": 500, "day_return": 0.5, "drawdown": 0.0}]).astype(str)
        out = evaluator.per_symbol(rows)
        self.assertEqual([(o["ticker"], o["plRank"], o["daysHeld"]) for o in out], [("B", 1, 1), ("A", 2, 2)])
        self.assertEqual((out[1]["maxDrawdownFromHwm"], out[1]["plInr"]), (-0.02, 80.0))
        self.assertAlmostEqual(out[1]["returnPct"], 1.1 * 0.98 - 1, places=5)

    def test_positions_rows_value_day_pl_and_drawdown_from_the_high(self):
        self.price("XYZ", closes=[100.0] * 397 + [120.0, 110.0, 108.0])
        held = [{"ticker": "XYZ", "qty": 10, "trackStart": self.days[-3], "avgCostInr": 100.0}]
        from app.adapters.market import history
        row, = evaluator.positions_rows(FRIDAY, held, self.md, history)
        self.assertEqual((row["value"], row["day_pl"], row["close"]), (1080.0, -20.0, 108.0))
        self.assertAlmostEqual(row["drawdown"], 108 / 120 - 1, places=5)
        self.assertEqual(evaluator.positions_rows(FRIDAY, [{**held[0], "ticker": "NONE"}], self.md, history), [])


class EvaluateStageTests(JournalEnv, DailyEnv):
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
        self.assertEqual(set(stats), {"asOf", "benchmark", "benchmarkNote", "riskFreeRatePct", "windows", "perSymbol", "trades", "rules"})
        self.assertIn("inception", stats["windows"])
        self.assertIn("fy:2026-27", stats["windows"])
        self.assertIn("price index", stats["benchmarkNote"])
        self.assertTrue((self.risk / "reports/tax_2026-27.json").exists())
        self.assertEqual(report.block["statsFile"], "reports/stats_2026-09-25.json")

    def test_statistics_only_on_the_stats_day(self):
        shutil.rmtree(self.strategy_home() / "_state")  # setUp ran Friday: a run of Thursday after it would start from later memory
        self.set_day(THURSDAY)
        self.price("XYZ", days=self.days_to(THURSDAY))
        self.surveillance(day=THURSDAY)
        self.assertEqual(self.run_risk(datetime(2026, 9, 24, 21, 45, tzinfo=IST)).status(), "ok")
        self.nav_history()
        report = self.go(datetime(2026, 9, 24, 22, 30, tzinfo=IST))
        self.assertEqual(report.status(), "ok")
        # the live run writes the day's HTML page into reports/; the statistics and tax files come only on the stats day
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


class TradingDaysPerYear(unittest.TestCase):
    def test_h11_default_is_252_and_scaling_follows_the_setting(self):
        r = series(np.random.default_rng(2).normal(0.001, 0.01, 300))
        self.assertEqual(evaluator.perf(r, 0.05), evaluator.perf(r, 0.05, days=252))
        a, b = evaluator.perf(r, 0.0, days=252), evaluator.perf(r, 0.0, days=365)
        self.assertAlmostEqual(b["volatility"] / a["volatility"], math.sqrt(365 / 252), places=4)
        self.assertEqual((a["totalReturn"], a["maxDrawdown"]), (b["totalReturn"], b["maxDrawdown"]))  # only the annualised figures move
        self.assertNotEqual(a["cagr"], b["cagr"])
        self.assertEqual(evaluator.days_of({"evaluator": {}}), 252)
        self.assertEqual(evaluator.days_of({"evaluator": {"tradingDaysPerYear": 250}}), 250)


if __name__ == "__main__":
    unittest.main()
