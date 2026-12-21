"""A strategy reads its portfolio through the View: holdings with lots, unrealised P&L and days held, matching the book frame."""

from datetime import date

from app.strategy.base import Decision, Order
from backtest import surv_proxy
from backtest.engine import clock, loop
from backtest.engine.broker import Broker
from backtest.engine.execution import Models
from backtest.engine.feed import Feed
from portfolio.sim import SimLedger
from tests.backtest.helpers import CAPITAL, Engine


class Recorder:
    name, version = "recorder", "1"

    def __init__(self):
        self.seen = []

    def on_session(self, view):
        pv = view.portfolio()
        self.seen.append((view.asof, pv, view.book()))
        orders = [Order("L1", "LargeCap", "BUY", 10, "TEST")] if len(self.seen) in (1, 3) else []
        return Decision(orders, {"date": view.asof, "cash": view.cash}, [])


class ViewPortfolio(Engine):
    def test_strategy_sees_holdings_and_lots(self):
        feed, cal = Feed(self.data), self.md.calendar()
        ledger, strategy = SimLedger(CAPITAL, paise=True), Recorder()
        sessions = clock.sessions(cal, feed, self.start, self.days[410], compat=False)
        loop.run(feed, strategy, Broker(5, Models(self.risk["costs"])), ledger, sessions, None, surv_proxy.no_surveillance, cal)
        day, pv, book = strategy.seen[-1]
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
        self.assertEqual(strategy.seen[0][1].holdings(), {})
