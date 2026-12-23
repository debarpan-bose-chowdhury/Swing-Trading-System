"""Rolling windows against the taxed buy-and-hold benchmark, the holdout lock file, and the verdict."""

import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from backtest.engine import evaluation
from backtest.engine.evaluation import Holdout, HoldoutError, verdict, windows
from backtest.tax import buy_and_hold_after_tax
from tests.backtest.helpers import REPO, repo_config

SCHEDULE = repo_config()["tax"]["schedule"]
SEEDED = ["momentum_rotation.regime_weekly", "momentum_rotation.vol_adjusted_monthly", "momentum_rotation.vol_adjusted_monthly_keep30",
          "momentum_rotation.vol_adjusted_monthly_no_small"]  # live_rules, simple and its two variants, under their new labels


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


class HoldoutFile(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.path = self.dir / "holdout.json"

    def test_holdout_start_is_fixed_after_creation(self):
        h = Holdout(self.path)
        self.assertEqual(h.start("2026-12-11"), "2024-12-11")  # 730 calendar days earlier
        self.assertTrue(self.path.exists())
        self.assertEqual(h.start("2027-06-30"), "2024-12-11")
        self.assertEqual(Holdout(self.path).start("2030-01-01"), "2024-12-11")
        self.assertEqual(json.loads(self.path.read_text())["start"], "2024-12-11")

    def test_null_start_is_set_once(self):
        self.path.write_text(json.dumps({"start": None, "strategies": {"simple": [{"date": "2026-12-12"}]}}))
        self.assertEqual(Holdout(self.path).start("2026-01-01"), "2024-01-02")  # 2024 is a leap year
        self.assertEqual(Holdout(self.path).openings("simple"), 1)  # existing openings kept

    def test_a_key_named_twice_is_refused(self):
        """The holdout file was read with json.loads, which keeps the last of two "start" keys without a word and names no file
        on a parse error; it is read with app.fileio.read_json, which refuses both naming the file."""
        self.path.write_text('{"start": "2024-12-11", "start": null, "strategies": {}}')
        with self.assertRaisesRegex(ValueError, "holdout.json: start: named twice in one object"):
            Holdout(self.path).peek_start("2026-12-11")
        self.path.write_text('{"start": ')
        with self.assertRaisesRegex(ValueError, "holdout.json: invalid JSON"):
            Holdout(self.path).openings("simple")

    def test_second_opening_needs_a_reason(self):
        h = Holdout(self.path)
        self.assertEqual(h.check_open("momentum", None), 1)
        self.assertEqual(h.record("momentum", "1.0", "abc", {"excess": 0.01}, today=date(2027, 1, 5)), 1)
        for reason in (None, "", "   "):
            with self.assertRaises(HoldoutError) as e:
                h.check_open("momentum", reason)
            self.assertIn("momentum", str(e.exception))
            self.assertIn("1 time", str(e.exception))
        with self.assertRaises(HoldoutError):
            h.record("momentum", "1.1", "def", {})  # record refuses too
        self.assertEqual(h.check_open("momentum", "fixed a data bug"), 2)
        self.assertEqual(h.check_open("other", None), 1)  # per strategy name

    def test_check_open_writes_nothing(self):
        h = Holdout(self.path)
        h.check_open("momentum", None)
        self.assertFalse(self.path.exists())
        h.record("momentum", "1.0", "abc", {}, today=date(2027, 1, 5))
        before = self.path.read_bytes()
        h.check_open("momentum", "again")
        self.assertEqual(self.path.read_bytes(), before)

    def test_record_round_trip(self):
        h = Holdout(self.path)
        h.start("2026-12-11")
        h.record("zeta", "2", "h1", {"excess": 0.02, "verdict": "passed"}, today=date(2027, 1, 5))
        h.record("alpha", "1", "h0", None, today=date(2027, 1, 6))
        h.record("zeta", "3", "h2", {"excess": -0.01}, reason="new costs model", today=date(2027, 2, 1))
        text = self.path.read_text(encoding="utf-8")
        self.assertTrue(text.endswith("}\n"))
        data = json.loads(text)
        self.assertEqual(list(data), ["start", "strategies"])
        self.assertEqual(data["start"], "2024-12-11")
        self.assertEqual(list(data["strategies"]), ["alpha", "zeta"])
        z = data["strategies"]["zeta"]
        self.assertEqual([list(o) for o in z], [["date", "version", "configHash", "reason", "result"]] * 2)
        self.assertEqual(z[0], {"date": "2027-01-05", "version": "2", "configHash": "h1", "reason": None,
                                "result": {"excess": 0.02, "verdict": "passed"}})
        self.assertEqual(z[1]["reason"], "new costs model")
        self.assertEqual(Holdout(self.path).openings("zeta"), 2)
        self.assertEqual([p.name for p in self.dir.iterdir()], ["holdout.json"])  # no temp file left behind
        self.assertEqual(self.path.stat().st_mode & 0o644, 0o644)  # readable by all, not the temp file's owner-only mode
        # Rewriting unchanged data gives the same bytes (stable order).
        Holdout(self.path)._save(Holdout(self.path)._load())
        self.assertEqual(self.path.read_text(encoding="utf-8"), text)

    def test_seeded_repo_file(self):
        path = REPO / "backtest/holdout.json"
        before = path.read_bytes()
        data = json.loads(before)
        self.assertIsNone(data["start"])
        self.assertEqual(sorted(data["strategies"]), SEEDED)
        h = Holdout(path)
        for name in SEEDED:
            self.assertEqual(data["strategies"][name], [{"date": "2026-12-12", "version": None, "configHash": None,
                                                         "reason": "run through 2026 before the lock", "result": None}])
            self.assertEqual(h.openings(name), 1)
            with self.assertRaises(HoldoutError):
                h.check_open(name, None)
            self.assertEqual(h.check_open(name, "a reason"), 2)
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(before.endswith(b"\n"))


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


if __name__ == "__main__":
    unittest.main()
