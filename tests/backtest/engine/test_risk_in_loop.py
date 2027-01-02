"""The risk manager between the strategy and the broker (backtest/engine/loop.py): a buy over the name cap is trimmed to it, a held
name on a surveillance exit list is sold by the risk manager and fills at the next open, a halted account fills nothing (the loop's
and backtest.run's --account), View.limits() is the room before the session's orders, and the simulated owner restarts a drawdown
cap locked at 0%. Every order still queued after a session's fill is reviewed again with the new orders (PendingOrders). The
four drawdown comparison accounts (backtest/config/accounts/compare_drawdown) each run and give their own NAV path.
"""

import copy
import json
import shutil
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

import numpy as np

from backtest import config, surv_proxy
from backtest import data as bt_data
from backtest import run as runner
from backtest.engine import loop, risk_facts
from backtest.engine.execution import Models, VolumeCap
from backtest.engine.orders import Decision, Order
from risk.core.drawdown import replay_drawdown, volatility_cap
from risk.core.manager import Caps
from tests.backtest.helpers import ACCOUNT_DOC, BUCKETS, CAPITAL, REPO, Engine, account, bt_config


class Scripted:
    """A strategy that proposes the given orders on the sessions it names (by index) and keeps what it saw."""

    name, version = "scripted", "1"

    def __init__(self, plan: dict[int, list[Order]]):
        self.plan, self.n, self.limits, self.views = plan, 0, [], []

    def on_session(self, view):
        self.limits.append(view.limits())
        self.views.append((view.asof, view.cash, len(view.book())))
        orders = self.plan.get(self.n, [])
        self.n += 1
        return Decision(orders, {"date": view.asof, "cash": view.cash}, [])


class RiskInLoop(Engine):
    def close(self, ticker: str, day: str) -> float:
        df = self.data.series[ticker]
        return float(df[df.Date == day].Close.iloc[0])

    def test_a_buy_of_half_the_nav_is_trimmed_to_the_name_cap(self):
        first = self.start
        price = self.close("L1", first)
        qty = int(0.5 * CAPITAL / price)
        strategy = Scripted({0: [Order("L1", "LargeCap", "BUY", qty, "ENTRY", 6, round(price * 0.9, 2))]})
        r, ledger = self.new(strategy=strategy, end=self.days[self.days.index(first) + 3], keep_signals=True)
        cap = 0.10 * CAPITAL  # LargeCap name cap of the default account
        (fill,) = r.fills.itertuples()
        self.assertEqual(fill.ticker, "L1")
        self.assertEqual(fill.qty, int(cap / price))
        self.assertLessEqual(fill.qty * price, cap)
        (v,) = [v for v in r.verdicts if v["ticker"] == "L1"]
        self.assertEqual((v["status"], v["rule"], v["qty_in"], v["qty_out"]), ("TRIMMED", "NAME_CAP", qty, int(cap / price)))
        self.assertEqual(r.warnings["TRIMMED:NAME_CAP"], 1)
        self.assertEqual(int(ledger.book().set_index("ticker").qty["L1"]), int(cap / price))

    def test_a_buy_without_a_stop_is_refused_and_the_run_goes_on(self):
        strategy = Scripted({0: [Order("L1", "LargeCap", "BUY", 10, "ENTRY")], 1: [Order("L2", "LargeCap", "BUY", -3, "ENTRY", 6, 1.0)]})
        r, _ = self.new(strategy=strategy, end=self.days[self.days.index(self.start) + 3], keep_signals=True)
        self.assertEqual(len(r.fills), 0)
        self.assertEqual([(v["ticker"], v["status"], v["rule"]) for v in r.verdicts], [("L1", "REFUSED", "NO_STOP"), ("L2", "REFUSED", "BAD_ORDER")])
        self.assertEqual((r.warnings["REFUSED:NO_STOP"], r.warnings["REFUSED:BAD_ORDER"]), (1, 1))

    def test_a_held_name_on_a_surveillance_exit_list_is_sold_at_the_next_open(self):
        i = self.days.index(self.start)
        price = self.close("L1", self.start)
        qty = int(0.06 * CAPITAL / price)  # above the minimum order, inside the name and heat caps
        strategy = Scripted({0: [Order("L1", "LargeCap", "BUY", qty, "ENTRY", 6, round(price * 0.5, 2))]})
        flagged = self.days[i + 5]

        def lists(asof):
            s = surv_proxy.no_surveillance(asof)
            if asof >= flagged:
                s["data"]["t2t"] = ["L1"]
            return s

        r, ledger = self.new(strategy=strategy, end=self.days[i + 8], surveillance=lists, keep_signals=True)
        buys, sells = r.fills[r.fills.side == "BUY"], r.fills[r.fills.side == "SELL"]
        self.assertEqual(list(buys.trade_date), [self.days[i + 1]])
        self.assertEqual(list(zip(sells.ticker, sells.trade_date, sells.qty, strict=True)), [("L1", self.days[i + 6], qty)])  # the next open
        self.assertEqual(r.reasons[list(r.fills.side).index("SELL")], "RISK_SURVEILLANCE")
        self.assertTrue(any(v["status"] == "RISK_SELL" and v["asof"] == flagged for v in r.verdicts))
        self.assertEqual(r.warnings["RISK_SELL:RISK_SURVEILLANCE"], 1)
        self.assertTrue(ledger.book().empty)

    def test_a_halted_account_fills_nothing(self):
        r, ledger = self.new(acct=account(tradingState="halted"), keep_signals=True)
        self.assertEqual(len(r.fills), 0)
        self.assertTrue(r.verdicts)  # the strategy still proposes: every order is refused
        self.assertEqual({(v["status"], v["rule"]) for v in r.verdicts}, {("REFUSED", "TRADING_STATE")})
        self.assertEqual(ledger.cash, CAPITAL)
        active, _ = self.new()
        self.assertGreater(len(active.fills), 10)  # not vacuous: the same run trades when active

    def test_view_limits_is_the_room_before_the_sessions_orders(self):
        i = self.days.index(self.start)
        price = self.close("L1", self.start)
        qty = int(0.06 * CAPITAL / price)
        strategy = Scripted({0: [Order("L1", "LargeCap", "BUY", qty, "ENTRY", 6, round(price * 0.9, 2))]})
        self.new(strategy=strategy, end=self.days[i + 2])
        first, second = strategy.limits[0], strategy.limits[1]
        self.assertEqual((first.base_inr, first.invested_cap_pct, first.trading_state), (CAPITAL, 1.0, "active"))
        self.assertEqual(dict(first.name_cap_inr), {"LargeCap": 0.10 * CAPITAL, "MidCap": 0.08 * CAPITAL, "SmallCap": 0.06 * CAPITAL})
        self.assertAlmostEqual(first.cash_room_inr, CAPITAL - 0.02 * CAPITAL)
        self.assertEqual((first.min_new_inr, first.min_adjust_inr), (min(25000, 0.03 * CAPITAL), min(10000, 0.015 * CAPITAL)))
        self.assertAlmostEqual(first.heat_room_inr, 0.12 * CAPITAL)
        # the next session holds L1 without a stop yet (the previous decision named none): all of it counts as heat
        held = qty * self.close("L1", self.days[i + 1])
        self.assertAlmostEqual(second.heat_room_inr, 0.12 * second.base_inr - held, delta=1e-6)

    def test_the_simulated_owner_restarts_a_locked_cushion(self):
        tight = account(drawdown={"kind": "cushion", "maxDrawdownPct": 0.01, "multiplier": 100.0, "restartFrom": None})
        end = self.days[850]
        locked, _ = self.new(acct=tight, end=end, keep_signals=True)
        restarted, _ = self.new(acct=tight, end=end, restart_after=20, keep_signals=True)
        lock_days = [s["asOf"] for s in locked.signals if s["ladder"]["flatLocked"]]
        self.assertTrue(lock_days, "the tight cushion must lock in this world")
        self.assertEqual(locked.restarts, [])
        after = locked.fills[locked.fills.trade_date > lock_days[0]]
        self.assertTrue((after.side == "SELL").all())  # locked at 0%: only sells
        self.assertTrue(restarted.restarts)
        first = self.days.index(restarted.restarts[0])
        since = next(s["asOf"] for s in restarted.signals if s["ladder"]["flatLocked"])
        self.assertGreaterEqual(first - self.days.index(since), 20)
        self.assertIs(next(s for s in restarted.signals if s["asOf"] == restarted.restarts[0])["ladder"]["flatLocked"], False)

    def test_the_guards_stepped_caps_are_the_replayed_ones_across_owner_restarts(self):
        """The Guard steps the drawdown one day a session (and a fresh Stepper after an owner restart): each session's caps are
        what manager.caps replays from the whole series under the account of that session, both kinds, with the volatility cap on."""
        real, seen = loop.manager.review, []

        def review(acct, proposal, facts, session_caps=None):
            self.assertEqual(session_caps, loop.manager.caps(acct, facts), facts.asof)
            seen.append(session_caps)
            return real(acct, proposal, facts, session_caps)

        vol = {"targetPct": 0.02, "windowDays": 20}
        rules = ({"kind": "cushion", "maxDrawdownPct": 0.01, "multiplier": 100.0, "restartFrom": None},
                 {"kind": "steps", "levels": [{"drawdownPct": 0.005, "maxInvestedPct": 0.5}, {"drawdownPct": 0.01, "maxInvestedPct": 0.0}],
                  "reRiskAfterWeeks": 1, "rungsPerWeek": 1, "restartFrom": None})
        for rule in rules:
            seen.clear()
            with mock.patch.object(loop.manager, "review", review):
                r, _ = self.new(acct=account(drawdown=rule, volatilityCap=vol), end=self.days[self.days.index(self.start) + 250], restart_after=5)
            self.assertGreaterEqual(len(r.restarts), 2, rule["kind"])
            self.assertTrue(any(c.vol < 1.0 for c in seen) and any(c.drawdown.locked for c in seen), rule["kind"])

    def test_signals_carry_the_risk_managers_figures(self):
        r, _ = self.new(keep_signals=True)
        s = r.signals[-1]
        self.assertEqual(set(s["ladder"]), {"rung", "maxInvestedPct", "reRiskEligible", "flatLocked"})
        self.assertIsNone(s["ladder"]["rung"])  # cushion has no rungs
        self.assertEqual((s["exposure"]["heatCapPct"], s["exposure"]["ladderCap"]), (0.12, s["ladder"]["maxInvestedPct"]))
        self.assertIsNotNone(s["nav"]["drawdownPct"])
        self.assertTrue(r.nav.rung.isna().all())


class GuardCaps(unittest.TestCase):
    """Guard.caps mirrors manager.caps (a replay of the whole series) by stepping only the new days: a series that does not continue
    the one it stepped (shorter, or a stepped day that is not there) gets a fresh Stepper instead of being stepped on wrong."""

    def test_a_series_that_does_not_continue_the_stepped_one_is_replayed_afresh(self):
        acct = account(drawdown={"kind": "cushion", "maxDrawdownPct": 0.1, "multiplier": 5.0, "restartFrom": None})
        guard = loop.Guard(acct, None, None)

        def at(twr):
            return risk_facts.Session(twr[-1][0], {}, tuple(twr), 0.0, (), frozenset())

        def replayed(twr):
            twr = tuple(twr)
            cap = replay_drawdown(acct.drawdown, twr, set(), acct.min_order["newPctOfNav"])
            return Caps(cap, volatility_cap(acct.vol_target_pct, acct.vol_window_days, twr), twr[-1][0])

        a = [("2026-01-01", 1.0), ("2026-01-02", 1.2), ("2026-01-05", 1.1)]
        for n in range(1, 4):
            self.assertEqual(guard.caps(at(a[:n])), replayed(a[:n]))
        b = [("2026-01-01", 1.0), ("2026-01-02", 0.9), ("2026-01-06", 0.95), ("2026-01-07", 0.97)]  # its third day is not a's
        self.assertEqual(guard.caps(at(b)), replayed(b))
        self.assertEqual(guard.caps(at(b[:2])), replayed(b[:2]))  # shorter than what was stepped
        self.assertEqual(guard.caps(at(b)), replayed(b))
        still = [("2026-01-01", 1.0), *((f"2026-01-{d:02d}", 0.91) for d in range(2, 31))]  # the cap is 4.9%, under four smallest orders
        for n in range(1, len(still) + 1):
            self.assertEqual(guard.caps(at(still[:n])), replayed(still[:n]))
        self.assertTrue(guard.caps(at(still)).drawdown.locked)


def halted_from(day: str):
    """The owner halts the account (tradingState halted, accepted) before the session `day` is reviewed."""
    real = loop.Guard.restart

    def restart(guard, asof, n):
        if asof == day:
            guard.account = replace(guard.account, trading_state="halted")
        return real(guard, asof, n)

    return mock.patch.object(loop.Guard, "restart", restart)


class PendingOrders(Engine):
    """An order the broker still holds after a session's fill (no open, a volume remainder) is reviewed again each session: it never
    fills once the account halts or the risk manager sells the name, a remainder keeps its first submit date (its expiry), and a
    new order of the same ticker and side replaces a pending plain one."""

    def setUp(self):
        super().setUp()
        self.i = self.days.index(self.start)
        self.price = self.close("L1", self.start)
        self.stop = round(self.price * 0.9, 2)

    def close(self, ticker: str, day: str) -> float:
        df = self.data.series[ticker]
        return float(df[df.Date == day].Close.iloc[0])

    def no_open(self, ticker: str, days: list[str]):
        """The world with no usable open for ticker on days (its Open NaN; the Close stays, so the name is still priced)."""
        data = copy.copy(self.data)
        df = data.series[ticker].copy()
        df.loc[df.Date.isin(days), "Open"] = np.nan
        data.series = {**data.series, ticker: df}
        data._reindex()
        return data

    def day(self, k: int) -> str:
        return self.days[self.i + k]

    def test_a_queued_buy_never_fills_once_the_account_is_halted(self):
        qty = int(0.06 * CAPITAL / self.price)
        data = self.no_open("L1", [self.day(1), self.day(2)])
        plan = {0: [Order("L1", "LargeCap", "BUY", qty, "ENTRY", 6, self.stop)]}
        active, _ = self.new(data, strategy=Scripted(plan), end=self.day(5), keep_signals=True)
        self.assertEqual(list(zip(active.fills.trade_date, active.fills.qty, strict=True)), [(self.day(3), qty)])  # not vacuous
        self.assertEqual([(v["asof"], v["status"]) for v in active.verdicts], [(self.day(k), "APPROVED") for k in range(3)])
        with halted_from(self.day(1)):
            halted, ledger = self.new(data, strategy=Scripted(plan), end=self.day(5), keep_signals=True)
        self.assertEqual(len(halted.fills), 0)
        self.assertEqual([(v["asof"], v["ticker"], v["status"], v["rule"]) for v in halted.verdicts],
                         [(self.day(0), "L1", "APPROVED", None), (self.day(1), "L1", "REFUSED", "TRADING_STATE")])
        self.assertEqual(ledger.cash, CAPITAL)

    def test_a_pending_buy_of_a_name_the_risk_manager_sells_is_dropped(self):
        qty = int(0.06 * CAPITAL / self.price)
        top = int(0.02 * CAPITAL / self.price)
        data = self.no_open("L1", [self.day(4)])
        plan = {0: [Order("L1", "LargeCap", "BUY", qty, "ENTRY", 6, self.stop)],
                3: [Order("L1", "LargeCap", "BUY", top, "TOPUP", 6, self.stop)]}

        def lists(asof):
            s = surv_proxy.no_surveillance(asof)
            if asof >= self.day(4):
                s["data"]["t2t"] = ["L1"]
            return s

        r, ledger = self.new(data, strategy=Scripted(plan), end=self.day(7), surveillance=lists, keep_signals=True)
        self.assertEqual([(f.trade_date, f.side, f.qty) for f in r.fills.itertuples()],
                         [(self.day(1), "BUY", qty), (self.day(5), "SELL", qty)])  # the top-up never fills
        self.assertIn({"asof": self.day(4), "ticker": "L1", "side": "BUY", "status": "REFUSED", "rule": "RISK_OVERRIDE", "qty_in": top,
                       "qty_out": 0, "reason": "TOPUP"}, r.verdicts)
        self.assertTrue(ledger.book().empty)

    def test_a_pending_remainder_keeps_its_first_submit_date(self):
        """The volume cap fills 10 shares a session; the remainder is reviewed (and approved) every session, keeps the parent's
        submit date and so expires 7 calendar days after it: sessions 1 to 5 fill; reviewed once more after the fifth, it is dropped
        at the sixth session's fill."""
        qty = int(0.06 * CAPITAL / self.price)
        capped = Models(self.risk["costs"], volume_cap=VolumeCap({"LargeCap": 1e-6}))  # 10 shares of the world's 1e7 a session
        plan = {0: [Order("L1", "LargeCap", "BUY", qty, "ENTRY", 6, self.stop)]}
        r, _ = self.new(strategy=Scripted(plan), end=self.day(9), keep_signals=True, models=capped)
        self.assertEqual(list(zip(r.fills.trade_date, r.fills.qty, strict=True)), [(self.day(k), 10) for k in range(1, 6)])
        self.assertEqual([(v["asof"], v["qty_in"]) for v in r.verdicts], [(self.day(k), qty - 10 * k) for k in range(6)])
        self.assertEqual(r.reasons, ["ENTRY"] * 5)

    def test_a_new_buy_replaces_a_pending_plain_buy_of_the_same_name(self):
        first, second = int(0.06 * CAPITAL / self.price), int(0.04 * CAPITAL / self.price)
        data = self.no_open("L1", [self.day(1)])
        plan = {0: [Order("L1", "LargeCap", "BUY", first, "A", 6, self.stop)], 1: [Order("L1", "LargeCap", "BUY", second, "B", 6, self.stop)]}
        r, _ = self.new(data, strategy=Scripted(plan), end=self.day(4), keep_signals=True)
        self.assertEqual([(f.trade_date, f.qty) for f in r.fills.itertuples()], [(self.day(2), second)])
        self.assertEqual(r.reasons, ["B"])
        self.assertEqual([(v["asof"], v["qty_in"], v["reason"]) for v in r.verdicts], [(self.day(0), first, "A"), (self.day(1), second, "B")])


class AccountOption(Engine):
    """--account FILE replaces backtest.json's account; its SHA-256 goes into the config hash."""

    def test_account_option_and_hash(self):
        shutil.copytree(REPO / "backtest/config", "backtest/config")  # backtest.json at its path from the repo root
        # the hash holds the Evaluator's settings, read from their own package wherever the working directory is; nothing of app/
        Path("acct").mkdir()
        halted = Path("acct/halted.json")
        halted.write_text(json.dumps({**copy.deepcopy(ACCOUNT_DOC), "tradingState": "halted"}), encoding="utf-8")
        cfg = runner.load_config(account=str(halted))
        self.assertEqual(cfg["account"], str(halted))
        acct, sha = config.load_account(cfg)
        self.assertEqual(acct.trading_state, "halted")
        default = runner.load_config()
        self.assertEqual(default["account"], "backtest/config/accounts/default.json")
        _, default_sha = config.load_account(default)
        self.assertNotEqual(sha, default_sha)
        run = config.setup(cfg)
        self.assertNotEqual(config.config_hash(cfg, run, sha), config.config_hash(cfg, run, default_sha))

    def test_a_bad_account_file_is_refused_naming_the_key(self):
        Path("acct").mkdir()
        bad = Path("acct/bad.json")
        bad.write_text(json.dumps({**copy.deepcopy(ACCOUNT_DOC), "heatCap": 0.1}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, r"(?s)acct[/\\]bad\.json.*unknown key: heatCap"):
            config.load_account({"account": str(bad)})
        half = Path("acct/half.json")
        half.write_text('{"version": 1, "live":', encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "not valid JSON"):
            config.load_account({"account": str(half)})
        with self.assertRaisesRegex(ValueError, "outside"):
            config.load_account({"account": "/etc/passwd.json"})


class Holder:
    """A strategy that keeps every liquid name of the world at its bucket's name cap of NAV, topped up on every rebalance day with a
    stop 8% under the price (the heat cap leaves that room), so what it holds is the drawdown rule's alone: the risk manager trims
    the buys to its caps and sells down to them."""

    name, version = "holder", "1"
    WEIGHT = {"LargeCap": 0.10, "MidCap": 0.08, "SmallCap": 0.06}  # default.json's nameCapPct

    def __init__(self, closes: dict[str, dict[str, float]]):
        self.closes = closes

    def on_session(self, view):
        orders, pv = [], view.portfolio()
        if view.rebalance:
            held = {t: h.qty for t, h in pv.holdings().items()}
            for bucket, names in BUCKETS.items():
                for t in names:
                    price = self.closes[t].get(view.asof)
                    want = int(self.WEIGHT[bucket] * pv.nav / price) - held.get(t, 0) if price and t != "L4" else 0  # L4 is illiquid
                    if want > 0:
                        orders.append(Order(t, bucket, "BUY", want, "ENTRY", 6, round(price * 0.92, 2)))
        return Decision(orders, {"date": view.asof, "positions_value": pv.positions_value, "cash": pv.cash, "nav": pv.nav}, [])


class DrawdownComparison(Engine):
    """backtest/config/accounts/compare_drawdown (the Beast comparison, guide §5): each of the four accounts runs, and each gives its
    own NAV path, on a world whose stocks move with the index at three times its moves (beta 3: its fall on days 450-600 is a
    deep drawdown and its realised volatility is over 20% a year), so every rule binds (steps' rungs, the cushion, the 20%
    volatility cap). The simulated owner restarts a 0% lock after 60 sessions (backtest.json's drawdownRestart, 126, is
    shorter here to fit the world)."""

    def setUp(self):
        super().setUp()
        index = self.frames["^NSEI"].set_index("Date").Close
        common = (index / index.iloc[0]) ** 3  # every stock moves with the market at three times its moves (beta 3)
        out = []
        for t, df in self.frames.items():
            f = df.Date.map(common).to_numpy() if t != "^NSEI" else 1.0
            out.append(df.assign(**{c: (df[c] * f).round(2) for c in ("Open", "High", "Low", "Close", "AdjClose")}))
        self.md = self.market.write(out).open()
        self.data = bt_data.load_pit(self.md, bt_config(), None)
        self.start = self.days[300]
        self.closes = {t: dict(zip(df.Date, df.Close, strict=True)) for df in out for t in [df.Ticker.iloc[0]]}

    def test_the_four_accounts_run_and_give_different_nav_paths(self):
        folder = REPO / "backtest/config/accounts/compare_drawdown"
        navs, restarts = {}, {}
        for name in ("none", "steps", "cushion", "cushion_vol20"):
            acct, _ = config.load_account({"account": str(folder / f"{name}.json")})
            r, _ = self.new(acct=acct, strategy=Holder(self.closes), end=None, restart_after=60)
            navs[name], restarts[name] = tuple(r.nav.nav.round(2)), r.restarts
            self.assertTrue(np.isfinite(navs[name]).all(), name)
        self.assertEqual({len(v) for v in navs.values()}, {600})
        self.assertEqual(len(set(navs.values())), 4, "each drawdown rule gives its own NAV path")

        def worst(name):
            v = np.array(navs[name])
            return float((1 - v / np.maximum.accumulate(v)).max())

        self.assertEqual(restarts["none"], [])  # never binds: nothing locks, nothing to restart
        self.assertGreater(worst("none"), 0.6)
        for name in ("steps", "cushion", "cushion_vol20"):
            self.assertLess(worst(name), worst("none"), name)
            self.assertTrue(restarts[name], f"{name} locks at 0% and the simulated owner restarts it")
