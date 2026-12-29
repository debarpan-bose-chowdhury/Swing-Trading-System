"""Rolling windows against the taxed buy-and-hold benchmark, and the verdict (moved from the backtest's tests on 28 Dec 2026)."""

import functools
import unittest
from datetime import date, timedelta

import pandas as pd

from evaluator import api
from evaluator.core import tax
from evaluator.core import verdict as evaluation
from evaluator.core.verdict import verdict
from portfolio.api import holding_is_long

SCHEDULE = api.settings({})["tax"]["schedule"]
windows = functools.partial(evaluation.windows, is_long=holding_is_long)
buy_and_hold_after_tax = functools.partial(tax.buy_and_hold_after_tax, is_long=holding_is_long)


def weekdays_between(first: str, last: str) -> list[str]:
    d, end, out = date.fromisoformat(first), date.fromisoformat(last), []
    while d <= end:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(1)
    return out


class Windows(unittest.TestCase):
    def test_ten_year_curve_gives_eight_windows_with_exact_dates(self):
        days = weekdays_between("2014-01-01", "2024-01-01")  # 2014-01-01 is a Wednesday, 2024-01-01 a Monday
        nav = pd.Series([1_000_000 * 1.0004 ** i for i in range(len(days))], index=days)
        bench = pd.Series([100 * 1.0003 ** i for i in range(len(days))], index=days)
        w = windows(nav, bench, SCHEDULE)
        self.assertEqual(list(w.columns), ["start", "end", "cagr", "maxDrawdown", "benchCagr", "excess", "won"])
        self.assertEqual(len(w), 8)
        self.assertEqual(list(w.start), ["2014-01-01", "2015-01-01", "2016-01-01", "2017-01-02",
                                         "2018-01-01", "2019-01-01", "2020-01-01", "2021-01-01"])
        self.assertEqual(list(w.end), ["2016-12-30", "2018-01-01", "2019-01-01", "2020-01-01",
                                       "2021-01-01", "2021-12-31", "2022-12-30", "2024-01-01"])
        self.assertTrue(w.won.all())
        for row in w.itertuples():  # the benchmark is bought with the strategy's post-tax value at each window start
            b = buy_and_hold_after_tax(bench, row.start, row.end, SCHEDULE, capital=nav[row.start])
            self.assertAlmostEqual(row.benchCagr, (b.iloc[-1] / b.iloc[0]) ** (252 / (len(b) - 1)) - 1, places=6)
            self.assertAlmostEqual(row.excess, row.cagr - row.benchCagr, places=5)
        self.assertEqual(len(windows(nav.iloc[:-1], bench, SCHEDULE)), 7)  # one day short of ten years: the last window drops

    def test_a_benchmark_missing_days_still_ties_with_the_same_growth(self):
        """S1-EV-023: the missing days shortened the benchmark's span, so its CAGR came out too high."""
        days = weekdays_between("2014-01-01", "2018-01-01")
        curve = pd.Series([100 * 1.0004 ** i for i in range(len(days))], index=days)
        no_tax = [{"from": "2007-04-01", "stcgPct": 0.0, "ltcgPct": 0.0, "ltcgExemptionInr": 0, "cessPct": 0.0}]
        holed = curve[[i % 10 != 5 for i in range(len(days))]]
        for excess in windows(curve, holed, no_tax).excess:
            self.assertAlmostEqual(excess, 0.0, places=3)
        with self.assertRaisesRegex(ValueError, "no value between"):
            windows(curve, curve[:5], no_tax, years=1)

    def test_step_and_years(self):
        days = weekdays_between("2014-01-01", "2024-01-01")
        nav = pd.Series(1_000_000.0, index=days)
        w = windows(nav, pd.Series(100.0, index=days), SCHEDULE, years=5, step=2)
        self.assertEqual(list(w.start), ["2014-01-01", "2016-01-01", "2018-01-01"])
        self.assertEqual(list(w.end), ["2019-01-01", "2021-01-01", "2022-12-30"])
        self.assertFalse(w.won.any())  # flat on both sides: excess 0 is not a win
        self.assertEqual(list(w.excess), [0.0, 0.0, 0.0])

    def test_a_29_february_start_anchors_on_28_february_in_other_years(self):
        days = weekdays_between("2016-02-29", "2020-03-02")  # 2016-02-29 is a Monday
        nav = pd.Series(1_000_000.0, index=days)
        w = windows(nav, pd.Series(100.0, index=days), SCHEDULE, years=3, step=1)
        self.assertEqual(list(w.start), ["2016-02-29", "2017-02-28"])  # 2017 has no 29 February: the anchor falls back a day
        self.assertEqual(list(w.end), ["2019-02-28", "2020-02-28"])

    def test_hand_checked_window_with_long_term_tax(self):
        days = weekdays_between("2019-01-01", "2022-01-03")  # one window: 2019-01-01 to 2021-12-31 (2022-01-01 is a Saturday)
        nav = pd.Series(1_000_000.0, index=days)
        nav.iloc[5] = 800_000.0  # a 20% dip after the first days
        nav[nav.index >= "2021-12-31"] = 1_600_000.0
        bench = pd.Series(100.0, index=days)
        bench[bench.index >= "2021-12-31"] = 150.0
        w = windows(nav, bench, SCHEDULE)
        self.assertEqual(len(w), 1)
        row = w.iloc[0]
        self.assertEqual((row.start, row.end), ("2019-01-01", "2021-12-31"))
        n = days.index("2021-12-31")  # daily returns in the window
        # Long-term gain 500,000 sold in FY 2021-22: (500,000 - 100,000 exemption) x 10% x 1.04 cess = 41,600.
        self.assertAlmostEqual(row.benchCagr, (1_458_400 / 1_000_000) ** (252 / n) - 1, places=6)
        self.assertAlmostEqual(row.cagr, 1.6 ** (252 / n) - 1, places=6)
        self.assertAlmostEqual(row.maxDrawdown, -0.2, places=6)
        self.assertAlmostEqual(row.excess, row.cagr - row.benchCagr, places=6)
        self.assertTrue(row.won)

    def test_exemption_is_on_the_strategy_scale(self):
        days = weekdays_between("2019-01-01", "2022-01-03")
        bench = pd.Series(100.0, index=days)
        bench[bench.index >= "2021-12-31"] = 150.0
        small = windows(pd.Series(100_000.0, index=days), bench, SCHEDULE).iloc[0]  # gain 50,000 < exemption: untaxed
        n = days.index("2021-12-31")
        self.assertAlmostEqual(small.benchCagr, 1.5 ** (252 / n) - 1, places=6)

    def test_datetime_index_and_short_curve(self):
        days = weekdays_between("2019-01-01", "2022-01-03")
        nav = pd.Series(1_000_000.0, index=pd.to_datetime(days))
        self.assertEqual(windows(nav, pd.Series(100.0, index=pd.to_datetime(days)), SCHEDULE).iloc[0].start, "2019-01-01")
        short = windows(nav.iloc[:100], pd.Series(100.0, index=days), SCHEDULE)
        self.assertEqual(len(short), 0)
        self.assertEqual(list(short.columns), evaluation.WINDOW_COLS)


def frame(won: list[bool]) -> pd.DataFrame:
    return pd.DataFrame({"start": ["2020-01-01"] * len(won), "won": won})


class Verdict(unittest.TestCase):
    KEYS = ["windows", "windowShare", "holdout", "pass"]

    def test_verdict_needs_both(self):
        good = frame([True, True, True, False])
        self.assertEqual(verdict(good, 0.01, 0.6), {"windows": "passed", "windowShare": 0.75, "holdout": "passed", "pass": True})
        self.assertFalse(verdict(good, -0.01, 0.6)["pass"])
        self.assertEqual(verdict(good, 0.0, 0.6)["holdout"], "failed")
        self.assertEqual(verdict(good, None, 0.6), {"windows": "passed", "windowShare": 0.75, "holdout": "not opened", "pass": False})
        bad = verdict(frame([True, False, False]), 0.05, 0.6)
        self.assertEqual((bad["windows"], bad["holdout"], bad["pass"]), ("failed", "passed", False))
        self.assertAlmostEqual(bad["windowShare"], 1 / 3, places=6)
        self.assertEqual(list(bad), self.KEYS)

    def test_exactly_the_share_passes(self):
        self.assertEqual(verdict(frame([True, True, True, False, False]), 0.01, 0.6)["windows"], "passed")
        self.assertEqual(verdict(frame([True] * 6 + [False] * 4), 0.01, 0.6)["windowShare"], 0.6)
        self.assertEqual(verdict(frame([True] * 6 + [False] * 4), 0.01, 0.6)["windows"], "passed")
        self.assertEqual(verdict(frame([True] * 5 + [False] * 4), 0.01, 0.6)["windows"], "failed")  # 55.6%

    def test_zero_windows_fail(self):
        empty = pd.DataFrame(columns=evaluation.WINDOW_COLS)
        self.assertEqual(verdict(empty, 0.1, 0.6), {"windows": "failed", "windowShare": None, "holdout": "passed", "pass": False})
        self.assertEqual(verdict(empty, None, 0.0)["windows"], "failed")


class ThroughTheApi(unittest.TestCase):
    def test_the_api_reads_the_pass_rule_and_the_schedule_from_the_settings(self):
        days = weekdays_between("2019-01-01", "2022-01-03")
        nav = pd.Series(1_000_000.0, index=days)
        bench = pd.Series(100.0, index=days)
        cfg = api.settings({})
        w = api.windows(nav, bench, cfg)
        pd.testing.assert_frame_equal(w, windows(nav, bench, SCHEDULE))
        self.assertEqual(api.verdict(w, 0.01, cfg), verdict(w, 0.01, 0.6))
        rising = pd.Series([1000.0 * 1.0005 ** i for i in range(len(days))], index=days)
        v = api.versus_taxed_benchmark(rising, bench, cfg)  # a flat benchmark: its CAGR is 0, the excess the curve's own CAGR
        self.assertEqual((v["benchCagr"], v["excess"]), (0.0, v["cagr"]))
        self.assertGreater(v["cagr"], 0)
        frame = pd.DataFrame({"date": days, "nav": 100.0})
        self.assertEqual(list(api.post_tax_curve(frame, {"2019-20": {"taxInr": 1.0}}).iloc[[0, -1]]), [100.0, 99.0])
        self.assertEqual(api.per_year(nav), {"2019": 0.0, "2020": 0.0, "2021": 0.0, "2022": 0.0})
        stressed = api.stress(frame.assign(bench_close=1.0), {"a": [["2020-01-01", "2020-02-01"]]})
        self.assertEqual(stressed["a"][0]["strategy"], 0.0)


if __name__ == "__main__":
    unittest.main()
