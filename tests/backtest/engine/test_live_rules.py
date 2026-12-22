"""live_rules: the app's own targets (`python -m app.analyst.signals --as-of`) through LiveRules.targets on every rebalance date of the
synthetic world, the compat and single selection paths, and a session-by-session run that equals the old engine's stored run
(tests/backtest/engine/golden.json) day for day, with and without the owner's restart, and the same sessions run through the app's own
state files and commit()."""

import copy
import json
import unittest
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pandas as pd

from app.analyst import regime
from app.risk import common as risk_common
from app.risk import nav
from app.risk import run as risk_run
from app.risk.common import TABLES, Account
from app.shared.clock import IST
from app.strategy.live_rules import LiveRules, rules
from backtest import pit, surv_proxy
from backtest.engine.feed import Feed
from marketdata.core.calendar import Calendar, rebalance_dates
from portfolio.sim import SimLedger
from tests.backtest.engine.test_golden import assert_same
from tests.backtest.helpers import BUCKETS, RISK_CFG, Engine, Membership, World, digest

HERE = Path(__file__).parent
OLD_TARGETS = json.loads((HERE / "old_core.json").read_text(encoding="utf-8"))["targets"]  # read before the cwd changes


def view_at(feed: Feed, cal: Calendar, asof: str, book: pd.DataFrame | None = None, cash: float = 0.0) -> SimpleNamespace:
    """Feed.at(asof) for the data parts plus a fake broker: the given book and cash, no open orders, the calendar's weekly
    rebalance flag and the 'proxy off' surveillance dict."""
    a, d = feed.at(asof), date.fromisoformat(asof)
    book = SimLedger(0.0, paise=False).book() if book is None else book
    return SimpleNamespace(asof=asof, store=a.store, members=a.members, panels=a.panels, bench_close=a.bench_close, index_closes=a.index_closes,
                           book=lambda: book, cash=cash, open_orders=list, cal=cal, rebalance=cal.live_rebalance_date(d) == d,
                           surveillance=surv_proxy.no_surveillance(asof))


class TargetsCase(World):
    def setUp(self):
        super().setUp()
        self.feed, self.cal, self.risk = Feed(self.data), self.md.calendar(), copy.deepcopy(RISK_CFG)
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
        after = self.rules().targets(self.at(d, Feed(pit.PitData(poisoned, index, self.data.buckets))))
        self.assertEqual(before, after)

    def test_unknown_regime_selects_nothing(self):
        lr = self.rules()
        early = next(d for d in self.dates() if d >= self.days[210] and lr.targets(self.at(d))["regime"]["active"] == "Unknown")
        self.assertTrue(all(e["selected"] == [] for e in lr.targets(self.at(early))["buckets"].values()))

    def test_too_short_index_is_refused(self):
        short = pit.PitData(self.data.series, self.data.index.iloc[:50].reset_index(drop=True), self.data.buckets)
        d = self.dates(short)[5]
        with self.assertRaises(ValueError):
            self.rules().targets(self.at(d, Feed(short)))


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
        feed = Feed(data)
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
        static, pitmode, moved_feed = self.rules(single_path=True), self.rules(single_path=True), Feed(moved)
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

    def test_stops_for_every_held_ticker_and_on_every_buy(self):
        """Decision.stops holds every held ticker with a stop, in raw price (close x adjusted stop / adjusted close); every BUY
        carries a stop: the entry stop for a new name, the held stop for a top-up; sells carry none."""
        lr, r, _ = self.run_rules()
        buys = 0
        for dec, sig in zip(lr.decisions, r.signals, strict=True):
            with self.subTest(sig["asOf"]):
                with_stop = {p["ticker"]: p for p in sig["positions"] if p["stopPrice"] is not None}
                self.assertEqual(set(dec.stops), set(with_stop))
                for t, p in with_stop.items():  # stopDistancePct is (adj - stop) / adj, rounded to 4 places
                    self.assertAlmostEqual(dec.stops[t], p["closeInr"] * (1 - p["stopDistancePct"]), delta=p["closeInr"] * 1e-4)
                for o, a in zip(dec.orders, sig["actions"], strict=True):
                    if o.side == "SELL":
                        self.assertIsNone(o.stop)
                        continue
                    buys += 1
                    self.assertIsNotNone(o.stop)
                    self.assertGreater(o.stop, 0)
                    self.assertLess(o.stop, a["refPriceInr"])
                    if a["kind"] == "ENTRY":
                        self.assertEqual(o.stop, a["detail"]["stopPriceAtEntry"])
                    else:
                        self.assertEqual(o.stop, dec.stops[o.ticker])
        self.assertGreater(buys, 5)  # not vacuous
        self.assertTrue(any(dec.stops for dec in lr.decisions))

    def tighten_ladder(self) -> None:
        self.risk["ladder"]["levels"] = [{"drawdownPct": d, "maxInvestedPct": m} for d, m in ((0.004, 0.75), (0.008, 0.5), (0.012, 0.25), (0.016, 0.0))]
        risk_common.validate(self.risk, "run")

    def test_restart_counts_the_sessions_it_has_seen(self):
        self.tighten_ladder()
        self.risk["sizing"].update(minNewOrderPct=None, minAdjustmentPct=None)  # the old replay was recorded with the rupee-only minimum
        lr, r, ledger = self.run_rules(restart_after=20, end=self.days[850])
        self.assert_same("ownerRestart", lr, r, ledger)
        locked = [s["asOf"] for s in r.signals if s["ladder"]["flatLocked"]]
        self.assertTrue(locked and lr.restarts, "the tightened ladder must flat-lock and restart in this world")
        self.assertGreaterEqual(self.days.index(lr.restarts[0]) - self.days.index(locked[0]), 20)
        self.assertIs(next(s for s in r.signals if s["asOf"] == lr.restarts[0])["ladder"]["flatLocked"], False)  # in effect that day

    def test_without_a_restart_a_flat_locked_ladder_only_sells(self):
        self.tighten_ladder()
        lr, r, _ = self.run_rules(end=self.days[850])
        locked = [s["asOf"] for s in r.signals if s["ladder"]["flatLocked"]]
        self.assertTrue(locked, "the tightened ladder must flat-lock in this world")
        self.assertEqual(lr.restarts, [])
        after = r.fills[r.fills.trade_date > locked[0]]
        self.assertTrue((after.side == "SELL").all())

    def test_the_restart_rule_waits_for_the_lock_age_and_the_regime_recovery(self):
        lr = LiveRules(self.risk, self.cfg, 20, single_path=False)
        weeks = self.risk["ladder"]["reRisk"]["consecutiveWeeks"]
        good = list(self.risk["ladder"]["reRisk"]["regimes"])[:1] * weeks
        bad = good[:-1] + ["BEAR"]
        self.assertNotIn("BEAR", self.risk["ladder"]["reRisk"]["regimes"])
        lr.state["ladder"], lr._lock, lr._sessions = {"flatLocked": True, "flatLockedSince": self.days[10]}, (self.days[10], 5), 25
        self.assertTrue(lr._restart_due(good))
        self.assertFalse(lr._restart_due(["WEAK"] + bad))  # the regime has not recovered
        self.assertFalse(lr._restart_due(good[:-1]))  # not enough weeks of history
        lr._sessions = 24
        self.assertFalse(lr._restart_due(good))  # 19 sessions since the lock: too soon
        lr._sessions = 25
        lr._lock = (self.days[9], 5)
        self.assertFalse(lr._restart_due(good))  # the lock this strategy saw is not the ladder's current one
        for ladder in (None, {"flatLocked": False, "flatLockedSince": None}, {"flatLocked": True, "flatLockedSince": None}):
            lr.state["ladder"], lr._lock = ladder, (self.days[10], 5)
            self.assertFalse(lr._restart_due(good), ladder)


class ThroughFiles(Engine):
    """LiveRules keeps decide()'s state and NAV history in memory, as "what save_state / upsert_nav and the next load would give
    back". Here the same sessions also run with decide() fed from the app's own files: before each session the state and NAV history
    are read with load_state and read_nav from a folder, and decide()'s output goes back through the app's real commit(). Both runs
    must give the same NAV, fills, signals and state, so a change to the live state files that the in-memory copy does not follow
    fails here."""

    def through_files(self, folder: Path, sessions: list):
        """decide() replaced, for the run inside the `with`, by one that reads and commits its state through `folder` (inside the
        cwd: the app refuses paths outside it) and keeps the NAV rows as the record would (one per day), and records, per session,
        LiveRules' in-memory state and NAV history beside what the files and the kept rows gave."""
        real = rules.decide
        self.kept_navs: list[dict] = []

        def decide(ctx, pf, st, navs, flows, bench, regimes, run_id, untracked):
            kept = pd.DataFrame(self.kept_navs, columns=nav.NAV_COLS)
            ref = Account(pf.name, folder / "state", kept, folder / "signals", pf.book, pf.cash)
            on_disk = risk_run.load_state(ref.state)
            sessions.append((ctx.asof, st, navs, on_disk, kept))
            out = real(ctx, ref, on_disk, kept, flows, bench, regimes, run_id, untracked)
            risk_run.commit(ref, out, datetime.fromisoformat(ctx.asof).replace(hour=21, tzinfo=IST))  # the session's evening
            self.kept_navs = [r for r in self.kept_navs if r["date"] != ctx.asof] + [out["nav_row"]]
            return out

        return patch.object(rules, "decide", decide)

    def assert_same_state(self, memory: dict, on_disk: dict, msg: str) -> None:
        for name in TABLES:  # row labels aside: decide()'s tables keep the labels of the rows it kept, a load numbers them from 0
            pd.testing.assert_frame_equal(memory[name].reset_index(drop=True), on_disk[name], obj=f"{msg} {name}")
        self.assertEqual(memory["ladder"], on_disk["ladder"], msg)

    def check(self) -> tuple[list, object]:
        fast = LiveRules(self.risk, self.cfg, None, single_path=False)
        r_fast, _ = self.new(strategy=fast, keep_signals=True)
        slow, sessions, folder = LiveRules(self.risk, self.cfg, None, single_path=False), [], Path("reference")
        with self.through_files(folder, sessions):
            r_slow, _ = self.new(strategy=slow, keep_signals=True)
        self.assertEqual(len(sessions), len(r_fast.nav))
        pd.testing.assert_frame_equal(r_fast.nav, r_slow.nav)
        pd.testing.assert_frame_equal(r_fast.fills, r_slow.fills)
        self.assertEqual(r_fast.reasons, r_slow.reasons)
        self.assertEqual(r_fast.warnings, r_slow.warnings)
        self.assertEqual(r_fast.restarts, r_slow.restarts)
        strip = lambda sigs: [{k: v for k, v in s.items() if k != "generatedAt"} for s in sigs]
        self.assertEqual(strip(r_fast.signals), strip(r_slow.signals))
        # LiveRules' in-memory copy equals what the files give back, before every session and after the last
        for asof, st, navs, on_disk, navs_on_disk in sessions:
            self.assert_same_state(st, on_disk, asof)
            # the values must agree; the record's history has its own dtypes (all float, an Int64 rung)
            pd.testing.assert_frame_equal(navs, navs_on_disk, check_dtype=False, obj=f"{asof} nav")
        self.assert_same_state(fast.state, risk_run.load_state(folder / "state"), "after the last session")
        pd.testing.assert_frame_equal(fast._navs(), pd.DataFrame(self.kept_navs, columns=nav.NAV_COLS), check_dtype=False,
                                      obj="nav after the last session")
        self.assertEqual(sorted(p.name for p in (folder / "signals").glob("signals_*.json")), [f"signals_{s['asOf']}.json" for s in r_slow.signals])
        return sessions, r_fast

    def test_in_memory_run_equals_the_run_through_the_apps_commit(self):
        sessions, r = self.check()
        self.assertGreater(len(r.fills), 10)  # the comparison is not vacuous
        self.assertGreaterEqual(len({s["ladder"]["rung"] for s in r.signals}) + len({s["regime"]["active"] for s in r.signals}), 3)
        self.assertTrue(any(len(on_disk["positions"]) for _, _, _, on_disk, _ in sessions))  # the state tables round-trip rows, not only headers


if __name__ == "__main__":
    unittest.main()
