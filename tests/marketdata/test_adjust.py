"""Adjustment: back-adjustment factors, adjusted frames, splits implied by prev_close, and confirmation against a source."""

import unittest
from datetime import date, timedelta

import numpy as np
import pandas as pd

from backtest import adjust as old_adjust
from marketdata.core.adjust import NICE_RATIOS, adjust_frame, confirm, factors, implied_actions
from marketdata.core.models import Action

D = ["2024-01-01", "2024-01-02", "2024-01-03", "2024-01-04"]


def weekdays(start: str, n: int) -> list[str]:
    out, day = [], date.fromisoformat(start)
    while len(out) < n:
        if day.weekday() < 5:
            out.append(day.isoformat())
        day += timedelta(days=1)
    return out


def split(ex_date, ratio, symbol="AAA", source="yahoo", kind="split"):
    return Action(symbol, ex_date, kind, ratio, None, source)


def dividend(ex_date, amount, symbol="AAA", source="yahoo"):
    return Action(symbol, ex_date, "dividend", None, amount, source)


def frame(dates, close, volume=1000, prev_close=None, symbol="AAA"):
    c = np.asarray(close, float)
    prev = np.r_[np.nan, c[:-1]] if prev_close is None else np.asarray(prev_close, float)
    v = np.full(len(c), volume) if np.isscalar(volume) else np.asarray(volume)
    return pd.DataFrame({"symbol": symbol, "date": list(dates), "open": c, "high": c * 1.01, "low": c * 0.99, "close": c,
                         "prev_close": prev, "volume": v, "value": c * v, "open_interest": np.nan})


class FactorTests(unittest.TestCase):
    def test_split_back_adjusts(self):
        bars = frame(D, [100, 100, 20, 20], volume=[10, 10, 50, 50])
        out = adjust_frame(bars, [split(D[2], 5.0)], "splits")
        np.testing.assert_allclose(out.close, [20, 20, 20, 20])
        np.testing.assert_allclose(out.open, [20, 20, 20, 20])
        np.testing.assert_allclose(out.volume, [50, 50, 50, 50])
        np.testing.assert_allclose(out.value, bars.value)  # turnover in rupees does not change with the share count
        np.testing.assert_allclose(factors(D, bars.close.to_numpy(), [split(D[2], 5.0)], "splits"), [0.2, 0.2, 1, 1])

    def test_dividend_total_only(self):
        bars = frame(D[:2], [100, 100], volume=[10, 10])
        acts = [dividend(D[1], 2.0)]
        self.assertEqual(adjust_frame(bars, acts, "splits").close.iloc[0], 100.0)
        total = adjust_frame(bars, acts, "total")
        self.assertAlmostEqual(total.close.iloc[0], 98.0)
        self.assertEqual(total.close.iloc[1], 100.0)  # the newest row is never moved
        np.testing.assert_allclose(total.volume, [10, 10])  # a dividend never changes volume

    def test_raw_is_identity(self):
        bars = frame(D, [100, 100, 20, 20], volume=[10, 10, 50, 50])
        acts = [split(D[2], 5.0), dividend(D[1], 2.0)]
        pd.testing.assert_frame_equal(adjust_frame(bars, acts, "raw"), bars)
        np.testing.assert_array_equal(factors(D, bars.close.to_numpy(), acts, "raw"), np.ones(4))

    def test_total_compounds_splits_and_dividends_and_volume_takes_the_split_part_only(self):
        bars = frame(D, [100, 100, 20, 20], volume=[10, 10, 50, 50])
        acts = [dividend(D[1], 10.0), split(D[2], 5.0)]  # ₹10 on 100 before the split: 0.9 on row 0
        f = factors(D, bars.close.to_numpy(), acts, "total")
        np.testing.assert_allclose(f, [0.2 * 0.9, 0.2, 1, 1])
        out = adjust_frame(bars, acts, "total")
        np.testing.assert_allclose(out.close, [18, 20, 20, 20])
        np.testing.assert_allclose(out.volume, [50, 50, 50, 50])
        for col in ("open", "high", "low", "close", "prev_close", "volume"):
            self.assertEqual(out[col].dtype, np.float64, col)

    def test_dividend_on_the_first_row_or_before_the_data_has_no_effect(self):
        closes = np.array([100.0, 100.0, 100.0, 100.0])
        for ex in (D[0], "2023-12-01"):
            np.testing.assert_array_equal(factors(D, closes, [dividend(ex, 2.0), split(ex, 2.0)], "total"), np.ones(4), ex)

    def test_ex_date_after_the_last_row_has_no_effect(self):
        closes = np.array([100.0, 100.0, 100.0, 100.0])
        np.testing.assert_array_equal(factors(D, closes, [split("2024-02-01", 5.0), dividend("2024-02-01", 2.0)], "total"), np.ones(4))

    def test_ex_date_missing_from_dates_adjusts_the_rows_before_it(self):
        dates = ["2024-01-01", "2024-01-02", "2024-01-04", "2024-01-05"]  # no row on the ex-date 2024-01-03
        closes = np.array([100.0, 50.0, 20.0, 20.0])
        f = factors(dates, closes, [split("2024-01-03", 5.0), dividend("2024-01-03", 5.0)], "total")
        np.testing.assert_allclose(f, [0.2 * 0.9, 0.2 * 0.9, 1, 1])  # the dividend uses 50, the close on the trading row before

    def test_two_actions_on_one_day_compound(self):
        np.testing.assert_allclose(factors(D, np.full(4, 100.0), [split(D[2], 2.0), split(D[2], 5.0, kind="bonus")], "splits"),
                                   [0.1, 0.1, 1, 1])

    def test_bad_input_is_refused(self):
        closes = np.full(4, 100.0)
        with self.assertRaisesRegex(ValueError, "mode"):
            factors(D, closes, [], "adjusted")
        with self.assertRaisesRegex(ValueError, "ascending"):
            factors([D[1], D[0], D[2], D[3]], closes, [], "splits")
        with self.assertRaisesRegex(ValueError, "length"):
            factors(D, closes[:3], [], "splits")
        with self.assertRaisesRegex(ValueError, "dividend"):
            factors(D, closes, [dividend(D[1], 100.0)], "total")  # a dividend as large as the close before it
        with self.assertRaisesRegex(ValueError, "BBB"):
            adjust_frame(frame(D, closes), [split(D[2], 2.0, symbol="BBB")], "splits")


class ImpliedTests(unittest.TestCase):
    def test_implied_from_prev_close(self):
        bars = frame(D, [100, 100, 20, 20], prev_close=[np.nan, 100, 20, 20])
        self.assertEqual(implied_actions(bars), [Action("AAA", D[2], "split", 5.0, None, "nse_prev_close")])
        small = frame(D, [100, 100, 100.3, 100.3], prev_close=[np.nan, 100, 100.3, 100.3])  # 0.3% between the close and prev_close
        self.assertEqual(implied_actions(small), [])

    def test_bonus_and_reverse_ratios_and_tolerance(self):
        bars = frame(D, [150, 100, 100, 500], prev_close=[np.nan, 100.4, 100, 500])  # 150/100.4: 1.5 within 0.5%; 100/500 a 5:1 merge
        got = implied_actions(bars)
        self.assertEqual([(a.ex_date, a.ratio) for a in got], [(D[1], 1.5), (D[3], 0.2)])
        self.assertEqual(implied_actions(bars, tol=0.001)[0].ex_date, D[3])  # 0.4% off 1.5 is outside a 0.1% tolerance

    def test_a_drop_of_dividend_size_is_not_inferred(self):
        self.assertEqual(implied_actions(frame(D, [100, 100, 97, 97], prev_close=[np.nan, 100, 98, 97])), [])

    def test_each_symbol_is_compared_with_its_own_previous_close(self):
        a = frame(D[:2], [100, 100], prev_close=[np.nan, 100])
        b = frame(D[:2], [50, 25], prev_close=[np.nan, 25], symbol="BBB")
        got = implied_actions(pd.concat([b, a], ignore_index=True))
        self.assertEqual(got, [Action("BBB", D[1], "split", 2.0, None, "nse_prev_close")])


class ConfirmTests(unittest.TestCase):
    def test_confirm_reports_disagreement(self):
        implied = [Action("AAA", D[2], "split", 5.0, None, "nse_prev_close")]
        ok, notes = confirm([split(D[2], 4.0)], implied, 0.005)
        self.assertEqual(ok, [])
        self.assertEqual(len(notes), 1)
        self.assertIn("AAA", notes[0])
        self.assertIn(D[2], notes[0])
        self.assertIn("4", notes[0])
        self.assertIn("5", notes[0])

    def test_agreeing_actions_are_confirmed_and_dividends_pass_through(self):
        implied = [Action("AAA", D[2], "split", 5.0, None, "nse_prev_close")]
        acts = [split(D[2], 5.0, kind="bonus"), dividend(D[1], 2.0)]
        self.assertEqual(confirm(acts, implied, 0.005), (acts, []))

    def test_a_split_on_one_side_only_is_a_disagreement(self):
        implied = [Action("AAA", D[3], "split", 2.0, None, "nse_prev_close")]
        ok, notes = confirm([split(D[2], 5.0)], implied, 0.005)
        self.assertEqual(ok, [])
        self.assertEqual(len(notes), 2)
        self.assertTrue(any(D[2] in n for n in notes) and any(D[3] in n for n in notes))


# The scenarios tests/backtest/test_universe.py (AdjustTests) feeds backtest/adjust.py, with the true share-count factor of each
# (old close / new close for a split or bonus; None for a real price move). prev_close is what an exchange that adjusts prev_close on
# an ex-date would publish: the previous close divided by that factor on the ex-date, the previous close itself on every other day.
def _scenarios():
    def steps(n, a, b, at=20):
        return np.r_[np.full(at, a), np.full(n - at, b)]

    spike = np.full(40, 1000.0)
    spike[20:22] = 20000.0
    one_day = np.full(40, 1000.0)
    one_day[20] = 9000.0
    out = [
        ("one-for-one bonus", steps(40, 200.0, 100.0), steps(40, 1000.0, 2000.0), 2.0),
        ("reverse split", steps(40, 10.0, 50.0), steps(40, 1000.0, 200.0), 0.2),
        ("crash with a fading volume spike", steps(40, 100.0, 55.0), spike, None),
        ("unexplained break", steps(40, 100.0, 55.0), steps(40, 1000.0, 3000.0), None),
        ("exact factor, flat volume", steps(40, 200.0, 98.0), steps(40, 1000.0, 1100.0), 2.0),
        ("same move with a one-day spike", steps(40, 200.0, 98.0), one_day, None),
        ("small move", steps(30, 100.0, 75.0, at=15), np.full(30, 1000.0), None),
        ("halving three sessions before the end", steps(30, 100.0, 50.0, at=27), np.full(30, 1000.0), None),
        ("price noise around the factor", steps(40, 200.0, 96.0), steps(40, 1000.0, 1800.0), 2.0),
    ]
    out += [(f"bonus {k:.4g}", steps(40, 100.0, 100.0 / k), steps(40, 1000.0, 1000.0 * k), k) for k in (5 / 3, 1.75)]
    return out


class OldAdjusterTests(unittest.TestCase):
    def test_nice_ratios_are_the_old_adjusters(self):
        self.assertEqual(NICE_RATIOS, old_adjust.NICE)

    def test_matches_old_adjuster(self):
        for name, close, volume, true_k in _scenarios():
            with self.subTest(name):
                days = weekdays("2024-01-01", len(close))
                at = int(np.flatnonzero(np.diff(close))[0]) + 1
                prev = np.r_[np.nan, close[:-1]]
                if true_k is not None:
                    prev[at] = close[at - 1] / true_k
                ev = old_adjust.events(pd.DataFrame({"Date": days, "Close": close, "Volume": volume}), old_adjust.DEFAULTS)
                old = {(e.Date, round(e.k if e.kind == "split" else 1 / e.k, 9)) for e in ev.itertuples() if e.kind in ("split", "reverse")}
                new = {(a.ex_date, round(a.ratio, 9)) for a in implied_actions(frame(days, close, volume, prev_close=prev))}
                self.assertEqual(new, old)
