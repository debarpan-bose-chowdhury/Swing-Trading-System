"""Make the book's quantities match the broker's holdings (design §6.5, sync step 7). Pure: returns events and digest lines.

Call it after the day's fills and the store's corporate actions are applied and the session is closed (pending fills refused).
Quantities decide, over both parts together. A gap is one of:
- UNSEEDED: on the first sync, a holding the book has never seen: a `Buy` UNKNOWN in the own part at the broker's average
  (the cost of shares bought long ago, not today's price).
- MISSED_BUY: a `Buy` BROKER_AVG at the price implied by the broker's average, `(broker_qty * broker_avg - book_qty * book_avg)
  / extra`, or the day's close when that is not positive or lies outside the day's low-high (how Angel One averages after a
  partial sale is not verified yet), else the last LTP, else the broker's average. It goes to the part routing gives a buy.
- MISSED_SELL: a `Sell` ESTIMATED at the last known LTP (the book's average when none); from the strategy part first when an
  open SELL intent names the ticker, otherwise from the own part first. A later Correct event replaces the estimate.
- ACTION_GAP: the gap looks like a corporate action: one with its ex-date since the last sync explains it (the broker has not
  applied it yet), or the holding's value is unchanged within tolerance (the store does not have it). Nothing is booked, so
  no trade, cash or P&L is invented; the ticker is returned as held back and the sync is partial until the broker or the
  store catches up. A gap that stays is Deba's to fix (a Move or a correction, or the market data store).
- UNPRICED: a missed buy with no positive price from any source: not booked, held back like an ACTION_GAP.

A split floors each part's lots separately, so a holding in both parts can be a share short of the broker after a split
with a fraction (3 + 3 shares at 1.5 make 4 + 4, the broker 9): reconcile books that share as a missed buy.
"""

import math
from collections.abc import Callable, Mapping

from portfolio.core.book import Book
from portfolio.core.events import Event
from portfolio.core.routing import route

Bar = tuple[float, float, float]  # the day's low, high and close
TOLERANCE = 0.01  # the holding's value at the broker within 1% of the book's: a corporate action, not a trade


def _held(book: Book, ticker: str) -> tuple[int, float]:
    """(qty over both parts, their weighted average cost)."""
    qty, cost = 0, 0.0
    for part in ("strategy", "own"):
        p = book.position(ticker, part)
        if p is not None and p.qty > 0:
            qty, cost = qty + p.qty, cost + p.qty * p.avg
    return qty, (cost / qty if qty else 0.0)


def explained(book_qty: int, broker_qty: int, ratio: float | None) -> bool:
    """Whether a split or bonus of ratio (shares after per share before, as marketdata: a 1:5 split 5.0, a 1:1 bonus 2.0)
    turns one quantity into the other: the book has applied it and the broker not yet, or the other way round."""
    if not ratio or ratio <= 0:
        return False
    return math.floor(broker_qty * ratio + 1e-9) == book_qty or math.floor(book_qty * ratio + 1e-9) == broker_qty


def _value_kept(bq: int, ba: float, oq: int, oa: float, tol: float) -> bool:
    return bq > 0 and oq > 0 and abs(oq * oa - bq * ba) <= tol * bq * ba


def missed_buy_price(book_qty: int, book_avg: float, broker_qty: int, broker_avg: float, bar: Bar | None,
                     ltp: float | None = None) -> float | None:
    """The price of the shares the book is missing (see the module docstring), or None when no source gives a positive one."""
    implied = (broker_qty * broker_avg - book_qty * book_avg) / (broker_qty - book_qty)
    if bar is not None and implied > 0 and bar[0] <= implied <= bar[1]:
        return implied
    if bar is None and implied > 0:
        return implied
    for price in (bar[2] if bar else None, ltp, broker_avg):
        if price is not None and price > 0:
            return price
    return None


def reconcile(book: Book, observed: Mapping[str, tuple[int, float]], day: str, run_id: str,
              last_ltp: Callable[[str], float | None], day_bar: Callable[[str], Bar | None],
              actions: Mapping[str, float], first_sync: bool, ignore: frozenset[str] = frozenset(),
              tol: float = TOLERANCE) -> tuple[list[Event], list[str], set[str]]:
    """(events that make book match observed, digest lines, tickers held back) for day. observed: ticker -> (qty, average
    price) at the broker. actions: ticker -> ratio of a split or bonus with its ex-date since the last sync."""
    if book.pending:
        raise RuntimeError("reconcile after the session is closed: the book has pending fills")
    events, lines, held_back = [], [], set()
    tickers = {t for part in ("strategy", "own") for t in book.positions(part)} | {t for t, (q, _) in observed.items() if q > 0}
    for t in sorted(tickers):
        bq, ba = _held(book, t)
        oq, oa = observed.get(t, (0, 0.0))
        if oq == bq:
            continue
        if explained(bq, oq, actions.get(t)) or _value_kept(bq, ba, oq, oa, tol):
            why = "a corporate action since the last sync explains it" if explained(bq, oq, actions.get(t)) else \
                "the holding's value is unchanged, so it looks like a corporate action the market data store does not have"
            lines.append(f"ACTION_GAP {t}: book {bq}, broker {oq}: {why}; nothing booked until the broker or the store catches up")
            held_back.add(t)
            continue
        if oq > bq:
            unknown = first_sync and bq == 0
            if unknown:
                price = oa if oa > 0 else missed_buy_price(0, 0.0, oq, oa, day_bar(t), last_ltp(t))
            else:
                price = missed_buy_price(bq, ba, oq, oa, day_bar(t), last_ltp(t))
            if price is None:
                lines.append(f"UNPRICED {t}: book {bq}, broker {oq}: no price for the missing shares; nothing booked")
                held_back.add(t)
                continue
            extra = oq - bq
            part = "own" if unknown else route("BUY", t, day, book, ignore)[0]
            source = "UNKNOWN" if unknown else "BROKER_AVG"
            events.append(Event(book.portfolio, part, day, "Buy", f"ADJ-{day}-{t}-{source}-{part}-{oq}", {"ticker": t, "qty": extra,
                                "price": price, "charges": 0.0, "cashDelta": -extra * price}, source, run_id))
            lines.append(f"{'UNSEEDED' if unknown else 'MISSED_BUY'} {t}: book {bq} -> broker {oq}, {extra} share(s) at {price:.2f} "
                         f"in the {part} part")
            continue
        left = bq - oq
        price = last_ltp(t) or ba
        order = ("strategy", "own") if t not in ignore and _sell_intent(book, t, day) else ("own", "strategy")
        for part in order:
            take = min(left, book.held(t, part))
            if take <= 0:
                continue
            events.append(Event(book.portfolio, part, day, "Sell", f"ADJ-{day}-{t}-ESTIMATED-{part}-{oq}", {"ticker": t, "qty": take,
                                "price": price, "charges": 0.0, "cashDelta": take * price}, "ESTIMATED", run_id))
            left -= take
        lines.append(f"MISSED_SELL {t}: book {bq} -> broker {oq}, {bq - oq} share(s) booked at an estimated {price:.2f}; "
                     "correct it from the contract note (corrections.csv)")
    return events, lines, held_back


def _sell_intent(book: Book, ticker: str, day: str) -> bool:
    return any(e.part == "strategy" and e.get("side") == "SELL" and e.get("ticker") == ticker and e.get("executionDate") <= day for e in book.open_intents(day))
