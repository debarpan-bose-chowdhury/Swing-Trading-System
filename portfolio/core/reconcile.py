"""Make the book's quantities match the broker's holdings (design §6.5, sync step 7). Pure: returns events and digest lines.

Quantities decide, over both parts together. A gap left after the store's corporate actions is:
- MISSED_BUY: a `Buy` BROKER_AVG (UNKNOWN on the first sync for a holding the book has never seen, booked in the own part)
  at the price implied by the broker's average, `(broker_qty * broker_avg - book_qty * book_avg) / extra`, or the day's close
  when that price is not positive or lies outside the day's low-high (how Angel One averages after a partial sale is not
  verified yet), or the broker's average when no bar is known. It goes to the part routing gives a buy.
- MISSED_SELL: a `Sell` ESTIMATED at the last known LTP (the book's average when none), from the own part first, then the
  strategy part. A later Correct event replaces the estimate with the contract note's price.
- ACTION_GAP: the gap is what a corporate action with its ex-date today would explain (the broker has not applied it yet, or
  the store has not got it). Flagged for Deba and still booked as a missed buy or sell, so the book always matches the broker.
"""

import math
from collections.abc import Callable, Mapping

from portfolio.core.book import Book
from portfolio.core.events import Event
from portfolio.core.routing import route

Bar = tuple[float, float, float]  # the day's low, high and close


def _held(book: Book, ticker: str) -> tuple[int, float]:
    """(qty over both parts, their weighted average cost)."""
    qty, cost = 0, 0.0
    for part in ("strategy", "own"):
        p = book.position(ticker, part)
        if p is not None and p.qty > 0:
            qty, cost = qty + p.qty, cost + p.qty * p.avg
    return qty, (cost / qty if qty else 0.0)


def _explained(book_qty: int, broker_qty: int, ratio: float | None) -> bool:
    if not ratio or book_qty <= 0:
        return False
    return broker_qty in (math.floor(book_qty * ratio + 1e-9), math.floor(book_qty / ratio + 1e-9))


def missed_buy_price(book_qty: int, book_avg: float, broker_qty: int, broker_avg: float, bar: Bar | None) -> float:
    """The implied price of the shares the book is missing, checked against the day's bar (see the module docstring)."""
    extra = broker_qty - book_qty
    implied = (broker_qty * broker_avg - book_qty * book_avg) / extra
    if bar is None:
        return implied if implied > 0 else broker_avg
    low, high, close = bar
    return implied if implied > 0 and low <= implied <= high else close


def reconcile(book: Book, observed: Mapping[str, tuple[int, float]], day: str, run_id: str,
              last_ltp: Callable[[str], float | None], day_bar: Callable[[str], Bar | None],
              actions_today: Mapping[str, float], first_sync: bool, ignore: frozenset[str] = frozenset()) -> tuple[list[Event], list[str]]:
    """Events that make book match observed (ticker -> (qty, average price) at the broker) on day, and the digest lines.
    actions_today: ticker -> share ratio (new shares per old) of a split or bonus with its ex-date today. Call it after the
    day's fills and actions are applied and the session closed."""
    events, lines = [], []
    tickers = {t for part in ("strategy", "own") for t in book.positions(part)} | {t for t, (q, _) in observed.items() if q > 0}
    for t in sorted(tickers):
        bq, ba = _held(book, t)
        oq, oa = observed.get(t, (0, 0.0))
        if oq == bq:
            continue
        if _explained(bq, oq, actions_today.get(t)):
            lines.append(f"ACTION_GAP {t}: book {bq} -> broker {oq}, what today's corporate action would explain; booked as a "
                         f"missed {'buy' if oq > bq else 'sell'}: check the broker and the market data store")
        if oq > bq:
            extra = oq - bq
            unknown = first_sync and bq == 0
            price = missed_buy_price(bq, ba, oq, oa, day_bar(t))
            part = "own" if unknown else route("BUY", t, day, book, ignore)[0]
            source = "UNKNOWN" if unknown else "BROKER_AVG"
            events.append(Event(book.portfolio, part, day, "Buy", f"ADJ-{day}-{t}-{source}", {"ticker": t, "qty": extra, "price": price,
                                "charges": 0.0, "cashDelta": -extra * price}, source, run_id))
            lines.append(f"{'UNSEEDED' if unknown else 'MISSED_BUY'} {t}: book {bq} -> broker {oq}, {extra} share(s) at {price:.2f} "
                         f"in the {part} part")
            continue
        left = bq - oq
        price = last_ltp(t) or ba
        for part in ("own", "strategy"):
            take = min(left, book.held(t, part))
            if take <= 0:
                continue
            events.append(Event(book.portfolio, part, day, "Sell", f"ADJ-{day}-{t}-ESTIMATED-{part}", {"ticker": t, "qty": take,
                                "price": price, "charges": 0.0, "cashDelta": take * price}, "ESTIMATED", run_id))
            left -= take
        lines.append(f"MISSED_SELL {t}: book {bq} -> broker {oq}, {bq - oq} share(s) booked at an estimated {price:.2f}; "
                     "correct it from the contract note (corrections.csv)")
    return events, lines
