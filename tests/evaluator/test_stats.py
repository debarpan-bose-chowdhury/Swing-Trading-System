"""The statistics (moved from the Engine's report tests on 28 Dec 2026): performance and risk, the report's windows, trade and rule
figures, per-symbol rows, and the weekly report against the benchmark's total return index."""

import math
import unittest
from datetime import date, timedelta

import numpy as np
import pandas as pd

from evaluator import api
from evaluator.core import stats as evaluator

EV = api.settings({})["evaluator"]
THURSDAY, FRIDAY = "2026-09-24", "2026-09-25"
FILL_COLS = ["fill_key", "trade_date", "ticker", "side", "qty", "price", "kind"]  # the record's fill frame (the Engine's record adapter)
JOURNAL_COLS = ["trade_id", "ticker", "qty", "entry_date", "entry_price", "exit_date", "exit_price", "pl", "pl_pct", "est_charges", "net_pl",
                "source", "term"]


def add_weekdays(day: date, n: int) -> date:
    """A weekday calendar's add_sessions (the market's calendar in the Engine)."""
    while n:
        day += timedelta(1)
        n -= day.weekday() < 5
    return day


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


    def test_a_curve_below_zero_has_no_drawdown_figure(self):
        p = evaluator.perf(pd.Series([100.0, -10.0, 20.0, 30.0], index=["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08"]).pct_change(), 0.0)
        self.assertEqual((p["maxDrawdown"], p["ulcerIndex"], p["calmar"]), (None, None, None))


class WindowTests(unittest.TestCase):
    def test_a_missing_benchmark_day_keeps_its_move(self):
        navs = pd.DataFrame({"date": ["2026-01-05", "2026-01-06", "2026-01-07"], "twr_index": 1.0, "bench_close": [200.0, np.nan, 220.0],
                             "active_regime": "BULL"})
        self.assertAlmostEqual(evaluator.compound(evaluator.frames(navs, navs.iloc[:0]).bench.dropna()), 0.1)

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
        rep = evaluator.window_report(df, self.navs(df), EV)
        bear = df[df.regime == "BEAR"]
        self.assertEqual(rep["bear"]["bearDays"], 40)
        self.assertAlmostEqual(rep["bear"]["strategyCompound"], round((1 + bear.actual).prod() - 1, 6), places=5)
        self.assertAlmostEqual(rep["bear"]["benchmarkCompound"], round((1 + bear.bench).prod() - 1, 6), places=5)
        self.assertEqual((rep["bear"]["negativeDaysStrategy"], rep["bear"]["negativeDaysBenchmark"]), (int((df.actual < 0).sum()), int((df.bench < 0).sum())))

    def test_regime_table_and_dominant_regime(self):
        rep = evaluator.window_report(self.frame(), self.navs(self.frame()), EV)["regime"]
        self.assertEqual(rep["dominant"], "BULL")
        self.assertEqual((rep["byRegime"]["BULL"]["days"], rep["byRegime"]["BEAR"]["days"]), (60, 40))
        self.assertEqual(set(rep["byRegime"]["BEAR"]), {"days", "return", "volatility", "maxDrawdown"})

    def test_low_sample_flag_under_min_obs(self):
        df = self.frame(n=59)
        self.assertEqual(evaluator.window_report(df, self.navs(df), EV)["flags"], ["LOW_SAMPLE"])
        df = self.frame(n=60)
        self.assertEqual(evaluator.window_report(df, self.navs(df), EV)["flags"], [])

    def test_tracking_gap_is_actual_minus_shadow_total_return(self):
        df = self.frame()
        rep = evaluator.window_report(df, self.navs(df), EV)
        self.assertAlmostEqual(rep["trackingGap"], round(evaluator.compound(df.actual) - evaluator.compound(df.shadow), 6), places=5)

    def test_windows_split_by_financial_and_calendar_year(self):
        idx = ["2026-03-30", "2026-03-31", "2026-04-01", "2026-04-02", "2027-01-04"]
        df = pd.DataFrame({"actual": 0.01, "bench": 0.01, "shadow": 0.01, "regime": "BULL"}, index=idx)
        w = evaluator.periods(df)
        self.assertEqual(set(w), {"inception", "trailing252", "fy:2025-26", "fy:2026-27", "cy:2026", "cy:2027"})
        self.assertEqual((len(w["fy:2025-26"]), len(w["fy:2026-27"]), len(w["cy:2026"])), (2, 3, 4))

    def test_xirr_is_used_when_the_window_has_flows(self):
        df = self.frame(n=70)
        navs = pd.DataFrame({"date": df.index, "nav": np.linspace(1000, 1300, 70), "flow": 0.0, "positions_value": 500.0})
        navs.loc[30, "flow"] = 100.0
        with_flow = evaluator.window_report(df, navs, EV)["actual"]["cagr"]
        without = evaluator.window_report(df, navs.assign(flow=0.0), EV)["actual"]["cagr"]
        self.assertNotEqual(with_flow, without)


class JournalEnv(unittest.TestCase):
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


class TradeStatsTests(JournalEnv):
    def setUp(self):
        self.files, self.shadow = [], []

    def build(self, rows, fills=None):
        navs = pd.DataFrame({"date": ["2026-05-01"], "nav": [100000.0], "positions_value": [50000.0], "flow": [0.0]})
        fills = fills if fills is not None else pd.DataFrame(columns=FILL_COLS).astype({"qty": "int64", "price": "float64"})
        return evaluator.trade_stats(FRIDAY, navs, self.journal(rows), fills, sorted(self.files), self.shadow, add_weekdays)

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
        action = {"ticker": ticker, "bucket": "SmallCap", "side": "SELL", "reason": "STOP", "detail": {} if positions else {"stopPrice": stop}}
        doc = {"schemaVersion": 3 if positions else 1, "actions": [action]}
        if positions:
            doc["positions"] = [{"ticker": ticker, "stopPrice": stop}]
        self.files.append((day, doc))

    def buy_file(self, day: str, ticker: str) -> None:
        self.files.append((day, {"schemaVersion": 3, "positions": [], "actions": [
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
        self.shadow += [{"asOf": "2026-08-01", "executionDate": "2026-08-03", "actions": [{"ticker": "OLD", "side": "BUY"}]},
                        {"asOf": THURSDAY, "executionDate": FRIDAY, "actions": [{"ticker": "A", "side": "BUY"}, {"ticker": "B", "side": "SELL"}]}]
        fills = pd.DataFrame([{"fill_key": "a", "trade_date": "2026-09-28", "ticker": "A", "broker_symbol": "A", "side": "BUY", "qty": 1, "price": 1.0,
                               "fill_time": "", "order_id": "", "run_id": "", "kind": "FILL"}], columns=FILL_COLS)
        self.assertEqual(self.build([], fills)["rules"]["signalFollowedRate"], 0.5)  # A followed within 3 trading days, B not, OLD out of the week

    def test_last_friday_s_signal_is_judged_by_this_week_s_fills(self):
        """A weekly strategy's rate was always 0: its signal of a week ago was left out, today's can't have fills yet."""
        asof = date.fromisoformat(FRIDAY)
        before, monday = (asof - timedelta(days=7)).isoformat(), (asof - timedelta(days=4)).isoformat()
        self.shadow += [{"asOf": before, "executionDate": monday, "actions": [{"ticker": "A", "side": "BUY"}]},
                        {"asOf": FRIDAY, "executionDate": (asof + timedelta(days=3)).isoformat(), "actions": [{"ticker": "B", "side": "BUY"}]}]
        fills = pd.DataFrame([{"fill_key": "a", "trade_date": monday, "ticker": "A", "broker_symbol": "A", "side": "BUY", "qty": 1, "price": 1.0,
                               "fill_time": "", "order_id": "", "run_id": "", "kind": "FILL"}], columns=FILL_COLS)
        self.assertEqual(self.build([], fills)["rules"]["signalFollowedRate"], 1.0)

    def test_expectancy_is_the_mean_with_break_even_trades_and_with_winners_only(self):
        won, even = ("A", "2026-01-01", "2026-02-01", 100.0, 120.0, 100, "FILLS"), ("B", "2026-01-01", "2026-02-01", 100.0, 100.1, 100, "FILLS")
        self.assertAlmostEqual(self.build([won])["trades"]["expectancyInr"], 1990.0, places=2)
        self.assertAlmostEqual(self.build([won, even])["trades"]["expectancyInr"], 995.0, places=2)  # +1,990 and 0

    def test_a_steady_rate_has_no_sharpe_ratio(self):
        r = pd.Series([0.001] * 60, index=[(date(2026, 1, 1) + timedelta(days=i)).isoformat() for i in range(60)])
        self.assertIsNone(evaluator.perf(r, 0.0)["sharpe"])


class PerSymbolTests(unittest.TestCase):
    def test_per_symbol_ranks_by_contribution(self):
        rows = pd.DataFrame([{"date": "d1", "ticker": "A", "qty": 1, "close": 1, "value": 1, "day_pl": 100, "day_return": 0.1, "drawdown": 0.0},
                             {"date": "d2", "ticker": "A", "qty": 1, "close": 1, "value": 1, "day_pl": -20, "day_return": -0.02, "drawdown": -0.02},
                             {"date": "d1", "ticker": "B", "qty": 1, "close": 1, "value": 1, "day_pl": 500, "day_return": 0.5, "drawdown": 0.0}]).astype(str)
        out = evaluator.per_symbol(rows)
        self.assertEqual([(o["ticker"], o["plRank"], o["daysHeld"]) for o in out], [("B", 1, 1), ("A", 2, 2)])
        self.assertEqual((out[1]["maxDrawdownFromHwm"], out[1]["plInr"]), (-0.02, 80.0))
        self.assertAlmostEqual(out[1]["returnPct"], 1.1 * 0.98 - 1, places=5)

class TradingDaysPerYear(unittest.TestCase):
    def test_h11_default_is_252_and_scaling_follows_the_setting(self):
        r = series(np.random.default_rng(2).normal(0.001, 0.01, 300))
        self.assertEqual(evaluator.perf(r, 0.05), evaluator.perf(r, 0.05, days=252))
        a, b = evaluator.perf(r, 0.0, days=252), evaluator.perf(r, 0.0, days=365)
        self.assertAlmostEqual(b["volatility"] / a["volatility"], math.sqrt(365 / 252), places=4)
        self.assertEqual((a["totalReturn"], a["maxDrawdown"]), (b["totalReturn"], b["maxDrawdown"]))  # only the annualised figures move
        self.assertNotEqual(a["cagr"], b["cagr"])


class WeeklyReport(unittest.TestCase):
    def test_the_weekly_report_compares_against_the_total_return_index_it_is_given(self):
        days = [d.date().isoformat() for d in pd.bdate_range("2026-01-05", periods=80)]
        rng = np.random.default_rng(5)
        twr = 100 * np.cumprod(1 + rng.normal(0.001, 0.01, 80))
        actual = pd.DataFrame({"date": days, "nav": twr * 1000, "flow": 0.0, "positions_value": 1.0, "twr_index": twr,
                               "bench_close": 50.0, "active_regime": "BULL"})  # the record's price-index close, which the report ignores
        tri = pd.Series(200 * np.cumprod(1 + rng.normal(0.0005, 0.01, 80)), index=days)
        empty = pd.DataFrame(columns=JOURNAL_COLS)
        rep = api.weekly_stats(days[-1], actual, pd.DataFrame(), empty, pd.DataFrame(columns=FILL_COLS), pd.DataFrame(columns=["ticker"]),
                               [], [], add_weekdays, tri)
        bench = rep["windows"]["inception"]["benchmark"]
        self.assertAlmostEqual(bench["totalReturn"], round(tri.iloc[-1] / tri.iloc[0] - 1, 6), places=6)
        self.assertEqual((rep["benchmark"], rep["asOf"]), ("NIFTY 50", days[-1]))
        self.assertNotIn("benchmarkNote", rep)  # the TRI holds the dividends: no note that alpha is flattered
        gap = api.weekly_stats(days[-1], actual, pd.DataFrame(), empty, pd.DataFrame(columns=FILL_COLS), pd.DataFrame(columns=["ticker"]),
                               [], [], add_weekdays, tri.iloc[:-5])  # a TRI five sessions short: those days have no benchmark return
        self.assertEqual(gap["windows"]["inception"]["benchmark"]["totalReturn"], round(tri.iloc[-6] / tri.iloc[0] - 1, 6))


if __name__ == "__main__":
    unittest.main()
