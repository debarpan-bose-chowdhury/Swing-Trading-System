"""Which part of the portfolio a broker fill belongs to (design §6.5). Pure: reads the book, changes nothing.

- A buy belongs to the strategy part while the stock is on the strategy's buy list, and for 1 trading day after it leaves,
  up to the quantity the signal asks for: the governing BUY intent (the newest listing, `Book.buy_intent`) and what its
  strategy-part fills have not yet covered. The stock leaves the list on the first signal day that no longer names it; the
  trading day after that signal is its last day (so Tuesday's signal dropping it leaves Wednesday). The intent's expiry still
  ends it. Shares above that go to the own part, as does any buy with no intent.
- shortcut: a forced rerun of an earlier signal day, after later fills were booked, restarts its intent at the full quantity;
  work the room out from the strategy part's buys since the execution date if risk reruns ever reach back that far.
- A sell comes from the strategy part when an open SELL intent names the ticker; otherwise from the own part if it holds the
  ticker; otherwise from the strategy part, flagged SELL_WITHOUT_SIGNAL.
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


def route_sell(ticker: str, day: str, book: Book, ignore: frozenset[str] = frozenset()) -> tuple[str, list[str]]:
    """(part, flags) of a sale of ticker on day."""
    if ticker in ignore:
        return "own", []
    if has_intent(book, "SELL", ticker, day):
        return "strategy", []
    if book.held(ticker, "own") > 0:
        return "own", []
    return "strategy", [f"SELL_WITHOUT_SIGNAL:{ticker}"]
