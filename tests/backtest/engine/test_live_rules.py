"""live_rules: the app's own targets (`python -m app.analyst.signals --as-of`) through LiveRules.targets on every rebalance date of the
synthetic world, the compat and single selection paths, and a session-by-session run that equals the old engine's stored run
(tests/backtest/engine/golden.json) day for day, with and without the owner's restart."""

import copy
import hashlib
import json
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

from app.analyst import regime
from app.market.tradingcal import Calendar, rebalance_dates
from app.risk import common as risk_common
from app.strategy.live_rules import LiveRules
from backtest import pit, surv_proxy
from backtest.engine.feed import Feed
from backtest.engine.ledger import Ledger
from tests.backtest.engine.test_golden import assert_same
from tests.backtest.helpers import BUCKETS, RISK_CFG, Engine, Membership, World

HERE = Path(__file__).parent
OLD_TARGETS = json.loads((HERE / "old_core.json").read_text(encoding="utf-8"))["targets"]  # read before the cwd changes


def view_at(feed: Feed, cal: Calendar, asof: str, book: pd.DataFrame | None = None, cash: float = 0.0) -> SimpleNamespace:
    """Feed.at(asof) for the data parts plus a fake broker: the given book and cash, no open orders, the calendar's weekly
    rebalance flag and the 'proxy off' surveillance dict."""
    a, d = feed.at(asof), date.fromisoformat(asof)
    book = Ledger(0.0, paise=False).book() if book is None else book
    return SimpleNamespace(asof=asof, store=a.store, members=a.members, panels=a.panels, bench_close=a.bench_close, index_closes=a.index_closes,
                           book=lambda: book, cash=cash, open_orders=list, cal=cal, rebalance=cal.live_rebalance_date(d) == d,
                           surveillance=surv_proxy.no_surveillance(asof))


def digest(x) -> str:
    """SHA-256 of x's canonical JSON (sorted keys, numpy scalars as Python), as old_core.json stores the old targets."""
    text = json.dumps(x, sort_keys=True, separators=(",", ":"), default=lambda o: o.item() if isinstance(o, np.generic) else str(o))
    return hashlib.sha256(text.encode()).hexdigest()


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
        """single_path=False is the old engine's targets (backtest/targets.py Targets.build, stored as digests in old_core.json) exactly,
        also where a bucket's own dates differ from the index's."""
        lr = self.rules()
        found = next(d for d in self.dates() if d >= self.days[300] and lr.targets(self.at(d))["buckets"]["SmallCap"]["selected"])
        self.assertEqual(found, OLD_TARGETS["found"])
        i = self.days.index(found)
        gaps = set(self.days[i - 170:i - 1:6])  # 28 sessions no SmallCap name traded, inside the selection window before `found`
        series = {k: (df[~df.Date.isin(gaps)].reset_index(drop=True) if k in BUCKETS["SmallCap"] else df) for k, df in self.data.series.items()}
        data = pit.PitData(series, self.data.index, self.data.buckets)
        feed = Feed.from_pit(data)
        compat, single = self.rules(single_path=False), self.rules(single_path=True)
        differs, dates = 0, [d for d in self.dates() if d >= self.days[210]]
        self.assertEqual(dates, list(OLD_TARGETS["targets"]))
        for d in dates:
            mine = compat.targets(self.at(d, feed))
            self.assertEqual(digest(mine), OLD_TARGETS["targets"][d], d)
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


class Recording(LiveRules):
    """LiveRules that keeps every Decision it returned."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self.decisions = []

    def on_session(self, view):
        dec = super().on_session(view)
        self.decisions.append(dec)
        return dec


class Sessions(Engine):
    """LiveRules driven one session at a time by the engine in compat equals the old engine's stored run (golden.json) day for day,
    and each Decision agrees with the signal it carries."""

    def run_rules(self, restart_after: int | None = None, end: str | None = None):
        lr = Recording(self.risk, self.cfg, restart_after, single_path=False)
        r, ledger = self.new(strategy=lr, end=end or self.end, keep_signals=True)
        return lr, r, ledger

    def assert_same(self, case: str, lr: LiveRules, r, ledger) -> None:
        assert_same(self, case, r, ledger)
        self.assertEqual(lr.restarts, r.restarts)
        for dec, sig in zip(lr.decisions, r.signals, strict=True):
            self.assertEqual(dec.warnings, sig["warnings"])
            self.assertEqual([(o.ticker, o.bucket, o.side, o.qty, o.reason, o.priority) for o in dec.orders],
                             [(a["ticker"], a["bucket"], a["side"], a["qty"], a["reason"], a["priority"]) for a in sig["actions"]])
        self.assertEqual(lr.nav_rows, [d.nav_row for d in lr.decisions])  # the strategy keeps the NAV history it returned

    def test_sessions_equal_the_old_replay(self):
        lr, r, ledger = self.run_rules()
        self.assert_same("static", lr, r, ledger)
        self.assertGreater(len(r.fills), 10)  # not vacuous: it trades, sells and buys
        self.assertEqual(set(r.fills.side), {"BUY", "SELL"})
        self.assertTrue(any(s["weekly"]["included"] for s in r.signals))
        self.assertGreaterEqual(len({s["ladder"]["rung"] for s in r.signals}) + len({s["regime"]["active"] for s in r.signals}), 3)

    def test_restart_counts_the_sessions_it_has_seen(self):
        self.risk["ladder"]["levels"] = [{"drawdownPct": d, "maxInvestedPct": m} for d, m in ((0.004, 0.75), (0.008, 0.5), (0.012, 0.25), (0.016, 0.0))]
        risk_common.validate(self.risk, "run")
        lr, r, ledger = self.run_rules(restart_after=20, end=self.days[850])
        self.assert_same("ownerRestart", lr, r, ledger)
        locked = [s["asOf"] for s in r.signals if s["ladder"]["flatLocked"]]
        self.assertTrue(locked and lr.restarts, "the tightened ladder must flat-lock and restart in this world")
        self.assertGreaterEqual(self.days.index(lr.restarts[0]) - self.days.index(locked[0]), 20)


if __name__ == "__main__":
    unittest.main()
