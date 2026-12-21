"""Which part of the portfolio a broker fill belongs to (design §6.5). Pure: reads the book, changes nothing.

- A buy goes to the strategy part when an open BUY intent names the ticker for the fill's day (execution day <= day <= expiry)
  or the strategy part already holds the ticker; otherwise to the own part.
- A sell comes from the strategy part when an open SELL intent names the ticker; otherwise from the own part if it holds the
  ticker; otherwise from the strategy part, flagged SELL_WITHOUT_SIGNAL.
- A symbol in ignore (the portfolio config's ignoreSymbols) always goes to the own part.

A wrong guess is fixed with one row in moves.csv (a Move event), never by editing the record.
"""

from portfolio.core.book import Book
from portfolio.core.events import SIDES


def has_intent(book: Book, side: str, ticker: str, day: str) -> bool:
    """Whether an open strategy order of side names ticker and is due by day."""
    return any(e.part == "strategy" and e.get("side") == side and e.get("ticker") == ticker and e.get("executionDate") <= day
               for e in book.open_intents(day))


def route(side: str, ticker: str, day: str, book: Book, ignore: frozenset[str] = frozenset()) -> tuple[str, list[str]]:
    """(part, flags) of a fill of side ("BUY" or "SELL") in ticker on day."""
    if side not in SIDES:
        raise ValueError(f"side {side!r}: expected one of {SIDES}")
    if ticker in ignore:
        return "own", []
    if side == "BUY":
        return ("strategy" if has_intent(book, "BUY", ticker, day) or book.held(ticker, "strategy") > 0 else "own"), []
    if has_intent(book, "SELL", ticker, day):
        return "strategy", []
    if book.held(ticker, "own") > 0:
        return "own", []
    return "strategy", [f"SELL_WITHOUT_SIGNAL:{ticker}"]
