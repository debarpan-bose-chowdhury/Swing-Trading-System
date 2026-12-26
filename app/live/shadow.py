"""Shadow portfolio: follows every signal exactly, as the portfolio `shadow` in the record. Its fills (previous signals at the
next raw Open plus slippage and charges, app.shared.fills) are SIMULATED Buy and Sell events; it gets the market data store's
dividends, splits and bonus issues like the live record, so the live-against-shadow comparison stays fair. A rerun of a day
reverses that day's earlier fills first, so it is idempotent."""

import hashlib
import uuid
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path

from app.live.common import CARRY_OVER_DAYS, risk_dir
from app.shared import market, record
from app.shared.clock import is_date
from app.shared.files import read_json_or_none
from app.shared.fills import fill_action
from portfolio.adapters.marketdata import StoreActions
from portfolio.api import Book, Event, RunRecord, action_grace_days

COMMAND = "shadow"


def carry_over_days(cfg: dict) -> int:
    return cfg.get("shadow", {}).get("carryOverDays", CARRY_OVER_DAYS)


def root(cfg: dict) -> Path:
    return risk_dir(cfg) / "shadow"


def start_day_of(rec) -> str | None:
    return next((e.day for e in rec.events() if e.key == "OPEN"), None)


def start_day() -> str | None:
    """The day the shadow portfolio was started (its OPEN cash flow), or None when the record holds no shadow yet."""
    with record.open_record(record.SHADOW) as rec:
        return start_day_of(rec)


def seed(live_book: Book, asof: str) -> None:
    """Start: the live book's strategy part (SEED buys keeping their entry dates, UNKNOWN where none is known; no cash moves) and its
    cash. Only for a record with no shadow yet (start_day() is None); the run id is unique, so a start the run then fails after is
    not retried (the next run sees start_day() set)."""
    events = [Event(record.SHADOW, "strategy", asof, "CashFlow", "OPEN", {"type": "OPENING", "amount": round(live_book.cash, 2)}, "MANUAL")]
    for r in record.book_frame(live_book).itertuples():
        known = is_date(r.entry_date)
        events.append(Event(record.SHADOW, "strategy", r.entry_date if known else asof, "Buy", f"SEED-strategy-{r.ticker}",
                            {"ticker": r.ticker, "qty": int(r.qty), "price": float(r.avg_price), "charges": 0.0, "cashDelta": 0.0},
                            "SEED" if known else "UNKNOWN"))
    run = RunRecord(f"shadow-start-{asof}-{uuid.uuid4().hex[:6]}", COMMAND, asof, asof, "ok", {"day": asof, "start": True})
    with record.open_record(record.SHADOW, readonly=False) as rec:
        rec.record(events, run)


def _command(name: str) -> str:
    """The run rows' command of a simulated portfolio's fills (run rows are shared by every portfolio of the record)."""
    return COMMAND if name == record.SHADOW else name


def _last_day(rec, name: str = record.SHADOW) -> str | None:
    days = [r.summary.get("day") for r in rec.runs(_command(name)) if r.summary.get("day")]
    return max(days) if days else None


def apply(cfg: dict, md, asof: str, run_id: str, warn: Callable[[str], None], name: str = record.SHADOW,  # noqa: ANN001 - MarketData
          folder: Path | None = None) -> Book:
    """Apply the store's corporate actions since the portfolio's last simulated day and its earlier signals (folder/signals) at
    asOf's Open (md: the market data store; warn: where a fill's warning goes); returns the portfolio's book as of the end of asOf.
    name and folder default to the shadow's (record SHADOW, root(cfg)); a paper portfolio of the live run passes its own. Every
    portfolio fills with the config's cost model and shadow.carryOverDays."""
    c = cfg["costs"]
    folder = folder if folder is not None else root(cfg)
    carry, tag = carry_over_days(cfg), hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:8]
    new: list[tuple[str, str]] = []
    summary = {"day": asof}

    def open_of(ticker: str) -> float:
        df = market.history(md, ticker, asof, asof)
        return float(df.Open.iloc[-1]) if len(df) and df.Date.iloc[-1] == asof else float("nan")

    def build(rec) -> list[Event]:
        new.clear()  # what this build adds (build runs once, under the writer lock)
        book = rec.book()
        events: list[Event] = []
        today = record.day_events(rec, book, asof, ("SIM",))
        if today:  # a rerun starts from the state before today's fills
            events.append(Event(name, "strategy", asof, "Reverse", f"REV-SIM-{asof}-{tag}", {"keys": today}, "SIMULATED"))
        last = _last_day(rec, name)
        held_names = {t for part in ("strategy", "own") for t in book.positions(part)}
        if last is not None and last < asof:  # a window back, as the live sync: the store can learn of an action a day or more late
            since = max(start_day_of(rec) or last, min(last, (date.fromisoformat(asof) - timedelta(days=action_grace_days())).isoformat()))
            known = {e.key for e in rec.events()}
            events += [e for e in StoreActions(md, name).actions(held_names, since, asof) if e.key not in known]
        book = rec.preview(events)
        done = record.fills_frame(rec, book)
        cash, held = book.cash, {t: p.qty for t, p in book.positions("strategy").items()}
        files = sorted(f for f in (folder / "signals").glob("signals_*.json") if "superseded" not in f.name)
        for f in files:
            sig = read_json_or_none(f)
            day = f.stem.removeprefix("signals_")
            if not sig and is_date(day) and day < asof and (date.fromisoformat(asof) - date.fromisoformat(day)).days <= carry:
                raise ValueError(f"{f} cannot be read, so its orders would never be filled: restore the file, or move it out of the "
                                 "folder to drop its orders")
            if not sig or sig["asOf"] >= asof or sig["executionDate"] > asof or (date.fromisoformat(asof) - date.fromisoformat(sig["asOf"])).days > carry:
                continue
            for a in sig["actions"]:
                t, side = a["ticker"], a["side"]
                if any(x == (t, side) for x in new) or (
                        (done.ticker == t) & (done.side == side) & (done.trade_date >= sig["executionDate"]) & (done.kind == "FILL")).any():
                    continue  # already executed (a STOP repeats daily until the position is gone)
                fill, warning = fill_action(c, a, open_of(t), cash, held.get(t, 0))
                if warning:
                    warn(warning)
                if fill is None:
                    continue
                qty = fill["qty"]
                cash += fill["cash_delta"]
                held[t] = held.get(t, 0) + (qty if side == "BUY" else -qty)
                new.append((t, side))
                events.append(Event(name, "strategy", asof, "Buy" if side == "BUY" else "Sell", f"SIM-{asof}-{t}-{side}-{tag}",
                                    {"ticker": t, "qty": qty, "price": fill["price"], "charges": fill["charges"], "cashDelta": fill["cash_delta"]},
                                    "SIMULATED"))
        summary["fills"] = len(new)  # the run row is appended after build returns
        return events

    with record.open_record(name, readonly=False) as rec:
        rec.record_with(build, RunRecord(f"{run_id}-{name}", _command(name), asof, asof, "ok", summary))
        return rec.book(upto=asof)  # as the live run's book: a rerun of an earlier day sees nothing recorded for later days
