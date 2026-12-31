"""Shadow portfolio (the record's `shadow`): start copy, fills at the next Open with slippage and charges, shortfall, missing Open,
store dividends, independence, idempotence; and through the daily run, the shadow following the live entry with its own memory."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import pandas as pd

from app.adapters import record
from app.services import shadow
from marketdata.core.models import Action
from portfolio.core import charges as charge_model
from tests.app.daily_helpers import DailyEnv, settings
from tests.app.live_helpers import FRIDAY, THURSDAY, Env


def signal(asof, execution, actions):
    return {"asOf": asof, "executionDate": execution, "actions": actions}


def act(ticker, side, qty, bucket="SmallCap"):
    return {"ticker": ticker, "bucket": bucket, "side": side, "qty": qty}


class ApplyEnv(Env):
    """A shadow with one seeded position and a hand-written signal file executing on Friday."""

    def setUp(self):
        super().setUp()
        self.buckets(SmallCap=["XYZ", "NEW"])
        opens = [250.0] * (len(self.days) - 1) + [240.0]  # Friday opens at 240
        self.price("XYZ", opens=opens)
        self.price("NEW", opens=[100.0] * (len(self.days) - 1) + [100.0], base=100.0)

    def seed(self, cash=100000.0, book=(("XYZ", 40, 200.0, "2026-01-05"),)):
        """The live record's strategy part holds book with cash, and the shadow starts from it on Thursday."""
        self.flows([("2026-01-01", "OPENING", cash)])
        self.book(list(book))
        with record.open_record(record.LIVE) as live:
            shadow.seed(live.book(upto=THURSDAY), THURSDAY)

    def signals_file(self, asof, execution, actions):
        folder = self.risk / "shadow" / "signals"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"signals_{asof}.json").write_text(json.dumps(signal(asof, execution, actions)))

    runs = 0

    def apply(self, asof=FRIDAY):
        """(the shadow as of asof: its cash and its book in the old book.csv columns, the fills' warnings)."""
        ApplyEnv.runs += 1
        warnings = []
        book = shadow.apply(self.cfg, self.md, asof, f"test-run-{ApplyEnv.runs}", warnings.append)
        return SimpleNamespace(cash=book.cash, book=record.book_frame(book)), SimpleNamespace(warnings=warnings)

    def fills(self):
        return shadow_fills()

    def fresh_record(self):
        for f in self.home.glob("portfolio.sqlite*"):
            f.unlink()
        self.write_record()


def shadow_fills():
    """The shadow's Buy and Sell events in force, as the old fills.csv columns (SIMULATED reads as FILL)."""
    with record.open_record(record.SHADOW) as r:
        return record.fills_frame(r, r.book())


class SeedTests(ApplyEnv):
    def test_start_copies_book_with_entry_dates_and_cash(self):
        self.seed(cash=123456.0, book=(("XYZ", 40, 200.0, "2026-01-05"), ("NEW", 10, 90.0, "UNKNOWN")))
        f = self.fills().sort_values("ticker")  # the live book, by ticker: NEW (entry unknown) then XYZ
        self.assertEqual(list(f.kind), ["UNKNOWN", "SEED"])
        self.assertEqual(list(f.trade_date), [THURSDAY, "2026-01-05"])
        pf, _ = self.apply(THURSDAY)
        self.assertEqual(pf.cash, 123456.0)
        book = pf.book.set_index("ticker")
        self.assertEqual((book.qty["XYZ"], book.avg_price["XYZ"], book.entry_date["XYZ"], book.entry_date["NEW"]), (40, 200.0, "2026-01-05", "UNKNOWN"))

    def test_an_empty_book_starts_an_empty_shadow(self):
        self.seed(book=())
        pf, _ = self.apply(THURSDAY)
        self.assertEqual((len(pf.book), pf.cash), (0, 100000.0))


class FillTests(ApplyEnv):
    def test_buy_fills_at_next_open_plus_slippage_and_charges(self):
        self.seed(book=())
        self.signals_file(THURSDAY, FRIDAY, [act("XYZ", "BUY", 100)])
        pf, _ = self.apply()
        price = 240.0 * (1 + 50 / 10000)  # SmallCap 50 bps
        n = 100 * price
        f = self.fills()
        self.assertEqual((f.side[0], int(f.qty[0]), f.trade_date[0], f.kind[0], round(float(f.price[0]), 4)), ("BUY", 100, FRIDAY, "FILL", round(price, 4)))
        self.assertAlmostEqual(pf.cash, 100000 - n - charge_model.buy_charges(self.cfg["costs"], n), places=1)
        self.assertEqual((pf.book.qty[0], pf.book.entry_date[0]), (100, FRIDAY))

    def test_sell_fills_at_open_minus_slippage_less_charges(self):
        self.seed()
        self.signals_file(THURSDAY, FRIDAY, [act("XYZ", "SELL", 40)])
        pf, _ = self.apply()
        price = 240.0 * (1 - 50 / 10000)
        n = 40 * price
        self.assertAlmostEqual(pf.cash, 100000 + n - charge_model.sell_charges(self.cfg["costs"], n), places=1)
        self.assertEqual(len(pf.book), 0)

    def test_sell_is_capped_at_the_quantity_held(self):
        self.seed()
        self.signals_file(THURSDAY, FRIDAY, [act("XYZ", "SELL", 500)])
        pf, _ = self.apply()
        self.assertEqual(int(self.fills().qty.iloc[-1]), 40)
        self.assertEqual(len(pf.book), 0)

    def test_buy_beyond_cash_is_reduced_to_affordable_whole_shares_with_a_warning(self):
        self.seed(cash=5000.0, book=())
        self.signals_file(THURSDAY, FRIDAY, [act("XYZ", "BUY", 100)])
        pf, ctx = self.apply()
        qty = int(self.fills().qty.iloc[-1])
        price = 240.0 * 1.005
        self.assertTrue(0 < qty < 100 and qty * price + charge_model.buy_charges(self.cfg["costs"], qty * price) <= 5000.0)
        self.assertGreaterEqual(pf.cash, 0)
        self.assertIn("SHADOW_SHORTFALL:XYZ", ctx.warnings)

    def test_buy_with_no_affordable_share_is_skipped(self):
        self.seed(cash=100.0, book=())
        self.signals_file(THURSDAY, FRIDAY, [act("XYZ", "BUY", 100)])
        pf, ctx = self.apply()
        self.assertEqual((len(self.fills()), pf.cash), (0, 100.0))
        self.assertIn("SHADOW_SHORTFALL:XYZ", ctx.warnings)

    def test_signals_execute_only_on_their_execution_day(self):
        self.seed()
        self.signals_file(FRIDAY, "2026-09-28", [act("XYZ", "SELL", 40)])  # executes next Monday
        pf, _ = self.apply()
        self.assertEqual(len(pf.book), 1)

    def test_missing_open_leaves_the_action_to_be_retried_the_next_trading_day(self):
        self.seed()
        self.price("XYZ", opens=[250.0] * (len(self.days) - 2) + [0.0, 240.0])  # Thursday has no Open
        self.signals_file("2026-09-23", THURSDAY, [act("XYZ", "SELL", 40)])
        pf, ctx = self.apply(THURSDAY)
        self.assertEqual(len(pf.book), 1)
        self.assertIn("SHADOW_NO_OPEN:XYZ", ctx.warnings)
        pf, ctx = self.apply(FRIDAY)  # Friday has an Open: the same signal fills now
        self.assertEqual((len(pf.book), self.fills().trade_date.iloc[-1]), (0, FRIDAY))
        self.assertEqual(ctx.warnings, [])

    def test_a_repeating_stop_signal_fills_once(self):
        self.seed()
        self.signals_file("2026-09-22", "2026-09-23", [act("XYZ", "SELL", 40)])
        self.signals_file("2026-09-23", THURSDAY, [act("XYZ", "SELL", 40)])
        self.price("XYZ", opens=[250.0] * (len(self.days) - 3) + [0.0, 250.0, 240.0])  # Wed (09-23) has no Open
        self.apply("2026-09-23")
        pf, _ = self.apply(THURSDAY)
        self.assertEqual(len(self.fills()[self.fills().kind == "FILL"]), 1)
        self.assertEqual(len(pf.book), 0)

    def test_rerunning_the_same_day_is_idempotent(self):
        self.seed()
        self.signals_file(THURSDAY, FRIDAY, [act("XYZ", "SELL", 20), act("NEW", "BUY", 10, "SmallCap")])
        first, _ = self.apply()
        fills, cash = self.fills().copy(), first.cash
        second, _ = self.apply()
        self.assertEqual((len(self.fills()), second.cash), (len(fills), cash))
        pd.testing.assert_frame_equal(first.book.reset_index(drop=True), second.book.reset_index(drop=True))
        with record.open_record(record.SHADOW) as r:
            self.assertTrue(r.store.verify().ok)

    def test_shadow_gets_dividends(self):
        self.seed()
        self.store_actions.append(Action("XYZ", FRIDAY, "dividend", None, 5.0, "test"))
        self.changed()
        pf, _ = self.apply()
        self.assertEqual(pf.cash, 100000.0 + 40 * 5.0)
        pf, _ = self.apply()  # a rerun of the day adds it once
        self.assertEqual(pf.cash, 100000.0 + 40 * 5.0)

    def test_old_signal_files_are_not_replayed(self):
        self.seed()
        self.signals_file("2026-09-01", "2026-09-02", [act("XYZ", "SELL", 40)])  # far outside the retry window
        pf, _ = self.apply()
        self.assertEqual(len(pf.book), 1)


class PendingTests(unittest.TestCase):
    def test_a_signal_file_whose_orders_do_not_read_is_refused_by_name(self):
        action = {"ticker": "A", "side": "BUY", "bucket": "LargeCap", "qty": 10}
        head = {"asOf": "2026-09-24", "executionDate": "2026-09-25"}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "signals" / "signals_2026-09-24.json"
            path.parent.mkdir()
            for doc in (head, [1], *(head | {"actions": [action | {"qty": q}]} for q in (10.9, "10", True, None))):
                path.write_text(json.dumps(doc))
                with self.assertRaisesRegex(ValueError, "signals_2026-09-24.json: its orders do not read"):
                    shadow.pending(Path(tmp), "2026-09-25", 5)
            path.write_text(json.dumps(head | {"actions": [action]}))
            self.assertEqual([p.qty for p in shadow.pending(Path(tmp), "2026-09-25", 5)], [10])


class ShadowRunTests(DailyEnv):
    """Through the daily run: the shadow follows the live entry one session later, on its own book and with its own memory."""

    def setUp(self):
        super().setUp()
        self.now = self.set_day(THURSDAY)
        self.buckets(SmallCap=["XYZ"])
        self.surveillance(day=THURSDAY)
        self.price("XYZ", days=self.days_to(THURSDAY))
        self.book([("XYZ", 40, 280.0, "2026-01-05")])
        self.account(values={"values/tester_daily.json": settings(sell_all=True, top_n=0)})  # sells what it holds, buys nothing

    def friday(self):
        self.now = self.set_day(FRIDAY)
        self.surveillance()
        self.price("XYZ", opens=[250.0] * 399 + [240.0])
        self.assertEqual(self.run_risk(self.now).status(), "ok")

    def test_first_run_starts_the_shadow_from_the_actual_book_and_records_the_date(self):
        self.assertEqual(self.run_risk(self.now).status(), "ok")
        with record.open_record(record.SHADOW) as r:
            self.assertEqual([e.day for e in r.events() if e.key == "OPEN"], [THURSDAY])  # the shadow's start is the record's
        sig = self.shadow_signals(THURSDAY)
        self.assertEqual([(a["ticker"], a["reason"]) for a in sig["actions"]], [("XYZ", "SELL_ALL")])  # the shadow sells too
        self.assertEqual((sig["portfolio"], sig["mode"]), ("shadow", "shadow"))
        row = self.nav_rows("shadow").iloc[0]
        self.assertEqual((row.nav, row.twr_index), (self.nav_rows().nav[0], 1.0))

    def test_the_sell_fills_at_the_next_open(self):
        self.run_risk(self.now)
        self.friday()
        fill = shadow_fills().iloc[-1]
        self.assertEqual((fill.side, fill.trade_date, round(float(fill.price), 4)), ("SELL", FRIDAY, round(240 * 0.995, 4)))
        sig = self.shadow_signals(FRIDAY)
        self.assertEqual((sig["actions"], sig["positions"]), ([], []))  # the shadow no longer holds it

    def test_the_shadow_never_reads_the_actual_book_after_its_start(self):
        self.run_risk(self.now)
        self.book([("OTHER", 5, 100.0, "2026-09-10")])  # the actual account diverges
        self.price("OTHER", base=100.0)
        self.buckets(SmallCap=["XYZ", "OTHER"])
        self.friday()
        self.assertNotIn("OTHER", [p["ticker"] for p in self.shadow_signals(FRIDAY)["positions"]])

    def test_the_shadow_keeps_its_own_memory(self):
        self.run_risk(self.now)
        self.friday()
        self.assertEqual((self.memory("shadow")["after"], self.memory("live")["after"]), ({"runs": 2}, {"runs": 2}))
        self.assertEqual(self.memory("shadow")["portfolio"], "shadow")
        self.assertFalse((self.risk / "shadow/state").exists())  # the memory is the SDK's (STRATEGY_HOME/_state), nothing else

    def test_shadow_can_be_disabled(self):
        self.cfg["shadow"]["enabled"] = False
        self.assertEqual(self.run_risk(self.now).status(), "ok")
        self.assertFalse((self.risk / "shadow").exists())
        self.assertTrue(self.nav_rows("shadow").empty)
        self.assertIsNone(self.memory("shadow"))

    def test_shadow_warnings_go_to_the_digest_not_the_actual_signal_file(self):
        self.run_risk(self.now)
        self.now = self.set_day(FRIDAY)
        self.surveillance()
        self.price("XYZ", opens=[250.0] * 399 + [0.0])  # no Open on Friday
        report = self.run_risk(self.now)
        self.assertTrue(any("SHADOW_NO_OPEN:XYZ" in line for line in report.lines))
        self.assertNotIn("SHADOW_NO_OPEN:XYZ", self.signals()["warnings"])
        self.assertIn("SHADOW_NO_OPEN:XYZ", self.shadow_signals(FRIDAY)["warnings"])


class CarryOverDays(ApplyEnv):
    def test_h9_default_is_seven_days(self):
        self.assertEqual(shadow.carry_over_days(self.cfg), 7)
        self.assertEqual(shadow.carry_over_days({}), 7)

    def test_h9_a_signal_older_than_the_carry_over_is_dropped(self):
        for days, filled in ((7, True), (3, False)):
            self.fresh_record()
            self.seed()
            self.cfg["shadow"]["carryOverDays"] = days
            self.signals_file("2026-09-18", FRIDAY, [act("XYZ", "SELL", 40)])  # 7 calendar days old on Friday 09-25
            pf, _ = self.apply()
            self.assertEqual(len(pf.book) == 0, filled, days)


if __name__ == "__main__":
    unittest.main()
