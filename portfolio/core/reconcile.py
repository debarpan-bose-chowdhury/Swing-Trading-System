"""Make the book's quantities match the broker's holdings (design §6.5, sync step 7). Pure: returns events and digest lines.
`reconcile` covers the delivery shares; `reconcile_contracts` and `close_expired` (at the end) the contracts (ADR 0012).

Call it after the day's fills and the store's corporate actions are applied and the session is closed (pending fills refused).
Quantities decide, over both parts together. A gap is one of:
- UNSEEDED: on the first sync, a holding the book has never seen: a `Buy` UNKNOWN in the own part at the broker's average
  (the cost of shares bought long ago, not today's price).
- MISSED_BUY: a `Buy` BROKER_AVG at the price implied by the broker's average, `(broker_qty * broker_avg - book_qty * book_avg)
  / extra`, or the day's close when that is not positive or lies outside the day's low-high (how Angel One averages after a
  partial sale is not verified yet), else the last LTP, else the broker's average. It is split as a buy fill is
  (routing.split_buy) on the sync's day: the trade's own day is unknown, so shares bought while the stock was listed but
  found days later may land in the own part (moves.csv moves them).
- MISSED_SELL: a `Sell` ESTIMATED at the last known LTP (the book's average when none), split as a sale fill is
  (routing.split_sell): the strategy part up to its open SELL intents, then the own part, then the strategy part. A later Correct event replaces the estimate.
- A split or bonus the broker and the store meet at different times (ADR 0009). The depository credits the new shares a day or
  more after the ex-date, and the store can learn of an action a day or more late, so the two can disagree for a while:
  - AWAITING_CREDIT: the record has applied a split or bonus of the last `grace_days` (its ex-date) that explains the gap and
    Angel One has not credited it yet. Nothing is booked: the record is right and the broker is late. The gap is the new shares
    alone (`owed`), so a sale or a buy since the ex-date does not hide it. New shares the broker credited before the store
    knew of the action can have been booked as a missed buy (`credited_as_buy`): the sync reverses that one when the action arrives.
  - CREDIT_OVERDUE: the same gap, older than `grace_days`. Still nothing booked (the shares are owed, not sold); the ticker is
    held back and the sync is partial, for Deba to ask Angel One. Only while the credit was never seen: the last sync waited
    for it, or no sync has run since the ex-date. After a sync that found the shares credited, the gap is a trade. When a missed
    buy was booked since the ex-date, it held them (`counted_twice`): the sync reverses it and books what is left, a buy or a sale.
    When the broker's average shows the credit though the gap is the new shares (`credit_shows`), as many were sold unseen: a MISSED_SELL.
  - AWAITING_STORE: the broker shows a new quantity at the same holding value (within `tol`), and the store has no action
    for it. Nothing is booked for `grace_days` from the first sync that saw it (the store usually catches up and its action
    settles the gap).
  - INFERRED_SPLIT: the store still has nothing after `grace_days`: a `Split` sourced BROKER_AVG is booked, dated the day the
    gap was first seen, at the ratio the broker's quantity gives the shares held before that day. When the store's own split
    or bonus for the ticker arrives later, the sync reverses this one and books the store's. When no ratio fits (the shares
    bought since that day leave none), the gap is a trade: MISSED_BUY or MISSED_SELL below.
- UNPRICED: a missed buy with no positive price from any source: not booked, held back.

A split floors each part's lots separately, so a holding in both parts can be a share short of the broker after a split
with a fraction (3 + 3 shares at 1.5 make 4 + 4, the broker 9): reconcile books that share as a missed buy.
"""

import math
from collections.abc import Callable, Mapping
from datetime import date

from portfolio.core.book import Book
from portfolio.core.events import Event
from portfolio.core.instruments import expired, is_delivery, is_derivative, is_option
from portfolio.core.routing import NextDay, split_buy, split_sell

Bar = tuple[float, float, float]  # the day's low, high and close
TOLERANCE = 0.01  # the holding's value at the broker within 1% of the book's: a corporate action, not a trade
GRACE_DAYS = 10  # calendar days a split or bonus may take to reach the broker or the store (SEBI: credit within days of the record date)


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


def owed(book: Book, ticker: str, ratio: float | None, ex_date: str | None) -> int:
    """The new shares (negative: the fewer shares of a consolidation) a split or bonus of ratio made of what each part held the evening
    before ex_date: the gap to the broker until it credits them, whatever was bought or sold since."""
    if not ratio or ratio <= 0 or ex_date is None:
        return 0
    held = [book.earning(ticker, part, ex_date) for part in book.parts]
    return sum(math.floor(n * ratio + 1e-9) - n for n in held)


def credited_as_buy(book: Book, ticker: str, ratio: float | None, ex_date: str | None) -> list[str]:
    """The keys of the missed buys of one day that are really the new shares of a split or bonus: Angel One credited them before the
    store knew of it, after a sale had changed the holding's value. They count whether still held or sold since."""
    found: dict[str, dict[str, int]] = {}
    rows = [(lot.lot_id, lot.acquired, lot.qty) for part in book.parts if (p := book.position(ticker, part)) for lot in p.lots]
    for key, day, qty in rows + [(pc.lot_id, pc.buy_day, pc.qty) for pc in book.pieces if pc.ticker == ticker]:
        if ex_date is not None and day >= ex_date and key.startswith(f"ADJ-{day}-{ticker}-BROKER_AVG-"):
            found.setdefault(day, {})[key] = found.get(day, {}).get(key, 0) + qty
    return next((list(keys) for keys in found.values() if sum(keys.values()) == owed(book, ticker, ratio, ex_date)), [])


def _guessed(lot, ticker: str, ex_date: str) -> bool:
    """Whether lot is a missed buy booked since ex_date: its price is worked out from the broker's figures, not known."""
    return lot.acquired >= ex_date and lot.lot_id.startswith(f"ADJ-{lot.acquired}-{ticker}-BROKER_AVG-")


def credit_shows(book: Book, ticker: str, ratio: float | None, ex_date: str | None, broker_avg: float) -> bool:
    """Whether the broker's average price already has the new shares of a split or bonus of ratio in it: nearer to the record's, which
    has them, than to ratio times it, the average without them. The record's is that of its known shares (a guessed price would
    only mirror the broker's); False when it has none."""
    lots = [lot for part in book.parts if (p := book.position(ticker, part)) for lot in p.lots if ex_date and not _guessed(lot, ticker, ex_date)]
    cost = sum(lot.qty * lot.price for lot in lots)
    if not ratio or ratio <= 0 or cost <= 0 or broker_avg <= 0:
        return False
    avg = cost / sum(lot.qty for lot in lots)
    return abs(math.log(broker_avg / avg)) < abs(math.log(broker_avg / (avg * ratio)))


def counted_twice(book: Book, ticker: str, ratio: float | None, ex_date: str, broker_qty: int, broker_avg: float) -> list[str]:
    """The keys of one day's missed buys whose quantity was the broker's with the new shares of a split or bonus already in it, next to
    trades nobody saw (a purchase makes it more than the new shares, a sale less): the record then counts those shares twice, and the
    gap to the broker is exactly them. Only when the broker's average shows the credit (else it is late), every share of them is still
    held and no price of theirs was typed in ([] otherwise)."""
    n = owed(book, ticker, ratio, ex_date)
    if n <= 0 or _held(book, ticker)[0] - broker_qty != n or not credit_shows(book, ticker, ratio, ex_date, broker_avg):
        return []
    taken = {pc.lot_id for pc in book.pieces} | book.corrected  # sold since, or confirmed by the owner's price
    found: dict[str, list[str]] = {}
    for part in book.parts:
        for lot in p.lots if (p := book.position(ticker, part)) else ():
            if _guessed(lot, ticker, ex_date):
                found.setdefault(lot.acquired, []).append(lot.lot_id)
    return next((keys for _, keys in sorted(found.items()) if not taken & set(keys)), [])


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
              actions: Mapping[str, tuple[float, str]], first_sync: bool, ignore: frozenset[str] = frozenset(),
              tol: float = TOLERANCE, grace_days: int = GRACE_DAYS,
              waiting_since: Mapping[str, str] | None = None, next_day: NextDay | None = None, synced: str | None = None
              ) -> tuple[list[Event], list[str], set[str], dict[str, str]]:
    """(events that make book match observed, digest lines, tickers held back, tickers awaiting the store or a credit -> the day
    the wait started (a credit's: the ex-date)) for day. observed: ticker -> (qty, average price) at the broker. actions:
    ticker -> (ratio, ex-date) of the record's newest split or bonus from the store (its age decides AWAITING_CREDIT or
    CREDIT_OVERDUE). waiting_since: the last sync's awaiting map, so a store wait is counted from the first sync that saw the
    gap. next_day: the trading day after a day (routes a missed buy as a fill is routed; None: a missed buy goes to the own
    part). synced: the last sync's day, None before the first."""
    if book.pending:
        raise RuntimeError("reconcile after the session is closed: the book has pending fills")
    events, lines, held_back, waiting = [], [], set(), {}
    since_of = dict(waiting_since or {})
    tickers = {t for part in ("strategy", "own") for t in book.positions(part)} | {t for t, (q, _) in observed.items() if q > 0}
    for t in sorted(t for t in tickers if is_delivery(t)):  # contracts: reconcile_contracts; intraday: squared off or converted the same day
        bq, ba = _held(book, t)
        oq, oa = observed.get(t, (0, 0.0))
        if oq == bq:
            continue
        ratio, ex = actions.get(t, (None, None))
        recent = ex is not None and _days(ex, day) <= grace_days
        uncredited = explained(bq, oq, ratio) or (bq - oq == owed(book, t, ratio, ex) and not credited_as_buy(book, t, ratio, ex))
        sold_unseen = uncredited and not recent and oq < bq and credit_shows(book, t, ratio, ex, oa)
        if uncredited and not sold_unseen and (recent or t in since_of or (synced is not None and synced < ex)):
            waiting[t] = ex
            if recent:
                lines.append(f"AWAITING_CREDIT {t}: book {bq}, broker {oq}: the split or bonus of {ex} is in the record and Angel One "
                             "has not credited it yet; nothing booked")
            else:
                held_back.add(t)
                lines.append(f"CREDIT_OVERDUE {t}: book {bq}, broker {oq}: the split or bonus of {ex} is still not credited after "
                             f"{grace_days} days; nothing booked; ask Angel One")
            continue
        if not sold_unseen and _value_kept(bq, ba, oq, oa, tol):
            since = since_of.get(t, day)
            if _days(since, day) < grace_days:
                waiting[t] = since
                lines.append(f"AWAITING_STORE {t}: book {bq}, broker {oq} at the same holding value since {since}: a split or bonus "
                             f"the market data store does not have yet; nothing booked for up to {grace_days} days")
                continue
            inferred = _inferred_split(book, t, bq, oq, since, run_id)
            if inferred is not None:
                events.append(inferred)
                lines.append(f"INFERRED_SPLIT {t}: book {bq} -> broker {oq}: the store has no action after {grace_days} days, so a split "
                             f"of {inferred.get('ratio'):g} from {since} is booked from Angel One's quantity; the store's own action "
                             "replaces it when it arrives (a bonus issue then gets its zero-cost lot)")
                continue
            # no ratio explains it once the shares bought since are counted: the gap is a trade, booked below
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
            parts = [("own", extra)] if unknown or next_day is None else split_buy(book, t, day, extra, next_day, ignore)
            source = "UNKNOWN" if unknown else "BROKER_AVG"
            for part, n in parts:
                events.append(Event(book.portfolio, part, day, "Buy", f"ADJ-{day}-{t}-{source}-{part}-{oq}", {"ticker": t, "qty": n,
                                    "price": price, "charges": 0.0, "cashDelta": -n * price}, source, run_id))
            where = " and ".join(f"{n} in the {part} part" for part, n in parts)
            lines.append(f"{'UNSEEDED' if unknown else 'MISSED_BUY'} {t}: book {bq} -> broker {oq}, {extra} share(s) at {price:.2f}, {where}")
            continue
        price = last_ltp(t) or ba
        parts, _ = split_sell(book, t, day, bq - oq, ignore)  # as a fill would be: the strategy part up to its sell orders, then own
        for part, take in parts:
            events.append(Event(book.portfolio, part, day, "Sell", f"ADJ-{day}-{t}-ESTIMATED-{part}-{oq}", {"ticker": t, "qty": take,
                                "price": price, "charges": 0.0, "cashDelta": take * price}, "ESTIMATED", run_id))
        lines.append(f"MISSED_SELL {t}: book {bq} -> broker {oq}, {bq - oq} share(s) booked at an estimated {price:.2f}; "
                     "correct it from the contract note (corrections.csv)")
    return events, lines, held_back, waiting


def _days(start: str, end: str) -> int:
    return (date.fromisoformat(end) - date.fromisoformat(start)).days


def _inferred_split(book: Book, t: str, bq: int, oq: int, since: str, run_id: str) -> Event | None:
    """A Split dated since (the first day the gap was seen) on the shares held before it, at the ratio that turns them into what
    the broker shows less the shares bought since; None when no such ratio exists (the gap is then a trade)."""
    later = sum(lot.qty for part in ("strategy", "own") if (p := book.position(t, part)) for lot in p.lots if lot.acquired >= since)
    before, after = bq - later, oq - later
    if before <= 0 or after <= 0 or after == before:
        return None
    return Event(book.portfolio, "strategy", since, "Split", f"ACT-{t}-{since}-split-BROKER", {"ticker": t, "ratio": after / before},
                 "BROKER_AVG", run_id)


def reconcile_contracts(book: Book, observed: Mapping[str, tuple[int, str]], expiry_of: Mapping[str, str], day: str, run_id: str,
                        price_of: Callable[[str], float | None]) -> tuple[list[Event], list[str]]:
    """(events, digest lines) that make the book's open contracts match the broker's net positions (observed: contract ->
    (net qty, expiry), short below 0). Contracts are the own part's only. A contract that has expired by day is left out
    (close_expired closes it). A gap is booked ESTIMATED at Angel One's last price (the position's average cost when none is
    known) for a correction from the contract note: a sale when the book holds more, a buy when it holds less (a sale can open
    a short, a buy can close one)."""
    if book.pending:
        raise RuntimeError("reconcile after the session is closed: the book has pending fills")
    events, lines = [], []
    tickers = {t for t in book.positions("own") if is_derivative(t)} | {t for t, (q, _) in observed.items() if q}
    for t in sorted(tickers):
        oq, ex = observed.get(t, (0, ""))
        if expired(ex or expiry_of.get(t, ""), day, t):
            continue
        bq = book.held(t, "own")
        if oq == bq:
            continue
        p = book.position(t, "own")
        price = price_of(t)
        price = price if price is not None else (p.avg if p else None)
        if price is None:
            lines.append(f"CONTRACT_UNPRICED {t}: book {bq}, broker {oq}: no price known; nothing booked")
            continue
        qty, kind = abs(oq - bq), "Buy" if oq > bq else "Sell"
        events.append(Event(book.portfolio, "own", day, kind, f"ADJ-{day}-{t}-ESTIMATED-{oq}", {"ticker": t, "qty": qty, "price": price,
                            "charges": 0.0, "cashDelta": -qty * price if kind == "Buy" else qty * price, "expiry": expiry_of.get(t) or ex},
                            "ESTIMATED", run_id))
        lines.append(f"CONTRACT_GAP {t}: book {bq} -> broker {oq}: a {kind.lower()} of {qty} booked at an estimated {price:.2f}; correct "
                     "it from the contract note (corrections.csv)")
    return events, lines


def close_expired(book: Book, expiry_of: Mapping[str, str], day: str, run_id: str,
                  price_of: Callable[[str], float | None]) -> tuple[list[Event], list[str]]:
    """(events, digest lines) that close every contract the book still holds that has expired by day (instruments.expired): a
    long one sold, a short one bought back, ESTIMATED at Angel One's last price, for a correction from the contract note. With
    no price, an option closes at 0 (out of the money it expires worthless) and a future at its average cost (no gain or loss
    until corrected). A stock future or option settled by delivery brings shares the delivery reconcile then finds."""
    events, lines = [], []
    for t, p in sorted(book.positions("own").items()):
        if not is_derivative(t) or not expired(expiry_of.get(t, ""), day, t) or p.qty == 0:
            continue
        price = price_of(t)
        if price is None:  # an option shows none once worthless; a future settles near its last price, so without one its cost
            price = 0.0 if is_option(t) else p.avg
        qty, kind = abs(p.qty), "Sell" if p.qty > 0 else "Buy"
        events.append(Event(book.portfolio, "own", day, kind, f"EXP-{t}-{expiry_of[t]}", {"ticker": t, "qty": qty, "price": price,
                            "charges": 0.0, "cashDelta": qty * price if kind == "Sell" else -qty * price, "expiry": expiry_of[t]},
                            "ESTIMATED", run_id))
        lines.append(f"EXPIRED {t}: {'long' if p.qty > 0 else 'short'} {qty} closed at its expiry ({expiry_of[t]}) at an estimated "
                     f"{price:.2f}; correct it from the contract note (corrections.csv)")
    return events, lines
