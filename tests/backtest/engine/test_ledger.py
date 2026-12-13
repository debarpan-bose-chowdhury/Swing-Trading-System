"""The engine's ledger: book-keeping identical to the old engine's (fills.execute, fills.vanish and Dividends.credit, their output
stored in old_core.json), plus a delisting grace so a name whose newest bar is merely missing is held, not written off."""

import copy
import json
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from app.analyst import common
from app.risk import shadow
from backtest import dividends
from backtest.engine.feed import Feed
from backtest.engine.ledger import Ledger
from backtest.pit import PitData
from tests.backtest.helpers import bars, weekdays

COSTS = common.load_config()["costs"]  # read before any test changes the working directory
DAYS = weekdays("2024-01-01", 40)
CAPITAL = 100000.0
OLD = json.loads((Path(__file__).parent / "old_core.json").read_text(encoding="utf-8"))["ledger"]  # the old engine's output


def make_feed(spans: dict[str, list[str]], closes: dict[str, float] | None = None) -> Feed:
    closes = closes or {}
    series = {t: bars(t, days, closes.get(t, 100.0 + i * 10)) for i, (t, days) in enumerate(spans.items())}
    return Feed.from_pit(PitData(series, bars("^NSEI", DAYS, 10000.0), {"LargeCap": sorted(spans)}))


def session(ledger: Ledger, asof: str, signals: list[dict], open_price, carry: int) -> tuple[float, list[str]]:
    """One session's fills through shadow.fill_action and Ledger.apply, with the old fills.execute's rules (what the broker does)."""
    warnings = []
    for sig in signals:
        if sig["asOf"] >= asof or sig["executionDate"] > asof or (pd.Timestamp(asof) - pd.Timestamp(sig["asOf"])).days > carry:
            continue
        for a in sig["actions"]:
            t, side = a["ticker"], a["side"]
            if ledger.last_fill.get((t, side), "") >= sig["executionDate"] or any(p["ticker"] == t and p["side"] == side for p in ledger.pending):
                continue
            fill, warning = shadow.fill_action(COSTS, a, open_price(t), ledger.cash, ledger.held(t))
            if warning:
                warnings.append(warning)
            if fill is not None:
                ledger.apply(fill | {"ticker": t, "side": side, "date": asof, "bucket": a["bucket"]}, a.get("reason", ""))
    return ledger.close_session(), list(dict.fromkeys(warnings))


def buy_signal(asof: str, execution: str, orders: list[tuple[str, str, int]], side="BUY") -> dict:
    return {"asOf": asof, "executionDate": execution, "actions": [{"ticker": t, "bucket": b, "side": side, "qty": q, "reason": "R"} for t, b, q in orders]}


def twin(feed: Feed, orders: list[tuple[str, str, int]], day=1) -> Ledger:
    """A Ledger holding the positions, bought at DAYS[day]'s Open (as the old engine's references were built)."""
    ledger = Ledger(CAPITAL, paise=False)
    session(ledger, DAYS[day], [buy_signal(DAYS[day - 1], DAYS[day], orders)], lambda t: feed.open(t, DAYS[day]), 7)
    return ledger


def stored(f: dict) -> pd.DataFrame:
    """A frame as old_core.json holds it (columns, dtypes, rows)."""
    return pd.DataFrame(f["rows"], columns=f["columns"]).astype(f["dtypes"])


def last_fills(ledger: Ledger) -> dict:
    return {f"{t}|{s}": d for (t, s), d in sorted(ledger.last_fill.items())}


class Delisting(unittest.TestCase):
    def test_one_missing_bar_is_not_a_delisting(self):
        """STALE's newest bar is missing on DAYS[10] (its data stops at DAYS[9]); GAP misses DAYS[10] mid-series. With the default
        grace of 5 neither is written off on that day or the next four: both stay in the book, cash is untouched, and each is flagged
        DELIST_GRACE on the sessions it has no row (decide then values it at its last close, as monitor.holdings does for any held name
        without today's row): GAP on DAYS[10] only, though its series resumes later, STALE on all five."""
        feed = make_feed({"STALE": DAYS[:10], "GAP": DAYS[:10] + DAYS[11:], "OK": DAYS})
        orders = [("STALE", "LargeCap", 10), ("GAP", "LargeCap", 10), ("OK", "LargeCap", 10)]
        ledger = twin(feed, orders)
        before, cash = ledger.book(), ledger.cash
        for asof in DAYS[10:15]:
            self.assertEqual(ledger.delist(asof, feed, 5, 0.0, DAYS), [], asof)
            gap = ["DELIST_GRACE:GAP"] if asof == DAYS[10] else []
            self.assertEqual(ledger.warnings, gap + ["DELIST_GRACE:STALE"], asof)
        pd.testing.assert_frame_equal(ledger.book(), before)
        self.assertEqual(ledger.cash, cash)
        self.assertEqual(ledger.reasons, ["R", "R", "R"])
        # the old engine (grace 0) would have written STALE off on its first missing bar
        self.assertEqual([v["ticker"] for v in twin(feed, orders).delist(DAYS[10], feed, 0, 0.0, DAYS)], ["STALE"])

    def test_the_in_grace_warning_reads_only_the_session_and_grace_zero_warns_nothing(self):
        """The warning is decided from asof's row alone: a mid-series gap warns on the gap whatever comes after it; with grace 0 (compat)
        nothing warns, and only the series' end writes off."""
        feed = make_feed({"GAP": DAYS[:10] + DAYS[11:], "OK": DAYS})
        ledger = twin(feed, [("GAP", "LargeCap", 10), ("OK", "LargeCap", 10)])
        self.assertEqual(ledger.delist(DAYS[9], feed, 5, 0.0, DAYS), [])
        self.assertEqual(ledger.warnings, [])
        self.assertEqual(ledger.delist(DAYS[10], feed, 5, 0.0, DAYS), [])
        self.assertEqual(ledger.warnings, ["DELIST_GRACE:GAP"])
        self.assertEqual(ledger.delist(DAYS[11], feed, 5, 0.0, DAYS), [])
        self.assertEqual(ledger.warnings, [])
        self.assertEqual(ledger.delist(DAYS[10], feed, 0, 0.0, DAYS), [])  # grace 0: the gap is neither written off nor flagged
        self.assertEqual(ledger.warnings, [])
        self.assertEqual(sorted(ledger.book().ticker), ["GAP", "OK"])

    def test_delisting_after_grace_at_last_close_less_haircut(self):
        feed = make_feed({"GONE": DAYS[:10], "OK": DAYS}, closes={"GONE": 120.0})
        ledger = twin(feed, [("GONE", "MidCap", 7), ("OK", "LargeCap", 5)])
        entry = ledger.book().set_index("ticker").entry_date["GONE"]
        cash = ledger.cash
        for asof in DAYS[10:15]:  # five sessions without a row: held
            self.assertEqual(ledger.delist(asof, feed, 5, 0.25, DAYS), [], asof)
        exits = ledger.delist(DAYS[15], feed, 5, 0.25, DAYS)  # the sixth: written off
        price = round(120.0 * 0.75, 4)
        self.assertEqual(exits, [{"trade_date": DAYS[15], "ticker": "GONE", "bucket": "MidCap", "side": "SELL", "qty": 7, "price": price,
                                  "charges": 0.0, "book_entry_date": entry, "lastClose": 120.0, "haircut": 0.25}])
        self.assertEqual(ledger.warnings, [])
        self.assertEqual(ledger.cash, round(cash + 7 * price, 2))
        self.assertEqual(list(ledger.book().ticker), ["OK"])
        self.assertEqual((ledger.fills[-1]["ticker"], ledger.reasons[-1]), ("GONE", "VANISH"))
        self.assertEqual(ledger.last_fill[("GONE", "SELL")], DAYS[15])
        self.assertEqual(ledger.delist(DAYS[16], feed, 5, 0.25, DAYS), [])  # never again

    def test_grace_counts_sessions_from_the_list_not_calendar_days(self):
        feed = make_feed({"GONE": DAYS[:10], "OK": DAYS})
        ledger = twin(feed, [("GONE", "LargeCap", 3)])
        sparse = DAYS[:10] + DAYS[20:]  # the run's sessions skip DAYS[10:20]
        self.assertEqual(ledger.delist(DAYS[21], feed, 2, 0.0, sparse), [])  # two sessions (DAYS[20], DAYS[21]) since the last row
        self.assertEqual(len(ledger.delist(DAYS[22], feed, 2, 0.0, sparse)), 1)

    def test_grace_zero_matches_old_vanish(self):
        """Same exits, fills, reasons, book and cash as the old engine's fills.vanish day by day (old_core.json)."""
        feed = make_feed({"AAA": DAYS[:5], "BBB": DAYS[:8], "CCC": DAYS, "DDD": DAYS[:6] + DAYS[9:], "EEE": DAYS[:8]})
        ledger = twin(feed, [("AAA", "LargeCap", 10), ("BBB", "MidCap", 20), ("CCC", "LargeCap", 5), ("DDD", "SmallCap", 8), ("EEE", "MidCap", 4)])
        more = [buy_signal(DAYS[1], DAYS[2], [("AAA", "SmallCap", 3)])]  # a second BUY in another bucket: the exit takes the last one's
        session(ledger, DAYS[2], copy.deepcopy(more), lambda t: feed.open(t, DAYS[2]), 7)
        exited = 0
        self.assertEqual([o["day"] for o in OLD["vanish"]], DAYS[3:20])
        for asof, old in zip(DAYS[3:20], OLD["vanish"], strict=True):
            new = ledger.delist(asof, feed, 0, 0.3, DAYS)
            self.assertEqual(new, old["exits"], asof)
            self.assertEqual(ledger.warnings, [], asof)
            self.assertEqual(ledger.cash, old["cash"], asof)
            self.assertEqual(ledger.fills, old["fills"], asof)
            self.assertEqual(ledger.reasons, old["reasons"], asof)
            self.assertEqual(last_fills(ledger), old["lastFill"], asof)
            pd.testing.assert_frame_equal(ledger.book(), stored(old["book"]), obj=asof)
            exited += len(new)
        self.assertEqual(exited, 3)  # AAA, BBB, EEE: the comparison is not vacuous
        self.assertEqual(next(v for v in ledger.fills if v["ticker"] == "AAA" and v["side"] == "SELL")["bucket"], "SmallCap")


class Dividend(unittest.TestCase):
    def test_dividend_credit_matches_old(self):
        """A dividend on a held name lifts cash (and so that day's NAV) by exactly qty x amount,
        and the ledger's credit equals what the old engine credited on the same book (rows and cash, old_core.json)."""
        feed = make_feed({"AAA": DAYS, "BBB": DAYS})
        ledger = twin(feed, [("AAA", "LargeCap", 13)])
        fills = copy.deepcopy(ledger.fills)
        divs = dividends.Dividends(pd.DataFrame({"Ticker": ["AAA", "BBB", "AAA", "AAA"], "ExDate": [DAYS[3], DAYS[3], DAYS[4], DAYS[5]],
                                                 "Amount": [5.0, 2.0, 0.0, 1.237]}))
        self.assertEqual([o["day"] for o in OLD["dividends"]], DAYS[2:7])
        for asof, old in zip(DAYS[2:7], OLD["dividends"], strict=True):
            before = ledger.cash
            new = ledger.credit_dividends(divs, asof)
            self.assertEqual(new, old["rows"], asof)
            self.assertEqual(ledger.cash, old["cash"], asof)
            if asof == DAYS[3]:
                self.assertEqual(new, [{"date": DAYS[3], "ticker": "AAA", "qty": 13, "perShare": 5.0, "amountInr": 65.0}])
                self.assertAlmostEqual(ledger.cash - before, 13 * 5.0, delta=0.011)
        self.assertEqual(ledger.fills, fills)  # a dividend is not a fill

    def divs(self, ticker: str, ex: str, amount: float) -> dividends.Dividends:
        return dividends.Dividends(pd.DataFrame({"Ticker": [ticker], "ExDate": [ex], "Amount": [amount]}))

    def test_a_buy_filled_on_the_ex_date_gets_no_dividend(self):
        """Dividends go to the positions as of the previous close: a name bought at the ex-date's open was not held then."""
        ledger = Ledger(CAPITAL, paise=False)
        divs = self.divs("AAA", DAYS[3], 5.0)
        self.assertEqual(ledger.credit_dividends(divs, DAYS[3]), [])
        fill, _ = shadow.fill_action(COSTS, {"ticker": "AAA", "bucket": "LargeCap", "side": "BUY", "qty": 10}, 100.0, ledger.cash, 0)
        ledger.apply(fill | {"ticker": "AAA", "side": "BUY", "date": DAYS[3], "bucket": "LargeCap"}, "R")
        cash = ledger.close_session()
        self.assertEqual(cash, CAPITAL + fill["cash_delta"])  # nothing credited
        self.assertEqual(ledger.credit_dividends(divs, DAYS[4]), [])  # and not the next day either: the ex-date has passed

    def test_a_sell_filled_on_the_ex_date_still_gets_the_dividend(self):
        feed = make_feed({"AAA": DAYS})
        ledger = twin(feed, [("AAA", "LargeCap", 10)])
        before = ledger.cash
        rows = ledger.credit_dividends(self.divs("AAA", DAYS[3], 5.0), DAYS[3])
        self.assertEqual(rows, [{"date": DAYS[3], "ticker": "AAA", "qty": 10, "perShare": 5.0, "amountInr": 50.0}])
        self.assertEqual(ledger.cash, round(before + 50.0, 2))
        fill, _ = shadow.fill_action(COSTS, {"ticker": "AAA", "bucket": "LargeCap", "side": "SELL", "qty": 10}, 100.0, ledger.cash, 10)
        ledger.apply(fill | {"ticker": "AAA", "side": "SELL", "date": DAYS[3], "bucket": "LargeCap"}, "S")
        self.assertEqual(ledger.close_session(), round(before + 50.0, 2) + fill["cash_delta"])
        self.assertTrue(ledger.book().empty)

    def test_dividends_and_delist_refuse_to_run_after_the_sessions_fills(self):
        ledger = Ledger(CAPITAL, paise=False)
        fill, _ = shadow.fill_action(COSTS, {"ticker": "AAA", "bucket": "LargeCap", "side": "BUY", "qty": 1}, 100.0, ledger.cash, 0)
        ledger.apply(fill | {"ticker": "AAA", "side": "BUY", "date": DAYS[1], "bucket": "LargeCap"}, "R")
        with self.assertRaises(AssertionError):
            ledger.credit_dividends(self.divs("AAA", DAYS[1], 1.0), DAYS[1])
        with self.assertRaises(AssertionError):
            ledger.delist(DAYS[1], make_feed({"AAA": DAYS}), 5, 0.0, DAYS)


class Fills(unittest.TestCase):
    def test_apply_matches_execute_day_by_day(self):
        """paise=False: fills, book, stored cash and the cash decide sees equal the old fills.execute (old_core.json) on random signals,
        including sells larger than held, shortfalls, missing Opens and repeated stops."""
        rng = np.random.default_rng(5)
        names = {"L1": "LargeCap", "L2": "LargeCap", "M1": "MidCap", "S1": "SmallCap"}
        spans = dict.fromkeys(names, DAYS)
        spans["M1"] = DAYS[:12] + DAYS[15:]  # no Open for a few days: retried, then filled
        feed = make_feed(spans)
        ledger = Ledger(CAPITAL, paise=False)
        queue, prev, count, seen = [], None, 0, set()
        self.assertEqual([o["day"] for o in OLD["apply"]], DAYS[:-1])
        for i, (day, old) in enumerate(zip(DAYS[:-1], OLD["apply"], strict=True)):
            n = len(ledger.fills)
            cash, warn = session(ledger, day, copy.deepcopy(queue), lambda t, d=day: feed.open(t, d), 7)
            new = ledger.fills[n:]
            self.assertEqual(cash, old["cash"], day)
            self.assertEqual(ledger.cash, old["storedCash"], day)
            self.assertEqual(warn, old["warnings"], day)
            self.assertEqual(new, old["fills"], day)
            self.assertEqual(ledger.reasons[n:], old["reasons"], day)
            pd.testing.assert_frame_equal(ledger.book(), stored(old["book"]), obj=day)
            count += len(new)
            seen |= {w.split(":")[0] for w in warn}
            acts = [{"ticker": t, "bucket": names[t], "side": "SELL", "qty": int(p["qty"] * rng.choice([0.5, 1.0, 1.5])), "reason": "S"}
                    for t, p in sorted(ledger.pos.items()) if rng.random() < 0.3]
            acts += [a for a in (prev or {"actions": []})["actions"] if a["side"] == "SELL"]
            acts += [{"ticker": str(t), "bucket": names[t], "side": "BUY", "qty": int(rng.choice([5, 40, 300, 2000])), "reason": "B"}
                     for t in rng.choice(sorted(names), size=2, replace=False)]
            prev = {"asOf": day, "executionDate": DAYS[i + 1], "actions": acts}
            queue = [s for s in queue if (pd.Timestamp(day) - pd.Timestamp(s["asOf"])).days <= 7] + [prev]
        self.assertGreater(count, 20)
        self.assertEqual(seen, {"SHADOW_NO_OPEN", "SHADOW_SHORTFALL"})  # both paths were exercised

    def test_a_sessions_buys_reach_the_book_before_its_sells(self):
        """A SELL then a BUY of the same name in one session: the book is built BUYs first, as ledger.replay orders a day."""
        feed = make_feed({"AAA": DAYS})
        ledger = twin(feed, [("AAA", "LargeCap", 10)])
        sigs = [buy_signal(DAYS[1], DAYS[2], [("AAA", "LargeCap", 10)], side="SELL"), buy_signal(DAYS[1], DAYS[2], [("AAA", "LargeCap", 4)])]
        session(ledger, DAYS[2], copy.deepcopy(sigs), lambda t: 150.0, 7)
        old = OLD["buysFirst"]  # the old fills.execute's book, fills and cash after the same session
        pd.testing.assert_frame_equal(ledger.book(), stored(old["book"]))
        self.assertEqual(ledger.fills, old["fills"])
        self.assertEqual(ledger.cash, old["cash"])

    def test_paise_rounds_cash_after_every_fill(self):
        ledger = Ledger(CAPITAL, paise=True)
        a = {"ticker": "AAA", "bucket": "LargeCap", "side": "BUY", "qty": 7}
        cash = ledger.cash
        for t, op in (("AAA", 101.37), ("BBB", 33.333)):
            fill, _ = shadow.fill_action(COSTS, a | {"ticker": t}, op, ledger.cash, 0)
            ledger.apply(fill | {"ticker": t, "side": "BUY", "date": DAYS[1], "bucket": "LargeCap"}, "R")
            cash = round(cash + fill["cash_delta"], 2)
            self.assertEqual(ledger.cash, cash)
        self.assertEqual(ledger.close_session(), cash)
        self.assertEqual(ledger.cash, cash)
        self.assertEqual(list(ledger.book().ticker), ["AAA", "BBB"])

    def test_paise_off_rounds_only_at_the_end_of_the_session(self):
        ledger = Ledger(CAPITAL, paise=False)
        a = {"ticker": "AAA", "bucket": "LargeCap", "side": "BUY", "qty": 7}
        fill, _ = shadow.fill_action(COSTS, a, 101.37, ledger.cash, 0)
        ledger.apply(fill | {"ticker": "AAA", "side": "BUY", "date": DAYS[1], "bucket": "LargeCap"}, "R")
        self.assertEqual(ledger.cash, CAPITAL + fill["cash_delta"])
        self.assertTrue(ledger.book().empty)  # positions settle at close_session
        self.assertEqual(ledger.held("AAA"), 7)
        self.assertEqual(ledger.close_session(), CAPITAL + fill["cash_delta"])
        self.assertEqual(ledger.cash, round(CAPITAL + fill["cash_delta"], 2))
        self.assertEqual(ledger.last_fill, {("AAA", "BUY"): DAYS[1]})
        self.assertEqual(ledger.pending, [])

    def test_apply_refuses_a_fill_without_a_date_or_an_oversell(self):
        ledger = Ledger(CAPITAL, paise=False)
        buy, _ = shadow.fill_action(COSTS, {"ticker": "AAA", "bucket": "LargeCap", "side": "BUY", "qty": 5}, 100.0, ledger.cash, 0)
        with self.assertRaises(ValueError):
            ledger.apply(buy | {"ticker": "AAA", "side": "BUY", "bucket": "LargeCap"}, "R")
        ledger.apply(buy | {"ticker": "AAA", "side": "BUY", "date": DAYS[1], "bucket": "LargeCap"}, "R")
        sell, _ = shadow.fill_action(COSTS, {"ticker": "AAA", "bucket": "LargeCap", "side": "SELL", "qty": 6}, 100.0, ledger.cash, 6)
        with self.assertRaises(ValueError):  # 6 > the 5 held (pending fills included)
            ledger.apply(sell | {"ticker": "AAA", "side": "SELL", "date": DAYS[1], "bucket": "LargeCap"}, "S")
        self.assertEqual(len(ledger.fills), 1)  # a refused fill books nothing
        sell, _ = shadow.fill_action(COSTS, {"ticker": "AAA", "bucket": "LargeCap", "side": "SELL", "qty": 5}, 100.0, ledger.cash, 5)
        ledger.apply(sell | {"ticker": "AAA", "side": "SELL", "date": DAYS[1], "bucket": "LargeCap"}, "S")
        self.assertEqual(ledger.held("AAA"), 0)


if __name__ == "__main__":
    unittest.main()
