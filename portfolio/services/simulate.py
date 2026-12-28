"""A simulated portfolio's day (the daily run's shadow and paper portfolios): the market data store's corporate actions since its last
simulated day, then the orders it was sent, each filled at the day's raw open plus slippage and charges (core.fills), as SIMULATED
Buy and Sell events in the record. The caller (the Engine) says which orders are due; this module only books them.

A rerun of a day reverses that day's earlier simulated fills first, so it is idempotent; an order already filled on or after its
execution day (a fill of the same ticker and side) is not filled again (a stop the strategy repeats daily until the position is gone).
Every fill reads the day's open through the store adapter (adapters.marketdata.StoreActions.open_on); a missing open is a warning,
never a guess.
"""

import hashlib
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, timedelta

from portfolio.core.book import Book
from portfolio.core.events import Event
from portfolio.core.fills import fill_action
from portfolio.core.ports import RunRecord

SHADOW = "shadow"
OPEN = "OPEN"


@dataclass(frozen=True)
class Pending:
    """One order a simulated portfolio was sent: its signal day (as_of), the day it executes at the open, and the order."""

    as_of: str
    execution_date: str
    ticker: str
    side: str  # BUY or SELL
    qty: int
    bucket: str  # the cost model's bucket: its fixed slippage


def command(name: str) -> str:
    """The run rows' command of a simulated portfolio's fills (run rows are shared by every portfolio of the record): the shadow's
    is "shadow", a paper portfolio's its own name."""
    return SHADOW if name == SHADOW else name


def start_day_of(rec) -> str | None:  # noqa: ANN001 - api.Portfolio
    """The day the portfolio was started (its OPEN cash flow), None when the record holds none yet."""
    return next((e.day for e in rec.events() if e.key == OPEN), None)


def opening(rec) -> float | None:  # noqa: ANN001 - api.Portfolio
    """The amount the portfolio was opened with, None when it has no OPEN cash flow."""
    return next((float(e.payload["amount"]) for e in rec.events() if e.key == OPEN), None)


def open_with_cash(rec, day: str, amount: float) -> None:  # noqa: ANN001 - api.Portfolio, writable
    """Start the portfolio with amount in cash (an OPEN cash flow) on day; only for a record with none yet (start_day_of is None)."""
    events = [Event(rec.name, "strategy", day, "CashFlow", OPEN, {"type": "OPENING", "amount": round(float(amount), 2)}, "MANUAL")]
    rec.record(events, RunRecord(f"{rec.name}-start-{day}-{uuid.uuid4().hex[:6]}", rec.name, day, day, "ok", {"day": day, "start": True}))


def seed(rec, source: Book, day: str, known: Callable[[str], bool]) -> None:  # noqa: ANN001 - api.Portfolio, writable
    """Start the portfolio as a copy of source's strategy part: SEED buys keeping their entry dates (UNKNOWN where known() says the
    entry date is not a date; then day), no cash moves, and source's cash as the OPEN cash flow. Only for a record with none yet; the run
    id is unique, so a start the caller then fails after is not retried (start_day_of is set)."""
    events = [Event(rec.name, "strategy", day, "CashFlow", OPEN, {"type": "OPENING", "amount": round(source.cash, 2)}, "MANUAL")]
    for ticker, p in sorted(source.positions("strategy").items()):
        ok = known(p.opened)
        events.append(Event(rec.name, "strategy", p.opened if ok else day, "Buy", f"SEED-strategy-{ticker}",
                            {"ticker": ticker, "qty": int(p.qty), "price": float(round(p.avg, 4)), "charges": 0.0, "cashDelta": 0.0},
                            "SEED" if ok else "UNKNOWN"))
    rec.record(events, RunRecord(f"{rec.name}-start-{day}-{uuid.uuid4().hex[:6]}", command(rec.name), day, day, "ok", {"day": day, "start": True}))


def _last_day(rec) -> str | None:  # noqa: ANN001 - api.Portfolio
    days = [r.summary.get("day") for r in rec.runs(command(rec.name)) if r.summary.get("day")]
    return max(days) if days else None


def _day_keys(rec, book: Book, day: str) -> list[str]:  # noqa: ANN001 - api.Portfolio
    """The keys of day's simulated fills still in force (not reversed)."""
    return [e.key for e in rec.events() if e.key.startswith(f"SIM-{day}-") and e.key not in book.voided]


def _fills(rec, book: Book) -> list[tuple[str, str, str]]:  # noqa: ANN001 - api.Portfolio
    """(ticker, side, day) of every executed Buy and Sell of the strategy part (a simulated or a broker fill; a SEED copy is none)
    that is not reversed."""
    return [(e.get("ticker"), e.kind.upper(), e.day) for e in rec.events()
            if e.kind in ("Buy", "Sell") and e.part == "strategy" and e.key not in book.voided and e.source in ("SIMULATED", "FILL")]


def simulate(rec, market, asof: str, run_id: str, orders: Iterable[Pending], costs: dict, carry_days: int,  # noqa: ANN001 - api.Portfolio (writable), adapters.marketdata.StoreActions
             grace_days: int, warn: Callable[[str], None]) -> Book:
    """Book asof's corporate actions and fills of orders (those due: execution day on or before asof, signal day before it, at most
    carry_days old); returns the book as of the end of asof. market: the store adapter (actions, open_on); grace_days: how far back
    the store's actions are looked for again (it can learn of one a day or more late); warn: where a fill's warning goes."""
    tag = hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:8]
    today = date.fromisoformat(asof)
    due = [o for o in orders if o.as_of < asof and o.execution_date <= asof and (today - date.fromisoformat(o.as_of)).days <= carry_days]
    new: list[tuple[str, str]] = []
    summary = {"day": asof}

    def build(r) -> list[Event]:  # noqa: ANN001 - api.Portfolio
        new.clear()  # what this build adds (build runs once, under the writer lock)
        book = r.book()
        events: list[Event] = []
        if old := _day_keys(r, book, asof):  # a rerun starts from the state before today's fills
            events.append(Event(r.name, "strategy", asof, "Reverse", f"REV-SIM-{asof}-{tag}", {"keys": old}, "SIMULATED"))
        last = _last_day(r)
        held_names = {t for part in ("strategy", "own") for t in book.positions(part)}
        if last is not None and last < asof:
            since = max(start_day_of(r) or last, min(last, (today - timedelta(days=grace_days)).isoformat()))
            known = {e.key for e in r.events()}
            events += [e for e in market.actions(held_names, since, asof) if e.key not in known]
        book = r.preview(events)
        done = _fills(r, book)
        cash, held = book.cash, {t: p.qty for t, p in book.positions("strategy").items()}
        for o in due:
            if (o.ticker, o.side) in new or any((t, s) == (o.ticker, o.side) and d >= o.execution_date for t, s, d in done):
                continue  # already executed (a STOP repeats daily until the position is gone)
            fill, warning = fill_action(costs, {"ticker": o.ticker, "side": o.side, "qty": o.qty, "bucket": o.bucket},
                                        market.open_on(o.ticker, asof), cash, held.get(o.ticker, 0))
            if warning:
                warn(warning)
            if fill is None:
                continue
            qty = fill["qty"]
            cash += fill["cash_delta"]
            held[o.ticker] = held.get(o.ticker, 0) + (qty if o.side == "BUY" else -qty)
            new.append((o.ticker, o.side))
            events.append(Event(r.name, "strategy", asof, "Buy" if o.side == "BUY" else "Sell", f"SIM-{asof}-{o.ticker}-{o.side}-{tag}",
                                {"ticker": o.ticker, "qty": qty, "price": fill["price"], "charges": fill["charges"], "cashDelta": fill["cash_delta"]},
                                "SIMULATED"))
        summary["fills"] = len(new)  # the run row is appended after build returns
        return events

    rec.record_with(build, RunRecord(f"{run_id}-{rec.name}", command(rec.name), asof, asof, "ok", summary))
    return rec.book(upto=asof)  # a rerun of an earlier day sees nothing recorded for later days
