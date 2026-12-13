"""The engine's ledger: cash, positions and every fill of one simulated portfolio, plus dividends and delistings. No I/O.

It keeps backtest.fills.Book's book-keeping (and Dividends.credit's), so a compat run reproduces today's numbers:
- a fill's price is the one fill_action rounded to 4 decimals; cash moves by its cash_delta (from the unrounded price);
- paise=False: cash is rounded to 2 decimals once per session, at close_session(), as fills.execute does at the end of a call;
  paise=True: cash is rounded to 2 decimals after every fill, as a contract note does;
- a session's fills reach the positions at close_session(), BUYs before SELLs, as ledger.replay orders a day; held() includes
  the session's pending fills, as execute's running `held` does;
- the book is average-cost with the entry date of the first buy; a SELL records the position's entry date (book_entry_date);
- dividends and write-offs round cash after each credit, as Dividends.credit and fills.vanish do.

The day's order is: credit_dividends, delist, then the fills (apply ... close_session).
"""

from bisect import bisect_left, bisect_right

import pandas as pd

from app.analyst.ledger import BOOK_COLS

COLS = BOOK_COLS[:-1]  # what ledger.replay (and fills.Book.frame) returns: no last_reconciled
FILL_COLS = ["trade_date", "ticker", "bucket", "side", "qty", "price", "charges", "book_entry_date"]  # a settled fill's keys, in order


class Ledger:
    def __init__(self, cash: float, paise: bool):
        self.cash = round(cash, 2)
        self.paise = paise
        self.pos: dict[str, dict] = {}  # ticker -> {qty, avg, entry_date}
        self.fills: list[dict] = []  # trade_date, ticker, bucket, side, qty, price, charges (+ book_entry_date), as fills.Book
        self.reasons: list[str] = []  # why each fill happened, aligned with fills
        self.last_fill: dict[tuple[str, str], str] = {}  # (ticker, side) -> date of its last fill
        self.pending: list[dict] = []  # this session's fills, not yet in the positions
        self.warnings: list[str] = []  # from the last delist(): DELIST_GRACE for a held name without a row on asof (grace > 0)
        self._book: tuple[tuple, pd.DataFrame] | None = None  # (the positions it was built from, the frame)

    def book(self) -> pd.DataFrame:
        """The open book in the layout app.risk.run.Portfolio expects (as fills.Book.frame); the session's pending fills are not in it.

        Built again only when the positions changed since the last call; each caller gets its own (copy-on-write) frame."""
        key = tuple((t, p["qty"], p["avg"], p["entry_date"]) for t, p in sorted(self.pos.items()))
        if self._book is None or self._book[0] != key:
            self._book = (key, self._frame())
        return self._book[1].copy(deep=False)

    def _frame(self) -> pd.DataFrame:
        rows = [{"ticker": t, "qty": int(p["qty"]), "avg_price": round(p["avg"], 4), "entry_date": p["entry_date"], "entry_source": "FILLS"}
                for t, p in sorted(self.pos.items())]
        return pd.DataFrame(rows, columns=COLS).astype({"qty": "int64", "avg_price": "float64"})

    def held(self, ticker: str) -> int:
        """Shares of ticker held now, this session's pending fills included (the `held` fill_action takes)."""
        q = int(self.pos[ticker]["qty"]) if ticker in self.pos else 0
        return q + sum(f["qty"] if f["side"] == "BUY" else -f["qty"] for f in self.pending if f["ticker"] == ticker)

    def apply(self, fill: dict, reason: str) -> None:
        """Book one fill of the session: fill_action's result (qty, price, charges, cash_delta) plus ticker, side, date and bucket.

        Raises ValueError for a fill without a date (date or trade_date) and for a SELL of more than held() (pending fills included).
        """
        day = fill.get("date", fill.get("trade_date"))
        if not day:
            raise ValueError(f"a fill needs a date: {fill}")
        if fill["side"] == "SELL" and int(fill["qty"]) > self.held(fill["ticker"]):
            raise ValueError(f"SELL of {int(fill['qty'])} {fill['ticker']} exceeds the {self.held(fill['ticker'])} held")
        f = {"trade_date": day, "ticker": fill["ticker"], "bucket": fill["bucket"], "side": fill["side"],
             "qty": int(fill["qty"]), "price": fill["price"], "charges": fill["charges"]}
        self.cash += fill["cash_delta"]
        if self.paise:
            self.cash = round(self.cash, 2)
        self.pending.append(f)
        self.fills.append(f)
        self.reasons.append(reason)

    def close_session(self) -> float:
        """Settle the session's fills into the positions (BUYs first) and, with paise=False, round cash to 2 decimals.

        Returns cash before that rounding: the figure decide sees, as fills.execute returns it. Without fills it is a no-op.
        """
        for f in sorted(self.pending, key=lambda f: f["side"] != "BUY"):
            self._settle(f)
            self.last_fill[(f["ticker"], f["side"])] = f["trade_date"]
        self.pending = []
        cash = self.cash
        self.cash = round(cash, 2)
        return cash

    def _settle(self, f: dict) -> None:
        p = self.pos.get(f["ticker"])
        f["book_entry_date"] = ""
        if f["side"] == "BUY":
            if p is None:
                p = self.pos[f["ticker"]] = {"qty": 0, "avg": 0.0, "entry_date": f["trade_date"]}
            p["avg"] = (p["qty"] * p["avg"] + f["qty"] * f["price"]) / (p["qty"] + f["qty"])
            p["qty"] += f["qty"]
        elif p is not None:
            f["book_entry_date"] = p["entry_date"]
            p["qty"] -= min(f["qty"], p["qty"])
            if p["qty"] <= 0:
                del self.pos[f["ticker"]]

    def credit_dividends(self, divs, asof: str) -> list[dict]:
        """Credit asof's cash dividends (divs: backtest.dividends.Dividends) on the positions as they stood at the previous close.

        Call before the session's fills. Cash is rounded to 2 decimals after each credit, as Dividends.credit does.
        """
        assert not self.pending, "credit_dividends runs before the session's fills"
        rows = []
        for t, amount in divs.by_date.get(asof, ()):
            p = self.pos.get(t)
            if p and amount > 0:
                self.cash = round(self.cash + p["qty"] * amount, 2)
                rows.append({"date": asof, "ticker": t, "qty": int(p["qty"]), "perShare": amount, "amountInr": round(p["qty"] * amount, 2)})
        return rows

    def delist(self, asof: str, feed, grace: int, haircut: float, sessions: list[str]) -> list[dict]:
        """Write off every held name whose series ended before asof once more than `grace` sessions have passed without a row.

        feed: last_date(t) (None for a ticker with no series: never closed), last_close(t) and has_row(t, day). sessions: the run's
        sessions, ascending; the sessions after the last row and before asof are counted, plus asof itself. A written-off name is sold
        at its last close x (1 - haircut), without charges, as a SELL fill with reason VANISH; cash is rounded after each exit.
        grace=0 is fills.vanish: the exit comes on the first session after the last row. Returns the exits (fill + lastClose, haircut).

        The write-off decision uses the series' end (feed.last_date, the last row of the whole series), as the old engine's vanish
        does: a known look-ahead, kept so compat stays exact, and documented with the engine's known limits.

        The in-grace warning uses only data up to asof: with grace > 0, every held name that has no row on asof and is not written
        off this session stays in the book (decide values it at its last close) and is listed in self.warnings as
        DELIST_GRACE:<ticker>, whether its series ended or resumes later (a one-bar gap mid-holding). grace=0 warns about nothing.
        """
        assert not self.pending, "delist runs before the session's fills"
        out, self.warnings = [], []
        for t in sorted(self.pos):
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
        qty = int(self.pos[t]["qty"])
        bucket = next((f["bucket"] for f in reversed(self.fills) if f["ticker"] == t and f["side"] == "BUY"), "")
        f = {"trade_date": asof, "ticker": t, "bucket": bucket, "side": "SELL", "qty": qty, "price": round(last * (1 - haircut), 4), "charges": 0.0}
        self._settle(f)
        self.last_fill[(t, "SELL")] = asof
        self.fills.append(f)
        self.reasons.append("VANISH")
        self.cash = round(self.cash + qty * f["price"], 2)
        return f | {"lastClose": last, "haircut": haircut}
