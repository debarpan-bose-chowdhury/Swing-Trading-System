"""The engine's broker: with every model off it fills as the old engine's fills.execute did (its output stored in old_core.json) and
as the live shadow portfolio's app.risk.shadow.apply does; with the volume cap or a circuit lock the rest spills to later sessions
as a remainder that a new order replaces, so a STOP re-issued daily never oversells."""

import json
import logging
import os
import tempfile
import unittest
from pathlib import Path

import numpy as np
import pandas as pd

from app.analyst import common, costs
from app.market.common import COLS
from app.risk import shadow
from app.risk.common import Context, Portfolio
from app.strategy.base import Order
from backtest import pit
from backtest.engine.broker import Broker
from backtest.engine.execution import CircuitLock, Models, SqrtSlippage, VolumeCap
from backtest.engine.feed import Feed
from backtest.engine.ledger import Ledger
from backtest.pit import PitData
from tests.backtest.helpers import PitStore, bars, weekdays

COSTS = common.load_config()["costs"]  # read before any test changes the working directory
DAYS = weekdays("2024-01-01", 40)  # DAYS[0] is a Monday
CAPITAL = 100000.0
OFF = Models(COSTS)
OLD = json.loads((Path(__file__).parent / "old_core.json").read_text(encoding="utf-8"))["broker"]["sessions"]
LOG = logging.getLogger("test.broker")


def make_feed(spans: dict[str, list[str]], close: dict | None = None, volume: dict | None = None) -> Feed:
    close, volume = close or {}, volume or {}
    series = {t: bars(t, days, close.get(t, 100.0 + i * 10), volume=volume.get(t, 1000)) for i, (t, days) in enumerate(spans.items())}
    return Feed(PitData(series, bars("^NSEI", DAYS, 10000.0), {"LargeCap": sorted(spans)}))


class OpenOnly:
    """A feed that answers only open(): with every model off the broker must read nothing else (speed)."""

    def __init__(self, feed: Feed):
        self.open = feed.open


def holding(qty: int, ticker="T", capital=1_000_000.0) -> Ledger:
    """A ledger holding qty of ticker, bought at 100 before DAYS[0]."""
    ledger = Ledger(capital, paise=False)
    ledger.apply({"qty": qty, "price": 100.0, "charges": 0.0, "cash_delta": -100.0 * qty, "ticker": ticker, "bucket": "LargeCap",
                  "side": "BUY", "date": "2023-12-29"}, "R")
    ledger.close_session()
    return ledger


def session(broker: Broker, ledger: Ledger, day: str, feed) -> tuple[list[dict], list[str], float]:
    """One session's fill: (its fills, its warnings, the cash close_session returns)."""
    n = len(ledger.fills)
    warnings = broker.fill(day, feed, ledger)
    cash = ledger.close_session()
    return ledger.fills[n:], warnings, cash


def sold(fs: list[dict], ticker="T") -> int:
    return sum(f["qty"] for f in fs if f["ticker"] == ticker and f["side"] == "SELL")


class ModelsOff(unittest.TestCase):
    def test_models_off_matches_fills_execute(self):
        """The same queue session by session as the old engine's fills.execute (old_core.json): identical fills, reasons, warnings, book,
        last fills and cash (the figure decide sees and the stored one), over BUYs, SELLs larger than held, a STOP repeated daily,
        execution dates two sessions out, cash shortfalls, and G1's missing opens: a two-session gap retried inside the carry window
        and filled, a long one whose orders are dropped."""
        rng = np.random.default_rng(11)
        names = {"L1": "LargeCap", "L2": "LargeCap", "M1": "MidCap", "S1": "SmallCap", "G1": "MidCap"}
        spans = dict.fromkeys(names, DAYS)
        spans["G1"] = DAYS[:6] + DAYS[8:12] + DAYS[22:]  # no open on DAYS[6:8] (2 sessions) and DAYS[12:22] (14 calendar days)
        feed = make_feed(spans, close={"G1": 0.2})  # a penny stock: its 5-share buys stay affordable when cash runs out
        ledger, broker = Ledger(CAPITAL, paise=False), Broker(7, OFF)
        stop_qty, count, seen, g1_fills = 0, 0, set(), []
        self.assertEqual([o["day"] for o in OLD], DAYS[:-2])
        for i, (day, old) in enumerate(zip(DAYS[:-2], OLD, strict=True)):
            got, warn, cash = session(broker, ledger, day, OpenOnly(feed))
            self.assertEqual(got, old["fills"], day)
            self.assertEqual(warn, old["warnings"], day)
            self.assertEqual(cash, old["cash"], day)
            self.assertEqual(ledger.cash, old["storedCash"], day)
            self.assertEqual(ledger.reasons[len(ledger.reasons) - len(got):], old["reasons"], day)
            self.assertEqual({f"{t}|{s}": d for (t, s), d in sorted(ledger.last_fill.items())}, old["lastFill"], day)
            book = old["book"]
            pd.testing.assert_frame_equal(ledger.book(), pd.DataFrame(book["rows"], columns=book["columns"]).astype(book["dtypes"]), obj=day)
            count += len(got)
            seen |= {w.split(":")[0] for w in warn}
            g1_fills += [day for f in got if f["ticker"] == "G1" and f["side"] == "BUY"]
            if i == 18:  # the G1 BUYs submitted before its long gap have all expired and left the queue
                self.assertEqual([o for o in broker.open_orders() if o.ticker == "G1" and o.side == "BUY"], [])
            # the next session's orders
            acts = [{"ticker": t, "bucket": names[t], "side": "SELL", "qty": int(p["qty"] * rng.choice([0.5, 1.0, 1.5])), "reason": "S"}
                    for t, p in sorted(ledger.pos.items()) if t != "L2" and rng.random() < 0.3]
            if "L2" in ledger.pos and not stop_qty:
                stop_qty = int(ledger.pos["L2"]["qty"])
            if stop_qty:  # a STOP on L2, re-issued every session with its first qty, as live repeats it until the position is gone
                acts.append({"ticker": "L2", "bucket": "LargeCap", "side": "SELL", "qty": stop_qty, "reason": "STOP"})
            buys = [str(t) for t in rng.choice(["L1", "L2", "M1", "S1"], size=2, replace=False)] + (["G1"] if 4 <= i < 12 else [])
            acts += [{"ticker": t, "bucket": names[t], "side": "BUY", "qty": 5 if t == "G1" else int(rng.choice([5, 40, 300, 2000])),
                      "reason": f"B{i}"} for t in buys]
            execution = DAYS[i + 2] if rng.random() < 0.2 else DAYS[i + 1]
            broker.submit(day, execution, [Order(a["ticker"], a["bucket"], a["side"], a["qty"], a["reason"]) for a in acts])
        self.assertGreater(count, 25)
        self.assertEqual(seen, {"SHADOW_NO_OPEN", "SHADOW_SHORTFALL"})
        self.assertIn(DAYS[8], g1_fills)  # a missing open retried inside the carry window, then filled
        self.assertFalse([d for d in g1_fills if d >= DAYS[12]])  # the orders that waited out the long gap were dropped
        self.assertGreaterEqual(sum(1 for f in ledger.fills if f["ticker"] == "L2" and f["side"] == "SELL"), 1)

    def test_order_expires_after_lifetime(self):
        """A missing open is retried for lifetime_days calendar days from the submitting session, then the order is dropped; an order
        not yet due waits."""
        feed = make_feed({"T": DAYS[:1] + DAYS[10:], "U": DAYS})
        ledger, broker = Ledger(CAPITAL, paise=False), Broker(7, OFF)
        broker.submit(DAYS[0], DAYS[1], [Order("T", "LargeCap", "BUY", 10, "B")])
        broker.submit(DAYS[0], DAYS[8], [Order("U", "LargeCap", "BUY", 10, "late")])  # due on DAYS[8], 9 days after: expires first
        for day in DAYS[1:6]:  # 2024-01-02 .. 2024-01-08: up to 7 days after the submit
            fs, warnings, _ = session(broker, ledger, day, feed)
            self.assertEqual((fs, warnings), ([], ["SHADOW_NO_OPEN:T"]), day)
            self.assertEqual([o.ticker for o in broker.open_orders()], ["T", "U"], day)
        fs, warnings, _ = session(broker, ledger, DAYS[6], feed)  # 8 days: both dropped
        self.assertEqual((fs, warnings, broker.open_orders()), ([], [], []))
        for day in DAYS[7:12]:  # T trades again from DAYS[10]: nothing fills
            self.assertEqual(session(broker, ledger, day, feed)[:2], ([], []), day)
        self.assertEqual(ledger.fills, [])


class CostParity(unittest.TestCase):
    def test_round_trip_on_one_lakh_is_293_28(self):
        self.assertEqual(round(costs.buy_charges(COSTS, 100000) + costs.sell_charges(COSTS, 100000), 2), 293.28)


class ShadowParity(unittest.TestCase):
    """Models off, the broker and ledger equal the live shadow portfolio (app.risk.shadow.apply on its files) day by day, on scripted
    signals: fills, book, cash and warnings."""

    BUCKETS = {"LargeCap": ["L1", "L2"], "MidCap": ["M1", "M2"], "SmallCap": ["S1", "S2", "S3"]}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        previous = os.getcwd()
        os.chdir(Path(tmp.name).resolve())
        self.addCleanup(os.chdir, previous)
        self.rng = np.random.default_rng(11)
        self.days = [d.date().isoformat() for d in pd.bdate_range("2024-01-01", periods=130)]
        series = {}
        for symbols in self.BUCKETS.values():
            for s in symbols:
                close = 200 * np.exp(np.cumsum(self.rng.normal(0, 0.02, len(self.days))))
                openp = close * (1 + self.rng.normal(0, 0.01, len(self.days)))
                df = pd.DataFrame({"Ticker": s, "Date": self.days, "Open": openp, "High": close * 1.02, "Low": close * 0.98, "Close": close,
                                   "AdjClose": close, "Volume": 10**6})[COLS]
                if s == "M1":
                    df = df.drop(df.index[[40, 41, 42]]).reset_index(drop=True)  # no Open for a few days: the order is retried
                if s == "S3":
                    df = df.drop(df.index[range(60, 75)]).reset_index(drop=True)  # gone for more than 7 days: the order lapses
                series[s] = df.round(2)
        self.data = pit.PitData(series, series["L1"].assign(Ticker="^NSEI"), self.BUCKETS)
        self.store = PitStore(self.data)
        self.cfg = {"paths": {"risk": "data/risk"}, "costs": COSTS}
        self.bucket_of = {s: b for b, ss in self.BUCKETS.items() for s in ss}

    def signal(self, i: int, ledger: Ledger, prev: dict | None) -> dict:
        """Random actions for day i: sells (some larger than held), big and small buys, and a repeat of yesterday's sells."""
        acts = []
        for t, p in sorted(ledger.pos.items()):
            if self.rng.random() < 0.3:
                acts.append({"ticker": t, "bucket": self.bucket_of[t], "side": "SELL", "qty": int(p["qty"] * self.rng.choice([0.5, 1.0, 1.5]))})
        if prev:
            acts += [a for a in prev["actions"] if a["side"] == "SELL"]  # a STOP repeats until the position is gone
        for t in self.rng.choice(sorted(self.bucket_of), size=3, replace=False):
            acts.append({"ticker": str(t), "bucket": self.bucket_of[t], "side": "BUY", "qty": int(self.rng.choice([10, 50, 400, 5000]))})
        nxt = self.days[min(i + 1, len(self.days) - 1)]
        return {"asOf": self.days[i], "executionDate": nxt, "actions": acts}

    def test_day_by_day_against_shadow_apply(self):
        ledger, broker, feed = Ledger(100000.0, paise=False), Broker(shadow.LOOKBACK_DAYS, OFF), Feed(self.data)
        shadow.seed(self.cfg, Portfolio("actual", Path("s"), Path("n"), Path("g"), ledger.book(), 100000.0), self.days[0])
        sig_dir = shadow.root(self.cfg) / "signals"
        sig_dir.mkdir(parents=True)
        seen, prev = {"fills": 0, "NO_OPEN": 0, "SHORTFALL": 0}, None
        for i, day in enumerate(self.days[:-1]):
            self.store.asof = day
            ctx = Context(self.cfg, day, None, self.store, LOG, {})
            pf = shadow.apply(ctx)
            new, warns, cash = session(broker, ledger, day, OpenOnly(feed))

            live = shadow.read_fills(shadow.root(self.cfg) / "fills.csv")
            live = live[(live.trade_date == day) & (live.kind == "FILL")]
            self.assertEqual([(f["ticker"], f["side"], f["qty"], f["price"]) for f in new],
                             list(zip(live.ticker, live.side, live.qty, live.price, strict=True)), day)
            pd.testing.assert_frame_equal(ledger.book(), pf.book.reset_index(drop=True), check_dtype=False, obj=f"book {day}")
            self.assertEqual(cash, pf.cash, day)
            stored = pd.read_csv(shadow.root(self.cfg) / "cash.csv", dtype=str)
            self.assertEqual(f"{ledger.cash:.2f}", f"{float(stored.cash.iloc[-1]):.2f}", day)
            self.assertEqual(sorted(warns), sorted(ctx.warnings), day)
            seen["fills"] += len(new)
            seen["NO_OPEN"] += any(w.startswith("SHADOW_NO_OPEN") for w in warns)
            seen["SHORTFALL"] += any(w.startswith("SHADOW_SHORTFALL") for w in warns)

            sig = self.signal(i, ledger, prev)
            (sig_dir / f"signals_{day}.json").write_text(json.dumps({**sig, "schemaVersion": 1}))
            broker.submit(day, sig["executionDate"], [Order(a["ticker"], a["bucket"], a["side"], a["qty"], "") for a in sig["actions"]])
            prev = sig
        self.assertGreater(seen["fills"], 40)
        self.assertGreater(seen["NO_OPEN"], 0)
        self.assertGreater(seen["SHORTFALL"], 0)


class Spill(unittest.TestCase):
    def cap(self, pct: float) -> Models:
        return Models(COSTS, volume_cap=VolumeCap({"LargeCap": pct}))

    def test_daily_stop_with_volume_cap_never_oversells(self):
        """hold 1,000, the cap allows 300 a session, and the STOP is re-issued every session for the full 1,000. Each new
        STOP replaces the unfilled remainder (never adds to it): 300, 300, 300, 100, then nothing; held never goes negative."""
        feed = make_feed({"T": DAYS}, volume={"T": 1000})
        ledger, broker = holding(1000), Broker(7, self.cap(0.3))
        stop = [Order("T", "LargeCap", "SELL", 1000, "STOP")]
        broker.submit(DAYS[0], DAYS[1], stop)
        per_day, cap_warned = [], []
        for i in range(1, 8):
            fs, warnings, _ = session(broker, ledger, DAYS[i], feed)
            per_day.append(sold(fs))
            cap_warned.append("VOLUME_CAP:T" in warnings)
            self.assertGreaterEqual(ledger.held("T"), 0)
            broker.submit(DAYS[i], DAYS[i + 1], stop)
            self.assertEqual([o for o in broker.open_orders() if o.qty != 1000], [])  # the new STOP replaced the remainder
        self.assertEqual(per_day, [300, 300, 300, 100, 0, 0, 0])
        self.assertEqual(cap_warned, [True, True, True, False, False, False, False])
        self.assertEqual(ledger.held("T"), 0)
        self.assertTrue(ledger.book().empty)

    def test_remainder_skips_the_last_fill_rule_and_expires_with_its_parent(self):
        """One STOP, never re-issued: its remainder fills on the sessions after its execution date (exempt from the skip rule) until the
        parent's lifetime runs out (7 calendar days from DAYS[0]: DAYS[1:6]), then it is dropped."""
        feed = make_feed({"T": DAYS}, volume={"T": 1000})
        ledger, broker = holding(1000), Broker(7, self.cap(0.1))
        broker.submit(DAYS[0], DAYS[1], [Order("T", "LargeCap", "SELL", 1000, "STOP")])
        per_day = []
        for day in DAYS[1:9]:
            fs, _, _ = session(broker, ledger, day, feed)
            per_day.append(sold(fs))
            if day == DAYS[1]:
                self.assertEqual(broker.open_orders(), [Order("T", "LargeCap", "SELL", 900, "STOP")])
        self.assertEqual(per_day, [100] * 5 + [0] * 3)
        self.assertEqual(broker.open_orders(), [])
        self.assertEqual(ledger.held("T"), 500)
        self.assertEqual(ledger.reasons[1:], ["STOP"] * 5)

    def test_new_order_replaces_a_pending_remainder_but_not_another_order(self):
        feed = make_feed({"T": DAYS}, volume={"T": 1000})
        ledger, broker = Ledger(CAPITAL, paise=False), Broker(7, self.cap(0.3))
        broker.submit(DAYS[0], DAYS[1], [Order("T", "LargeCap", "BUY", 1000, "B")])
        fs, warnings, _ = session(broker, ledger, DAYS[1], feed)
        self.assertEqual(([f["qty"] for f in fs], warnings), ([300], ["VOLUME_CAP:T"]))
        self.assertEqual(broker.open_orders(), [Order("T", "LargeCap", "BUY", 700, "B")])
        broker.submit(DAYS[1], DAYS[2], [Order("T", "LargeCap", "BUY", 50, "B2"), Order("T", "LargeCap", "SELL", 10, "S")])
        self.assertEqual(broker.open_orders(), [Order("T", "LargeCap", "BUY", 50, "B2"), Order("T", "LargeCap", "SELL", 10, "S")])
        fs, warnings, _ = session(broker, ledger, DAYS[2], feed)
        self.assertEqual([(f["side"], f["qty"]) for f in fs], [("BUY", 50), ("SELL", 10)])
        self.assertEqual(ledger.reasons, ["B", "B2", "S"])
        # two plain orders for the same ticker and side coexist, as today: the first due fills and the skip rule drops the other
        broker.submit(DAYS[2], DAYS[3], [Order("T", "LargeCap", "BUY", 5, "x")])
        broker.submit(DAYS[2], DAYS[3], [Order("T", "LargeCap", "BUY", 7, "y")])
        self.assertEqual([o.reason for o in broker.open_orders()], ["x", "y"])
        fs, _, _ = session(broker, ledger, DAYS[3], feed)
        self.assertEqual(([f["qty"] for f in fs], ledger.reasons[-1]), ([5], "x"))
        self.assertEqual(broker.open_orders(), [])

    def test_a_remainder_fills_at_most_once_a_session(self):
        """An older order for the same ticker and side falls due while a remainder waits: the older one (first in the queue) fills, and
        the remainder waits for the next session."""
        feed = make_feed({"T": DAYS}, volume={"T": 1000})
        ledger, broker = Ledger(CAPITAL, paise=False), Broker(7, self.cap(0.3))
        broker.submit(DAYS[0], DAYS[2], [Order("T", "LargeCap", "BUY", 100, "A")])
        broker.submit(DAYS[0], DAYS[1], [Order("T", "LargeCap", "BUY", 400, "B")])
        bought = [[(f["qty"], ledger.reasons[ledger.fills.index(f)]) for f in session(broker, ledger, day, feed)[0]] for day in DAYS[1:5]]
        self.assertEqual(bought, [[(300, "B")], [(100, "A")], [(100, "B")], []])

    def test_volume_cap_to_zero_is_warned_and_waits(self):
        feed = make_feed({"T": DAYS}, volume={"T": [0] * 3 + [1000] * 37})
        ledger, broker = Ledger(CAPITAL, paise=False), Broker(7, self.cap(0.3))
        broker.submit(DAYS[0], DAYS[1], [Order("T", "LargeCap", "BUY", 200, "B")])
        for day in DAYS[1:3]:
            self.assertEqual(session(broker, ledger, day, feed)[:2], ([], ["VOLUME_CAP:T"]), day)
            self.assertEqual(broker.open_orders(), [Order("T", "LargeCap", "BUY", 200, "B")])
        fs, warnings, _ = session(broker, ledger, DAYS[3], feed)
        self.assertEqual(([f["qty"] for f in fs], warnings, broker.open_orders()), ([200], [], []))

    def test_a_sell_remainder_is_dropped_once_nothing_is_held(self):
        """T's series ends on DAYS[1]: the cap sold 300 of 1,000 there; on DAYS[2] the ledger writes the rest off (grace 0) before the
        fills, and the remainder goes with it, so it can never sell a later position."""
        feed = make_feed({"T": DAYS[:2]}, volume={"T": 1000})
        ledger, broker = holding(1000), Broker(7, self.cap(0.3))
        broker.submit(DAYS[0], DAYS[1], [Order("T", "LargeCap", "SELL", 1000, "STOP")])
        self.assertEqual(sold(session(broker, ledger, DAYS[1], feed)[0]), 300)
        self.assertEqual(len(ledger.delist(DAYS[2], feed, 0, 0.0, DAYS)), 1)
        self.assertEqual(session(broker, ledger, DAYS[2], feed)[:2], ([], []))
        self.assertEqual(broker.open_orders(), [])

    def test_a_capped_stop_after_a_day_without_an_open_waits_whole_then_spills(self):
        """T has no row on DAYS[1]: the STOP fills nothing and holds nothing back (no cap warning), so it waits whole as a plain order;
        from DAYS[2] the cap sells 300 a session and the remainder runs out on DAYS[5], within the parent's lifetime."""
        feed = make_feed({"T": [d for d in DAYS if d != DAYS[1]]}, volume={"T": 1000})
        ledger, broker = holding(1000), Broker(7, self.cap(0.3))
        broker.submit(DAYS[0], DAYS[1], [Order("T", "LargeCap", "SELL", 1000, "STOP")])
        fs, warnings, _ = session(broker, ledger, DAYS[1], feed)
        self.assertEqual((sold(fs), warnings, broker.open_orders()), (0, ["SHADOW_NO_OPEN:T"], [Order("T", "LargeCap", "SELL", 1000, "STOP")]))
        self.assertEqual([sold(session(broker, ledger, day, feed)[0]) for day in DAYS[2:7]], [300, 300, 300, 100, 0])
        self.assertEqual((ledger.held("T"), broker.open_orders()), (0, []))

    def test_a_sell_remainder_sells_only_what_is_still_held(self):
        """A sell remainder of 700 when something else has cut the holding to 100: it sells the 100 and is done, never more."""
        feed = make_feed({"T": DAYS}, volume={"T": 1000})
        ledger, broker = holding(1000), Broker(7, self.cap(0.3))
        broker.submit(DAYS[0], DAYS[1], [Order("T", "LargeCap", "SELL", 1000, "STOP")])
        self.assertEqual(sold(session(broker, ledger, DAYS[1], feed)[0]), 300)
        ledger.apply({"qty": 600, "price": 100.0, "charges": 0.0, "cash_delta": 60000.0, "ticker": "T", "bucket": "LargeCap", "side": "SELL",
                      "date": DAYS[1]}, "X")
        ledger.close_session()
        fs, warnings, _ = session(broker, ledger, DAYS[2], feed)
        self.assertEqual((sold(fs), warnings, broker.open_orders(), ledger.held("T")), (100, [], [], 0))

    def test_a_remainder_ahead_of_a_due_plain_order_fills_first_and_the_plain_order_is_dropped(self):
        """B's remainder sits ahead of A (same ticker and side, due DAYS[2]) in the queue: the remainder fills on DAYS[2], and A, which
        can no longer fill (this session already filled the pair, and the last-fill rule then holds), is dropped."""
        feed = make_feed({"T": DAYS}, volume={"T": 1000})
        ledger, broker = Ledger(CAPITAL, paise=False), Broker(7, self.cap(0.3))
        broker.submit(DAYS[0], DAYS[1], [Order("T", "LargeCap", "BUY", 400, "B")])
        broker.submit(DAYS[0], DAYS[2], [Order("T", "LargeCap", "BUY", 100, "A")])
        session(broker, ledger, DAYS[1], feed)
        self.assertEqual([o.reason for o in broker.open_orders()], ["B", "A"])
        bought = [[(f["qty"], ledger.reasons[ledger.fills.index(f)]) for f in session(broker, ledger, day, feed)[0]] for day in DAYS[2:4]]
        self.assertEqual(bought, [[(100, "B")], []])
        self.assertEqual(broker.open_orders(), [])

    def test_circuit_lock_waits_whole_without_a_cap_warning(self):
        frame = bars("T", DAYS, 100.0)
        frame.loc[1, ["Open", "High", "Low", "Close"]] = 120.0  # flat at +20%: an upper lock
        feed = Feed(PitData({"T": frame}, bars("^NSEI", DAYS, 10000.0), {"LargeCap": ["T"]}))
        ledger = Ledger(CAPITAL, paise=False)
        broker = Broker(7, Models(COSTS, circuit=CircuitLock({"LargeCap": 20}, lambda t: None)))
        broker.submit(DAYS[0], DAYS[1], [Order("T", "LargeCap", "BUY", 50, "B")])
        self.assertEqual(session(broker, ledger, DAYS[1], feed)[:2], ([], ["CIRCUIT_LOCK:T"]))
        self.assertEqual(broker.open_orders(), [Order("T", "LargeCap", "BUY", 50, "B")])
        fs, warnings, _ = session(broker, ledger, DAYS[2], feed)
        self.assertEqual(([f["qty"] for f in fs], warnings), ([50], []))


class Slippage(unittest.TestCase):
    def test_size_slippage_uses_adv_from_sessions_before_the_fill(self):
        """ADV for the square-root slippage is the mean Close x Volume of the 20 sessions before the fill: the session's own bar (here a
        huge volume) is not known at its open."""
        volume = list(range(1000, 1025)) + [10**9] * 15
        feed = make_feed({"T": DAYS}, close={"T": 100.0}, volume={"T": volume})
        slip = SqrtSlippage(COSTS, {"LargeCap": 40})
        ledger, broker = Ledger(CAPITAL, paise=False), Broker(7, Models(COSTS, slippage=slip))
        broker.submit(DAYS[24], DAYS[25], [Order("T", "LargeCap", "BUY", 100, "B")])
        fs, _, _ = session(broker, ledger, DAYS[25], feed)
        adv = float(np.mean([100.0 * v for v in volume[5:25]]))
        self.assertEqual(fs[0]["price"], round(100.0 * (1 + slip.bps("LargeCap", 100.0 * 100, adv)), 4))
        self.assertNotEqual(fs[0]["price"], round(100.0 * (1 + slip.bps("LargeCap", 100.0 * 100, feed.adv_value("T", DAYS[26]))), 4))

    def test_a_model_that_needs_no_adv_reads_only_the_open(self):
        """A model with needs_adv False (here the fixed bps) does not make the broker compute ADV (speed): the fill is the
        models-off fill."""
        class FixedBps:
            needs_adv = False

            def bps(self, bucket, order_value, adv_value):
                return costs.slippage(COSTS, bucket, 1.0)

        feed = make_feed({"T": DAYS})
        fixed, off = Broker(7, Models(COSTS, slippage=FixedBps())), Broker(7, OFF)
        for broker in (fixed, off):
            broker.submit(DAYS[0], DAYS[1], [Order("T", "LargeCap", "BUY", 100, "B")])
        got = session(fixed, Ledger(CAPITAL, paise=False), DAYS[1], OpenOnly(feed))
        self.assertEqual(got, session(off, Ledger(CAPITAL, paise=False), DAYS[1], feed))
        self.assertEqual(len(got[0]), 1)


    def test_a_slippage_model_that_does_not_say_gets_the_adv(self):
        """A model without needs_adv is treated as needing ADV: it is given the feed's ADV, not NaN."""
        class Undeclared:
            def __init__(self):
                self.seen = []

            def bps(self, bucket, order_value, adv_value):
                self.seen.append(adv_value)
                return 0.0

        feed, slip = make_feed({"T": DAYS}), Undeclared()
        broker = Broker(7, Models(COSTS, slippage=slip))
        broker.submit(DAYS[24], DAYS[25], [Order("T", "LargeCap", "BUY", 10, "B")])
        session(broker, Ledger(CAPITAL, paise=False), DAYS[25], feed)
        self.assertEqual(slip.seen, [feed.adv_value("T", DAYS[25])])
        self.assertFalse(np.isnan(slip.seen[0]))


if __name__ == "__main__":
    unittest.main()
