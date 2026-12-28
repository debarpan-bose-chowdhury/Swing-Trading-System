"""A strategy reads its portfolio through the View: holdings with lots, unrealised P&L and days held, matching the book frame."""

import copy
from datetime import date

import pandas as pd

from backtest import pit, surv_proxy
from backtest.engine import clock, loop
from backtest.engine.broker import Broker
from backtest.engine.execution import Models
from backtest.engine.feed import Feed
from backtest.engine.strategy import Decision, Order
from portfolio.sim import SimLedger
from tests.app.live_helpers import limits
from tests.backtest.helpers import CAPITAL, LOOSE_MIN, Engine, account


class ViewEnv(Engine):
    def setUp(self):
        super().setUp()
        self.account = account(minOrder=LOOSE_MIN)  # ten shares are an order


class Recorder:
    name, version = "recorder", "1"

    def __init__(self, look: bool = True):
        self.seen, self.look, self.limits = [], look, []

    def on_session(self, view):
        self.limits.append(view.limits())
        pv = view.portfolio() if self.look else None
        self.seen.append((view.asof, pv, view.book(), view.cash))
        orders = [Order("L1", "LargeCap", "BUY", 10, "TEST", 6, 1.0)] if len(self.seen) in (1, 3) else []
        return Decision(orders, {"date": view.asof, "cash": view.cash}, [])


class ViewPortfolio(ViewEnv):
    def test_strategy_sees_holdings_and_lots(self):
        feed, cal = Feed(self.data), self.md.calendar()
        ledger, strategy = SimLedger(CAPITAL, paise=True), Recorder()
        sessions = clock.sessions(cal, feed, self.start, self.days[410], compat=False)
        loop.run(feed, strategy, Broker(5, Models(self.risk["costs"])), ledger, sessions, None, surv_proxy.no_surveillance, cal,
                 **self.loop_kw())
        day, pv, book, cash = strategy.seen[-1]
        h = pv.holdings()["L1"]
        self.assertEqual((h.qty, len(h.lots)), (20, 2))  # two buys, two lots
        self.assertEqual(h.opened, sessions[1])
        self.assertEqual(h.days_held, (date.fromisoformat(day) - date.fromisoformat(sessions[1])).days)
        self.assertEqual(h.priced, "close")
        self.assertEqual(h.close, feed.bar("L1", day)["Close"])
        self.assertAlmostEqual(h.unrealised, 20 * (h.close - h.avg_cost))
        row = book.set_index("ticker").loc["L1"]
        self.assertEqual((int(row.qty), round(h.avg_cost, 4), row.entry_date), (h.qty, float(row.avg_price), h.opened))
        self.assertEqual(pv.cash, ledger.cash)
        self.assertLess(abs(pv.cash - cash), 0.005)  # View.cash is the same figure before rounding to paise
        self.assertEqual(strategy.seen[0][1].holdings(), {})
        self.assertTrue(all(lim.trading_state == "active" for lim in strategy.limits))  # the risk manager's room, every session

    def test_open_orders_are_the_brokers_queue(self):
        feed, cal = Feed(self.data), self.md.calendar()
        ledger, strategy = SimLedger(CAPITAL, paise=True), Recorder()
        sessions = clock.sessions(cal, feed, self.start, self.days[405], compat=False)
        loop.run(feed, strategy, Broker(5, Models(self.risk["costs"])), ledger, sessions, None, surv_proxy.no_surveillance, cal,
                 **self.loop_kw())
        self.assertEqual(strategy.seen[0][1].open_orders(), [])  # nothing queued before the first decision
        orders = loop.portfolio_view(ledger, feed, sessions[-1], lambda: [Order("L2", "LargeCap", "SELL", 3, "STOP")])().open_orders()
        self.assertEqual([(o.ticker, o.side, o.qty, o.reason) for o in orders], [("L2", "SELL", 3, "STOP")])

    def test_looking_at_the_portfolio_changes_no_number(self):
        feed, cal = Feed(self.data), self.md.calendar()
        sessions = clock.sessions(cal, feed, self.start, self.days[420], compat=False)
        runs = []
        for look in (False, True):
            r = loop.run(feed, Recorder(look), Broker(5, Models(self.risk["costs"])), SimLedger(CAPITAL, paise=True), sessions, None,
                         surv_proxy.no_surveillance, cal, **self.loop_kw())
            runs.append(r)
        pd.testing.assert_frame_equal(runs[0].nav, runs[1].nav)
        pd.testing.assert_frame_equal(runs[0].fills, runs[1].fills)
        self.assertEqual(runs[0].reasons, runs[1].reasons)

    def test_a_held_name_without_a_bar_is_valued_at_its_last_close(self):
        series = copy.deepcopy(self.data.series)
        series["L1"] = series["L1"][series["L1"].Date != self.days[404]].reset_index(drop=True)
        gap = pit.PitData(series, self.data.index.copy(), self.data.buckets)
        feed, cal = Feed(gap), self.md.calendar()
        strategy = Recorder()
        sessions = clock.sessions(cal, feed, self.start, self.days[406], compat=False)
        loop.run(feed, strategy, Broker(5, Models(self.risk["costs"])), SimLedger(CAPITAL, paise=True), sessions, None,
                 surv_proxy.no_surveillance, cal, **self.loop_kw())
        day, pv, _, _ = next(s for s in strategy.seen if s[0] == self.days[404])
        h = pv.holdings()["L1"]
        self.assertEqual((h.priced, h.close, h.value), ("last", None, h.qty * feed.prev_close("L1", day)))

    def test_a_view_without_a_portfolio_says_so(self):
        feed = Feed(self.data)
        view = loop.View(feed.at(self.days[401]), 0.0, self.md.calendar(), {}, lambda: None, list, limits=lambda: limits(1_000_000.0))
        with self.assertRaisesRegex(RuntimeError, "without a portfolio"):
            view.portfolio()
