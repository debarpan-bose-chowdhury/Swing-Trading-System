"""The analyzer's metrics (hand-computed and against the old report on the golden run, stored in golden.json), the buy-and-hold tax
and the TRI import."""

import json
import math
import statistics
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from app.risk import evaluator
from backtest import prep, tax
from backtest.engine import analyzer
from backtest.engine.ledger import FILL_COLS
from tests.backtest.engine.test_golden import GOLDEN, stored
from tests.backtest.helpers import Engine, TreeCase, repo_config, weekdays

SCHEDULE = repo_config()["tax"]["schedule"]
DAYS6 = ["2024-01-01", "2024-01-02", "2024-01-03", "2024-01-04", "2024-01-05", "2024-01-08"]
NAV6 = [100.0, 102.0, 99.0, 103.0, 101.0, 106.0]


def fill(day, ticker, side, qty, price, charges):
    return {"trade_date": day, "ticker": ticker, "bucket": "LargeCap", "side": side, "qty": qty, "price": price, "charges": charges,
            "book_entry_date": ""}


class HandComputed(unittest.TestCase):
    def test_six_day_nav(self):
        nav = pd.Series(NAV6, index=DAYS6)
        rf = 0.05
        m = analyzer.metrics(nav, None, rf, None)
        r = [NAV6[i] / NAV6[i - 1] - 1 for i in range(1, 6)]
        self.assertAlmostEqual(m["cagr"], 1.06 ** (252 / 5) - 1, places=6)
        self.assertAlmostEqual(m["maxDrawdown"], 99 / 102 - 1, places=6)
        ex = [x - rf / 252 for x in r]
        self.assertAlmostEqual(m["sharpe"], statistics.mean(ex) / statistics.stdev(r) * math.sqrt(252), places=6)
        down = math.sqrt(sum(min(0.0, x) ** 2 for x in ex) / 5)
        self.assertAlmostEqual(m["sortino"], statistics.mean(ex) / down * math.sqrt(252), places=6)
        self.assertAlmostEqual(m["vol"], statistics.stdev(r) * math.sqrt(252), places=6)
        self.assertAlmostEqual(m["calmar"], (1.06 ** (252 / 5) - 1) / (1 - 99 / 102), places=4)
        self.assertEqual(m["maxDrawdownDays"], 2)  # the deepest: peak 01-02, trough 01-03, back above on 01-04
        self.assertEqual(m["timeUnderWaterDays"], 4)  # the longest: 103 on 01-04, below it until 106 on 01-08
        self.assertAlmostEqual(analyzer.metrics(nav, None, rf, None, days=250)["cagr"], 1.06 ** (250 / 5) - 1, places=6)  # days is a keyword
        same = analyzer.metrics(pd.Series(NAV6, index=pd.DatetimeIndex(DAYS6)), None, rf, None)
        self.assertEqual(same, m)  # a DatetimeIndex reads the same as ISO text

    def test_unrecovered_drawdown_runs_to_the_last_date_and_the_deepest_one_is_measured(self):
        days = ["2024-01-01", "2024-01-02", "2024-01-03", "2024-01-10", "2024-01-11", "2024-01-31", "2024-02-01"]
        nav = pd.Series([100.0, 90.0, 100.0, 110.0, 80.0, 100.0, 105.0], index=days)
        m = analyzer.metrics(nav, None, 0.0, None)
        self.assertEqual(m["maxDrawdownDays"], 22)  # the deepest (-27%) from 01-10, not recovered by 02-01
        self.assertEqual(m["timeUnderWaterDays"], 22)

    def test_time_under_water_on_the_full_curve(self):
        nav = pd.Series([100.0, 95.0, 100.0, 101.0], index=DAYS6[:4])
        m = analyzer.metrics(nav, None, 0.0, None)
        # one spell, from the starting NAV (01-01) to its recovery at 100 on 01-03: both readings are that spell
        self.assertEqual(m["maxDrawdownDays"], 2)
        self.assertEqual(m["timeUnderWaterDays"], 2)
        self.assertIsInstance(m["timeUnderWaterDays"], int)
        rising = pd.Series([100.0, 101.0, 102.0, 103.0], index=["2024-01-04", "2024-01-05", "2024-01-08", "2024-01-09"])
        m = analyzer.metrics(rising, None, 0.0, None)
        self.assertEqual((m["maxDrawdownDays"], m["timeUnderWaterDays"]), (0, 0))  # never under a peak, the weekend included

    def test_tradingview_ratios_on_month_end_nav(self):
        days = ["2024-01-30", "2024-01-31", "2024-02-15", "2024-02-29", "2024-03-29", "2024-04-30"]
        nav = pd.Series([99.0, 100.0, 120.0, 103.0, 101.0, 106.0], index=days)
        r = [103 / 100 - 1, 101 / 103 - 1, 106 / 101 - 1]  # month-end to month-end; mid-month values do not count
        ex = [x - 0.02 / 12 for x in r]
        mean = sum(ex) / 3
        sd = math.sqrt(sum((x - mean) ** 2 for x in ex) / 2)
        down = math.sqrt(min(0.0, ex[1]) ** 2 / 3)
        m = analyzer.metrics(nav, None, 0.05, None)
        self.assertAlmostEqual(m["sharpeTV"], mean / sd, places=6)
        self.assertAlmostEqual(m["sortinoTV"], mean / down, places=6)
        self.assertEqual(analyzer.tv_ratios(nav.iloc[:4]), {"sharpeTV": None, "sortinoTV": None})  # one monthly return only

    def test_trade_statistics_from_round_trips(self):
        fills = pd.DataFrame([fill("2024-01-02", "A", "BUY", 10, 100.0, 10.0), fill("2024-01-04", "A", "SELL", 10, 120.0, 10.0),
                              fill("2024-01-02", "B", "BUY", 5, 200.0, 5.0), fill("2024-01-05", "B", "SELL", 5, 180.0, 5.0),
                              fill("2024-01-03", "C", "BUY", 2, 50.0, 0.0), fill("2024-01-08", "C", "SELL", 2, 60.0, 0.0)],
                             columns=FILL_COLS)
        nav = pd.DataFrame({"date": DAYS6, "nav": NAV6, "positions_value": [0.0, 50.0, 60.0, 0.0, 0.0, 0.0]})
        m = analyzer.metrics(nav, None, 0.0, fills, capital=1000.0)
        # pieces: A (20 - 1 - 1) x 10 = 180; B (-20 - 1 - 1) x 5 = -110; C 10 x 2 = 20
        self.assertEqual(m["trades"], 3)
        self.assertAlmostEqual(m["profitFactor"], 200 / 110, places=6)
        self.assertAlmostEqual(m["winRate"], 2 / 3, places=6)
        self.assertAlmostEqual(m["avgWin"], 100.0)
        self.assertAlmostEqual(m["avgLoss"], -110.0)
        self.assertAlmostEqual(m["expectancy"], 30.0)
        self.assertAlmostEqual(m["exposure"], 2 / 6, places=6)
        traded = 1000 + 1200 + 1000 + 900 + 100 + 120
        self.assertAlmostEqual(m["turnover"], traded / (sum(NAV6) / 6) / (5 / 252), places=4)
        self.assertAlmostEqual(m["chargesShare"], 30 / 1000)
        self.assertAlmostEqual(analyzer.metrics(nav, None, 0.0, fills)["chargesShare"], 30 / 100)  # default base: the first NAV
        winners = fills[fills.ticker != "B"]
        self.assertIsNone(analyzer.metrics(nav, None, 0.0, winners)["profitFactor"])  # no losses

    def test_benchmark_comparison(self):
        b = pd.Series([100.0, 101.0, 99.0, 102.0, 100.0, 103.0, 104.0], index=[*DAYS6, "2024-01-09"])
        r = b.pct_change().dropna()
        strat = (1 + 2 * r[:-1]).cumprod().mul(100.0)  # twice the benchmark's daily returns, one date fewer
        strat = pd.concat([pd.Series([100.0], index=[DAYS6[0]]), strat])
        m = analyzer.metrics(strat, b, 0.0, None)
        self.assertAlmostEqual(m["beta"], 2.0, places=6)
        self.assertAlmostEqual(m["upCapture"], 2.0, places=6)
        self.assertAlmostEqual(m["downCapture"], 2.0, places=6)
        self.assertAlmostEqual(m["alpha"], 0.0, places=6)
        common = b.iloc[:6]
        cs = (strat.iloc[-1] / 100) ** (252 / 5) - 1
        cb = (common.iloc[-1] / 100) ** (252 / 5) - 1
        self.assertAlmostEqual(m["excessCagr"], round(cs - cb, 6), places=6)
        active = r[:-1]  # 2r - r on the common dates
        te = statistics.stdev(active) * math.sqrt(252)
        self.assertAlmostEqual(m["trackingError"], te, places=6)
        self.assertAlmostEqual(m["informationRatio"], statistics.mean(active) * 252 / te, places=5)
        same = analyzer.metrics(b, b, 0.0, None)
        self.assertEqual((same["beta"], same["excessCagr"], same["trackingError"], same["informationRatio"]), (1.0, 0.0, 0.0, None))
        none = analyzer.metrics(b, None, 0.0, None)
        for k in ("excessCagr", "beta", "alpha", "trackingError", "informationRatio", "upCapture", "downCapture"):
            self.assertIsNone(none[k])

    def test_short_and_empty_inputs_return_none_not_raise(self):
        keys = {"cagr", "vol", "sharpe", "sortino", "calmar", "maxDrawdown", "maxDrawdownDays", "timeUnderWaterDays", "profitFactor", "winRate",
                "avgWin", "avgLoss", "expectancy", "exposure", "turnover", "chargesShare", "trades", "excessCagr", "beta", "alpha",
                "trackingError", "informationRatio", "upCapture", "downCapture", "sharpeTV", "sortinoTV"}
        empty_fills = pd.DataFrame(columns=FILL_COLS)
        for nav in (pd.Series([], dtype=float), pd.Series([100.0], index=["2024-01-01"]), pd.Series([100.0, 101.0], index=DAYS6[:2])):
            m = analyzer.metrics(nav, nav, 0.05, empty_fills)
            self.assertEqual(set(m), keys)
            self.assertIsNone(m["sharpe"])
            self.assertEqual(m["trades"], 0)
            self.assertIsNone(m["profitFactor"])
            if len(nav) < 2:
                self.assertEqual(analyzer.per_year(nav), {})
        self.assertIsNone(analyzer.metrics(pd.Series(NAV6, index=DAYS6), None, 0.0, None)["trades"])

    def test_per_year(self):
        nav = pd.Series([100.0, 110.0, 120.0, 90.0, 99.0], index=["2022-06-01", "2022-12-30", "2023-06-01", "2023-12-29", "2024-01-02"])
        self.assertEqual(analyzer.per_year(nav), {"2022": 0.1, "2023": round(90 / 110 - 1, 6), "2024": 0.1})

    def test_stress_outside_the_range(self):
        nav = pd.DataFrame({"date": DAYS6, "nav": NAV6, "bench_close": [10.0, 10.1, 10.0, 10.2, 10.3, 10.1]})
        w = {"a": [["2024-01-02", "2024-01-05"]], "b": [["2020-01-01", "2020-02-01"]]}
        self.assertEqual(analyzer.stress(nav, w)["b"][0]["note"], "outside the simulated range")


class AgainstOldReport(Engine):
    def test_matches_old_report_where_both_exist(self):
        """golden.json's static case holds the old engine's NAV and fills and, under oldReport, the old report's figures on them."""
        old = GOLDEN["static"]
        old_nav, old_fills, rep = stored(old["nav"]), stored(old["fills"]), old["oldReport"]
        new, _ = self.new()
        bt = repo_config()
        schedule = bt["tax"]["schedule"]
        pieces = tax.lots(old_fills)
        taxes = tax.assess(pieces, schedule)
        post = tax.post_tax_curve(old_nav, taxes)

        # tax accepts the new loop's Result (fills in ledger.FILL_COLS)
        self.assertEqual(list(new.fills.columns), FILL_COLS)
        new_pieces = tax.lots(new.fills)
        pd.testing.assert_frame_equal(new_pieces, pieces)
        new_taxes = tax.assess(new_pieces, schedule)
        self.assertEqual(new_taxes, taxes)
        new_post = tax.post_tax_curve(new.nav, new_taxes)
        pd.testing.assert_series_equal(new_post, post)
        self.assertTrue(len(pieces) > 5)

        rf, days = self.risk["evaluator"]["riskFreeRatePct"], evaluator.days_of(self.risk)
        bench = pd.Series(new.nav.bench_close.to_numpy(float), index=new.nav.date)
        pre = analyzer.metrics(new.nav, bench, rf, new.fills, days=days)
        after = analyzer.metrics(new_post, bench, rf, new.fills, days=days)
        b = analyzer.metrics(bench, None, rf, None, days=days)
        for mine, theirs in ((pre, rep["preTax"]), (after, rep["postTax"]), (b, rep["benchmark"])):
            for k in ("cagr", "maxDrawdown", "sharpe"):
                self.assertIsNotNone(theirs[k])
                self.assertLessEqual(abs(mine[k] - theirs[k]), 1e-12, k)
        self.assertAlmostEqual(pre["exposure"], rep["exposure"]["timeInMarket"], places=4)
        self.assertEqual(analyzer.stress(new.nav, bt["stress"]), rep["stress"])


class BuyAndHoldTax(unittest.TestCase):
    def curve(self, days, values):
        return pd.Series(values, index=days, dtype=float)

    def test_buy_and_hold_tax_takes_ltcg_once_at_exit(self):
        c = self.curve(["2023-12-28", "2024-01-02", "2024-06-03", "2024-12-02", "2025-01-06", "2025-01-07"], [90, 100, 150, 250, 300, 310])
        got = tax.buy_and_hold_after_tax(c, "2024-01-01", "2025-01-06", SCHEDULE, capital=300000.0)
        self.assertEqual(list(got.index), ["2024-01-02", "2024-06-03", "2024-12-02", "2025-01-06"])
        units = 3000.0  # 300000 at 100
        self.assertEqual(list(got.iloc[:-1]), [300000.0, 450000.0, 750000.0])
        # long-term (held over a year); sale on 2025-01-06: 12.5% above the 125000 exemption, then 4% cess
        gain = units * (300 - 100)
        due = round(0.125 * (gain - 125000) * 1.04, 2)
        self.assertEqual(due, 61750.0)
        self.assertAlmostEqual(got.iloc[-1], units * 300 - due, places=6)

    def test_short_hold_pays_stcg_and_a_loss_pays_nothing(self):
        c = self.curve(["2024-08-01", "2024-10-01", "2025-01-06"], [100, 120, 110])
        got = tax.buy_and_hold_after_tax(c, "2024-08-01", "2025-01-06", SCHEDULE, capital=100000.0)
        self.assertEqual(list(got.iloc[:-1]), [100000.0, 120000.0])
        self.assertAlmostEqual(got.iloc[-1], 110000.0 - round(0.20 * 10000 * 1.04, 2), places=6)
        loss = tax.buy_and_hold_after_tax(self.curve(["2024-08-01", "2025-01-06"], [100, 90]), "2024-08-01", "2025-01-06", SCHEDULE,
                                          capital=100000.0)
        self.assertEqual(list(loss), [100000.0, 90000.0])  # no tax on a loss

    def test_capital_is_required(self):
        c = self.curve(["2024-08-01", "2025-01-06"], [100, 110])
        with self.assertRaises(TypeError):
            tax.buy_and_hold_after_tax(c, "2024-08-01", "2025-01-06", SCHEDULE)  # the plan's 4-argument call: no untaxed default
        with self.assertRaises(TypeError):
            tax.buy_and_hold_after_tax(c, "2024-08-01", "2025-01-06", SCHEDULE, 100000.0)  # keyword-only

    def test_sale_before_23_jul_2024_uses_the_sale_date_rates_and_the_fy_end_exemption_and_cess(self):
        # long-term: bought 2023-01-02, sold 2024-06-03 (FY 2024-25). Rate: the 2018 row in force on the sale date (10%);
        # exemption and cess: the row in force on 2025-03-31 (125000, 4%), as assess does
        c = self.curve(["2023-01-02", "2024-06-03"], [100, 150])
        got = tax.buy_and_hold_after_tax(c, "2023-01-01", "2024-06-30", SCHEDULE, capital=1000000.0)
        due = round(0.10 * (500000 - 125000) * 1.04, 2)
        self.assertEqual(due, 39000.0)
        self.assertAlmostEqual(got.iloc[-1], 1500000.0 - due, places=6)
        piece = pd.DataFrame([{"ticker": "X", "buy_date": "2023-01-02", "sell_date": "2024-06-03", "qty": 1.0, "pnl": 500000.0,
                               "long": True, "book_long": True}])
        self.assertEqual(tax.assess(piece, SCHEDULE)["2024-25"]["taxInr"], due)  # the same figure as assess
        # short-term, sold 2024-06-03: the 2018 row's 15%
        short = tax.buy_and_hold_after_tax(self.curve(["2024-01-02", "2024-06-03"], [100, 110]), "2024-01-01", "2024-06-30", SCHEDULE,
                                           capital=100000.0)
        self.assertAlmostEqual(short.iloc[-1], 110000.0 - round(0.15 * 10000 * 1.04, 2), places=6)


class BenchmarkImport(TreeCase):
    def setUp(self):
        super().setUp()
        self.cfg = repo_config()
        self.out = Path("backtest/data/benchmark/nifty50_tri.parquet")

    def write(self, dates: list[str], header=("Date", "Total Returns Index"), fmt="%d %b %Y") -> Path:
        rows = [f"{pd.Timestamp(d).strftime(fmt)},\"{1000 + i:,.2f}\"" for i, d in enumerate(dates)]
        path = Path("tri.csv")
        path.write_text(",".join(header) + "\n" + "\n".join(reversed(rows)) + "\n", encoding="utf-8")
        return path

    def main(self, path: Path) -> int:
        with patch("backtest.config.load", return_value=self.cfg):
            return prep.main(["--benchmark", str(path)])

    def test_imports_a_niftyindices_csv(self):
        days = weekdays("2020-01-01", 20)
        for header, fmt in ((("Date", "Total Returns Index"), "%d %b %Y"), ((" date ", "TotalReturnsIndex"), "%d-%b-%Y"),
                            (("Date", "CLOSE"), "%Y-%m-%d")):
            self.out.unlink(missing_ok=True)
            self.assertEqual(self.main(self.write(days, header, fmt)), 0)
            df = pd.read_parquet(self.out)
            self.assertEqual(list(df.columns), ["Date", "Close"])
            self.assertEqual(list(df.Date), days)  # ascending ISO text, though the file is newest first
            self.assertEqual(df.Close.dtype, float)
            self.assertEqual(df.Close.iloc[-1], 1019.0)

    def test_total_returns_column_is_preferred_over_close(self):
        days = weekdays("2020-01-01", 10)
        rows = [f"{pd.Timestamp(d).strftime('%d %b %Y')},{500 + i},{2000 + i}" for i, d in enumerate(days)]
        path = Path("both.csv")
        path.write_text("Date,Close,Total Returns Index\n" + "\n".join(rows) + "\n", encoding="utf-8")
        with self.assertLogs("backtest.prep", "INFO") as logs:
            self.assertEqual(self.main(path), 0)
        self.assertEqual(list(pd.read_parquet(self.out).Close), [2000.0 + i for i in range(10)])
        self.assertTrue(any("'Total Returns Index'" in line for line in logs.output))

    def test_benchmark_import_rejects_gaps(self):
        days = weekdays("2020-01-01", 30)
        cut = days[:3] + days[10:]  # 2020-01-03, then 2020-01-15: 7 weekday sessions missing
        with self.assertLogs("backtest.prep", "ERROR") as logs:
            self.assertEqual(self.main(self.write(cut)), 1)
        self.assertIn("2020-01-03", logs.output[0])
        self.assertIn("2020-01-15", logs.output[0])
        self.assertIn("weekdays", logs.output[0])  # the temp calendar has no holidays: checked against weekdays, and it says so
        self.assertFalse(self.out.exists())

    def test_gap_counts_trading_sessions_of_the_calendar_when_it_covers_the_span(self):
        Path("app/config/nse_calendar.json").write_text(json.dumps({"holidays": ["2020-01-10"], "specialSessions": []}))
        days = weekdays("2020-01-01", 30)
        six = days[:3] + days[9:]  # 2020-01-03 then 2020-01-14: six weekdays missing, one a holiday -> five sessions
        self.assertEqual(self.main(self.write(six)), 0)
        self.assertEqual(len(pd.read_parquet(self.out)), len(six))
        self.out.unlink()
        Path("app/config/nse_calendar.json").write_text(json.dumps({"holidays": [], "specialSessions": []}))
        with self.assertLogs("backtest.prep", "ERROR") as logs:
            self.assertEqual(self.main(self.write(six)), 1)  # the same file against weekdays: six missing
        self.assertIn("2020-01-03 and 2020-01-14", logs.output[0])

    def test_unreadable_files_are_refused(self):
        p = Path("bad.csv")
        p.write_text("When,Price\n01 Jan 2020,1\n", encoding="utf-8")
        self.assertEqual(self.main(p), 1)
        p.write_text("Date,Close\n01 Jan 2020,1\n01 Jan 2020,2\n", encoding="utf-8")
        self.assertEqual(self.main(p), 1)
        p.write_text("Date,Close\n2020/01/01,1\n", encoding="utf-8")
        self.assertEqual(self.main(p), 1)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
