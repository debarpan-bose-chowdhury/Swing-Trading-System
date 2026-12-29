"""The day loop, with the risk manager reviewing every order against the default backtest account, equals its stored runs in
golden.json exactly, in the static and the point-in-time universe, with dividends and a vanished name and with the simulated
owner's restart of a locked drawdown cap; plus determinism, the look-ahead canary, the accounting invariants and the delisting
grace.

golden.json's cases were first written by the old engine at commit 80f3d02 and re-baselined three times: when the risk manager joined the
loop (the risk step changes orders by design), and when the sample strategy on the Strategy SDK replaced the old one (one ranking
window for every size group where the old static cases used one per group, and the SDK's signal), and when a holding with no close
today began to count in the caps (risk ADR 0015: the same trades and NAV; one session's heat, and one more refusal). Each commit that did it starts
with moves-results: and lists each case's change.
Regenerate them only in such a commit: per case its NAV rows and fills (as frames with their dtypes), reasons, warnings, dividends,
write-offs, restarts, the inputs the case picked and, per session, a SHA-256 of the signal's canonical JSON. Its oldEngine block
keeps the old engine's static run and the old report's figures on it (test_evaluator_parity.py), which no new run can reproduce."""

import copy
import json
import unittest
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd

from backtest import dividends, pit, surv_proxy
from backtest.engine import clock, loop
from backtest.engine.broker import Broker
from backtest.engine.execution import Models
from backtest.engine.feed import Feed
from portfolio.sim import FILL_COLS, SimLedger
from tests.backtest.helpers import BUCKETS, CAPITAL, LOOSE_MIN, Engine, Membership, account, digest, stored

STORED = json.loads((Path(__file__).parent / "golden.json").read_text(encoding="utf-8"))  # read before the cwd changes
GOLDEN = STORED["cases"]


def strip(sigs: list[dict]) -> list[dict]:
    return [{k: v for k, v in s.items() if k != "generatedAt"} for s in sigs]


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


# --- the cases: each runs the engine one way; the test and the regeneration both call these ------------------------------------
def case_static(e: Engine, inputs: dict | None = None):
    """Static (today's names) universe."""
    return e.new(keep_signals=True)


def case_pit_static(e: Engine, inputs: dict | None = None):
    """Point-in-time universe (a static Membership through add_pit)."""
    moved = pit.PitData(e.data.series, e.data.index, e.data.buckets)
    moved.add_pit({}, Membership(BUCKETS))
    return e.new(moved, keep_signals=True)


def case_pit_changing(e: Engine, inputs: dict | None = None):
    """A membership that changes mid-run: L4 enters LargeCap and S5 leaves SmallCap on days[480]."""
    moved = pit.PitData(e.data.series, e.data.index, e.data.buckets)
    moved.add_pit({}, Changing(BUCKETS, e.days[480]))
    return e.new(moved, keep_signals=True)


def case_dividends_vanish(e: Engine, inputs: dict):
    """inputs: gone (a name held for a week, its series cut on `last`, two sessions after its buy), dividend [payer, ex, amount]
    (another held name) and the write-off haircut."""
    gone, last, (payer, ex, amount) = inputs["gone"], inputs["last"], inputs["dividend"]
    series = copy.deepcopy(e.data.series)
    series[gone] = series[gone][series[gone].Date <= last].reset_index(drop=True)
    cut = pit.PitData(series, e.data.index.copy(), e.data.buckets)
    divs = dividends.Dividends(pd.DataFrame({"Ticker": [payer], "ExDate": [ex], "Amount": [amount]}))
    return e.new(cut, divs=divs, haircut=inputs["haircut"], keep_signals=True)


def case_owner_restart(e: Engine, inputs: dict):
    """inputs: a drawdown rule tight enough to lock in this world, the sessions the simulated owner waits, the run's last day."""
    return e.new(acct=account(drawdown=inputs["drawdown"]), restart_after=inputs["restartAfter"], end=inputs["end"], keep_signals=True)


def case_grace_zero_gap(e: Engine, inputs: dict):
    """inputs: a ticker held for ten sessions and a day one bar of it is missing (grace 0)."""
    series = copy.deepcopy(e.data.series)
    series[inputs["ticker"]] = series[inputs["ticker"]][series[inputs["ticker"]].Date != inputs["missing"]].reset_index(drop=True)
    return e.new(pit.PitData(series, e.data.index.copy(), e.data.buckets), grace=0)


CASES = {"static": case_static, "pitStatic": case_pit_static, "pitChanging": case_pit_changing, "dividendsVanish": case_dividends_vanish,
         "ownerRestart": case_owner_restart, "graceZeroGap": case_grace_zero_gap}


def assert_same(t: unittest.TestCase, case: str, new: loop.Result, ledger: SimLedger) -> None:
    """The run equals the stored run `case` (the old assert_same's checks, the same tolerances)."""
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
    def test_static_equals_the_stored_run(self):
        self.assertEqual(pd.Timestamp(self.end).weekday(), 4)  # the run ends on a complete week
        new, ledger = case_static(self)
        assert_same(self, "static", new, ledger)
        self.assertGreater(len(new.fills), 10)  # not vacuous: it trades, sells and buys, in more than one regime
        self.assertEqual(set(new.fills.side), {"BUY", "SELL"})
        self.assertGreaterEqual(len({s["facts"]["regime"]["active"] for s in new.signals}), 2)  # at least two distinct active regimes
        self.assertEqual(len(new.signals), len(new.nav))

    def test_point_in_time_equals_the_stored_run(self):
        new, ledger = case_pit_static(self)
        assert_same(self, "pitStatic", new, ledger)
        self.assertGreater(len(new.fills), 10)

    def test_point_in_time_with_changing_membership_equals_the_stored_run(self):
        new, ledger = case_pit_changing(self)
        assert_same(self, "pitChanging", new, ledger)
        same, _ = case_pit_static(self)
        self.assertFalse(new.fills.equals(same.fills))  # not vacuous: the changes reach the trades
        self.assertGreater(len(new.fills), 10)

    def test_dividends_and_a_vanished_name_equal_the_stored_run(self):
        case = GOLDEN["dividendsVanish"]["inputs"]
        new, ledger = case_dividends_vanish(self, case)
        assert_same(self, "dividendsVanish", new, ledger)
        self.assertEqual([d["ticker"] for d in new.dividends], [case["dividend"][0]])
        self.assertEqual([v["ticker"] for v in new.delisted], [case["gone"]])
        self.assertEqual(new.delisted[0]["trade_date"], self.days[self.days.index(case["last"]) + 1])  # grace 0

    def test_owner_restart_equals_the_stored_run(self):
        case = GOLDEN["ownerRestart"]["inputs"]
        self.assertEqual(pd.Timestamp(case["end"]).weekday(), 4)  # the run ends on a complete week
        new, ledger = case_owner_restart(self, case)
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
    """a held name without a bar (stale data, not a delisting) is held, valued at its last close and flagged."""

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

    def assert_valued_at_last_close(self, r: loop.Result, ledger: SimLedger, data: pit.PitData, day: str) -> None:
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
        """Compat (grace 0): a mid-holding gap is neither written off nor flagged (golden.json's graceZeroGap)."""
        base, _ = self.new()
        stale, i = self.held_buy(base, 10)
        case = GOLDEN["graceZeroGap"]["inputs"]
        self.assertEqual((stale, self.days[i + 3]), (case["ticker"], case["missing"]))
        r, ledger = case_grace_zero_gap(self, case)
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

        # with grace 0 the same session writes it off; with grace 5 the sixth session without a bar does
        zero, _ = self.new(cut, grace=0, end=missing)
        self.assertEqual([(v["ticker"], v["trade_date"]) for v in zero.delisted], [(stale, missing)])
        full, _ = self.new(cut, grace=5)
        self.assertEqual([(v["ticker"], v["trade_date"]) for v in full.delisted], [(stale, self.days[i + 8])])
        self.assertEqual(full.warnings[f"DELIST_GRACE:{stale}"], 5)


class Wiring(Engine):
    def test_a_strategy_without_a_signal_executes_on_the_next_session(self):
        """A minimal strategy (no signal, no restarts attribute): its orders fill at the next session's open."""
        from backtest.engine.orders import Decision, Order

        class BuyOnce:
            name, version = "buy_once", "1"

            def __init__(self):
                self.seen = []

            def on_session(self, view):
                self.seen.append((view.asof, view.cash, len(view.book()), list(view.open_orders()), view.rebalance))
                orders = [Order("L1", "LargeCap", "BUY", 10, "TEST", 6, 1.0)] if len(self.seen) == 1 else []
                return Decision(orders, {"date": view.asof, "cash": view.cash}, ["W"])

        feed, cal = Feed(self.data), self.md.calendar()
        ledger, strategy = SimLedger(CAPITAL, paise=True), BuyOnce()
        sessions = clock.sessions(cal, feed, self.start, self.days[405])
        calls = []
        r = loop.run(feed, strategy, Broker(5, Models(self.risk["costs"])), ledger, sessions, None, surv_proxy.no_surveillance, cal,
                     **self.loop_kw(account(minOrder=LOOSE_MIN)), progress=lambda *a: calls.append(a), keep_signals=True)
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
                from backtest.engine.orders import Decision
                return Decision([], {"date": view.asof, "cash": view.cash}, [])

        feed, cal = Feed(self.data), self.md.calendar()
        sessions = clock.sessions(cal, feed, self.start, self.days[403])
        r = loop.run(feed, Idle(), Broker(5, Models(self.risk["costs"])), SimLedger(CAPITAL, paise=True), sessions, None,
                     surv_proxy.no_surveillance, cal, **self.loop_kw())
        self.assertEqual(len(r.fills), 0)
        self.assertEqual(list(r.fills.columns), FILL_COLS)


if __name__ == "__main__":
    unittest.main()
