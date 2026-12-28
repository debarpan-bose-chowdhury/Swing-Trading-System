"""The backtest's portfolio: the engine's fill ledger (backtest.engine.broker.FillLedger) over the portfolio core's Book.

The core does the book-keeping; this adapter keeps what only the engine needs beside it: the settled fills in the engine's
layout (with each sell's book_entry_date), why each fill happened, the session's pending fills, the delisting warnings and the
pandas book frame strategies read. paise=True books with Rounding.PER_FILL, paise=False with PER_SESSION (the old engine's
rounding). A SELL above what is held (pending fills included) is refused, as the old ledger refused it. Every fill, dividend
and write-off is checked as a portfolio event, so a price, last close or quantity that is not above 0, or a day that is not an ISO
date, raises ValueError (the old ledger would have booked it, e.g. turning cash into NaN).

The day's order is: credit_dividends, delist, then the fills (apply ... close_session).
"""

from bisect import bisect_left, bisect_right
from collections import defaultdict, deque
from collections.abc import Mapping

import pandas as pd

from portfolio.core.book import Book, Position
from portfolio.core.events import Event
from portfolio.core.lots import Lot, reduce_fifo
from portfolio.core.money import Rounding
from portfolio.core.view import PortfolioView, view_of

PORTFOLIO = "backtest"
BOOK_COLS = ["ticker", "qty", "avg_price", "entry_date", "entry_source"]  # the open book strategies read (no last_reconciled)
FILL_COLS = ["trade_date", "ticker", "bucket", "side", "qty", "price", "charges", "book_entry_date"]  # a settled fill's keys, in order
PIECE_COLS = ["ticker", "buy_date", "sell_date", "qty", "pnl", "long", "buy_price", "sell_price", "buy_cps", "sell_cps", "buy_row", "sell_row"]


def fifo_pieces(fills: pd.DataFrame) -> pd.DataFrame:
    """One row per (buy lot, sell) piece of a fill list, the lots reduced oldest first as the record does (core.lots.reduce_fifo, the
    demat rule): ticker, buy_date, sell_date, qty, pnl (price difference less both sides' charges, x qty), long (the lot's holding
    period), buy_price, sell_price (the fill prices), buy_cps, sell_cps (each fill's charges per share) and buy_row, sell_row (the
    positions of the buy and the sell in fills). fills: trade_date, ticker, side, qty, price, charges (FILL_COLS order), oldest
    first. A sale beyond the lots (none in a backtest) realises what they hold. Moved from backtest/tax.py (lots) on 28 Dec 2026."""
    if fills.empty:
        return pd.DataFrame(columns=PIECE_COLS)
    queues: dict[str, deque[Lot]] = defaultdict(deque)
    out = []
    for row, f in enumerate(fills.itertuples()):
        if f.side == "BUY":
            queues[f.ticker].append(Lot(str(row), int(f.qty), f.price, f.charges / f.qty, f.trade_date, "FILL"))
            continue
        q = queues[f.ticker]
        take = min(int(f.qty), sum(lot.qty for lot in q))
        if take <= 0:
            continue
        for pc in reduce_fifo(q, take, f.ticker, str(row), f.price, f.charges / f.qty, f.trade_date):
            out.append({"ticker": pc.ticker, "buy_date": pc.buy_day, "sell_date": pc.sell_day, "qty": pc.qty, "pnl": pc.pnl, "long": pc.long,
                        "buy_price": pc.buy_price, "sell_price": pc.sell_price, "buy_cps": pc.buy_cps, "sell_cps": pc.sell_cps,
                        "buy_row": int(pc.lot_id), "sell_row": row})
    return pd.DataFrame(out, columns=PIECE_COLS)


class SimLedger:
    def __init__(self, cash: float, paise: bool):
        self.core = Book(PORTFOLIO, cash, Rounding.PER_FILL if paise else Rounding.PER_SESSION, refuse_oversell=True)
        self.fills: list[dict] = []  # trade_date, ticker, bucket, side, qty, price, charges (+ book_entry_date once settled)
        self.reasons: list[str] = []  # why each fill happened, aligned with fills
        self.pending: list[dict] = []  # this session's fills, not yet in the positions
        self.warnings: list[str] = []  # from the last delist(): DELIST_GRACE:<ticker>
        self._by_key: dict[str, dict] = {}  # event key -> its fill dict, for the session's pending fills
        self._n = 0
        self._book: tuple[tuple, pd.DataFrame] | None = None

    # --- what the broker and the loop read -------------------------------------------------------------------
    @property
    def cash(self) -> float:
        return self.core.cash

    @property
    def last_fill(self) -> dict[tuple[str, str], str]:
        return self.core.last_fill

    def held(self, ticker: str) -> int:
        """Shares of ticker held now, this session's pending fills included."""
        return self.core.held(ticker)

    def position(self, ticker: str) -> Position | None:
        return self.core.position(ticker)

    def positions(self) -> dict[str, Position]:
        return self.core.positions()

    def book(self) -> pd.DataFrame:
        """The open book (BOOK_COLS); the session's pending fills are not in it. Built again only when the positions changed;
        each caller gets its own (copy-on-write) frame."""
        pos = self.core.positions()
        key = tuple((t, p.qty, p.avg, p.opened) for t, p in sorted(pos.items()))
        if self._book is None or self._book[0] != key:
            rows = [{"ticker": t, "qty": int(p.qty), "avg_price": round(p.avg, 4), "entry_date": p.opened, "entry_source": "FILLS"}
                    for t, p in sorted(pos.items())]
            self._book = (key, pd.DataFrame(rows, columns=BOOK_COLS).astype({"qty": "int64", "avg_price": "float64"}))
        return self._book[1].copy(deep=False)

    def view(self, asof: str, closes: Mapping[str, float], valuations=(), last: Mapping[str, float] | None = None) -> PortfolioView:
        return view_of(self.core, asof, closes, valuations, last)

    # --- writing -------------------------------------------------------------------------------------------------
    def _key(self) -> str:
        self._n += 1
        return f"sim-{self._n}"

    def apply(self, fill: dict, reason: str) -> None:
        """Book one fill of the session: fill_action's result (qty, price, charges, cash_delta) plus ticker, side, date and bucket.

        Raises ValueError for a fill without a date (date or trade_date) and for a SELL of more than held() (pending fills included).
        """
        day = fill.get("date", fill.get("trade_date"))
        if not day:
            raise ValueError(f"a fill needs a date: {fill}")
        side, qty = fill["side"], int(fill["qty"])
        f = {"trade_date": day, "ticker": fill["ticker"], "bucket": fill["bucket"], "side": side, "qty": qty, "price": fill["price"],
             "charges": fill["charges"]}  # built first: a malformed fill changes nothing
        key = self._key()
        self.core.apply(Event(PORTFOLIO, "strategy", day, "Buy" if side == "BUY" else "Sell", key,
                              {"ticker": fill["ticker"], "qty": qty, "price": fill["price"], "charges": fill["charges"],
                               "cashDelta": fill["cash_delta"]}, "SIMULATED"))
        self._by_key[key] = f
        self.pending.append(f)
        self.fills.append(f)
        self.reasons.append(reason)

    def close_session(self) -> float:
        """Settle the session's fills (BUYs first) and round cash; returns cash before that rounding (the figure the strategy sees)."""
        cash = self.core.close_session()
        for key, f in self._by_key.items():
            f["book_entry_date"] = self.core.sell_opened.pop(key, "") if f["side"] == "SELL" else ""
        self._by_key, self.pending = {}, []
        return cash

    def credit_dividends(self, divs, asof: str) -> list[dict]:
        """Credit asof's cash dividends (divs: backtest.dividends.Dividends) on the positions as they stood at the previous close.
        Call before the session's fills (RuntimeError otherwise). Cash is rounded to 2 decimals after each credit."""
        if self.pending:
            raise RuntimeError("credit_dividends runs before the session's fills")
        rows = []
        for t, amount in divs.by_date.get(asof, ()):
            p = self.core.position(t)
            if p and amount > 0:
                qty = p.qty
                self.core.apply(Event(PORTFOLIO, "strategy", asof, "Dividend", self._key(), {"ticker": t, "perShare": amount}, "STORE_ACTION"))
                rows.append({"date": asof, "ticker": t, "qty": int(qty), "perShare": amount, "amountInr": round(qty * amount, 2)})
        return rows

    def delist(self, asof: str, feed, grace: int, haircut: float, sessions: list[str]) -> list[dict]:
        """Write off every held name whose series ended before asof once more than `grace` sessions have passed without a row.

        feed: last_date(t) (None for a ticker with no series: never closed), last_close(t) and has_row(t, day). sessions: the run's
        sessions, ascending; the sessions after the last row and before asof are counted, plus asof itself. A written-off name is sold
        at its last close x (1 - haircut), without charges, as a SELL fill with reason VANISH; cash is rounded after each exit.
        grace=0 is the old engine's rule: the exit comes on the first session after the last row. Returns the exits (fill + lastClose,
        haircut).

        The write-off decision uses the series' end (feed.last_date, the last row of the whole series), as the old engine's vanish
        does: a known look-ahead, kept so grace=0 stays equal to it, and documented with the engine's known limits.

        With grace > 0, every held name that has no row on asof and is not written off this session stays in the book (valued at its
        last close) and is listed in self.warnings as DELIST_GRACE:<ticker>, whether its series ended or resumes later.
        """
        if self.pending:
            raise RuntimeError("delist runs before the session's fills")
        out, self.warnings = [], []
        for t in sorted(self.core.positions()):
            last_day = feed.last_date(t)
            if last_day is not None and last_day < asof:
                missed = bisect_left(sessions, asof) - bisect_right(sessions, last_day) + 1  # asof counts, listed or not
                if missed > grace:
                    out.append(self._write_off(t, asof, feed.last_close(t), haircut))
                    continue
            if grace > 0 and not feed.has_row(t, asof):
                self.warnings.append(f"DELIST_GRACE:{t}")
        return out

    def _write_off(self, t: str, asof: str, last: float, haircut: float) -> dict:
        qty = int(self.core.position(t).qty)
        bucket = next((f["bucket"] for f in reversed(self.fills) if f["ticker"] == t and f["side"] == "BUY"), "")
        key = self._key()
        self.core.apply(Event(PORTFOLIO, "strategy", asof, "WriteOff", key, {"ticker": t, "lastClose": last, "haircut": haircut}, "SIMULATED"))
        f = {"trade_date": asof, "ticker": t, "bucket": bucket, "side": "SELL", "qty": qty, "price": round(last * (1 - haircut), 4),
             "charges": 0.0, "book_entry_date": self.core.sell_opened.pop(key)}
        self.fills.append(f)
        self.reasons.append("VANISH")
        return f | {"lastClose": last, "haircut": haircut}
