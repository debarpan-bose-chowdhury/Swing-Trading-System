"""live_rules: every expectation of tests/backtest/test_targets.py through LiveRules.targets (compat window), the single
selection path, and a session-by-session run that equals the old replay day for day (with and without the owner's restart)."""

import copy
import unittest
from datetime import date
from types import SimpleNamespace

import numpy as np
import pandas as pd

from app.analyst import regime
from app.market.tradingcal import Calendar, rebalance_dates
from app.risk import common as risk_common
from app.risk import nav, shadow
from app.strategy.live_rules import LiveRules
from backtest import fills as fillmod
from backtest import pit, replay
from backtest.engine.feed import Feed
from backtest.targets import Targets
from tests.backtest.test_replay import CAPITAL, RISK_CFG, Replay
from tests.backtest.test_targets import BUCKETS, World


def view_at(feed: Feed, cal: Calendar, asof: str, book: pd.DataFrame | None = None, cash: float = 0.0) -> SimpleNamespace:
    """Feed.at(asof) for the data parts plus a fake broker: the given book and cash, no open orders, the calendar's weekly
    rebalance flag and the 'proxy off' surveillance dict."""
    a, d = feed.at(asof), date.fromisoformat(asof)
    book = fillmod.Book(0.0).frame() if book is None else book
    return SimpleNamespace(asof=asof, store=a.store, members=a.members, panels=a.panels, bench_close=a.bench_close, index_closes=a.index_closes,
                           book=lambda: book, cash=cash, open_orders=list, cal=cal, rebalance=cal.live_rebalance_date(d) == d,
                           surveillance=replay.no_surveillance(asof))


class Membership:
    """A point-in-time membership that always answers the static buckets (PitData.add_pit's interface)."""

    def __init__(self, buckets: dict[str, list[str]]):
        self.names, self._sets = list(buckets), {b: set(s) for b, s in buckets.items()}

    def at(self, _asof: str) -> dict[str, set]:
        return self._sets

    def hash_bytes(self) -> bytes:
        return b"static"


class TargetsCase(World):
    def setUp(self):
        super().setUp()
        self.feed, self.cal, self.risk = Feed.from_pit(self.data), Calendar(self.cfg["paths"]["calendar"]), copy.deepcopy(RISK_CFG)
        self.assertEqual(self.risk["buckets"], list(BUCKETS))

    def rules(self, single_path: bool = False) -> LiveRules:
        return LiveRules(self.risk, self.cfg, None, single_path)

    def at(self, d: str, feed: Feed | None = None) -> SimpleNamespace:
        return view_at(feed or self.feed, self.cal, d)

    def dates(self, data: pit.PitData | None = None) -> list[str]:
        """The weekly rows of the regime history (last Monday-Friday index date of each ISO week) whose week is over by the
        calendar: the data's last, unfinished week (it ends on a Thursday) is not a rebalance date."""
        days = rebalance_dates(pd.DatetimeIndex((data or self.data).index.Date))
        return [d.date().isoformat() for d in days if self.cal.live_rebalance_date(d.date()) == d.date()]

    def full_history(self) -> pd.DataFrame:
        close = pd.Series(self.data.index.Close.to_numpy(float), index=pd.DatetimeIndex(self.data.index.Date))
        return regime.regime_history(close, self.cfg["regime"]["persistenceWeeks"], regime.windows_of(self.cfg), **regime.shape_of(self.cfg))


class ParityTests(TargetsCase):
    def test_every_rebalance_date_matches_the_live_replay(self):
        lr = self.rules()
        regimes, picked = set(), 0
        for d in [d for d in self.dates() if d >= self.days[260]]:
            mine, live = lr.targets(self.at(d)), self.live(d)
            self.assertEqual(self.view(mine), self.view(live), d)
            regimes.add(mine["regime"]["active"])
            picked += sum(len(e["selected"]) for e in mine["buckets"].values())
        self.assertGreaterEqual(regimes, {"BULL", "BEAR"}, regimes)  # the world exercises more than one regime
        self.assertGreater(picked, 50)

    def test_parity_holds_with_tuned_windows_and_strategy(self):
        self.cfg["regime"].update(smaFast=30, smaSlow=120, momentumDays=40, minRows=200)
        self.cfg["strategies"]["BULL"]["LargeCap"].update(top_n=3, lookback=60)
        self.cfg["selector"]["liquidity"]["minAdvCr"] = 0.5
        lr = self.rules()
        for d in [d for d in self.dates() if d >= self.days[250]][::3]:
            self.assertEqual(self.view(lr.targets(self.at(d))), self.view(self.live(d)), d)

    def test_bear_composite_ranking_matches(self):
        lr = self.rules()
        bears = [d for d in self.dates() if d >= self.days[210] and lr.targets(self.at(d))["regime"]["active"] == "BEAR"]
        self.assertTrue(bears)
        for d in bears[::4]:
            self.assertEqual(self.view(lr.targets(self.at(d))), self.view(self.live(d)), d)


class BehaviourTests(TargetsCase):
    def test_regimes_are_causal_and_sliced_by_date(self):
        lr, h, dates = self.rules(), self.full_history(), self.dates()
        active = list(h.active_regime)
        self.assertEqual(list(h.date[:-1]), dates)
        self.assertEqual(date.fromisoformat(self.days[-1]).weekday(), 3)  # the data ends on a Thursday: its week is not over
        cur, hist = lr.regimes(self.at(self.days[-1]))
        self.assertEqual(hist, active[:-1])  # live has no row for an unfinished week (Targets on the whole index had one)
        self.assertEqual(lr.regimes(self.at(dates[-1]))[1], active[:-1])
        d = dates[100]
        cur, hist = lr.regimes(self.at(d))
        self.assertEqual(hist, active[:101])
        self.assertEqual(cur, {"raw": h.raw_regime.iloc[100], "active": h.active_regime.iloc[100]})
        self.assertEqual(cur["active"], hist[-1])
        wednesday = self.days[self.days.index(d) + 3]
        self.assertEqual(date.fromisoformat(wednesday).weekday(), 2)
        self.assertEqual(lr.regimes(self.at(wednesday)), lr.regimes(self.at(d)))  # mid-week: the row of the week before
        self.assertEqual(lr.regimes(self.at(self.days[self.days.index(d) + 4]))[1], active[:101])  # same week, cached
        self.assertEqual(lr.regimes(self.at(dates[101]))[1], active[:102])  # its week end adds the row
        self.assertEqual(lr.regimes(self.at("1999-01-01")), ({"raw": "Unknown", "active": "Unknown"}, []))

    def test_no_targets_for_a_date_that_is_not_a_rebalance_date(self):
        lr = self.rules()
        self.assertIsNone(lr.targets(self.at("1999-01-04")))
        d = self.dates()[150]
        self.assertIsNone(lr.targets(self.at(self.days[self.days.index(d) + 2])))  # a Tuesday
        self.assertIsNotNone(lr.targets(self.at(d)))

    def test_future_prices_cannot_change_a_past_selection(self):
        d = self.dates()[120]
        before = self.rules().targets(self.at(d))
        self.assertTrue(any(e["selected"] for e in before["buckets"].values()))
        poisoned = copy.deepcopy(self.data.series)
        for df in poisoned.values():
            df.loc[df.Date > d, ["AdjClose", "Close"]] *= 50
        index = self.data.index.copy()
        index.loc[index.Date > d, "Close"] *= 0.1
        after = self.rules().targets(self.at(d, Feed.from_pit(pit.PitData(poisoned, index, self.data.buckets))))
        self.assertEqual(before, after)

    def test_unknown_regime_selects_nothing(self):
        lr = self.rules()
        early = next(d for d in self.dates() if d >= self.days[210] and lr.targets(self.at(d))["regime"]["active"] == "Unknown")
        self.assertTrue(all(e["selected"] == [] for e in lr.targets(self.at(early))["buckets"].values()))

    def test_too_short_index_is_refused(self):
        short = pit.PitData(self.data.series, self.data.index.iloc[:50].reset_index(drop=True), self.data.buckets)
        d = self.dates(short)[5]
        with self.assertRaises(ValueError):
            self.rules().targets(self.at(d, Feed.from_pit(short)))


class SelectionPathTests(TargetsCase):
    def test_compat_window_equals_todays_targets_on_every_rebalance_date(self):
        """single_path=False is today's Targets.build exactly, also where a bucket's own dates differ from the index's."""
        lr = self.rules()
        found = next(d for d in self.dates() if d >= self.days[300] and lr.targets(self.at(d))["buckets"]["SmallCap"]["selected"])
        i = self.days.index(found)
        gaps = set(self.days[i - 170:i - 1:6])  # 28 sessions no SmallCap name traded, inside the selection window before `found`
        series = {k: (df[~df.Date.isin(gaps)].reset_index(drop=True) if k in BUCKETS["SmallCap"] else df) for k, df in self.data.series.items()}
        data = pit.PitData(series, self.data.index, self.data.buckets)
        feed, old = Feed.from_pit(data), Targets(data, self.cfg)
        compat, single = self.rules(single_path=False), self.rules(single_path=True)
        differs = 0
        for d in [d for d in self.dates() if d >= self.days[210]]:
            mine = compat.targets(self.at(d, feed))
            self.assertEqual(mine, old.build(d), d)
            differs += mine != single.targets(self.at(d, feed))
        self.assertGreater(differs, 0)  # the two windows really differ in this world: the index's last rows hold too few SmallCap rows
        self.assertEqual(single.targets(self.at(found, feed))["buckets"]["SmallCap"]["selected"], [])
        self.assertTrue(compat.targets(self.at(found, feed))["buckets"]["SmallCap"]["selected"])

    def test_single_path_uses_the_same_window_in_static_and_pit_modes(self):
        moved = pit.PitData(self.data.series, self.data.index, self.data.buckets)
        moved.add_pit({}, Membership(BUCKETS))
        self.assertIsNotNone(moved.membership)
        static, pitmode, moved_feed = self.rules(single_path=True), self.rules(single_path=True), Feed.from_pit(moved)
        picked = 0
        for d in [d for d in self.dates() if d >= self.days[210]]:
            a, b = static.targets(self.at(d)), pitmode.targets(self.at(d, moved_feed))
            self.assertEqual({k: e["selected"] for k, e in a["buckets"].items()}, {k: e["selected"] for k, e in b["buckets"].items()}, d)
            self.assertEqual(a, b, d)
            picked += sum(len(e["selected"]) for e in a["buckets"].values())
        self.assertGreater(picked, 50)

    def test_window_equals_the_reference_slices(self):
        """_window's tail-only dropna gives exactly the frames of the plain expressions, also when the tail is too sparse (the
        search widens) and when the bucket has fewer kept rows than the window (the whole panel)."""
        rng = np.random.default_rng(3)
        dates = pd.DatetimeIndex(pd.bdate_range("2020-01-01", periods=300), name="Date")
        adj = pd.DataFrame(rng.normal(100, 5, (300, 5)), index=dates, columns=pd.Index(["A", "B", "C", "D", "E"], name="Ticker"))
        value = adj * 1e6
        adj.loc[adj.index[40:290], ["A", "B"]] = np.nan  # A and B trade only at the start and in the last 10 rows
        adj.loc[adj.index[::7], "A"] = np.nan
        lr = self.rules()
        cases = [(["A", "B", "Z"], 25), (["A", "B"], 49), (["A"], 80), (["C", "D", "A"], 25), (["B"], 300)]
        for names, rows in cases:
            lr.rows = rows
            cols = sorted(c for c in names if c in adj.columns)
            for single, ref in ((False, adj[cols].dropna(how="all").iloc[-rows:]), (True, adj.iloc[-rows:][cols].dropna(how="all"))):
                lr.single_path = single
                a, v = lr._window(adj, value, names)
                pd.testing.assert_frame_equal(a, ref, obj=f"{names} {rows} {single}")
                pd.testing.assert_frame_equal(v, value[cols].loc[ref.index], obj=f"{names} {rows} {single}")
        lr.rows, lr.single_path = 25, False
        self.assertEqual(len(lr._window(adj, value, ["A", "B"])[0]), 25)  # 10 tail rows and 15 from the start: the search widened


class Sessions(Replay):
    """LiveRules driven one session at a time by a fake broker (the old fills.execute) equals replay.simulate day for day."""

    def run_rules(self, restart_after: int | None = None, end: str | None = None) -> tuple[LiveRules, dict]:
        lr = LiveRules(self.risk, self.cfg, restart_after, single_path=False)
        feed, cal, data = Feed.from_pit(self.data), Calendar(self.risk["paths"]["calendar"]), self.data
        book, queue, carry = fillmod.Book(CAPITAL), [], shadow.carry_over_days(self.risk)
        out = {"nav": [], "signals": [], "decisions": []}
        for asof in [d for d in self.days if self.start <= d <= (end or self.end)]:
            fillmod.vanish(book, asof, lambda t, a=asof: (data.last_date(t) or a) < a, data.last_close, 0.0)
            queue = [s for s in queue if (date.fromisoformat(asof) - date.fromisoformat(s["asOf"])).days <= carry]
            _, _, cash = fillmod.execute(book, self.risk["costs"], asof, queue, lambda t, a=asof: data.open_price(t, a), carry)
            dec = lr.on_session(view_at(feed, cal, asof, book.frame(), cash))
            actions = [{"ticker": o.ticker, "bucket": o.bucket, "side": o.side, "qty": o.qty, "reason": o.reason} for o in dec.orders]
            queue.append({"asOf": asof, "executionDate": cal.execution_date(date.fromisoformat(asof)).isoformat(), "actions": actions})
            out["nav"].append(dec.nav_row)
            out["signals"].append(dec.signal)
            out["decisions"].append(dec)
        out["nav"], out["fills"], out["reasons"] = pd.DataFrame(out["nav"], columns=nav.NAV_COLS), pd.DataFrame(book.fills), book.reasons
        return lr, out

    def assert_same(self, old: replay.Result, lr: LiveRules, new: dict) -> None:
        pd.testing.assert_frame_equal(new["nav"], old.nav)
        pd.testing.assert_frame_equal(new["fills"], old.fills)
        self.assertEqual(new["reasons"], old.reasons)
        strip = lambda sigs: [{k: v for k, v in s.items() if k != "generatedAt"} for s in sigs]
        self.assertEqual(strip(new["signals"]), strip(old.signals))
        self.assertEqual(lr.restarts, old.restarts)
        for dec, sig in zip(new["decisions"], new["signals"], strict=True):
            self.assertEqual(dec.warnings, sig["warnings"])
            self.assertEqual([(o.ticker, o.bucket, o.side, o.qty, o.reason, o.priority) for o in dec.orders],
                             [(a["ticker"], a["bucket"], a["side"], a["qty"], a["reason"], a["priority"]) for a in sig["actions"]])
        self.assertEqual(lr.nav_rows, [d.nav_row for d in new["decisions"]])  # the strategy keeps the NAV history it returned

    def test_sessions_equal_the_old_replay(self):
        old = self.sim(keep_signals=True)
        lr, new = self.run_rules()
        self.assert_same(old, lr, new)
        self.assertGreater(len(old.fills), 10)  # not vacuous: it trades, sells and buys
        self.assertEqual(set(old.fills.side), {"BUY", "SELL"})
        self.assertTrue(any(s["weekly"]["included"] for s in new["signals"]))
        self.assertGreaterEqual(len({s["ladder"]["rung"] for s in new["signals"]}) + len({s["regime"]["active"] for s in new["signals"]}), 3)

    def test_restart_counts_the_sessions_it_has_seen(self):
        self.risk["ladder"]["levels"] = [{"drawdownPct": d, "maxInvestedPct": m} for d, m in ((0.004, 0.75), (0.008, 0.5), (0.012, 0.25), (0.016, 0.0))]
        risk_common.validate(self.risk, "run")
        end = self.days[850]
        old = self.sim(keep_signals=True, restart_after=20, end=end)
        lr, new = self.run_rules(restart_after=20, end=end)
        self.assert_same(old, lr, new)
        locked = [s["asOf"] for s in new["signals"] if s["ladder"]["flatLocked"]]
        self.assertTrue(locked and lr.restarts, "the tightened ladder must flat-lock and restart in this world")
        self.assertGreaterEqual(self.days.index(lr.restarts[0]) - self.days.index(locked[0]), 20)


if __name__ == "__main__":
    unittest.main()
