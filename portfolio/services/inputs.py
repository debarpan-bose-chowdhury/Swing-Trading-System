"""Deba's input files, read at each sync; each new row becomes one event, once (design §6.4 "Your inputs").

- `cash_flows.csv` (date, type, amount_inr, note): CashFlow events. Exactly one OPENING row. DIVIDEND is refused: dividends come
  from the market data store now.
- `seed_positions.csv` (ticker, qty, entry_date, entry_price[, part]): read on the first sync only, one SEED buy per row; part
  `strategy` (default) or `own`. A seed moves no cash: those shares were bought before the record's opening cash. The record can't take
  a seed back, so with the market data store at hand a row that can't be right is refused before anything is booked (SeedMarket).
- `moves.csv` (date, ticker, qty, to): a Move of shares to the other part, valued at that day's close (no cash moves).
- `corrections.csv` (trade_id, exit_price, exit_date): a Correct event for an ESTIMATED sale (trade_id as the journal export
  shows it); the strategy part's cash is adjusted by the price difference.
- `notes.csv` (trade_id, notes, reason, tags): shown in the journal export, never events.

Each row's key is a hash of its values, so the same row is imported once. The files are append-only for rows already
imported: a changed or removed row is refused by name (`<file>: ...`), never silently re-read. Unknown columns, a missing
column, a bad number or date are refused naming the file, row and column.
"""

import csv
import hashlib
import io
import math
import re
from collections.abc import Callable, Container, Mapping
from datetime import date
from pathlib import Path
from typing import Protocol

from portfolio.core.book import Book
from portfolio.core.events import FLOW_TYPES, PARTS, Event
from portfolio.core.instruments import is_delivery, is_derivative

PORTFOLIO = "live"
WITHDRAWAL_SLACK = 1.0  # rupees: as the cash check (services.sync), paise of rounding are no gap
FLOW_COLS = ("date", "type", "amount_inr", "note")
SEED_COLS = ("ticker", "qty", "entry_date", "entry_price")
MOVE_COLS = ("date", "ticker", "qty", "to")
CORRECTION_COLS = ("trade_id", "exit_price", "exit_date")
NOTE_COLS = ("trade_id", "notes", "reason", "tags")


def _rows(path: Path, cols: tuple[str, ...], optional: tuple[str, ...] = ()) -> list[tuple[int, dict]]:
    """(row number as Excel shows it, row) of the non-blank rows; [] when the file does not exist. utf-8 with or without the BOM
    Excel writes."""
    path = Path(path)
    if not path.exists():  # NOSONAR: the path is the owner's own setting, confined by portfolio.config.confined (or the record's home)
        return []
    try:
        text = path.read_text(encoding="utf-8-sig")  # NOSONAR: as above, a file the owner names in their own settings
    except OSError as e:
        raise ValueError(f"{path}: can't be read ({e}); is it open in Excel?") from e
    except UnicodeDecodeError:  # Excel's plain "CSV (Comma delimited)" writes the Windows code page
        raise ValueError(f"{path}: not UTF-8 text; in Excel use Save As > CSV UTF-8 (Comma delimited)") from None
    reader = csv.DictReader(io.StringIO(text))
    header = [h.strip() for h in (reader.fieldnames or [])]
    if missing := [c for c in cols if c not in header]:
        raise ValueError(f"{path}: missing column(s) {missing}; the header is {','.join(cols + optional)}")
    if unknown := [h for h in header if h not in cols + optional]:
        raise ValueError(f"{path}: unknown column(s) {unknown}; the header is {','.join(cols + optional)}")
    if twice := sorted({h for h in header if header.count(h) > 1}):
        raise ValueError(f"{path}: column(s) {twice} given twice; the header is {','.join(cols + optional)}")
    reader.fieldnames = header
    out = []
    for row in reader:
        n = reader.line_num  # it skips empty lines, so counting rows would name another line
        clean = {k: (v or "").strip() for k, v in row.items() if k is not None}
        if None in row:
            raise ValueError(f"{path}: row {n}: more values than columns")
        if any(clean.values()):
            out.append((n, clean))
    return out


def _key(prefix: str, row: Mapping[str, str], cols: tuple[str, ...]) -> str:
    return f"{prefix}-" + hashlib.sha256("\x1f".join(row.get(c, "") for c in cols).encode("utf-8")).hexdigest()[:16]


def _number(path: Path, n: int, col: str, text: str, whole: bool = False, positive: bool = True) -> float:
    try:
        value = int(text) if whole else float(text)
    except ValueError:
        raise ValueError(f"{path}: row {n}: {col} {text!r} is not a {'whole number' if whole else 'number'}") from None
    if not math.isfinite(value):
        raise ValueError(f"{path}: row {n}: {col} must be a finite number, got {text}")
    if positive and not value > 0:
        raise ValueError(f"{path}: row {n}: {col} must be above 0, got {text}")
    return value


def _day(path: Path, n: int, col: str, text: str, today: str | None = None) -> str:
    try:
        d = date.fromisoformat(text)
        if d.isoformat() != text:  # Python also reads 20260602 and 2026-W23-2: only the one written form is a date here
            raise ValueError(text)
    except ValueError:
        raise ValueError(f"{path}: row {n}: {col} {text!r} is not a date (YYYY-MM-DD)") from None
    if today is not None and d.isoformat() > today:
        raise ValueError(f"{path}: row {n}: {col} {text} is in the future")
    return d.isoformat()


def _kept(path: Path, prefix: str, keys: set[str], imported: Mapping[str, Event], describe: Callable[[Event], str]) -> None:
    gone = sorted(k for k, e in imported.items() if k.startswith(prefix + "-") and k not in keys)
    if gone:
        rows = "; ".join(describe(imported[k]) for k in gone)
        raise ValueError(f"{path}: a row imported earlier was changed or removed ({rows}); rows are append-only: put it back as it "
                         "was and add a new row for the change")


def read_cash_flows(path: Path, imported: Mapping[str, Event] | None, today: str) -> list[Event]:
    """The new CashFlow events of cash_flows.csv (imported: the CashFlow events already in the record, by key; None: read without the
    record, for a check). A new row dated before the OPENING row is refused: the opening cash already holds that money. A row the
    record took before this rule stands, as rows are append-only."""
    recorded, imported = imported is not None, imported or {}
    events, keys, openings, rows, opened = [], set(), 0, {}, ""
    for n, r in _rows(path, FLOW_COLS):
        kind = r["type"].upper()
        if kind == "DIVIDEND":
            raise ValueError(f"{path}: row {n}: DIVIDEND is no longer a cash flow: dividends come from the market data store")
        if kind not in FLOW_TYPES:
            raise ValueError(f"{path}: row {n}: type {r['type']!r} must be one of {FLOW_TYPES}")
        openings += kind == "OPENING"
        day = _day(path, n, "date", r["date"], today)
        amount = _number(path, n, "amount_inr", r["amount_inr"], positive=kind != "OTHER")
        key = _key("CF", r, FLOW_COLS)
        if key in keys:
            raise ValueError(f"{path}: row {n} repeats an earlier row exactly; add a note to tell them apart")
        keys.add(key)
        opened = day if kind == "OPENING" else opened
        if key not in imported:
            rows[key] = n
            events.append(Event(PORTFOLIO, "strategy", day, "CashFlow", key, {"type": kind, "amount": amount, "note": r["note"]}, "MANUAL"))
    if (openings or imported or events) and openings != 1:
        raise ValueError(f"{path}: needs exactly one OPENING row (the cash at the start of the record), found {openings}")
    if recorded and (early := next((e for e in events if e.day < opened), None)):
        raise ValueError(f"{path}: row {rows[early.key]}: {early.get('type')} of {early.day} is before the OPENING row's {opened}: the opening "
                         "cash already holds it")
    _kept(path, "CF", keys, imported, lambda e: f"{e.day} {e.get('type')} {e.get('amount')}")
    return events


def withdrawal_problem(e: Event, cash: float) -> str | None:
    """Why the new WITHDRAWAL e can't be booked on a book with cash (the day's trades and the file's other rows in it): it takes out more
    than there is, by over WITHDRAWAL_SLACK. None when it can."""
    amount = float(e.get("amount"))
    if amount <= cash + WITHDRAWAL_SLACK:
        return None
    return (f"the WITHDRAWAL of {amount:.2f} on {e.day} is more than the strategy's cash, {cash:.2f}: not booked, read again next sync. If "
            "the money did leave, add the DEPOSIT that is missing, or an OTHER row for cash the record lacks")


class SeedMarket(Protocol):
    """What read_seed asks the market data store (portfolio.adapters.marketdata.StoreActions)."""

    def is_trading_day(self, day: str) -> bool: ...

    def trades(self, ticker: str, day: str) -> bool: ...

    def price_range(self, ticker: str, start: str, end: str) -> tuple[float, float] | None: ...


def read_seed(path: Path, symbol: Callable[[str], str] = str, today: str | None = None, known: Container[str] | None = None,
              market: SeedMarket | None = None, notes: list[str] | None = None) -> list[Event]:
    """One SEED buy per row of seed_positions.csv (first sync only); [] when the file does not exist. symbol maps a ticker as
    written (a broker symbol such as TATASTEEL-EQ) to the NSE symbol the record uses. With known (the store's symbols) and market:

    - refused: a strategy share the store does not know, or knows but has no price of in the last month, such as HDFC, merged away in
      2023 (the sync would find no such holding, book its sale and put the real shares in the own part), and an entry price more than
      SEED_SLACK outside every price since the entry date (the record keeps it for good);
    - a line in notes only: an own share the store does not know (a share only BSE lists is one), and an entry date with no session
      (shares allotted or received off the market have such dates, and a day more or less moves only the tax term)."""
    events, seen = [], set()
    for n, raw in _rows(path, SEED_COLS, ("part",)):
        r = {**raw, "ticker": symbol(raw["ticker"])}
        part = r.get("part") or "strategy"
        if part not in PARTS:
            raise ValueError(f"{path}: row {n}: part {part!r} must be one of {PARTS}")
        if part == "strategy" and not is_delivery(r["ticker"]):
            raise ValueError(f"{path}: row {n}: {r['ticker']} is an intraday trade or a contract: only your own part holds those")
        if (part, r["ticker"]) in seen:
            raise ValueError(f"{path}: row {n}: {r['ticker']} is seeded twice in the {part} part")
        seen.add((part, r["ticker"]))
        qty = int(_number(path, n, "qty", r["qty"], whole=True))
        price = _number(path, n, "entry_price", r["entry_price"])
        day = _day(path, n, "entry_date", r["entry_date"], today)
        if known is not None and market is not None and is_delivery(r["ticker"]):
            found = _check_seed(f"{path}: row {n}", r["ticker"], raw["ticker"], part, day, price, today or day, known, market)
            notes.extend(found) if notes is not None else None
        events.append(Event(PORTFOLIO, part, day, "Buy", f"SEED-{part}-{r['ticker']}", {"ticker": r["ticker"], "qty": qty, "price": price,
                                                                                         "charges": 0.0, "cashDelta": 0.0}, "SEED"))
    return events


SEED_SLACK = 2.0  # an average cost lies among the prices since the first buy; a demerger or a wrong first date stays within twice


def _check_seed(row: str, ticker: str, written: str, part: str, day: str, price: float, today: str, known: Container[str],
                market: SeedMarket) -> list[str]:
    """read_seed's checks of one row against the store: ValueError naming the row, or the lines that only say what looks odd."""
    if ticker not in known:
        hint = next((f"; did you mean {t}?" for t in (ticker.upper(),) if t in known), "")
        if part == "strategy" or hint:
            raise ValueError(f"{row}: the market data store has no share {written!r}{hint or '; write its NSE symbol as it is today'}")
        return [f"SEED_UNKNOWN {ticker} ({row}): no NSE share the store knows; right only for a share BSE alone lists"]
    if part == "strategy" and not market.trades(ticker, today):
        raise ValueError(f"{row}: {ticker} has not traded in the last month: write the symbol the share trades under today (a suspended "
                         "share goes in the own part)")
    out = []
    if not market.is_trading_day(day):
        out.append(f"SEED_DATE {ticker} ({row}): {day} ({date.fromisoformat(day):%A}) was no trading session; booked as written")
    prices = market.price_range(ticker, day, today)
    if prices is not None and not prices[0] / SEED_SLACK <= price <= prices[1] * SEED_SLACK:
        raise ValueError(f"{row}: entry_price {price:g} can't be right: {ticker} traded between {prices[0]:g} and {prices[1]:g} from {day} on")
    return out


def read_moves(path: Path, book: Book, close: Callable[[str, str], float | None], imported: Mapping[str, Event], today: str) -> list[Event]:
    """The new Move events of moves.csv; close(ticker, day) values the shares moved. A row whose day has no close in the
    market data store is refused (it would skew the strategy's return), and is read again once the store has it. So is a row dated before
    the shares it moves were bought, where the record knows that day (_bought_after)."""
    events, keys, moving = [], set(), {}
    for n, r in _rows(path, MOVE_COLS):
        to = r["to"].lower()
        if to not in PARTS:
            raise ValueError(f"{path}: row {n}: to {r['to']!r} must be one of {PARTS}")
        day = _day(path, n, "date", r["date"], today)
        qty = int(_number(path, n, "qty", r["qty"], whole=True))
        key = _key("MOVE", r, MOVE_COLS)
        if key in keys:
            raise ValueError(f"{path}: row {n}: the same row twice; put both moves in one row")
        keys.add(key)
        if key in imported:
            continue
        if not is_delivery(r["ticker"]):
            raise ValueError(f"{path}: row {n}: {r['ticker']} is an intraday trade or a contract: only your own part holds those, so it can't move")
        src = "own" if to == "strategy" else "strategy"
        left = book.held(r["ticker"], src) - moving.get((src, r["ticker"]), 0)
        if left < qty:
            raise ValueError(f"{path}: row {n}: the {src} part holds {left} {r['ticker']} not yet moved, fewer than {qty} to move")
        if late := _bought_after(book, r["ticker"], src, moving.get((src, r["ticker"]), 0), qty, day):
            raise ValueError(f"{path}: row {n}: {day} is before the {src} part bought these {r['ticker']} shares ({late})")
        moving[src, r["ticker"]] = moving.get((src, r["ticker"]), 0) + qty
        price = close(r["ticker"], day)
        if not price:
            raise ValueError(f"{path}: row {n}: no close for {r['ticker']} on {day} in the market data store yet; it is read again next sync")
        # dated the sync day (valued at the row day's close): the move can't land before shares it moves, and a book as of an
        # earlier day (replay.load_upto) never meets it
        events.append(Event(PORTFOLIO, src, today, "Move", key, {"ticker": r["ticker"], "qty": qty, "to": to, "closeValue": qty * price,
                                                                  "valuedOn": day}, "MANUAL"))
    _kept(path, "MOVE", keys, imported, lambda e: f"{e.get('valuedOn', e.day)} {e.get('ticker')} {e.get('qty')} to {e.get('to')}")
    return events


def _bought_after(book: Book, ticker: str, part: str, skip: int, qty: int, day: str) -> str | None:
    """The first purchase day after day among the lots a move of qty shares takes (oldest first, after the skip that earlier rows take), or
    None. Only a lot from a fill or a seed counts: one the reconciliation found is dated the day it was found, after the real purchase."""
    p = book.position(ticker, part)
    start = 0
    for lot in p.lots if p is not None else ():
        end = start + lot.qty
        if end > skip and start < skip + qty and lot.source in ("FILL", "SEED") and lot.acquired > day:
            return lot.acquired
        start = end
    return None


def read_corrections(path: Path, book: Book, imported: Mapping[str, Event], today: str | None = None) -> list[Event]:
    """The new Correct events of corrections.csv: each names an ESTIMATED sale by its trade_id as the journal export shows it
    (`<sale key>#<n>`, or the sale key alone) and gives the contract note's price and date. The strategy part's cash moves by
    (new price - estimated price) x shares."""
    events, keys, targets = [], set(), {e.get("target") for e in imported.values()}
    for n, r in _rows(path, CORRECTION_COLS):
        target = re.sub(r"#\d+$", "", r["trade_id"])
        key = _key("COR", r, CORRECTION_COLS)
        keys.add(key)
        if key in imported:
            continue
        if target in targets:
            raise ValueError(f"{path}: row {n}: {target} is already corrected")
        if target not in book.estimated:
            raise ValueError(f"{path}: row {n}: {target!r} is not an ESTIMATED sale of the record (see the journal export's trade_id)")
        targets.add(target)
        pieces = [pc for pc in book.pieces if pc.sell_key == target]
        contract = any(is_derivative(pc.ticker) for pc in pieces) or any(
            lot.lot_id == target for part in ("strategy", "own") for t, p in book.positions(part).items() if is_derivative(t) for lot in p.lots)
        worthless = contract and r["exit_price"].strip() in ("0", "0.0", "0.00")  # an option can expire worthless
        price = 0.0 if worthless else _number(path, n, "exit_price", r["exit_price"])
        day = _day(path, n, "exit_date", r["exit_date"], today)
        adjust = sum(((pc.buy_price - price) if pc.short else (price - pc.sell_price)) * pc.qty for pc in pieces)  # a short's estimate was its buy
        # dated the sync day, after the ESTIMATED sale it fixes; the contract note's day is in the payload
        events.append(Event(PORTFOLIO, book.estimated[target], today or day, "Correct", key, {"target": target, "price": price, "day": day,
                                                                                               "cashAdjust": adjust}, "MANUAL"))
    _kept(path, "COR", keys, imported, lambda e: f"{e.get('target')} at {e.get('price')} on {e.get('day')}")
    return events


def read_notes(path: Path) -> dict[str, dict[str, str]]:
    """trade_id -> {notes, reason, tags}; the last row of a trade_id wins."""
    return {r["trade_id"]: {"notes": r["notes"], "reason": r["reason"], "tags": r["tags"]} for _, r in _rows(path, NOTE_COLS)}
