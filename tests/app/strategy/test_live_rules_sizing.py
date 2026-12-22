"""Sizer: risk-based targets, bucket budgets, funding limits and order, KEEP resizing, delta and DROP reasons. The caps and minimums
are the risk manager's limits (View.limits(); live_helpers.limits gives Deba's account.json figures); without them the sizer sizes
uncapped and with no minimum."""

import unittest

import pandas as pd

from app.strategy.live_rules import exits as monitor
from app.strategy.live_rules import sizing as sizer
from app.strategy.live_rules.rules import regime_caps
from marketdata.core.models import Action
from tests.app.live_helpers import FRIDAY as FRIDAY_DAY
from tests.app.live_helpers import Env, limits

NAV = 700000.0
COOL = pd.DataFrame(columns=["ticker", "trigger_date", "release_after"])


def tgt(ticker="ABC", n=42000.0, close=250.0, s=0.18, bucket="SmallCap", rank=1, limited="NAME_CAP"):
    return {"ticker": ticker, "bucket": bucket, "rank": rank, "close": close, "adj": close, "s": s, "n": n, "limitedBy": limited}


def pos(ticker="XYZ", qty=100, close=250.0, stop=205.0, bucket="SmallCap"):
    return {"ticker": ticker, "bucket": bucket, "qty": qty, "avg": close, "entry_date": "2026-01-05", "entry_source": "FILLS", "close": close,
            "adj": close, "prev_close": close, "has_row": True, "value": qty * close, "track_start": "2026-01-05", "track_source": "ENTRY_DATE",
            "stop": stop, "hwm": close, "breach": None}


class TargetTests(Env):
    def setUp(self):
        super().setUp()
        self.buckets(SmallCap=["ABC", "DEF"], MidCap=["MID"], LargeCap=[])
        for t in ("ABC", "DEF", "MID"):
            self.price(t)
        self.caps = regime_caps(self.cfg, "BULL")

    def build(self, selected, lim=None, **kw):
        return sizer.targets(self.context(targets=self.targets(selected, **kw), lim=lim or limits(NAV)), NAV, self.caps)

    def test_worked_example_168_shares(self):
        x, = self.build({"SmallCap": ["ABC"]})
        self.assertAlmostEqual(x["s"], 0.18)  # 3.5 x 3.6% = 12.6% -> lower clamp
        self.assertAlmostEqual(x["n"], 42000.0)  # 8,750 / 0.18 = 48,611 -> 6% name cap
        self.assertEqual((x["limitedBy"], int(x["n"] // x["close"])), ("NAME_CAP", 168))
        self.assertAlmostEqual(x["n"] * x["s"] / NAV, 0.0108)  # heat contribution 1.08% of NAV

    def test_risk_target_below_the_name_cap_is_kept(self):
        self.price("ABC", rng=40.0)  # 3.5 x 16% = 56% -> upper clamp 28%: N = 8,750 / 0.28 = 31,250
        x, = self.build({"SmallCap": ["ABC"]})
        self.assertAlmostEqual(x["n"], 31250.0)
        self.assertEqual(x["limitedBy"], "RISK_TARGET")

    def test_bucket_budget_scales_all_names_proportionally(self):
        xs = self.build({"SmallCap": ["ABC", "DEF"]}, comp={"LargeCap": 0, "MidCap": 0, "SmallCap": 0.1})  # budget 70,000 < 84,000
        self.assertEqual([round(x["n"]) for x in xs], [35000, 35000])
        self.assertEqual({x["limitedBy"] for x in xs}, {"BUCKET_BUDGET"})

    def test_unused_budget_stays_cash_with_the_analyst_placeholders(self):
        xs = self.build({"SmallCap": ["ABC", "DEF"]})  # weight 1, top_n 2
        self.assertAlmostEqual(sum(x["n"] for x in xs) / NAV, 0.12)  # 88% stays in cash

    def test_the_risk_managers_invested_cap_shrinks_the_budget(self):
        xs = self.build({"SmallCap": ["ABC", "DEF", "MID"]}, lim=limits(NAV, invested=0.10), top_n=3)  # 10% invested
        self.assertAlmostEqual(sum(x["n"] for x in xs), NAV * 0.10)
        self.assertEqual({x["limitedBy"] for x in xs}, {"BUCKET_BUDGET"})

    def test_the_regime_cap_shrinks_the_budget(self):
        caps = {**self.caps, "finalCap": 0.10}
        xs = sizer.targets(self.context(targets=self.targets({"SmallCap": ["ABC", "DEF", "MID"]}, top_n=3), lim=limits(NAV)), NAV, caps)
        self.assertAlmostEqual(sum(x["n"] for x in xs), NAV * 0.10)

    def test_without_limits_the_risk_target_is_uncapped(self):
        ctx = self.context(targets=self.targets({"SmallCap": ["ABC"]}))
        x, = sizer.targets(ctx, NAV, self.caps)
        self.assertAlmostEqual(x["n"], 0.0125 * NAV / 0.18)  # 8,750 / 0.18 = 48,611, no name cap
        self.assertEqual(x["limitedBy"], "RISK_TARGET")
        self.assertFalse([w for w in ctx.warnings if w.startswith("MIN_ORDER_ABOVE_NAME_CAP")])

    def test_funding_order_is_bucket_weight_then_rank(self):
        xs = self.build({"SmallCap": ["DEF", "ABC"], "MidCap": ["MID"]}, comp={"LargeCap": 0, "MidCap": 0.6, "SmallCap": 0.4})
        self.assertEqual([x["ticker"] for x in xs], ["MID", "DEF", "ABC"])

    def test_names_without_a_row_on_asof_are_skipped_with_a_warning(self):
        self.price("ABC", days=self.days[:-1])
        ctx = self.context(targets=self.targets({"SmallCap": ["ABC", "DEF"]}), lim=limits(NAV))
        xs = sizer.targets(ctx, NAV, self.caps)
        self.assertEqual([x["ticker"] for x in xs], ["DEF"])
        self.assertIn("NO_ROW:ABC", ctx.warnings)

    def test_unknown_bucket_in_the_file_is_skipped(self):
        ctx = self.context(targets=self.targets({}, comp={"LargeCap": 0, "MidCap": 0, "SmallCap": 1, "NanoCap": 0}))
        sizer.targets(ctx, NAV, self.caps)
        self.assertIn("UNKNOWN_BUCKET:NanoCap", ctx.warnings)


    def test_a_minimum_above_a_name_cap_is_warned(self):
        # a rupee-only minimum of Rs 25,000 against a 6% small cap name cap of Rs 18,000 at Rs 3 lakh
        ctx = self.context(targets=self.targets({"SmallCap": ["ABC"]}), lim=limits(300000.0, min_new=25000.0))
        sizer.targets(ctx, 300000.0, self.caps)
        self.assertIn("MIN_ORDER_ABOVE_NAME_CAP:SmallCap", ctx.warnings)

    def test_the_shipped_minimum_is_not_warned(self):
        ctx = self.context(targets=self.targets({"SmallCap": ["ABC"]}), lim=limits(300000.0))
        sizer.targets(ctx, 300000.0, self.caps)
        self.assertNotIn("MIN_ORDER_ABOVE_NAME_CAP:SmallCap", ctx.warnings)


class StuckInCashTests(Env):
    """The Beast run of 13 Dec 2026: all cash from April 2013 at NAV Rs 2,49,356, drawdown 16.9% (a 50% invested cap), no buy for 11
    years."""

    NAV = 249356.0

    def setUp(self):
        super().setUp()
        self.surveillance()
        self.buckets(LargeCap=["BIG"], MidCap=[], SmallCap=[])
        self.price("BIG")
        self.caps = regime_caps(self.cfg, "BULL")

    def entries(self, lim):
        ctx = self.context(targets=self.targets({"LargeCap": ["BIG"]}, comp={"LargeCap": 0.5, "MidCap": 0.3, "SmallCap": 0.2}), lim=lim)
        tgts = sizer.targets(ctx, self.NAV, self.caps)
        return sizer.buys(ctx, [], {}, COOL, tgts, {}, self.NAV, self.NAV, self.caps)

    def test_the_fixed_rupee_minimum_blocked_every_buy(self):
        actions, blocked = self.entries(limits(self.NAV, invested=0.5, min_new=25000.0, min_adjust=10000.0))
        self.assertEqual((actions, [b["reason"] for b in blocked]), ([], ["BELOW_MIN_NOTIONAL"]))  # 10% name cap = Rs 24,936 < Rs 25,000

    def test_the_shipped_minimum_lets_the_all_cash_book_buy(self):
        actions, blocked = self.entries(limits(self.NAV, invested=0.5))
        self.assertEqual(([a["ticker"] for a in actions], blocked), (["BIG"], []))
        self.assertLessEqual(actions[0]["notionalInr"], 0.10 * self.NAV)


class DropReasonTests(Env):
    def test_reasons(self):
        T = self.targets({"SmallCap": ["A"]}, top_n=2)
        self.assertEqual(sizer.drop_reason(T, "SmallCap"), "NOT_SELECTED")
        self.assertEqual(sizer.drop_reason(T, "MidCap"), "NO_ALLOCATION")  # weight 0
        self.assertEqual(sizer.drop_reason(T, "NanoCap"), "NO_ALLOCATION")  # missing from the file
        self.assertEqual(sizer.drop_reason(self.targets({}, top_n=0), "SmallCap"), "NO_ALLOCATION")  # top_n 0
        self.assertEqual(sizer.drop_reason(self.targets({}, strategy=False), "SmallCap"), "NO_ALLOCATION")  # no strategy
        self.assertEqual(sizer.drop_reason(self.targets({}, regime=("BULL", "Unknown")), "SmallCap"), "UNKNOWN_REGIME")
        self.assertEqual(sizer.drop_reason(self.targets({}, regime=("BULL", "Unknown")), "MidCap"), "UNKNOWN_REGIME")  # takes precedence


class FundingTests(Env):
    """sizer.buys with hand-built inputs: every limit, its reason code and the order. The cash, heat and invested room and the
    minimum orders are the risk manager's limits (Deba's account.json figures for the NAV and cash unless a test sets them)."""

    def setUp(self):
        super().setUp()
        self.surveillance()
        self.lim = limits(NAV)
        self.ctx = self.context(lim=self.lim)
        self.caps = regime_caps(self.cfg, "BULL")

    def buys(self, tgts, held=(), sells=None, topups=None, cash=NAV, nav=NAV, caps=None, cool=COOL, lim=None):
        lim = lim or limits(nav, cash)
        self.ctx = self.context(lim=lim) if self.ctx.store is not self.md or lim != self.lim else self.ctx
        self.lim = lim
        return sizer.buys(self.ctx, list(held), sells or {}, cool, tgts, topups or {}, nav, cash, caps or self.caps)

    def blocked(self, tgts, **kw):
        _, blocked = self.buys(tgts, **kw)
        return [(b["ticker"], b["intent"], b["reason"]) for b in blocked]

    def test_entry_quantity_notional_and_detail(self):
        (a,), blocked = self.buys([tgt()])
        self.assertEqual((a["side"], a["kind"], a["qty"], a["notionalInr"], a["reason"], blocked), ("BUY", "ENTRY", 168, 42000.0, "ENTRY", []))
        self.assertEqual(
            (a["detail"]["limitedBy"], a["detail"]["stopWidthPct"], a["detail"]["stopPriceAtEntry"], a["detail"]["rank"]), ("NAME_CAP", 0.18, 205.0, 1)
        )

    def test_quantity_is_rounded_down(self):
        (a,), _ = self.buys([tgt(n=42100.0)])
        self.assertEqual(a["qty"], 168)

    def test_zero_quantity(self):
        self.assertEqual(self.blocked([tgt(close=100000.0)]), [("ABC", "ENTRY", "ZERO_QTY")])

    def test_below_minimum_notional(self):
        lim = limits(NAV, min_new=25000.0)  # the rupee floor alone
        self.assertEqual(self.blocked([tgt(n=21000.0)], lim=lim), [("ABC", "ENTRY", "BELOW_MIN_NOTIONAL")])
        self.assertEqual(len(self.buys([tgt(n=25000.0)], lim=lim)[0]), 1)  # exactly the minimum is fine

    def test_minimum_is_the_risk_managers(self):
        # 3% of 7 lakh = 21,000, below the 25,000 rupee floor: the lower of the two
        self.assertEqual(len(self.buys([tgt(n=21000.0)])[0]), 1)
        self.assertEqual(self.blocked([tgt(n=20000.0)]), [("ABC", "ENTRY", "BELOW_MIN_NOTIONAL")])

    def test_cash_limit_is_the_risk_managers_cash_room(self):
        # buffer 2% of 700,000 = 14,000: 50,000 cash leaves 36,000 for the first name, nothing worth buying for the second
        (a,), blocked = self.buys([tgt(), tgt("DEF", rank=2)], cash=50000.0)
        self.assertEqual((a["ticker"], a["qty"], a["detail"]["limitedBy"]), ("ABC", 143, "INSUFFICIENT_CASH"))
        self.assertEqual([(b["ticker"], b["reason"]) for b in blocked], [("DEF", "INSUFFICIENT_CASH")])

    def test_sale_proceeds_fund_buys(self):
        held = [pos("XYZ", qty=2000, close=250.0)]
        sells = {"XYZ": {"qty": 2000, "reason": "STOP", "kind": "EXIT", "detail": {}, "priority": 1}}
        self.assertEqual(len(self.buys([tgt()], held=held, sells=sells, cash=10000.0)[0]), 1)

    def test_exposure_cap_room(self):
        held = [pos("XYZ", qty=2600, close=250.0, stop=240.0)]  # 650,000 invested of a 700,000 NAV, cap 100% -> 50,000 room
        (a,), _ = self.buys([tgt()], held=held, cash=50000.0 + 14000.0)
        self.assertEqual(a["qty"], 168)
        lim = limits(NAV, invested=0.75)  # the risk manager's 75% cap = 525,000 < 650,000 invested: no room
        self.assertEqual(self.blocked([tgt()], held=held, lim=lim), [("ABC", "ENTRY", "EXPOSURE_CAP")])
        caps = {**self.caps, "finalCap": 0.95}  # the regime cap: room 15,000
        self.assertEqual(self.blocked([tgt()], held=held, caps=caps), [("ABC", "ENTRY", "EXPOSURE_CAP")])  # below the minimum order

    def test_heat_cap_scales_then_blocks(self):
        lim = limits(NAV, heat_used=0.12 * NAV - 14000.0)  # 14,000 of room: first name 7,560, 6,440 left for the second
        (a, b), _ = self.buys([tgt(), tgt("DEF", rank=2)], lim=lim)
        self.assertEqual((b["qty"], b["detail"]["limitedBy"]), (143, "HEAT_CAP"))
        lim = limits(NAV, heat_used=0.12 * NAV - 7700.0)
        self.assertEqual(self.blocked([tgt(), tgt("DEF", rank=2)], lim=lim), [("DEF", "ENTRY", "HEAT_CAP")])

    def test_heat_room_counts_what_the_strategys_sales_free(self):
        held = [pos("XYZ", qty=1000, close=250.0, stop=100.0)]  # 150,000 of heat: the risk manager leaves no room
        lim = limits(NAV, heat_used=150000.0)
        self.assertEqual(self.blocked([tgt()], held=held, lim=lim), [("ABC", "ENTRY", "HEAT_CAP")])
        sells = {"XYZ": {"qty": 1000, "reason": "STOP", "kind": "EXIT", "detail": {}, "priority": 1}}
        self.assertEqual(len(self.buys([tgt()], held=held, sells=sells, lim=lim)[0]), 1)  # the sale frees its 150,000

    def test_without_limits_only_target_cash_and_the_regime_cap_bind(self):
        ctx = self.context()  # no risk manager: no heat cap, no buffer, no minimum order
        (a,), blocked = sizer.buys(ctx, [], {}, COOL, [tgt(n=2500.0)], {}, NAV, 2400.0, self.caps)
        self.assertEqual((a["qty"], a["detail"]["limitedBy"], blocked), (9, "INSUFFICIENT_CASH", []))

    def test_cooldown_blocks_until_released_and_above_the_stop_close(self):
        self.price("ABC", closes=[240.0 if d == "2026-09-10" else 250.0 for d in self.days])
        cool = pd.DataFrame([{"ticker": "ABC", "trigger_date": "2026-09-10", "release_after": "2026-09-25"}])
        self.assertEqual(self.blocked([tgt()], cool=cool), [("ABC", "ENTRY", "COOLDOWN")])  # not later than release_after
        cool["release_after"] = "2026-09-24"
        self.assertEqual(self.blocked([tgt(close=250.0)], cool=cool), [])  # released, 250 > 240
        self.price("ABC")  # 250 on the stop day too
        self.assertEqual(self.blocked([tgt(close=250.0)], cool=cool), [("ABC", "ENTRY", "COOLDOWN")])  # not above the stop-day close
        self.cfg["cooldown"]["reentryAboveStopClose"] = False
        self.assertEqual(self.blocked([tgt(close=250.0)], cool=cool), [])

    def test_cooldown_compares_the_stop_day_in_todays_units_after_a_split(self):
        split = "2026-09-17"  # 1:5: the stop day's 250 is 50 in the store's adjusted history, and today's 55 is above it
        self.store_actions.append(Action("ABC", split, "split", 5.0, None, "test"))
        self.price("ABC", closes=[250.0 if d < split else 55.0 for d in self.days])
        cool = pd.DataFrame([{"ticker": "ABC", "trigger_date": "2026-09-10", "release_after": "2026-09-24"}])
        self.assertEqual(self.blocked([tgt(close=55.0)], cool=cool), [])
        self.assertEqual(self.blocked([tgt(close=49.0)], cool=cool), [("ABC", "ENTRY", "COOLDOWN")])

    def test_cooldown_holds_without_a_stop_day_row(self):
        cool = pd.DataFrame([{"ticker": "NEW", "trigger_date": "2026-09-10", "release_after": "2026-09-24"}])
        self.assertEqual(self.blocked([tgt("NEW", close=250.0)], cool=cool), [("NEW", "ENTRY", "COOLDOWN")])

    def test_cooldown_does_not_apply_to_a_topup(self):
        cool = pd.DataFrame([{"ticker": "XYZ", "trigger_date": "2026-09-10", "release_after": "2026-12-31"}])
        (a,), _ = self.buys([tgt("XYZ", n=60000.0)], held=[pos("XYZ", qty=40, close=250.0)], topups={"XYZ": 50000.0}, cool=cool)
        self.assertEqual(a["kind"], "TOPUP")

    def test_surveillance_lists_block_nothing_here(self):
        """Entry blocks are the risk manager's (account.json surveillance): the strategy proposes, the review refuses."""
        self.surveillance(gsm=["GSM1"], t2t=["T2T1"], asm={"ASM1": 1}, bands={"BND1": 5.0})
        self.ctx = self.context(lim=self.lim)
        tg = [tgt(t, n=30000.0, rank=i) for i, t in enumerate(["GSM1", "T2T1", "ASM1", "BND1"], 1)]
        self.assertEqual(self.blocked(tg), [])
        self.no_surveillance(FRIDAY_DAY)
        self.ctx = self.context(lim=self.lim)
        self.assertEqual(self.blocked([tgt()]), [])

    def test_a_ticker_being_sold_gets_no_buy(self):
        held = [pos("ABC", qty=100)]
        sells = {"ABC": {"qty": 100, "reason": "STOP", "kind": "EXIT", "detail": {}, "priority": 1}}
        self.assertEqual(self.buys([tgt("ABC", n=60000.0)], held=held, sells=sells, topups={"ABC": 50000.0}), ([], []))

    def test_a_held_name_inside_the_band_gets_no_buy(self):
        a, b = self.buys([tgt("XYZ")], held=[pos("XYZ", qty=100)])
        self.assertEqual((a, b), ([], []))

    def test_funding_is_first_come_first_served_in_the_given_order(self):
        (a,), blocked = self.buys([tgt("MID", bucket="MidCap"), tgt("ABC", rank=2)], cash=70000.0)  # 56,000 available after the buffer
        self.assertEqual((a["ticker"], a["qty"]), ("MID", 168))
        self.assertEqual([b["ticker"] for b in blocked], ["ABC"])


class ResizeTests(Env):
    """KEEP resizing: the no-trade band and the minimum adjustment (TDD example: target 8%, 10.6% trimmed, 10.4% left)."""

    def setUp(self):
        super().setUp()
        self.buckets(MidCap=["MID"])
        self.price("MID")
        self.caps = regime_caps(self.cfg, "BULL")
        self.lim = limits(NAV)

    def resize(self, qty, nav=NAV):
        self.book([("MID", qty, 250.0, "2026-01-05")])
        ctx = self.context(targets=self.targets({"MidCap": ["MID"]}, comp={"LargeCap": 0, "MidCap": 1, "SmallCap": 0}), lim=self.lim)
        st = {"deferred": pd.DataFrame(columns=["ticker", "drop_date", "anniversary", "entry_date"])}
        held, _ = monitor.holdings(
            ctx,
            self.portfolio(cash=nav - qty * 250.0),
            {**st, "positions": pd.DataFrame(columns=["ticker", "bucket", "track_start", "track_source", "last_seen"]), "cooldown": COOL},
        )
        tgts = sizer.targets(ctx, nav, self.caps)
        cands = monitor.new_cands()
        _, _, topups = sizer.plan_sells(ctx, held, st, cands, tgts, nav)
        return tgts[0], cands, topups

    def test_h7_floor_pct_default_is_the_hidden_2_5_percent(self):
        self.cfg["sizing"]["noTradeBand"].update(absolutePct=0.01)  # below the floor: today it has no effect
        _, cands, topups = self.resize(291)  # 2.39% < the 2.5% floor
        self.assertEqual((dict(cands), topups), ({}, {}))
        self.cfg["sizing"]["noTradeBand"].update(floorPct=0.025)
        _, cands, topups = self.resize(291)
        self.assertEqual((dict(cands), topups), ({}, {}))

    def test_h7_lower_floor_lets_a_narrower_band_act(self):
        self.cfg["sizing"]["noTradeBand"].update(absolutePct=0.01, floorPct=0.0)  # band = max(0.25 x 8% = 2%, 1%, 0) = 2%
        _, cands, _ = self.resize(291)  # 2.39% > 2%
        c, = cands["MID"]
        self.assertEqual(c["reason"], "REBALANCE_TRIM")

    def test_h7_higher_floor_widens_the_band(self):
        self.cfg["sizing"]["noTradeBand"].update(floorPct=0.05)
        _, cands, topups = self.resize(297)  # 2.6% > 2.5% but < 5%
        self.assertEqual((dict(cands), topups), ({}, {}))

    def test_target_weight_is_8_percent(self):
        x, _, _ = self.resize(100)
        self.assertAlmostEqual(x["n"], 56000.0)  # MidCap name cap 8% of 700,000

    def test_overweight_outside_the_band_is_trimmed(self):
        _, cands, topups = self.resize(297)  # 74,250 = 10.6%: diff 2.6% > 2.5%
        c, = cands["MID"]
        self.assertEqual((c["reason"], c["qty"], topups), ("REBALANCE_TRIM", 73, {}))  # (74,250 - 56,000) / 250

    def test_overweight_inside_the_band_is_left(self):
        _, cands, topups = self.resize(291)  # 72,750 = 10.39%: diff 2.39% < 2.5%
        self.assertEqual((dict(cands), topups), ({}, {}))

    def test_underweight_outside_the_band_is_topped_up(self):
        _, cands, topups = self.resize(80)  # 20,000 = 2.9% vs 8%
        self.assertEqual((dict(cands), round(topups["MID"])), ({}, 36000))

    def test_gap_below_the_minimum_adjustment_is_ignored(self):
        self.lim = limits(NAV, min_adjust=30000.0)  # the risk manager's minimum adjustment
        _, cands, topups = self.resize(297)  # trade value 18,250 < 30,000
        self.assertEqual((dict(cands), topups), ({}, {}))

    def test_a_ticker_already_selling_is_not_resized(self):
        self.book([("MID", 297, 250.0, "2026-01-05")])
        ctx = self.context(targets=self.targets({"MidCap": ["MID"]}, comp={"LargeCap": 0, "MidCap": 1, "SmallCap": 0}), lim=self.lim)
        st = {"deferred": pd.DataFrame(columns=["ticker", "drop_date", "anniversary", "entry_date"])}
        held, _ = monitor.holdings(
            ctx,
            self.portfolio(cash=625750.0),
            {**st, "positions": pd.DataFrame(columns=["ticker", "bucket", "track_start", "track_source", "last_seen"]), "cooldown": COOL},
        )
        cands = monitor.new_cands()
        monitor.add(cands, "MID", "STOP", 297)
        _, _, topups = sizer.plan_sells(ctx, held, st, cands, sizer.targets(ctx, NAV, self.caps), NAV)
        self.assertEqual([c["reason"] for c in cands["MID"]], ["STOP"])


if __name__ == "__main__":
    unittest.main()
