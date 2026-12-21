"""Adjustment: back-adjustment factors, adjusted frames, splits implied by prev_close or by the tape, and confirmation against a source."""

import json
import unittest
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from marketdata.core.adjust import NICE_RATIOS, TAPE_RULES, adjust_frame, confirm, factors, implied_actions, tape_actions
from marketdata.core.models import Action

FROZEN = Path(__file__).parent / "fixtures" / "frozen"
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

    def test_a_same_day_split_and_bonus_multiply(self):
        """A source can give a split and a bonus on one ex-date (the NSE site's AHCL 24 Apr 2026: split 5, bonus 2, a raw jump of
        about 10): both scale the earlier rows, whichever order they come in."""
        closes = np.array([1000.0, 1000.0, 100.0, 100.0])
        for acts in ([split(D[2], 5.0), split(D[2], 2.0, kind="bonus")], [split(D[2], 2.0, kind="bonus"), split(D[2], 5.0)]):
            np.testing.assert_allclose(factors(D, closes, acts, "splits"), [0.1, 0.1, 1, 1])
        out = adjust_frame(frame(D, closes, volume=[10, 10, 100, 100]), [split(D[2], 5.0), split(D[2], 2.0, kind="bonus")], "splits")
        np.testing.assert_allclose(out.close, [100, 100, 100, 100])
        np.testing.assert_allclose(out.volume, [100, 100, 100, 100])

    def test_dividend_total_only(self):
        bars = frame(D[:2], [100, 100], volume=[10, 10])
        acts = [dividend(D[1], 2.0)]
        self.assertEqual(adjust_frame(bars, acts, "splits").close.iloc[0], 100.0)
        total = adjust_frame(bars, acts, "total")
        self.assertAlmostEqual(total.close.iloc[0], 98.0)
        self.assertEqual(total.close.iloc[1], 100.0)  # the newest row is never moved
        np.testing.assert_allclose(total.volume, [10, 10])  # a dividend never changes volume

    def test_prev_close_is_the_previous_rows_adjusted_close(self):
        # NSE left prev_close unadjusted on the ex-date (100, the old close): scaling it by its own row's factor (1) would keep a 5x jump.
        bars = frame(D, [100, 100, 20, 20], volume=[10, 10, 50, 50], prev_close=[100, 100, 100, 20])
        out = adjust_frame(bars, [split(D[2], 5.0)], "splits")
        np.testing.assert_allclose(out.prev_close, [20, 20, 20, 20])  # the first row keeps its own prev_close x its factor
        np.testing.assert_allclose((out.close / out.prev_close).to_numpy(), [1, 1, 1, 1])  # no jump on the ex-date
        total = adjust_frame(frame(D[:2], [100, 100], prev_close=[np.nan, 100]), [dividend(D[1], 2.0)], "total")
        np.testing.assert_allclose(total.prev_close, [np.nan, 98.0])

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


def implied(ex_date, ratio, symbol="AAA"):
    return Action(symbol, ex_date, "split", ratio, None, "nse_prev_close")


class ConfirmTests(unittest.TestCase):
    def test_confirm_reports_disagreement(self):
        used, notes = confirm([split(D[2], 4.0)], [implied(D[2], 5.0)], 0.005)
        self.assertEqual(used, [implied(D[2], 5.0)])  # the exchange's own factor wins
        self.assertEqual(len(notes), 1)
        for part in ("AAA", D[2], "yahoo", "4", "5"):
            self.assertIn(part, notes[0])

    def test_a_disagreeing_bonus_keeps_its_kind_and_takes_the_implied_ratio(self):
        used, notes = confirm([split(D[2], 4.0, kind="bonus")], [implied(D[2], 5.0)], 0.005)
        self.assertEqual((used, len(notes)), ([Action("AAA", D[2], "bonus", 5.0, None, "nse_prev_close")], 1))

    def test_agreeing_actions_pass_through_without_a_note(self):
        acts = [split(D[2], 5.0, kind="bonus")]
        self.assertEqual(confirm(acts, [implied(D[2], 5.02)], 0.005), (acts, []))  # 0.4% apart: within tol

    def test_dividends_pass_through(self):
        acts = [dividend(D[1], 2.0), dividend(D[3], 1.0, symbol="BBB")]
        self.assertEqual(confirm(acts, [], 0.005), (acts, []))

    def test_a_source_split_prev_close_does_not_show_passes_without_a_note(self):
        acts = [split(D[2], 5.0), dividend(D[1], 2.0)]
        self.assertEqual(confirm(acts, [], 0.005), (acts, []))

    def test_an_implied_split_no_source_has_is_added_with_a_note(self):
        acts = [split("2023-12-20", 5.0), dividend(D[3], 2.0)]  # a dividend on the implied day is no split; the split is 15 days off
        used, notes = confirm(acts, [implied(D[3], 2.0), implied(D[2], 3.0, symbol="BBB")], 0.005)
        self.assertEqual(used, acts + [implied(D[3], 2.0), implied(D[2], 3.0, symbol="BBB")])
        self.assertEqual(len(notes), 2)
        self.assertTrue(D[3] in notes[0] and "BBB" in notes[1])

    def test_two_source_actions_on_one_day_are_checked_together(self):
        acts = [split(D[2], 2.0), split(D[2], 2.0, kind="bonus")]
        self.assertEqual(confirm(acts, [implied(D[2], 4.0)], 0.005), (acts, []))
        used, notes = confirm(acts, [implied(D[2], 5.0)], 0.005)
        self.assertEqual((used, len(notes)), ([implied(D[2], 5.0)], 1))  # replaced once, not once per source action

    def test_a_source_split_a_day_off_the_implied_one_is_the_same_event(self):
        days = weekdays("2024-01-01", 6)  # Mon 1 Jan .. Mon 8 Jan
        closes = np.array([100.0, 100.0, 100.0, 20.0, 20.0, 20.0])
        used, notes = confirm([split(days[2], 5.0)], [implied(days[3], 5.0)], 0.005)
        self.assertEqual(used, [split(days[3], 5.0)])  # one event, at the exchange's ex-date, the source's agreeing action kept
        self.assertEqual(len(notes), 1)
        for part in ("AAA", days[2], days[3], "yahoo"):
            self.assertIn(part, notes[0])
        np.testing.assert_allclose(factors(days, closes, used, "splits"), factors(days, closes, [split(days[3], 5.0)], "splits"))
        np.testing.assert_allclose(factors(days, closes, used, "splits"), [0.2, 0.2, 0.2, 1, 1, 1])

    def test_a_shifted_source_split_with_another_ratio_takes_the_implied_date_and_ratio(self):
        used, notes = confirm([split("2024-01-05", 4.0, kind="bonus")], [implied("2024-01-08", 5.0)], 0.005)  # Friday vs Monday: 3 days
        self.assertEqual(used, [Action("AAA", "2024-01-08", "bonus", 5.0, None, "nse_prev_close")])
        self.assertEqual(len(notes), 1)
        for part in ("2024-01-05", "2024-01-08", "4", "5"):
            self.assertIn(part, notes[0])

    def test_the_nearest_source_date_wins_and_a_tie_goes_to_the_earlier(self):
        acts = [split("2024-01-02", 2.0), split("2024-01-05", 2.0), split("2024-01-06", 2.0)]
        used, _ = confirm(acts, [implied("2024-01-04", 2.0)], 0.005)
        self.assertEqual(used, [split("2024-01-02", 2.0), split("2024-01-04", 2.0), split("2024-01-06", 2.0)])  # 1 day beats 2
        used, _ = confirm([split("2024-01-06", 2.0), split("2024-01-02", 2.0)], [implied("2024-01-04", 2.0)], 0.005)
        self.assertEqual(used, [split("2024-01-06", 2.0), split("2024-01-04", 2.0)])  # 2 days each way: the earlier date
        used, _ = confirm([split("2024-01-03", 2.0, symbol="BBB")], [implied("2024-01-04", 2.0)], 0.005)
        self.assertEqual(len(used), 2)  # another symbol's split is never a match

    def test_a_source_split_four_days_off_is_another_event(self):
        # Outside the 3-day window (which covers a source that dates a split a day off, or across a weekend), the two are taken as two
        # events: the source split passes as any split prev_close does not show, and the implied one is added with a note.
        days = weekdays("2024-01-01", 8)  # Mon 1 Jan .. Wed 10 Jan
        used, notes = confirm([split("2024-01-05", 5.0)], [implied("2024-01-09", 5.0)], 0.005)  # Friday vs Tuesday: 4 days
        self.assertEqual(used, [split("2024-01-05", 5.0), implied("2024-01-09", 5.0)])
        self.assertEqual(len(notes), 1)
        self.assertIn("added", notes[0])
        f = factors(days, np.full(8, 100.0), used, "splits")
        np.testing.assert_allclose(f, [0.04, 0.04, 0.04, 0.04, 0.2, 0.2, 1, 1])  # applied twice

    def test_a_negative_tolerance_is_refused(self):
        with self.assertRaisesRegex(ValueError, "tol"):
            confirm([], [], -0.1)


def steps(n, a, b, at=20):
    return np.r_[np.full(at, a), np.full(n - at, b)]


class TapeTests(unittest.TestCase):
    def test_a_bonus_is_a_tape_split(self):
        days = weekdays("2024-01-01", 40)
        acts, notes = tape_actions(frame(days, steps(40, 200.0, 100.0), steps(40, 1000.0, 2000.0)))
        self.assertEqual((acts, notes), ([Action("AAA", days[20], "split", 2.0, None, "tape")], []))
        self.assertIsInstance(acts[0].ratio, float)

    def test_a_reverse_split_has_a_ratio_below_one(self):
        days = weekdays("2024-01-01", 40)
        acts, notes = tape_actions(frame(days, steps(40, 10.0, 50.0), steps(40, 1000.0, 200.0)))
        self.assertEqual((acts, notes), ([Action("AAA", days[20], "split", 0.2, None, "tape")], []))

    def test_an_unresolved_break_is_one_note_with_the_reason(self):
        days = weekdays("2024-01-01", 40)
        acts, notes = tape_actions(frame(days, steps(40, 100.0, 55.0), steps(40, 1000.0, 3000.0)))  # 1.82x is near 1.75, volume x3 is not
        self.assertEqual((acts, len(notes)), ([], 1))
        for part in ("AAA", days[20], "unresolved", "x0.550", "x3.00", "factor 1.75"):
            self.assertIn(part, notes[0])
        _, notes = tape_actions(frame(days, steps(40, 100.0, 45.0), steps(40, 1000.0, 3000.0)))  # 2.22x: 11% from both 2 and 2.5
        self.assertEqual(len(notes), 1)
        self.assertIn("no usual factor near 2.22", notes[0])

    def test_moves_and_pending_are_neither_actions_nor_notes(self):
        days = weekdays("2024-01-01", 40)
        spike = np.full(40, 1000.0)
        spike[20:22] = 20000.0
        self.assertEqual(tape_actions(frame(days, steps(40, 100.0, 55.0), spike)), ([], []))  # a crash: move
        self.assertEqual(tape_actions(frame(days[:30], steps(30, 100.0, 50.0, at=27))), ([], []))  # pending

    def test_rules_override_the_defaults(self):
        days = weekdays("2012-01-02", 200)
        bars = frame(days, steps(200, 200.0, 40.0, at=100), steps(200, 1000.0, 2500.0, at=100))  # 5:1, volume only x2.5
        self.assertEqual(tape_actions(bars)[0], [Action("AAA", days[100], "split", 5.0, None, "tape")])  # exact 5: price-only rule
        acts, notes = tape_actions(bars, {"tightTolerance": 0.0, "volumeTolerance": 0.4})
        self.assertEqual((acts, len(notes)), ([], 1))
        self.assertIn("factor 5", notes[0])

    def test_rows_without_a_positive_close_are_skipped(self):
        days = weekdays("2024-01-01", 41)
        close = np.r_[np.full(20, 200.0), np.nan, np.full(20, 100.0)]
        close[5] = 0.0
        volume = np.r_[np.full(20, 1000.0), 0.0, np.full(20, 2000.0)]
        acts, _ = tape_actions(frame(days, close, volume))
        self.assertEqual(acts, [Action("AAA", days[21], "split", 2.0, None, "tape")])

    def test_an_empty_frame_has_nothing(self):
        self.assertEqual(tape_actions(frame([], [], prev_close=[])), ([], []))

    def test_bad_input_is_refused(self):
        days = weekdays("2024-01-01", 4)
        bars = frame(days, [10, 10, 10, 10])
        with self.assertRaisesRegex(ValueError, "one symbol"):
            tape_actions(pd.concat([bars, frame(days, [10, 10, 10, 10], symbol="BBB")], ignore_index=True))
        with self.assertRaisesRegex(ValueError, "volume"):
            tape_actions(bars.drop(columns="volume"))
        with self.assertRaisesRegex(ValueError, "ascending"):
            tape_actions(bars.iloc[[1, 0, 2, 3]])
        with self.assertRaisesRegex(ValueError, "ascending"):
            tape_actions(bars.iloc[[0, 1, 1, 2]])
        with self.assertRaisesRegex(ValueError, "minmove"):
            tape_actions(bars, {"minmove": 0.3})


# The inline scenarios the old tests fed backtest/adjust.py (AdjustTests, ValidateTests and TuneTests, both deleted at cleanup), with the
# true share-count factor of each (old close / new close for a split or bonus; None for a real price move), plus two longer series
# that put several events in one name. prev_close is used only by the implied_actions test.
def _scenarios():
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
        ("validate: 2:1 over 120 days", steps(120, 200.0, 100.0, at=60), steps(120, 1000.0, 2000.0, at=60), 2.0),
        ("tune: 5:1 with volume x2.5", steps(200, 200.0, 40.0, at=100), steps(200, 1000.0, 2500.0, at=100), 5.0),
    ]
    out += [(f"bonus {k:.4g}", steps(40, 100.0, 100.0 / k), steps(40, 1000.0, 1000.0 * k), k) for k in (5 / 3, 1.75)]
    return out


def _long_series():
    """A split, a reverse split, two breaks (unresolved by default, 1.75 bonuses under the repo config) and a late, pending move in
    one name; then a seeded random walk with splits, a reverse split and a crash on flat volume."""
    close = np.r_[np.full(30, 400.0), np.full(30, 200.0), np.full(30, 1000.0), np.full(30, 550.0), np.full(30, 300.0), np.full(3, 150.0)]
    volume = np.r_[np.full(30, 1000.0), np.full(30, 2000.0), np.full(30, 400.0), np.full(30, 1200.0), np.full(30, 3600.0), np.full(3, 3600.0)]
    volume[90:92] = 9000.0
    rng = np.random.default_rng(7)
    n = 600
    walk = 100 * np.exp(np.cumsum(rng.normal(0, 0.03, n)))
    vol = rng.lognormal(7, 0.4, n)
    for at, k in ((150, 2.0), (300, 5.0), (420, 0.1), (500, 1.5)):
        walk[at:] /= k
        vol[at:] *= k
    walk[250:] *= 0.5  # a crash on flat volume
    return [("several events in one name", close, volume), ("seeded random walk", walk, vol)]


class OldAdjusterTests(unittest.TestCase):
    """Parity with the old tape adjuster (backtest/adjust.py, deleted at cleanup): its events on these scenarios under three rule sets
    (its defaults, the repo config's universe.adjust block as it was, the tune grid's price-only-off point) were run once and frozen in
    fixtures/frozen/old_adjuster.json, with its NICE ratios and DEFAULTS."""

    @staticmethod
    def frozen() -> dict:
        """Read here, not at class definition, so a missing fixture fails this test and not the collection of the module."""
        return json.loads((FROZEN / "old_adjuster.json").read_text(encoding="utf-8"))

    def test_nice_ratios_are_the_old_adjusters(self):
        self.assertEqual(NICE_RATIOS, tuple(self.frozen()["nice"]))

    def test_tape_rules_are_the_old_defaults(self):
        self.assertEqual(TAPE_RULES, self.frozen()["defaults"])

    def test_matches_old_adjuster(self):
        frozen = self.frozen()
        cases = [(name, close, volume) for name, close, volume, _ in _scenarios()] + _long_series()
        found = set()
        for rules_name, rules in frozen["ruleSets"].items():
            for name, close, volume in cases:
                with self.subTest(rules=rules_name, scenario=name):
                    old = frozen["events"][rules_name][name]
                    days = weekdays("2012-01-02", len(close))
                    acts, notes = tape_actions(frame(days, close, volume), rules)
                    new = [(a.ex_date, "split" if a.ratio > 1 else "reverse", a.ratio if a.ratio > 1 else 1 / a.ratio) for a in acts]
                    self.assertEqual([(d, kind) for d, kind, _ in new], [(d, kind) for d, kind, _ in old["splits"]])
                    np.testing.assert_allclose([k for *_, k in new], [k for *_, k in old["splits"]], rtol=1e-12)
                    self.assertTrue(all(a.kind == "split" and a.source == "tape" and a.symbol == "AAA" for a in acts))
                    self.assertEqual([n.split()[1].rstrip(":") for n in notes], old["unresolved"])
                    found |= set(old["kinds"])
        self.assertEqual(found, {"split", "reverse", "move", "unresolved", "pending"})  # every kind of event is exercised
        self.assertEqual(sum(len(c) for c in frozen["events"].values()), len(frozen["ruleSets"]) * len(cases))  # no scenario left out

    def test_implied_actions_reads_splits_from_prev_close(self):
        # On the same scenarios, with the prev_close an exchange that adjusts it on an ex-date would publish (the previous close over
        # the true factor on the ex-date, the previous close on every other day), implied_actions finds exactly the true splits.
        for name, close, volume, true_k in _scenarios():
            with self.subTest(name):
                days = weekdays("2024-01-01", len(close))
                at = int(np.flatnonzero(np.diff(close))[0]) + 1
                prev = np.r_[np.nan, close[:-1]]
                if true_k is not None:
                    prev[at] = close[at - 1] / true_k
                got = [(a.ex_date, round(a.ratio, 9)) for a in implied_actions(frame(days, close, volume, prev_close=prev))]
                self.assertEqual(got, [] if true_k is None else [(days[at], round(true_k, 9))])
