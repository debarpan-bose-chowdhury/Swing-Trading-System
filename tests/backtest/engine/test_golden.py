"""The day loop: in compat it equals the old engine (backtest/replay.py, removed after the parity run on Beast) exactly, in the static
and the point-in-time universe, with dividends and a vanished name, against that engine's output stored in golden.json; plus
determinism, the look-ahead canary, the accounting invariants and the delisting grace, ported to the new loop.

golden.json was written once by the old engine (commit 80f3d02), before it was deleted: per case its NAV rows and fills (as frames
with their dtypes), reasons, warnings, dividends, write-offs, restarts and, per session, a SHA-256 of the signal's canonical JSON."""

import copy
import hashlib
import json
import unittest
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

from app.market.tradingcal import Calendar
from backtest import dividends, pit, surv_proxy
from backtest.engine import clock, loop
from backtest.engine.broker import Broker
from backtest.engine.execution import Models
from backtest.engine.feed import Feed
from backtest.engine.ledger import FILL_COLS, Ledger
from tests.backtest.helpers import BUCKETS, CAPITAL, Engine, Membership

GOLDEN = json.loads((Path(__file__).parent / "golden.json").read_text(encoding="utf-8"))["cases"]  # read before the cwd changes


def strip(sigs: list[dict]) -> list[dict]:
    return [{k: v for k, v in s.items() if k != "generatedAt"} for s in sigs]


def digest(x) -> str:
    """SHA-256 of x's canonical JSON (sorted keys, numpy scalars as Python), as golden.json stores each signal."""
    text = json.dumps(x, sort_keys=True, separators=(",", ":"), default=lambda o: o.item() if isinstance(o, np.generic) else str(o))
    return hashlib.sha256(text.encode()).hexdigest()


def stored(f: dict) -> pd.DataFrame:
    """A frame as golden.json holds it (columns, dtypes, rows)."""
    if not f["rows"]:
        return pd.DataFrame({c: pd.Series(dtype=t) for c, t in f["dtypes"].items()})
    return pd.DataFrame(f["rows"], columns=f["columns"]).astype(f["dtypes"])


def plain(x):
    """JSON types, as golden.json stores the dividends and write-offs."""
    return json.loads(json.dumps(x, default=lambda o: o.item() if isinstance(o, np.generic) else str(o)))


class Changing:
    """A point-in-time membership (PitData.add_pit's interface) in which L4 joins LargeCap and S5 leaves SmallCap on `change`."""

    def __init__(self, buckets: dict[str, list[str]], change: str):
        self.names, self.change = list(buckets), change
        full = {b: set(s) for b, s in buckets.items()}
        self.before = full | {"LargeCap": full["LargeCap"] - {"L4"}}
        self.after = full | {"SmallCap": full["SmallCap"] - {"S5"}}

    def at(self, asof: str) -> dict[str, set]:
        return self.before if asof < self.change else self.after

    def hash_bytes(self) -> bytes:
        return b"changing"


def assert_same(t: unittest.TestCase, case: str, new: loop.Result, ledger: Ledger) -> None:
    """The new run equals the old engine's stored run `case` (the old assert_same's checks, the same tolerances)."""
    old = GOLDEN[case]
    nav = stored(old["nav"])
    pd.testing.assert_frame_equal(new.nav, nav)
    pd.testing.assert_frame_equal(new.fills, stored(old["fills"]))
    t.assertEqual(new.reasons, old["reasons"])
    t.assertEqual(ledger.cash, nav.cash.iloc[-1])  # final cash: the ledger's, and the NAV row both engines recorded
    t.assertEqual(new.warnings, Counter(old["warnings"]))
    t.assertEqual(plain(new.dividends), old["dividends"])
    t.assertEqual(plain(new.delisted), old["vanished"])
    t.assertEqual(new.restarts, old["restarts"])
    if "signals" in old:
        t.assertEqual(len(new.signals), len(old["signals"]))
        for s, h in zip(strip(new.signals), old["signals"], strict=True):
            t.assertEqual(digest(s), h, s["asOf"])


class Golden(Engine):
    def test_new_engine_in_compat_equals_old_replay(self):
        """Static (today's names) universe: compat is single_path=False, the old Targets' per-bucket window."""
        self.assertEqual(pd.Timestamp(self.end).weekday(), 4)  # the run ends on a complete week
        new, ledger = self.new(keep_signals=True)
        assert_same(self, "static", new, ledger)
        self.assertGreater(len(new.fills), 10)  # not vacuous: it trades, sells and buys, in more than one regime or rung
        self.assertEqual(set(new.fills.side), {"BUY", "SELL"})
        self.assertGreaterEqual(len({s["regime"]["active"] for s in new.signals}), 2)  # at least two distinct active regimes
        self.assertEqual(len(new.signals), len(new.nav))

    def test_point_in_time_compat_equals_old_replay(self):
        """Point-in-time universe (a static Membership through add_pit): the old engine already used the single path there."""
        moved = pit.PitData(self.data.series, self.data.index, self.data.buckets)
        moved.add_pit({}, Membership(BUCKETS))
        new, ledger = self.new(moved, single_path=True, keep_signals=True)
        assert_same(self, "pitStatic", new, ledger)
        self.assertGreater(len(new.fills), 10)

    def test_point_in_time_with_changing_membership_equals_old_replay(self):
        """A membership that changes mid-run: L4 enters LargeCap and S5 leaves SmallCap on CHANGE. Both engines read it per session."""
        moved = pit.PitData(self.data.series, self.data.index, self.data.buckets)
        moved.add_pit({}, Changing(BUCKETS, self.days[480]))
        new, ledger = self.new(moved, single_path=True, keep_signals=True)
        assert_same(self, "pitChanging", new, ledger)
        static = pit.PitData(self.data.series, self.data.index, self.data.buckets)
        static.add_pit({}, Membership(BUCKETS))
        same, _ = self.new(static, single_path=True)
        self.assertFalse(new.fills.equals(same.fills))  # not vacuous: the changes reach the trades
        self.assertGreater(len(new.fills), 10)

    def test_compat_equals_old_replay_with_dividends_and_a_vanished_name(self):
        """A name held for a week has its series cut two sessions after its buy, and another held name pays a dividend; both picked
        on the old engine's runs when golden.json was written (its inputs)."""
        case = GOLDEN["dividendsVanish"]["inputs"]
        gone, last, (payer, ex, amount) = case["gone"], case["last"], case["dividend"]
        series = copy.deepcopy(self.data.series)
        series[gone] = series[gone][series[gone].Date <= last].reset_index(drop=True)
        cut = pit.PitData(series, self.data.index.copy(), self.data.buckets)
        divs = dividends.Dividends(pd.DataFrame({"Ticker": [payer], "ExDate": [ex], "Amount": [amount]}))
        new, ledger = self.new(cut, divs=divs, haircut=case["haircut"], keep_signals=True)
        assert_same(self, "dividendsVanish", new, ledger)
        self.assertEqual([d["ticker"] for d in new.dividends], [payer])
        self.assertEqual([v["ticker"] for v in new.delisted], [gone])
        self.assertEqual(new.delisted[0]["trade_date"], self.days[self.days.index(last) + 1])  # compat: no grace

    def test_owner_restart_equals_old_replay(self):
        self.risk["ladder"]["levels"] = [{"drawdownPct": d, "maxInvestedPct": m} for d, m in ((0.004, 0.75), (0.008, 0.5), (0.012, 0.25), (0.016, 0.0))]
        end = self.days[850]
        self.assertEqual(pd.Timestamp(end).weekday(), 4)  # the run ends on a complete week
        new, ledger = self.new(restart_after=20, end=end, keep_signals=True)
        assert_same(self, "ownerRestart", new, ledger)
        self.assertTrue(new.restarts)


class Invariants(Engine):
    def test_accounting_holds_every_day(self):
        r, ledger = self.new()
        n = r.nav
        self.assertEqual(len(n), self.days.index(self.end) - self.days.index(self.start) + 1)
        self.assertTrue((n.cash >= 0).all())
        self.assertTrue(((n.positions_value + n.cash - n.nav).abs() <= 0.011).all())
        f = r.fills
        sign = f.side.map({"BUY": -1.0, "SELL": 1.0})
        cash = CAPITAL + (sign * f.qty * f.price).sum() - f.charges.sum()
        self.assertAlmostEqual(cash, n.cash.iloc[-1], delta=1.0)  # only the daily 2-decimal rounding and 4-decimal prices differ
        self.assertAlmostEqual(cash, ledger.cash, delta=1.0)
        held = f.assign(q=f.qty * (f.side == "BUY").map({True: 1, False: -1})).groupby("ticker").q.sum()
        self.assertTrue((held >= 0).all())
        book = ledger.book().set_index("ticker").qty
        self.assertEqual(held[held > 0].sort_index().to_dict(), book.sort_index().to_dict())  # the fills rebuild the open book

    def test_runs_are_deterministic(self):
        (a, _), (b, _) = self.new(keep_signals=True), self.new(keep_signals=True)
        pd.testing.assert_frame_equal(a.nav, b.nav)
        pd.testing.assert_frame_equal(a.fills, b.fills)
        self.assertEqual(a.reasons, b.reasons)
        self.assertEqual(a.warnings, b.warnings)
        self.assertEqual(strip(a.signals), strip(b.signals))


class LookAheadCanary(Engine):
    def test_poisoning_data_after_day_t_leaves_everything_up_to_t_unchanged(self):
        t = self.days[480]
        self.assertEqual(pd.Timestamp(t).weekday(), 4)  # the run ends on a complete week
        clean, _ = self.new(end=t, keep_signals=True)
        full, _ = self.new(end=None, keep_signals=True)
        poisoned = copy.deepcopy(self.data.series)
        for df in poisoned.values():
            late = df.Date > t
            df.loc[late, ["Open", "High", "Low", "Close", "AdjClose"]] *= 37.0
            df.loc[late, "Volume"] = 1
        index = self.data.index.copy()
        index.loc[index.Date > t, "Close"] *= 0.05
        hit, _ = self.new(pit.PitData(poisoned, index, self.data.buckets), end=t, keep_signals=True)
        pd.testing.assert_frame_equal(clean.nav, hit.nav)
        pd.testing.assert_frame_equal(clean.fills, hit.fills)
        self.assertEqual([s["actions"] for s in clean.signals], [s["actions"] for s in hit.signals])
        self.assertEqual(clean.nav.iloc[-1].to_dict(), full.nav[full.nav.date == t].iloc[0].to_dict())  # ending early changes nothing either
        self.assertGreater(len(clean.fills), 5)


class DelistGrace(Engine):
    """Review Focus 1: a held name without a bar (stale data, not a delisting) is held, valued at its last close and flagged."""

    def held_buy(self, run: loop.Result, sessions: int) -> tuple[str, int]:
        """(ticker, index in self.days of its buy) for the first buy held for `sessions` sessions in the run."""
        buys, sells = run.fills[run.fills.side == "BUY"], run.fills[run.fills.side == "SELL"]
        for f in buys.itertuples():
            i = self.days.index(f.trade_date)
            if i + sessions < self.days.index(self.end) and not ((sells.ticker == f.ticker) & (sells.trade_date <= self.days[i + sessions])).any():
                return f.ticker, i
        self.fail(f"no buy that is held for {sessions} sessions in the synthetic run")

    def without(self, ticker: str, keep) -> pit.PitData:
        series = copy.deepcopy(self.data.series)
        series[ticker] = series[ticker][keep(series[ticker].Date)].reset_index(drop=True)
        return pit.PitData(series, self.data.index.copy(), self.data.buckets)

    def assert_valued_at_last_close(self, r: loop.Result, ledger: Ledger, data: pit.PitData, day: str) -> None:
        row = r.nav.iloc[-1]
        self.assertEqual(row.date, day)
        closes = {t: float(df[df.Date <= day].Close.iloc[-1]) for t, df in data.series.items()}
        book = ledger.book()
        expected = sum(q * closes[t] for t, q in zip(book.ticker, book.qty, strict=True))
        self.assertAlmostEqual(row.positions_value, expected, delta=0.011)

    def test_a_one_bar_gap_mid_holding_is_held_at_its_last_close_and_flagged_that_session_only(self):
        base, _ = self.new(grace=5)
        stale, i = self.held_buy(base, 10)
        missing = self.days[i + 3]  # one bar missing mid-holding; the series resumes the next session
        gap = self.without(stale, lambda d: d != missing)
        self.assertTrue(gap.series[stale].Date.gt(missing).any())

        r, ledger = self.new(gap, grace=5, end=missing)
        self.assertEqual(r.delisted, [])
        self.assertNotIn("VANISH", r.reasons)
        held = ledger.book().set_index("ticker").qty
        self.assertIn(stale, held.index)
        self.assertEqual(r.warnings[f"DELIST_GRACE:{stale}"], 1)
        self.assert_valued_at_last_close(r, ledger, gap, missing)
        self.assertEqual(float(gap.series[stale][gap.series[stale].Date <= missing].Close.iloc[-1]),
                         float(gap.series[stale].set_index("Date").Close[self.days[i + 2]]))  # the last close is the day before the gap

        after, later = self.new(gap, grace=5, end=self.days[i + 4])  # the series resumes: the position is intact
        self.assertEqual(after.delisted, [])
        self.assertEqual(int(later.book().set_index("ticker").qty[stale]), int(held[stale]))
        self.assertEqual(after.warnings[f"DELIST_GRACE:{stale}"], 1)  # counted for the gap's session only

        full, _ = self.new(gap, grace=5)
        self.assertEqual(full.delisted, [])
        self.assertNotIn("VANISH", full.reasons)
        self.assertEqual(full.warnings[f"DELIST_GRACE:{stale}"], 1)

    def test_grace_zero_flags_no_gap(self):
        """Compat (grace 0): a mid-holding gap is neither written off nor flagged, as the old engine (golden.json's graceZeroGap)."""
        base, _ = self.new()
        stale, i = self.held_buy(base, 10)
        case = GOLDEN["graceZeroGap"]["inputs"]
        self.assertEqual((stale, self.days[i + 3]), (case["ticker"], case["missing"]))
        gap = self.without(stale, lambda d: d != self.days[i + 3])
        r, ledger = self.new(gap, grace=0)
        self.assertEqual(r.delisted, [])
        self.assertFalse([w for w in r.warnings if w.startswith("DELIST_GRACE")])
        assert_same(self, "graceZeroGap", r, ledger)

    def test_a_series_that_ends_is_held_in_grace_at_its_last_close_then_written_off(self):
        base, _ = self.new(grace=5)
        stale, i = self.held_buy(base, 10)
        last = self.days[i + 2]
        cut = self.without(stale, lambda d: d <= last)
        missing = self.days[i + 3]  # the first session without its bar

        r, ledger = self.new(cut, grace=5, end=missing)
        self.assertEqual(r.delisted, [])
        self.assertNotIn("VANISH", r.reasons)
        self.assertIn(stale, set(ledger.book().ticker))  # still held
        self.assertEqual(r.warnings[f"DELIST_GRACE:{stale}"], 1)
        self.assert_valued_at_last_close(r, ledger, cut, missing)  # the stale name at its last close (day `last`)

        # under compat (grace 0) the same session writes it off; with grace 5 the sixth session without a bar does
        compat, _ = self.new(cut, grace=0, end=missing)
        self.assertEqual([(v["ticker"], v["trade_date"]) for v in compat.delisted], [(stale, missing)])
        full, _ = self.new(cut, grace=5)
        self.assertEqual([(v["ticker"], v["trade_date"]) for v in full.delisted], [(stale, self.days[i + 8])])
        self.assertEqual(full.warnings[f"DELIST_GRACE:{stale}"], 5)


class Wiring(Engine):
    def test_a_strategy_without_a_signal_executes_on_the_next_session(self):
        """A minimal strategy (no signal, no restarts attribute): its orders fill at the next session's open."""
        from app.strategy.base import Decision, Order

        class BuyOnce:
            name, version = "buy_once", "1"

            def __init__(self):
                self.seen = []

            def on_session(self, view):
                self.seen.append((view.asof, view.cash, len(view.book()), list(view.open_orders()), view.rebalance))
                orders = [Order("L1", "LargeCap", "BUY", 10, "TEST")] if len(self.seen) == 1 else []
                return Decision(orders, {"date": view.asof, "cash": view.cash}, ["W"])

        feed, cal = Feed.from_pit(self.data), Calendar(self.risk["paths"]["calendar"])
        ledger, strategy = Ledger(CAPITAL, paise=True), BuyOnce()
        sessions = clock.sessions(cal, feed, self.start, self.days[405], compat=False)
        calls = []
        r = loop.run(feed, strategy, Broker(5, Models(self.risk["costs"])), ledger, sessions, None, surv_proxy.no_surveillance, cal,
                     progress=lambda *a: calls.append(a), keep_signals=True)
        self.assertEqual(list(r.fills.trade_date), [sessions[1]])
        self.assertEqual(r.reasons, ["TEST"])
        self.assertEqual(r.restarts, [])
        self.assertEqual(r.signals, [])
        self.assertEqual(r.warnings, Counter({"W": len(sessions)}))
        self.assertEqual(strategy.seen[0][3], [])
        self.assertEqual(strategy.seen[1][2], 1)  # the fill is in the book the strategy sees that session
        self.assertLess(strategy.seen[1][1], CAPITAL)
        self.assertEqual(calls[-1], (len(sessions), len(sessions), sessions[-1]))
        self.assertEqual(list(r.nav.date), sessions)

    def test_a_run_without_fills_keeps_the_fill_columns(self):
        class Idle:
            name, version = "idle", "1"

            def on_session(self, view):
                from app.strategy.base import Decision
                return Decision([], {"date": view.asof, "cash": view.cash}, [])

        feed, cal = Feed.from_pit(self.data), Calendar(self.risk["paths"]["calendar"])
        sessions = clock.sessions(cal, feed, self.start, self.days[403], compat=False)
        r = loop.run(feed, Idle(), Broker(5, Models(self.risk["costs"])), Ledger(CAPITAL, paise=True), sessions, None,
                     surv_proxy.no_surveillance, cal)
        self.assertEqual(len(r.fills), 0)
        self.assertEqual(list(r.fills.columns), FILL_COLS)


if __name__ == "__main__":
    unittest.main()
