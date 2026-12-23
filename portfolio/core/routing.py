"""Which part of the portfolio a broker fill belongs to (design §6.5). Pure: reads the book, changes nothing.

- A buy belongs to the strategy part while the stock is on the strategy's buy list, and for 1 trading day after it leaves,
  up to the quantity the signal asks for: the governing BUY intent (the newest listing, `Book.buy_intent`) and what its
  strategy-part fills have not yet covered. The stock leaves the list on the first rebalance day (a day whose Valued event says
  `rebalance`, the day a new buy list is published) that no longer names it; the trading day after that is its last day (so
  Tuesday's list dropping it leaves Wednesday). A daily valuation that publishes no list does not end it. The intent's expiry
  still ends it. Shares above that go to the own part, as does any buy with no intent.
- shortcut: a forced rerun of an earlier signal day, after later fills were booked, restarts its intent at the full quantity;
  work the room out from the strategy part's buys since the execution date if risk reruns ever reach back that far.
- A sale is split as a buy is, fill by fill (oldest fill first): the strategy part up to its room (what its open SELL intents
  of the ticker have not yet covered, less this session's strategy sales, and no more than it holds); then the own part, up to
  what it holds; anything left from the strategy part, flagged SELL_WITHOUT_SIGNAL when no open SELL intent names the ticker
  (an oversell beyond that is the book's OVERSELL flag). So the strategy's exit and Deba's own sale of the same stock on one day,
  in one fill or two, each reach their own part.
- A symbol in ignore (the portfolio config's ignoreSymbols) always goes to the own part.

A wrong guess is fixed with one row in moves.csv (a Move event), never by editing the record.
"""

from collections.abc import Callable

from portfolio.core.book import Book

NextDay = Callable[[str], str]  # the trading day after a day


def has_intent(book: Book, side: str, ticker: str, day: str) -> bool:
    """Whether an open strategy order of side names ticker and is due by day (sales; a buy goes by buy_room)."""
    return any(e.part == "strategy" and e.get("side") == side and e.get("ticker") == ticker and e.get("executionDate") <= day
               for e in book.open_intents(day))


def buy_room(book: Book, ticker: str, day: str, next_day: NextDay, ignore: frozenset[str] = frozenset()) -> int:
    """Shares of ticker the strategy part may still buy on day (0 when none)."""
    x = None if ticker in ignore else book.buy_intent(ticker, day)
    if x is None or day > x.get("expires"):
        return 0
    left = book.intent_left.get(x.key, 0) - sum(int(e.get("qty")) for e in book.pending  # this session's fills, not yet covered
                                                 if e.part == "strategy" and e.kind == "Buy" and e.get("ticker") == ticker)
    dropped = book.dropped_on(x)
    if dropped is not None and day > next_day(dropped):  # off the list from the dropping signal; one more trading day
        return 0
    return max(0, left)


def split_buy(book: Book, ticker: str, day: str, qty: int, next_day: NextDay, ignore: frozenset[str] = frozenset()) -> list[tuple[str, int]]:
    """[(part, shares)] of a buy of qty: the strategy part up to its room, the rest to the own part."""
    mine = min(qty, buy_room(book, ticker, day, next_day, ignore))
    return [(part, n) for part, n in (("strategy", mine), ("own", qty - mine)) if n > 0]


def sell_room(book: Book, ticker: str, day: str, ignore: frozenset[str] = frozenset()) -> int:
    """Shares of ticker the strategy part may still sell on day for its open SELL intents (0 when none)."""
    if ticker in ignore:
        return 0
    left = sum(book.intent_left.get(x.key, 0) for x in book.open_intents(day)
               if x.part == "strategy" and x.get("side") == "SELL" and x.get("ticker") == ticker and x.get("executionDate") <= day)
    left -= sum(int(e.get("qty")) for e in book.pending  # this session's strategy sales, not yet covered
                if e.part == "strategy" and e.kind == "Sell" and e.get("ticker") == ticker)
    return max(0, min(left, book.held(ticker, "strategy")))


def split_sell(book: Book, ticker: str, day: str, qty: int, ignore: frozenset[str] = frozenset()) -> tuple[list[tuple[str, int]], list[str]]:
    """([(part, shares)], flags) of a sale of qty: the strategy part up to its sell room, then the own part up to what it holds,
    the rest from the strategy part (flagged SELL_WITHOUT_SIGNAL when no open SELL intent names the ticker)."""
    if ticker in ignore:  # never the strategy's, unless the own part holds less than the sale (a seed or a move put it there)
        own = min(qty, max(0, book.held(ticker, "own")))
        return [(part, n) for part, n in (("strategy", qty - own), ("own", own)) if n > 0], []
    mine = min(qty, sell_room(book, ticker, day, ignore))
    own = min(qty - mine, max(0, book.held(ticker, "own")))
    rest = qty - mine - own
    flags = [f"SELL_WITHOUT_SIGNAL:{ticker}"] if rest and not has_intent(book, "SELL", ticker, day) else []
    return [(part, n) for part, n in (("strategy", mine + rest), ("own", own)) if n > 0], flags
