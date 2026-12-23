"""Options behind the simple design (backtest/config/simple.json): each is off by default and changes nothing then."""

import copy
import unittest
from datetime import date
from unittest import mock

import numpy as np

from app.analyst import common, rankers, selector
from app.shared import market
from app.strategy.live_rules import sizing as sizer
from tests.app.test_analyst_selector import CFG, RD, STRATEGY, names, panel, pick, rising, sel


def wobbly(n=320, step=1.0, amp=0.0, seed=0):
    """A rising line with day-to-day noise of size amp (a higher amp is a more volatile stock)."""
    rng = np.random.default_rng(seed)
    return list(100.0 + step * np.arange(n) + amp * rng.standard_normal(n))


class VolAdjustTests(unittest.TestCase):
    def test_off_by_default_and_ranks_by_raw_momentum(self):
        prices = {"CALM": wobbly(step=1.0, amp=0.2, seed=1), "WILD": wobbly(step=1.2, amp=6.0, seed=2)}
        self.assertEqual(names(pick(prices)[0])[0], "WILD")
        self.assertNotIn("score", pick(prices)[0][0])

    def test_dividing_by_volatility_prefers_the_steadier_riser(self):
        prices = {"CALM": wobbly(step=1.0, amp=0.2, seed=1), "WILD": wobbly(step=1.2, amp=6.0, seed=2)}
        picks, _ = pick(prices, s=sel(volAdjustDays=60))
        self.assertEqual(names(picks)[0], "CALM")
        p = np.array(prices["CALM"])
        vol = np.std(np.diff(p[-61:]) / p[-61:-1], ddof=1)
        self.assertAlmostEqual(picks[0]["score"] * vol / picks[0]["momentum"], 1.0, places=4)  # momentum is rounded to 6 places


class TrendAndBearTests(unittest.TestCase):
    def test_trend_ma_zero_turns_the_trend_test_off(self):
        dip = rising(100) + [150.0 - 3 * i for i in range(20)]  # up 20 days ago, now below its 50-day average
        prices = {"A": rising(120), "DIP": dip}
        self.assertEqual(names(pick(prices)[0]), ["A"])
        no_trend = {**STRATEGY, "stock_trend_ma": 0}
        self.assertEqual(set(names(pick(prices, strategy=no_trend, s=sel(minMomentum=-1.0))[0])), {"A", "DIP"})

    def test_a_momentum_ranker_for_bear_ranks_by_momentum_in_bear_too(self):
        prices = {"A": rising(step=1), "B": rising(step=3), "C": rising(step=2)}
        self.assertEqual(names(pick(prices, regime="BEAR", s=sel(rankers={"BEAR": "momentum"}))[0]), ["B", "C", "A"])


class RankerTests(unittest.TestCase):
    def test_a_new_ranker_changes_the_order_and_nothing_else(self):
        prices = {"A": rising(step=1), "B": rising(step=3), "C": rising(step=2)}
        by_name = lambda frame, hist, s: (frame.sort_index(), 0)
        with mock.patch.dict(rankers.RANKERS, {"byName": by_name}):
            self.assertEqual(names(pick(prices, s=sel(rankers={"BULL": "byName"}))[0]), ["A", "B", "C"])
        self.assertEqual(names(pick(prices)[0]), ["B", "C", "A"])


class KeepRankTests(unittest.TestCase):
    PRICES = {k: rising(step=s) for k, s in zip("ABCDEF", (6, 5, 4, 3, 2, 1), strict=True)}

    def reserve_pick(self):
        adj, value = panel(self.PRICES, 1e7)
        return selector.pick(adj, value, RD, {**STRATEGY, "top_n": 2}, "BULL", sel(keepRank=4))

    def test_pick_returns_the_selected_names_and_the_reserve(self):
        selected, reserve, _ = self.reserve_pick()
        self.assertEqual((names(selected), names(reserve)), (["A", "B"], ["C", "D"]))
        self.assertEqual(len(pick(self.PRICES, strategy={**STRATEGY, "top_n": 2})[0]), 2)  # keepRank 0: top_n only

    def targets(self):
        selected, reserve, _ = self.reserve_pick()
        return {"regime": {"active": "BULL"}, "composition": {"SmallCap": 1.0},
                "buckets": {"SmallCap": {"strategy": {**STRATEGY, "top_n": 2}, "selected": selected, "reserve": reserve}}}

    def test_a_held_name_keeps_its_place_inside_the_reserve(self):
        T = sizer.keep_held(self.targets(), {"D"})
        self.assertEqual(names(T["buckets"]["SmallCap"]["selected"]), ["A", "D"])  # D (rank 4) stays; one free place goes to A

    def test_a_held_name_below_the_reserve_is_dropped(self):
        T = sizer.keep_held(self.targets(), {"F"})
        self.assertEqual(names(T["buckets"]["SmallCap"]["selected"]), ["A", "B"])

    def test_two_held_reserve_names_fill_both_places(self):
        T = sizer.keep_held(self.targets(), {"C", "D", "X"})
        self.assertEqual(names(T["buckets"]["SmallCap"]["selected"]), ["C", "D"])

    def test_without_a_reserve_the_targets_are_unchanged(self):
        T = self.targets()
        del T["buckets"]["SmallCap"]["reserve"]
        self.assertIs(sizer.keep_held(T, {"D"}), T)


class ScheduleTests(unittest.TestCase):
    """The rule lives in marketdata (Calendar.scheduled; tests/marketdata/test_calendar.py holds B-2's once-a-month test): the app
    reads it through app.shared.market. The 2026 holidays that move a week's rebalance date, not the whole NSE calendar."""

    cal = market.Calendar({"2026-05-01": "holiday", "2026-12-25": "holiday"})

    def test_weekly_is_every_week_and_monthly_the_last_week_of_the_month(self):
        self.assertTrue(self.cal.scheduled("2026-10-23", "weekly"))
        self.assertFalse(self.cal.scheduled("2026-10-23", "monthly"))
        self.assertTrue(self.cal.scheduled("2026-10-30", "monthly"))
        self.assertFalse(self.cal.scheduled("2026-12-18", "monthly"))
        self.assertTrue(self.cal.scheduled(date(2026, 12, 24), "monthly"))  # a Thursday before the 25 Dec holiday; the next is 1 Jan 2027
        self.assertFalse(self.cal.scheduled("2026-04-24", "monthly"))  # 1 May is a holiday, so Thursday 30 Apr is April's last
        self.assertTrue(self.cal.scheduled("2026-04-30", "monthly"))



class ValidationTests(unittest.TestCase):
    def check(self, edit, ok):
        c = copy.deepcopy(CFG)
        edit(c)
        if ok:
            common.validate(c)
        else:
            with self.assertRaises(ValueError):
                common.validate(c)

    def test_new_keys(self):
        self.check(lambda c: c["rebalance"].update(schedule="monthly"), True)
        self.check(lambda c: c["rebalance"].update(schedule="daily"), False)
        self.check(lambda c: c["selector"].update(volAdjustDays=126, keepRank=20, rankers={"BEAR": "momentum"}), True)
        self.check(lambda c: c["selector"].update(volAdjustDays=1), False)
        self.check(lambda c: c["selector"].update(keepRank=-1), False)
        self.check(lambda c: c["selector"].update(rankers={"BEAR": "noSuchRanker"}), False)
        self.check(lambda c: c["strategies"]["BULL"]["LargeCap"].update(stock_trend_ma=0), True)

    def test_rows_needed_covers_the_volatility_window(self):
        c = copy.deepcopy(CFG)
        c["selector"]["volAdjustDays"] = 400
        self.assertGreaterEqual(selector.rows_needed(c), 402)


if __name__ == "__main__":
    unittest.main()
