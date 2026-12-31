"""The CSV copies of the record for Excel, rewritten after each run in <home>/exports/ (design §6.4 "Exports"). They are copies:
the record is the event log, and editing a copy changes nothing (notes go in inputs/notes.csv).

- holdings.csv: one row per holding of both parts (part, ticker, qty, avg cost, opened, days held, close, value, unrealised
  P&L, source).
- lots.csv: one row per open lot (part, ticker, lot, qty, price, charges a share, acquired, long term from, unrealised).
- journal.csv: one row per sale and lot piece (the old trading journal's columns, P&L per lot, long or short term by the lot's
  own date; direction short for a short position a buy closed), with Deba's notes, reason and tags from notes.csv by trade_id.
- nav.csv: the strategy's NAV rows (the day's Valued events). cash.csv: the strategy part's external flows and dividends.

Written atomically (portfolio.files) as utf-8 with a BOM, so Excel opens them with the right characters.
"""

import csv
import io
from collections.abc import Mapping, Sequence
from pathlib import Path

from portfolio.core.book import Book
from portfolio.core.instruments import is_delivery
from portfolio.core.view import PortfolioView, view_of
from portfolio.files import write_text_atomic
from portfolio.services.inputs import read_notes

HOLDING_COLS = ("part", "ticker", "qty", "avg_cost", "opened", "days_held", "close", "value", "unrealised_pnl", "unrealised_pct", "source", "priced")
LOT_COLS = ("part", "ticker", "lot_id", "qty", "price", "charges_per_share", "acquired", "long_term_from", "unrealised_pnl")
JOURNAL_COLS = ("trade_id", "sell_key", "part", "ticker", "direction", "qty", "entry_date", "entry_price", "exit_date", "exit_price", "pl",
                "pl_pct", "charges", "net_pl", "term", "source", "notes", "reason", "tags")
NAV_COLS = ("date", "positions_value", "cash", "nav", "flow", "twr_index")
CASH_COLS = ("date", "kind", "ticker", "amount")


def _csv(cols: Sequence[str], rows: Sequence[Mapping]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(cols), lineterminator="\r\n", extrasaction="raise")
    w.writeheader()
    w.writerows(rows)
    return "\ufeff" + buf.getvalue()


def _money(x: float | None, places: int = 2) -> str:
    return "" if x is None else f"{x:.{places}f}"


def _price_used(h) -> float | None:  # noqa: ANN001 - a core.view.Holding
    """The price the holding is valued at: the day's close, else the last known one, else Angel One's last price (priced says
    which); none when valued at cost."""
    if h.close is not None:
        return h.close
    return h.value / h.qty if h.priced in ("last", "broker") and h.qty else None


def holdings_rows(view: PortfolioView) -> list[dict]:
    return [{"part": h.part, "ticker": h.ticker, "qty": h.qty, "avg_cost": _money(h.avg_cost, 4), "opened": h.opened,
             "days_held": "" if h.days_held is None else h.days_held, "close": _money(_price_used(h)), "value": _money(h.value),
             "unrealised_pnl": _money(h.unrealised), "unrealised_pct": _money(None if h.unrealised_pct is None else h.unrealised_pct * 100),
             "source": h.source, "priced": h.priced}
            for h in [*view.holdings().values(), *view.own_holdings().values()]]


def lot_rows(view: PortfolioView, book: Book) -> list[dict]:
    rows = []
    for h in [*view.holdings().values(), *view.own_holdings().values()]:
        p = book.position(h.ticker, h.part)
        for lot, lv in zip(p.lots, h.lots, strict=True):
            rows.append({"part": h.part, "ticker": h.ticker, "lot_id": lot.lot_id, "qty": lv.qty, "price": _money(lv.price, 4),
                         "charges_per_share": _money(lv.cps, 4), "acquired": lv.acquired, "long_term_from": lv.long_from,
                         "unrealised_pnl": _money(lv.unrealised)})
    return rows


def journal_rows(book: Book, notes: Mapping[str, Mapping[str, str]], writeoffs: frozenset[str] = frozenset()) -> list[dict]:
    rows, count = [], {}
    for pc in book.pieces:
        count[pc.sell_key] = n = count.get(pc.sell_key, 0) + 1
        trade_id = f"{pc.sell_key}#{n}"
        charges = (pc.buy_cps + pc.sell_cps) * pc.qty
        gross = pc.pnl + charges
        # a short (a contract or an intraday trade sold first) was entered by the sale and left by the buy
        entry, exit_ = ((pc.sell_day, pc.sell_price), (pc.buy_day, pc.buy_price)) if pc.short else ((pc.buy_day, pc.buy_price), (pc.sell_day, pc.sell_price))
        cost = entry[1] * pc.qty
        source = ("CORRECTED" if pc.sell_key in book.corrected else "ESTIMATED" if pc.sell_key in book.estimated
                  else "WRITEOFF" if pc.sell_key in writeoffs else "FILL")
        mine = notes.get(trade_id) or notes.get(pc.sell_key) or {}
        rows.append({"trade_id": trade_id, "sell_key": pc.sell_key, "part": pc.part, "ticker": pc.ticker,
                     "direction": "short" if pc.short else "long", "qty": pc.qty, "entry_date": entry[0], "entry_price": _money(entry[1], 4),
                     "exit_date": exit_[0], "exit_price": _money(exit_[1], 4), "pl": _money(gross), "pl_pct": _money(gross / cost * 100) if cost else "",
                     "charges": _money(charges), "net_pl": _money(pc.pnl), "term": "long" if pc.long else "short", "source": source,
                     "notes": mine.get("notes", ""), "reason": mine.get("reason", ""), "tags": mine.get("tags", "")})
    return rows


def nav_rows(book: Book) -> list[dict]:
    rows = []
    for day, e in sorted(book.valuations.items()):
        nav, pv = float(e.get("nav")), float(e.get("positionsValue"))
        rows.append({"date": day, "positions_value": _money(pv), "cash": _money(nav - pv), "nav": _money(nav), "flow": _money(float(e.get("flow"))),
                     "twr_index": f"{float(e.get('twrIndex')):.6f}"})
    return rows


def cash_rows(book: Book) -> list[dict]:
    rows = [{"date": d, "kind": "FLOW", "ticker": "", "amount": _money(a)} for d, a in book.flows]
    rows += [{"date": d, "kind": "DIVIDEND", "ticker": t, "amount": _money(a)} for d, part, t, a in book.income if part == "strategy"]
    return sorted(rows, key=lambda r: (r["date"], r["kind"], r["ticker"]))


def write_all(home: Path, book: Book, view: PortfolioView, notes: Mapping[str, Mapping[str, str]],
              writeoffs: frozenset[str] = frozenset()) -> list[Path]:
    """Rewrite the five copies in <home>/exports; returns their paths. writeoffs: the keys of the WriteOff events (a delisting
    sale, shown as WRITEOFF in the journal)."""
    out = Path(home) / "exports"
    files = {"holdings.csv": _csv(HOLDING_COLS, holdings_rows(view)), "lots.csv": _csv(LOT_COLS, lot_rows(view, book)),
             "journal.csv": _csv(JOURNAL_COLS, journal_rows(book, notes, writeoffs)), "nav.csv": _csv(NAV_COLS, nav_rows(book)),
             "cash.csv": _csv(CASH_COLS, cash_rows(book))}
    return [write_text_atomic(out / name, text) for name, text in files.items()]


def refresh(home: Path, book: Book, market, today: str, writeoffs: frozenset[str] = frozenset(),  # noqa: ANN001 - market: adapters.marketdata.StoreActions
            broker: Mapping[str, float] | None = None) -> list[Path]:
    """write_all for the book on today: holdings at today's closes (else each one's last close, else Angel One's last price in
    broker, for what the store does not hold), the NAV history up to today, your notes from <home>/inputs/notes.csv. The sync and
    `python -m portfolio export` both call it."""
    held = {t for part in ("strategy", "own") for t in book.positions(part)}
    tickers = {t for t in held if is_delivery(t)} & market.symbols()  # the store holds NSE shares only
    closes = market.closes(tickers, today)
    last = {t: c for t in tickers - set(closes) if (c := market.close_on(t, today))}
    navs = [{"twr_index": float(e.get("twrIndex"))} for day, e in sorted(book.valuations.items()) if day <= today]
    prices = {t: p for t, p in (broker or {}).items() if t in held}
    return write_all(home, book, view_of(book, today, closes, navs, last, prices), read_notes(Path(home) / "inputs" / "notes.csv"), writeoffs)
