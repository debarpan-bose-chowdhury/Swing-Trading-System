"""The engine's day loop: wires the feed, ledger and broker to a Strategy, one session at a time, with the risk manager (risk.core)
between the strategy and the broker.

Each session, in this order:
1. dividends: the ledger credits the session's cash dividends on the positions of the previous close;
2. delist: the ledger writes off names whose series ended more than `delist_grace` sessions ago; with grace > 0 every other held
   name without a row on the session stays, with a DELIST_GRACE:<ticker> warning;
3. fill: the broker fills the queued orders at the session's open, then the ledger closes the session (positions settle; the
   returned cash is the figure the strategy sees, unrounded in compat as the old engine passed it);
4. owner restart: with restart_after, a drawdown cap locked at 0% for that many sessions is restarted that day (the account's
   drawdown.restartFrom set to the session, as the owner would after `python -m risk accept`);
5. strategy: on_session with the session's View; View.limits() is the risk manager's room before any order (risk.core.manager.limits
   on the session's facts, risk_facts.py), built only when the strategy asks;
6. review: one proposal goes to risk.core.manager.review with the session's facts (holdings with the decision's stops): the
   decision's orders, then every order still pending in the broker after the fill (no open, no cash, a volume or circuit
   remainder, not due yet) that no new order of the same ticker and side replaces, in queue order; a pending buy carries the
   decision's stop for its ticker, else its own. The review's result replaces the queue: an approved or trimmed pending order stays
   at the reviewed quantity with its own submit date (expiry), execution date and remainder flag, a refused one is dropped; the
   approved and trimmed new orders and the risk manager's own sells go in for the signal's executionDate (the next session when
   there is no signal). Nothing unreviewed is ever filled, as live, where the owner places each day's orders from that day's
   reviewed signal;
7. record: NAV row (its rung the drawdown cap's), warnings (each distinct warning counted once per session; the strategy's, the
   review's, BENCH_GAP:<date> on a session whose index close the clock carried forward, and per verdict REFUSED:<rule>,
   TRIMMED:<rule> or RISK_SELL:<reason> counted once per order), optional signal (its ladder and exposure figures the review's)
   and verdicts.

tests/backtest/engine/golden.json holds this loop's runs on the synthetic world (re-baselined when the risk manager joined it).
"""

import math
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import date
from functools import partial

import pandas as pd

from app.risk import nav
from app.strategy.base import Order, Strategy
from backtest.engine import risk_facts
from backtest.engine.broker import Broker, Pending
from backtest.engine.feed import AsOf, Feed
from marketdata.core.calendar import Calendar
from portfolio.core.view import OpenOrder, PortfolioView
from portfolio.sim import FILL_COLS, SimLedger
from risk.core import manager
from risk.core.account import Account
from risk.core.checks import FALLBACK_BUCKET
from risk.core.drawdown import CapState, Stepper, volatility_cap
from risk.core.manager import Caps, LimitsView, Review
from risk.core.ports import ChargeModel, Facts, ProposedOrder, Surveillance


@dataclass
class Result:
    nav: pd.DataFrame
    fills: pd.DataFrame
    reasons: list[str] = field(default_factory=list)  # why each fill happened, row-aligned with fills
    # warning -> sessions it was raised in; REFUSED:<rule>, TRIMMED:<rule> and RISK_SELL:<reason> count orders (a pending order once
    # for each session it is reviewed again)
    warnings: Counter = field(default_factory=Counter)
    dividends: list[dict] = field(default_factory=list)  # the ledger's dividend credits
    delisted: list[dict] = field(default_factory=list)  # the ledger's write-offs (fill + lastClose, haircut)
    restarts: list[str] = field(default_factory=list)  # sessions on which the simulated owner restarted a drawdown cap locked at 0%
    signals: list[dict] = field(default_factory=list)  # the decisions' signals, with keep_signals
    # with keep_signals, every verdict of the review: asof, ticker, side, status, rule, qty_in, qty_out, reason
    verdicts: list[dict] = field(default_factory=list)


class View:
    """The strategy's read-only view of one session (app.strategy.base.View): the feed's as-of data, the ledger's book and the
    session's cash, the broker's open orders, portfolio(), the portfolio core's view of the session (built only when called), and
    limits(), the risk manager's room before any order (built only when called; None when the View was built without one).
    Data reads are the as-of view's slices; nothing is copied here."""

    __slots__ = ("asof", "rebalance", "store", "cash", "cal", "surveillance", "members", "panels", "bench_close", "index_closes",
                 "book", "open_orders", "portfolio", "limits")

    def __init__(self, a: AsOf, cash: float, cal: Calendar, surveillance: dict, book: Callable[[], pd.DataFrame],
                 open_orders: Callable[[], list[Order]], portfolio: Callable[[], PortfolioView] | None = None,
                 limits: Callable[[], LimitsView | None] | None = None):
        d = date.fromisoformat(a.asof)
        self.asof, self.store, self.cash, self.cal, self.surveillance = a.asof, a.store, cash, cal, surveillance
        self.rebalance = cal.live_rebalance_date(d) == d
        self.members, self.panels, self.bench_close, self.index_closes = a.members, a.panels, a.bench_close, a.index_closes
        self.book, self.open_orders, self.portfolio = book, open_orders, portfolio or _no_portfolio
        self.limits = limits or _no_limits


def _no_limits() -> None:
    """A View built without the risk manager's limits."""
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


class Guard:
    """The risk manager in the loop: the account (its drawdown restarted by the simulated owner), the charge model, the run's own
    NAV series and the drawdown cap seen last. The caps come from a drawdown Stepper kept across the run (one new day a session,
    where the live run replays the whole series: the same code, risk.core.drawdown) and are worked out once a session; a new
    restartFrom starts a fresh Stepper over the whole series, as a replay under the new rule would."""

    def __init__(self, account: Account, charges: ChargeModel, restart_after: int | None):
        self.account, self.charges, self.restart_after = account, charges, restart_after
        self.series = risk_facts.Series()
        self.cap: CapState | None = None
        self.bucket: dict[str, str] = {}  # the last review's buckets by ticker
        self.lock: tuple[str, int] | None = None  # (the lock's day, the session number it was first seen on)
        self._stepper: Stepper | None = None
        self._stepped = 0  # the days of the series the stepper has seen
        self._caps: tuple[str, Caps] | None = None  # (session, its caps) under the stepper's rule

    def restart(self, asof: str, n: int) -> bool:
        """Restart a drawdown cap locked at 0% for restart_after sessions, from asof (the account's drawdown.restartFrom)."""
        if self.restart_after is None or self.cap is None or not self.cap.locked:
            return False
        if self.lock is None or self.lock[0] != self.cap.locked_since:
            self.lock = (self.cap.locked_since, n - 1)  # first seen in the previous session's review
        if n - self.lock[1] < self.restart_after:
            return False
        self.account = replace(self.account, drawdown=replace(self.account.drawdown, restart_from=asof))
        return True

    def caps(self, book: risk_facts.Session) -> Caps:
        """The session's drawdown and volatility caps (manager.caps of its facts), stepping only the days not seen yet."""
        rule = self.account.drawdown
        if self._stepper is None or self._stepper.rule != rule:
            self._stepper, self._stepped, self._caps = Stepper(rule), 0, None
        if self._caps is None or self._caps[0] != book.asof:
            for day, value in book.twr[self._stepped:]:
                self._stepper.step(day, value, day in book.rebalance_days)
            self._stepped = len(book.twr)
            window = self.account.vol_window_days
            vol = volatility_cap(self.account.vol_target_pct, window, book.twr[-(window + 1):])
            self._caps = (book.asof, Caps(self._stepper.state(), vol))
        return self._caps[1]

    def facts(self, feed: Feed, book: risk_facts.Session, members: dict, surv: Surveillance, stops: dict[str, float],
              proposed=()) -> Facts:
        return risk_facts.facts(feed, book, members, surv, stops, proposed, self.account.liquidity_adv_days, self.charges)

    def limits(self, feed: Feed, book: risk_facts.Session, members: dict, surv: Surveillance, stops: dict[str, float]) -> LimitsView:
        """The room before the session's orders, with the previous decision's stops (today's are not known yet)."""
        return manager.limits(self.account, self.facts(feed, book, members, surv, stops), self.caps(book))

    def review(self, feed: Feed, book: risk_facts.Session, members: dict, surv: Surveillance, proposal: list[ProposedOrder],
               stops: dict[str, float]) -> Review:
        """The proposal reviewed with the decision's stops on the holdings; keeps the drawdown cap for the next restart check."""
        facts = self.facts(feed, book, members, surv, stops, (o.ticker for o in proposal))
        review = manager.review(self.account, proposal, facts, self.caps(book))
        self.cap = review.limits.drawdown
        self.bucket = dict(facts.bucket)
        return review


def _carried(new: list[Order], pending: list[Pending]) -> list[Pending]:
    """The pending orders the review sees again: those no new order of the same ticker and side replaces, in queue order."""
    replaced = {(o.ticker, o.side) for o in new}
    return [p for p in pending if (p.order.ticker, p.order.side) not in replaced]


def _proposal(new: list[Order], carried: list[Pending], stops: dict[str, float]) -> list[ProposedOrder]:
    """The new orders, then the carried ones; a carried buy with the decision's stop for its ticker, else the one it was sent with."""
    def stop(o: Order) -> float | None:
        return stops.get(o.ticker, o.stop) if o.side == "BUY" else o.stop

    return [ProposedOrder(o.ticker, o.side, o.qty, o.reason, o.priority, o.stop) for o in new] + \
        [ProposedOrder(o.ticker, o.side, o.qty, o.reason, o.priority, stop(o)) for o in (p.order for p in carried)]


def _queue(review: Review, new: list[Order], carried: list[Pending], bucket: dict[str, str]) -> tuple[list[Pending], list[Order]]:
    """The review's orders split for the broker: (the carried orders it approved or trimmed, at its quantity and stop, in queue
    order; the orders to submit: the risk manager's sells, then the approved and trimmed new orders, in the review's order). An order
    gets the strategy's bucket for its ticker, else the store's (SmallCap for a name in none, as the review sized it).

    The review's orders name each ticker once (a later order of a ticker in the proposal is refused as a repeat, and a risk sell
    refuses the strategy's orders on its ticker), so each approved order is the first proposal order of its ticker."""
    first: dict[str, int | None] = {}  # ticker -> the index in carried of its first proposal order (None: a new order)
    own: dict[str, str] = {}
    for o in new:
        first.setdefault(o.ticker, None)
        own.setdefault(o.ticker, o.bucket)
    for i, p in enumerate(carried):
        first.setdefault(p.order.ticker, i)
        own.setdefault(p.order.ticker, p.order.bucket)
    risk = {v.ticker for v in review.verdicts if v.status == "RISK_SELL"}
    kept: dict[int, Pending] = {}
    submit: list[Order] = []
    for o in review.orders:
        i = None if o.ticker in risk else first[o.ticker]
        if i is not None:
            kept[i] = replace(carried[i], order=replace(carried[i].order, qty=o.qty, stop=o.stop))
        else:
            submit.append(Order(o.ticker, own.get(o.ticker) or bucket.get(o.ticker, FALLBACK_BUCKET), o.side, o.qty, o.reason,
                                o.priority, o.stop))
    return [kept[i] for i in sorted(kept)], submit


def _signal(sig: dict, review: Review, account: Account) -> dict:
    """The decision's signal with the figures the risk manager now owns: ladder (the drawdown cap: rung for steps, None for cushion;
    maxInvestedPct the cap; reRiskEligible None; flatLocked a cap locked at 0%), nav.peakIndex and drawdownPct, and exposure's
    ladderCap, finalCap (the lower of the strategy's regime cap and the invested cap) and heat (after the risk manager's sells,
    before the strategy's orders, as a share of the sizing base)."""
    lim, dd = review.limits, review.limits.drawdown
    heat = account.heat_cap_pct * lim.base_inr - lim.heat_room_inr
    exposure = sig.get("exposure") or {}
    regime = exposure.get("regimeCap", 1.0)
    return {**sig, "ladder": {"rung": dd.rung, "maxInvestedPct": dd.cap, "reRiskEligible": None, "flatLocked": dd.locked},
            "nav": {**(sig.get("nav") or {}), "peakIndex": dd.peak, "drawdownPct": dd.drawdown_pct},
            "exposure": {**exposure, "ladderCap": dd.cap, "finalCap": min(regime, lim.invested_cap_pct),
                         "heatPct": round(heat / lim.base_inr, 4) if lim.base_inr > 0 else 0.0, "heatCapPct": account.heat_cap_pct}}


def run(feed: Feed, strategy: Strategy, broker: Broker, ledger: SimLedger, sessions: list[str], dividends, surveillance, cal: Calendar, *,
        account: Account, charges: ChargeModel, delist_grace: int = 5, haircut: float = 0.0, restart_after: int | None = None,
        progress=None, keep_signals: bool = False) -> Result:
    """Simulate `sessions` (ascending ISO dates, from clock.sessions) and return what happened.

    dividends: backtest.dividends.Dividends or None. surveillance: callable(asof) -> the surveillance dict the strategy sees (and the
    review reads). account: the parsed account.json every order is reviewed against; charges: the cost model the review prices
    orders with (risk_facts.Charges). delist_grace / haircut: SimLedger.delist's grace (in sessions; compat 0) and write-off
    haircut. restart_after: sessions a drawdown cap locked at 0% waits before the simulated owner restarts it (None: never, the live
    behaviour). progress: optional callable(done, total, asof), called about once per percent of the sessions and on the last one.
    """
    result = Result(pd.DataFrame(), pd.DataFrame())
    guard = Guard(account, charges, restart_after)
    rows: list[dict] = []
    step = max(1, len(sessions) // 100)
    stops: dict[str, float] = {}  # the previous decision's stops: the limits before today's decision
    for n, asof in enumerate(sessions, 1):
        if dividends is not None:
            result.dividends += ledger.credit_dividends(dividends, asof)
        result.delisted += ledger.delist(asof, feed, delist_grace, haircut, sessions)
        fill_warnings = broker.fill(asof, feed, ledger)
        cash = ledger.close_session()
        if guard.restart(asof, n):
            result.restarts.append(asof)
        a, surv = feed.at(asof), surveillance(asof)
        book = risk_facts.session(feed, ledger, asof, cash, guard.series, cal)
        surv_facts, members = risk_facts.surveillance(surv, asof, cal), a.members()
        limits = _once(partial(guard.limits, feed, book, members, surv_facts, stops))
        decision = strategy.on_session(View(a, cash, cal, surv, ledger.book, broker.open_orders,
                                            portfolio_view(ledger, feed, asof, broker.open_orders), limits))
        stops = dict(decision.stops)
        carried = _carried(decision.orders, broker.pending())
        review = guard.review(feed, book, members, surv_facts, _proposal(decision.orders, carried, stops), stops)
        guard.series.record(book)
        sig = decision.signal
        if sig is not None:
            execution_date = sig["executionDate"]
        else:
            execution_date = sessions[n] if n < len(sessions) else cal.execution_date(date.fromisoformat(asof)).isoformat()
        kept, new = _queue(review, decision.orders, carried, guard.bucket)
        broker.requeue(kept)
        broker.submit(asof, execution_date, new)
        rows.append({**decision.nav_row, "rung": review.limits.drawdown.rung})
        gap = {f"BENCH_GAP:{asof}"} if asof in feed.carried else set()  # the index had no row: the previous close was carried
        result.warnings.update(set(fill_warnings) | set(decision.warnings) | set(ledger.warnings) | set(review.warnings) | gap)
        result.warnings.update(f"{v.status}:{v.rule}" for v in review.verdicts if v.status != "APPROVED")
        if keep_signals:
            if sig is not None:
                result.signals.append(_signal(sig, review, guard.account))
            result.verdicts += [{"asof": asof, "ticker": v.ticker, "side": v.side, "status": v.status, "rule": v.rule, "qty_in": v.qty_in,
                                 "qty_out": v.qty_out, "reason": v.reason} for v in review.verdicts]
        if progress and (n % step == 0 or n == len(sessions)):
            progress(n, len(sessions), asof)
    result.nav = pd.DataFrame(rows, columns=nav.NAV_COLS)
    result.fills = pd.DataFrame(ledger.fills, columns=FILL_COLS)
    result.reasons = list(ledger.reasons)
    return result


def _once[T](build: Callable[[], T]) -> Callable[[], T]:
    """build, called at most once (the strategy may ask for its limits more than once a session)."""
    done: list[T] = []

    def get() -> T:
        if not done:
            done.append(build())
        return done[0]

    return get
