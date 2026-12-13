"""The day loop: in compat it equals the old engine (backtest/replay.py simulate) exactly, in the static and the point-in-time
universe, with dividends and a vanished name; plus determinism, the look-ahead canary, the accounting invariants and the
delisting grace, ported to the new loop."""

import copy
import unittest
from collections import Counter

import pandas as pd

from app.market.tradingcal import Calendar
from app.risk import shadow
from app.strategy.live_rules import LiveRules
from backtest import dividends, pit, replay
from backtest.engine import clock, loop
from backtest.engine.broker import Broker
from backtest.engine.execution import Models
from backtest.engine.feed import Feed
from backtest.engine.ledger import FILL_COLS, Ledger
from backtest.targets import Targets
from tests.backtest.engine.test_live_rules import Membership
from tests.backtest.test_replay import CAPITAL, Replay
from tests.backtest.test_targets import BUCKETS

END = object()  # run to self.end (None runs to the data's last session)


def strip(sigs: list[dict]) -> list[dict]:
    return [{k: v for k, v in s.items() if k != "generatedAt"} for s in sigs]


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


class Engine(Replay):
    """Replay's synthetic world driven through the new loop with compat components."""

    def new(self, data: pit.PitData | None = None, *, single_path: bool = False, end=END, divs=None, haircut: float = 0.0,
            grace: int = 0, restart_after: int | None = None, keep_signals: bool = False) -> tuple[loop.Result, Ledger]:
        data = data or self.data
        feed, cal = Feed.from_pit(data), Calendar(self.risk["paths"]["calendar"])
        ledger = Ledger(CAPITAL, paise=False)
        broker = Broker(shadow.carry_over_days(self.risk), Models(self.risk["costs"]))
        strategy = LiveRules(self.risk, self.cfg, restart_after, single_path)
        sessions = clock.sessions(cal, feed, self.start, self.end if end is END else end, compat=True)
        r = loop.run(feed, strategy, broker, ledger, sessions, divs, replay.no_surveillance, cal, delist_grace=grace, haircut=haircut,
                     keep_signals=keep_signals)
        return r, ledger

    def assert_same(self, old: replay.Result, new: loop.Result, ledger: Ledger) -> None:
        pd.testing.assert_frame_equal(new.nav, old.nav)
        pd.testing.assert_frame_equal(new.fills, old.fills)
        self.assertEqual(new.reasons, old.reasons)
        self.assertEqual(ledger.cash, old.nav.cash.iloc[-1])  # final cash: the ledger's, and the NAV row both engines recorded
        self.assertEqual(new.warnings, old.warnings)
        self.assertEqual(new.dividends, old.dividends)
        self.assertEqual(new.delisted, old.vanished)
        self.assertEqual(new.restarts, old.restarts)
        self.assertEqual(strip(new.signals), strip(old.signals))


class Golden(Engine):
    def test_new_engine_in_compat_equals_old_replay(self):
        """Static (today's names) universe: compat is single_path=False, the old Targets' per-bucket window."""
        self.assertEqual(pd.Timestamp(self.end).weekday(), 4)  # the run ends on a complete week
        old = self.sim(keep_signals=True)
        new, ledger = self.new(keep_signals=True)
        self.assert_same(old, new, ledger)
        self.assertGreater(len(old.fills), 10)  # not vacuous: it trades, sells and buys, in more than one regime or rung
        self.assertEqual(set(old.fills.side), {"BUY", "SELL"})
        self.assertGreaterEqual(len({s["regime"]["active"] for s in new.signals}), 2)  # at least two distinct active regimes
        self.assertEqual(len(new.signals), len(new.nav))

    def test_point_in_time_compat_equals_old_replay(self):
        """Point-in-time universe (a static Membership through add_pit): the old engine already used the single path there."""
        moved = pit.PitData(self.data.series, self.data.index, self.data.buckets)
        moved.add_pit({}, Membership(BUCKETS))
        old = self.sim(data=moved, targets=Targets(moved, self.cfg), keep_signals=True)
        new, ledger = self.new(moved, single_path=True, keep_signals=True)
        self.assert_same(old, new, ledger)
        self.assertGreater(len(old.fills), 10)

    def test_point_in_time_with_changing_membership_equals_old_replay(self):
        """A membership that changes mid-run: L4 enters LargeCap and S5 leaves SmallCap on CHANGE. Both engines read it per session."""
        moved = pit.PitData(self.data.series, self.data.index, self.data.buckets)
        moved.add_pit({}, Changing(BUCKETS, self.days[480]))
        old = self.sim(data=moved, targets=Targets(moved, self.cfg), keep_signals=True)
        new, ledger = self.new(moved, single_path=True, keep_signals=True)
        self.assert_same(old, new, ledger)
        static = pit.PitData(self.data.series, self.data.index, self.data.buckets)
        static.add_pit({}, Membership(BUCKETS))
        same, _ = self.new(static, single_path=True)
        self.assertFalse(new.fills.equals(same.fills))  # not vacuous: the changes reach the trades
        self.assertGreater(len(old.fills), 10)

    def test_compat_equals_old_replay_with_dividends_and_a_vanished_name(self):
        base = self.sim()
        buys, sells = base.fills[base.fills.side == "BUY"], base.fills[base.fills.side == "SELL"]
        for f in buys.itertuples():  # a name held for a week: its series is cut two sessions after the buy
            i = self.days.index(f.trade_date)
            if i + 6 < self.days.index(self.end) and not ((sells.ticker == f.ticker) & (sells.trade_date <= self.days[i + 6])).any():
                gone, last = f.ticker, self.days[i + 2]
                break
        else:
            self.fail("no buy that is held for a week in the synthetic run")
        series = copy.deepcopy(self.data.series)
        series[gone] = series[gone][series[gone].Date <= last].reset_index(drop=True)
        cut = pit.PitData(series, self.data.index.copy(), self.data.buckets)
        cut_run = self.sim(data=cut, targets=Targets(cut, self.cfg))
        b = cut_run.fills[(cut_run.fills.side == "BUY") & (cut_run.fills.ticker != gone)].iloc[0]  # a dividend on another held name
        i = self.days.index(b.trade_date)
        sold = cut_run.fills[(cut_run.fills.ticker == b.ticker) & (cut_run.fills.side == "SELL")]
        ex = next(d for d in self.days[i + 1:i + 4] if not (sold.trade_date <= d).any())
        divs = dividends.Dividends(pd.DataFrame({"Ticker": [b.ticker], "ExDate": [ex], "Amount": [5.0]}))
        old = self.sim(data=cut, targets=Targets(cut, self.cfg), dividends=divs, vanish_haircut=0.3, keep_signals=True)
        new, ledger = self.new(cut, divs=divs, haircut=0.3, keep_signals=True)
        self.assert_same(old, new, ledger)
        self.assertEqual([d["ticker"] for d in new.dividends], [b.ticker])
        self.assertEqual([v["ticker"] for v in new.delisted], [gone])
        self.assertEqual(new.delisted[0]["trade_date"], self.days[self.days.index(last) + 1])  # compat: no grace

    def test_owner_restart_equals_old_replay(self):
        self.risk["ladder"]["levels"] = [{"drawdownPct": d, "maxInvestedPct": m} for d, m in ((0.004, 0.75), (0.008, 0.5), (0.012, 0.25), (0.016, 0.0))]
        end = self.days[850]
        self.assertEqual(pd.Timestamp(end).weekday(), 4)  # the run ends on a complete week
        old = self.sim(keep_signals=True, restart_after=20, end=end)
        new, ledger = self.new(restart_after=20, end=end, keep_signals=True)
        self.assert_same(old, new, ledger)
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
        """Compat (grace 0): a mid-holding gap is neither written off nor flagged, as the old engine."""
        base, _ = self.new()
        stale, i = self.held_buy(base, 10)
        gap = self.without(stale, lambda d: d != self.days[i + 3])
        r, _ = self.new(gap, grace=0)
        self.assertEqual(r.delisted, [])
        self.assertFalse([w for w in r.warnings if w.startswith("DELIST_GRACE")])
        self.assert_same(self.sim(data=gap, targets=Targets(gap, self.cfg)), r, self.new(gap, grace=0)[1])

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
        r = loop.run(feed, strategy, Broker(5, Models(self.risk["costs"])), ledger, sessions, None, replay.no_surveillance, cal,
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
                     replay.no_surveillance, cal)
        self.assertEqual(len(r.fills), 0)
        self.assertEqual(list(r.fills.columns), FILL_COLS)


if __name__ == "__main__":
    unittest.main()
