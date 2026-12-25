"""backtest.xcheck: the yardstick regime on a made-up index, and main on the synthetic world: the holdout lock.
Every holdout file here is a temp path (Runner checks that the real
backtest/holdout.json is unchanged)."""

import contextlib
import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from backtest import xcheck
from backtest.engine.evaluation import Holdout
from tests.backtest.engine.test_runner import Runner

SMALL = [xcheck.Spec("small", top_n=2, lookback=60, skip=5, min_adv_cr=0.0)]


class XcheckHoldout(Runner):
    def xcheck(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with patch.object(xcheck, "SPECS", SMALL), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = xcheck.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    @staticmethod
    def rows(out: str) -> dict:
        return json.loads(out[out.index("{\n"):])

    def test_reads_nothing_on_or_after_the_holdout_start(self):
        """A poison row on or after the holdout start changes nothing, and the data momentum gets ends the day before it."""
        pinned = self.hfile.read_bytes()
        code, clean, _ = self.xcheck("--start", self.days[400])
        self.assertEqual(code, 0)
        self.poison_from(self.hstart)
        with patch.object(xcheck, "momentum", wraps=xcheck.momentum) as mom:
            code, hit, _ = self.xcheck("--start", self.days[400])
        self.assertEqual(code, 0)
        self.assertEqual(self.rows(clean), self.rows(hit))
        data, end = mom.call_args.args[0], mom.call_args.args[5]
        self.assertEqual(end, self.days[559])  # default end: the last row before the holdout start
        self.assertLess(data.index.Date.iloc[-1], self.hstart)
        self.assertLess(max(df.Date.iloc[-1] for df in data.series.values()), self.hstart)
        self.assertEqual(self.hfile.read_bytes(), pinned)  # peeked, never pinned or recorded

    def test_start_or_end_on_or_after_the_holdout_start_is_refused(self):
        for flag, day in (("--end", self.hstart), ("--end", self.days[600]), ("--start", self.hstart)):
            with patch.object(xcheck.bt_data, "load_pit") as load:
                code, out, err = self.xcheck(flag, day)
            self.assertEqual(code, 1)
            self.assertIn("holdout is locked", err)
            self.assertIn(self.hstart, err)
            self.assertEqual(out, "")
            load.assert_not_called()  # refused before any data is read

    def test_days_that_measure_nothing_are_refused_in_one_line(self):
        """N13: a start after the end gave exit 0 with every figure null, and a day that does not exist a pandas traceback."""
        for argv, said in ((("--start", "2022-01-01", "--end", "2021-01-01"), "--start 2022-01-01 is after --end 2021-01-01"),
                           (("--start", "2022-02-30"), "--start 2022-02-30 is not a day (YYYY-MM-DD)"),
                           (("--end", "20220105"), "--end 20220105 is not a day (YYYY-MM-DD)"),
                           (("--start", self.days[400], "--end", self.days[400]), f"fewer than 2 sessions from {self.days[400]} to {self.days[400]}: "
                                                                                 "nothing to measure"),
                           (("--end", "1999-01-01"), "nothing to measure")):
            with self.subTest(argv):
                code, out, err = self.xcheck(*argv)
                self.assertEqual((code, out, err.count("\n")), (1, "", 1), err)
                self.assertTrue(err.startswith("xcheck: ") and err.endswith(said + "\n"), err)

    def test_an_unpinned_holdout_is_not_written(self):
        """No holdout file yet: xcheck cuts at the start a run would pin (the data's end less holdoutDays) but writes no file."""
        self.cfg["evaluation"]["holdoutFile"] = "hold/unpinned.json"
        peek, pinned = Holdout(Path("hold/unpinned.json"), self.cfg["evaluation"]["holdoutDays"]).peek_start(self.days[-1])
        self.assertFalse(pinned)
        with patch.object(xcheck, "momentum", wraps=xcheck.momentum) as mom:
            code, _, _ = self.xcheck("--start", self.days[300])
        self.assertEqual(code, 0)
        self.assertLess(mom.call_args.args[0].index.Date.iloc[-1], peek)
        self.assertEqual(self.xcheck("--end", peek)[0], 1)
        self.assertFalse(Path("hold/unpinned.json").exists())

    def test_no_index_or_no_known_regime_is_a_message_not_a_traceback(self):
        with patch.dict("os.environ", {"MARKETDATA_HOME": str(self.root / "nowhere")}):
            code, out, err = self.xcheck()
        self.assertEqual(code, 3)
        self.assertIn("xcheck: ", err)
        self.assertIn("nowhere", err)  # no store there: the message names where it looked
        with patch.object(xcheck.run, "index_frame", return_value=xcheck.run.pd.DataFrame(columns=["Date"])):
            code, out, err = self.xcheck()
        self.assertEqual(code, 3)
        self.assertIn("xcheck: no NIFTY 50 index in the market data store", err)
        with patch.object(xcheck, "first_known", side_effect=xcheck.run.Refused("never gives a known regime")):
            code, out, err = self.xcheck()
        self.assertEqual((code, err), (1, "xcheck: never gives a known regime\n"))


if __name__ == "__main__":
    unittest.main()


class YardstickRegime(unittest.TestCase):
    """The yardstick's own regime on a made-up index: Unknown while the windows fill, BULL only on its fourth weekly reading in a
    row, BEAR at once after a crash (the rules the old regime code had, kept here so the yardstick never moves with a strategy)."""

    def test_known_switches(self):
        days = pd.bdate_range("2020-01-01", periods=420)
        close = pd.Series(np.r_[np.linspace(100, 200, 380), np.full(40, 120.0)], index=days)  # a steady rise, then a 40% drop
        got = xcheck.yardstick_regime(close)
        unknown_until = days[200 + 9]  # max(slow 200, momentum 63) + 9 rows are Unknown
        self.assertTrue((got[got.date < unknown_until.date().isoformat()].raw_regime == "Unknown").all())
        rising = got[(got.date >= unknown_until.date().isoformat()) & (got.date < days[380].date().isoformat())]
        self.assertTrue((rising.raw_regime == "BULL").all())
        self.assertEqual(list(rising.active_regime[:4]), ["Unknown", "Unknown", "Unknown", "BULL"])  # persistence: 4 weeks
        crash = got[got.date >= days[380].date().isoformat()]
        self.assertEqual(crash.raw_regime.iloc[0], "BEAR")
        self.assertEqual(crash.active_regime.iloc[0], "BEAR")  # BEAR is active on its first reading
