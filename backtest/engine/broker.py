"""The engine's broker: the queue of submitted orders and their fill at each session's open, through execution.execute and the ledger.

With every model off it fills exactly as the old engine did (the same fills, warnings and cash; tests/backtest/engine/old_core.json
holds the old engine's fills for tests/backtest/engine/test_broker.py):
- an order may fill from its execution date on, and lives `lifetime_days` calendar days from the session that submitted it (today's
  shadow.carryOverDays); an older one is dropped. Until then a missing open is retried each session, as is an order that filled
  nothing (a sell with nothing held, a buy that cash could not cover at all);
- orders fill oldest submission first, in list order within one submission (priority is the strategy's business: it already
  ordered its list);
- an order is skipped when its ticker and side last filled on or after its execution date (a STOP repeats daily until the
  position is gone), and a ticker and side fills at most once per session;
- a filled order is done, even when cash shrank it.

With the volume cap or a circuit lock on, what execute held back is a remainder: it keeps its parent's submit date (and so expires
with it) and is exempt from the last-fill skip, but still fills at most once per ticker and side per session. A new order for the
same ticker and side replaces it, so a STOP re-issued every day never adds to an unfilled remainder; a sell remainder is dropped
once nothing is held. Through submit alone, two orders for the same ticker and side, neither a remainder, coexist as in the old
engine (the skip rule picks; test_broker's parity tests hold that).

The backtest loop goes further, as the live owner places each day's orders from that day's reviewed signal only: after each fill it
takes every pending order (pending()), drops those a new order of the same ticker and side replaces (plain or remainder), has the
risk manager review the rest together with the new orders, and puts back only what the review approved (requeue()): each at its
reviewed quantity with its own submit date (its expiry), execution date and remainder flag; the refused ones are gone.
"""

import math
from dataclasses import dataclass, replace
from datetime import date
from typing import Protocol

from backtest.engine.execution import Models, execute
from backtest.engine.strategy import Order


class FillFeed(Protocol):
    """What fill reads of the market (backtest.engine.feed.Feed)."""

    def open(self, t: str, day: str) -> float | None: ...

    def bar(self, t: str, day: str) -> dict[str, float] | None: ...

    def prev_close(self, t: str, day: str) -> float | None: ...

    def adv_value(self, t: str, day: str, n: int = 20) -> float: ...


class FillLedger(Protocol):
    """What fill reads and writes of the book (portfolio.sim.SimLedger)."""

    @property
    def cash(self) -> float: ...

    @property
    def last_fill(self) -> dict[tuple[str, str], str]: ...

    def held(self, ticker: str) -> int: ...

    def apply(self, fill: dict, reason: str) -> None: ...


@dataclass(frozen=True)
class Pending:
    """One queued order: the session that submitted it (a remainder keeps its parent's, and so its expiry), the first session it may
    fill on, the order and whether it is what execute held back of an earlier fill."""

    asof: str
    execution_date: str
    order: Order
    remainder: bool = False


class Broker:
    def __init__(self, lifetime_days: int, models: Models, adv_days: int = 20):
        self.lifetime_days, self.models, self.adv_days = lifetime_days, models, adv_days
        self._queue: list[Pending] = []

    def submit(self, asof: str, execution_date: str, orders: list[Order]) -> None:
        """Queue a session's orders; each replaces any pending remainder of the same ticker and side.

        The replacement happens at submission, even when the new order is not due yet (its execution date is a later session than
        the next one): the remainder then sells or buys nothing in the sessions before that date."""
        new = {(o.ticker, o.side) for o in orders}
        self._queue = [e for e in self._queue if not (e.remainder and (e.order.ticker, e.order.side) in new)]
        self._queue += [Pending(asof, execution_date, o) for o in orders]

    def pending(self) -> list[Pending]:
        """The queue as it stands, oldest submission first (a copy: change it through requeue)."""
        return list(self._queue)

    def requeue(self, pending: list[Pending]) -> None:
        """Replace the queue with `pending` (a review's result: pending() entries kept, possibly at a lower quantity), in that order.
        New orders still come in through submit."""
        self._queue = list(pending)

    def open_orders(self) -> list[Order]:
        """The orders still queued (remainders with their remaining qty), oldest submission first."""
        return [e.order for e in self._queue]

    def fill(self, asof: str, feed: FillFeed, ledger: FillLedger) -> list[str]:
        """Fill the queue at asof's open into the ledger (ledger.apply; the caller then closes the session). Returns the session's
        warnings, deduplicated in first-seen order: execute's (SHADOW_NO_OPEN, SHADOW_SHORTFALL, CIRCUIT_LOCK) and VOLUME_CAP:<ticker>
        whenever the cap held shares back."""
        day = date.fromisoformat(asof)
        warnings: list[str] = []
        filled: set[tuple[str, str]] = set()
        keep: list[Pending] = []
        for e in self._queue:
            if (day - date.fromisoformat(e.asof)).days > self.lifetime_days:
                continue  # expired
            if e.asof >= asof or e.execution_date > asof:
                keep.append(e)  # not yet due
                continue
            o = e.order
            key = (o.ticker, o.side)
            if key in filled or (not e.remainder and ledger.last_fill.get(key, "") >= e.execution_date):
                # already filled this session, or since its execution date: a plain order can never fill now (last_fill only grows,
                # and this session's fill sets it to asof >= its execution date); a remainder waits for the next session
                if e.remainder:
                    keep.append(e)
                continue
            held = ledger.held(o.ticker)
            if e.remainder and o.side == "SELL" and held <= 0:
                continue  # nothing left to sell: never let a stale remainder sell a later position
            fill, remaining, warning = execute({"ticker": o.ticker, "bucket": o.bucket, "side": o.side, "qty": o.qty},
                                               *self._market(o.ticker, asof, feed), ledger.cash, held, self.models)
            if warning:
                warnings.append(warning)
            if remaining > 0 and not (warning or "").startswith("CIRCUIT_LOCK:"):
                warnings.append(f"VOLUME_CAP:{o.ticker}")
            if fill is not None:
                ledger.apply({**fill, "ticker": o.ticker, "bucket": o.bucket, "side": o.side, "date": asof}, o.reason)
                filled.add(key)
            if remaining > 0:
                keep.append(Pending(e.asof, e.execution_date, replace(o, qty=remaining), remainder=True))
            elif fill is None:
                keep.append(e)  # nothing filled and nothing held back (no open, no cash, nothing held): retried as today
        self._queue = keep
        return list(dict.fromkeys(warnings))

    def _market(self, t: str, asof: str, feed: FillFeed) -> tuple[dict, float | None, float]:
        """(bar, prev_close, adv_value) for execute, reading only what the models on need: just the open with every model off."""
        m = self.models
        if m.volume_cap is None and m.circuit is None:
            bar = {"Open": feed.open(t, asof)}
        else:
            bar = feed.bar(t, asof) or dict.fromkeys(("Open", "High", "Low", "Close", "Volume"))
        prev = feed.prev_close(t, asof) if m.circuit is not None else None
        adv = feed.adv_value(t, asof, self.adv_days) if m.slippage is not None else math.nan
        return bar, prev, adv
