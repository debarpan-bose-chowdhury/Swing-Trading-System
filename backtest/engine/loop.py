"""The engine's day loop: wires the feed, ledger and broker to a Strategy, one session at a time.

Each session, in this order:
1. dividends: the ledger credits the session's cash dividends on the positions of the previous close;
2. delist: the ledger writes off names whose series ended more than `delist_grace` sessions ago; with grace > 0 every other held
   name without a row on the session stays, with a DELIST_GRACE:<ticker> warning;
3. fill: the broker fills the queued orders at the session's open, then the ledger closes the session (positions settle; the
   returned cash is the figure the strategy sees, unrounded in compat as the old engine passed it);
4. strategy: on_session with the session's View;
5. submit: the decision's orders go to the broker for its signal's executionDate (the next session when there is no signal);
6. record: NAV row, warnings (each distinct warning counted once per session; BENCH_GAP:<date> on a session whose index close the
   clock carried forward), optional signal.

With compat components (SimLedger paise=False, delist_grace=0, every execution model off, compat sessions, LiveRules) a run equals
the old engine (backtest/replay.py, removed after the parity run on Beast) exactly: tests/backtest/engine/test_golden.py compares it
with that engine's stored output, tests/backtest/engine/golden.json.
"""

import math
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date

import pandas as pd

from app.risk import nav
from app.strategy.base import Order, Strategy
from backtest.engine.broker import Broker
from backtest.engine.feed import AsOf, Feed
from marketdata.core.calendar import Calendar
from portfolio.core.view import OpenOrder, PortfolioView
from portfolio.sim import FILL_COLS, SimLedger


@dataclass
class Result:
    nav: pd.DataFrame
    fills: pd.DataFrame
    reasons: list[str] = field(default_factory=list)  # why each fill happened, row-aligned with fills
    warnings: Counter = field(default_factory=Counter)  # warning -> number of sessions it was raised in
    dividends: list[dict] = field(default_factory=list)  # the ledger's dividend credits
    delisted: list[dict] = field(default_factory=list)  # the ledger's write-offs (fill + lastClose, haircut)
    restarts: list[str] = field(default_factory=list)  # sessions on which the strategy's simulated owner restarted the ladder
    signals: list[dict] = field(default_factory=list)  # the decisions' signals, with keep_signals


class View:
    """The strategy's read-only view of one session (app.strategy.base.View): the feed's as-of data, the ledger's book and the
    session's cash, the broker's open orders, portfolio(), the portfolio core's view of the session (built only when called), and
    limits(), None until the risk manager is wired in.
    Data reads are the as-of view's slices; nothing is copied here."""

    __slots__ = ("asof", "rebalance", "store", "cash", "cal", "surveillance", "members", "panels", "bench_close", "index_closes",
                 "book", "open_orders", "portfolio", "limits")

    def __init__(self, a: AsOf, cash: float, cal: Calendar, surveillance: dict, book: Callable[[], pd.DataFrame],
                 open_orders: Callable[[], list[Order]], portfolio: Callable[[], PortfolioView] | None = None):
        d = date.fromisoformat(a.asof)
        self.asof, self.store, self.cash, self.cal, self.surveillance = a.asof, a.store, cash, cal, surveillance
        self.rebalance = cal.live_rebalance_date(d) == d
        self.members, self.panels, self.bench_close, self.index_closes = a.members, a.panels, a.bench_close, a.index_closes
        self.book, self.open_orders, self.portfolio = book, open_orders, portfolio or _no_portfolio
        self.limits = _no_limits


def _no_limits() -> None:
    """No risk manager's limits in the loop yet."""
    return None


def _no_portfolio() -> PortfolioView:
    raise RuntimeError("this View was built without a portfolio")


def portfolio_view(ledger: SimLedger, feed: Feed, asof: str, open_orders: Callable[[], list[Order]]) -> Callable[[], PortfolioView]:
    """The ledger's portfolio view of asof, built when the strategy asks for it. Holdings are valued at the session's raw Close,
    else at the last finite Close before it (no look-ahead), else at cost. Its open orders are the broker's queue (with no
    execution window: the broker keeps those). Its cash is the book's, rounded to paise; View.cash is the figure before that
    rounding that the old engine handed the strategy, so the two may differ by less than a paisa. Its twr_index and drawdown are
    None: the NAV rows are the strategy's own."""

    def build() -> PortfolioView:
        held = list(ledger.positions())
        closes = {t: c for t in held if (b := feed.bar(t, asof)) is not None and math.isfinite(c := b["Close"])}
        last = {t: c for t in held if t not in closes and (c := feed.prev_close(t, asof)) is not None and math.isfinite(c)}
        pv = ledger.view(asof, closes, last=last)
        orders = tuple(OpenOrder("", o.ticker, o.side, o.qty, "", "", o.reason) for o in open_orders())
        return replace(pv, _orders=orders)

    return build


def run(feed: Feed, strategy: Strategy, broker: Broker, ledger: SimLedger, sessions: list[str], dividends, surveillance, cal: Calendar, *,
        delist_grace: int = 5, haircut: float = 0.0, progress=None, keep_signals: bool = False) -> Result:
    """Simulate `sessions` (ascending ISO dates, from clock.sessions) and return what happened.

    dividends: backtest.dividends.Dividends or None. surveillance: callable(asof) -> the surveillance dict the strategy sees.
    delist_grace / haircut: SimLedger.delist's grace (in sessions; compat 0) and write-off haircut. progress: optional
    callable(done, total, asof), called about once per percent of the sessions and on the last one.
    """
    result = Result(pd.DataFrame(), pd.DataFrame())
    rows: list[dict] = []
    step = max(1, len(sessions) // 100)
    for n, asof in enumerate(sessions, 1):
        if dividends is not None:
            result.dividends += ledger.credit_dividends(dividends, asof)
        result.delisted += ledger.delist(asof, feed, delist_grace, haircut, sessions)
        fill_warnings = broker.fill(asof, feed, ledger)
        cash = ledger.close_session()
        decision = strategy.on_session(View(feed.at(asof), cash, cal, surveillance(asof), ledger.book, broker.open_orders,
                                            portfolio_view(ledger, feed, asof, broker.open_orders)))
        sig = decision.signal
        if sig is not None:
            execution_date = sig["executionDate"]
        else:
            execution_date = sessions[n] if n < len(sessions) else cal.execution_date(date.fromisoformat(asof)).isoformat()
        broker.submit(asof, execution_date, decision.orders)
        rows.append(decision.nav_row)
        gap = {f"BENCH_GAP:{asof}"} if asof in feed.carried else set()  # the index had no row: the previous close was carried
        result.warnings.update(set(fill_warnings) | set(decision.warnings) | set(ledger.warnings) | gap)
        if keep_signals and sig is not None:
            result.signals.append(sig)
        if progress and (n % step == 0 or n == len(sessions)):
            progress(n, len(sessions), asof)
    result.nav = pd.DataFrame(rows, columns=nav.NAV_COLS)
    result.fills = pd.DataFrame(ledger.fills, columns=FILL_COLS)
    result.reasons = list(ledger.reasons)
    result.restarts = list(getattr(strategy, "restarts", []))
    return result
