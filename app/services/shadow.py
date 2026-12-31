"""Shadow portfolio: follows every signal exactly, as the portfolio `shadow` in the record. Which of its earlier signals are due is read
here, from its signal files; the fills (the next raw Open plus slippage and charges) and the store's dividends, splits and bonus issues
are booked by the portfolio layer (portfolio.api.simulate), like the live record's, so the live-against-shadow comparison stays fair.
A rerun of a day reverses that day's earlier fills first, so it is idempotent."""

from collections.abc import Callable
from datetime import date
from pathlib import Path

from app.adapters import record
from app.core.clock import is_date
from app.files import read_json_or_none
from app.services.common import CARRY_OVER_DAYS, risk_dir
from portfolio import api as portfolio_api
from portfolio.api import Book, action_grace_days


def carry_over_days(cfg: dict) -> int:
    return cfg.get("shadow", {}).get("carryOverDays", CARRY_OVER_DAYS)


def root(cfg: dict) -> Path:
    return risk_dir(cfg) / "shadow"


start_day_of = portfolio_api.start_day_of


def start_day() -> str | None:
    """The day the shadow portfolio was started (its OPEN cash flow), or None when the record holds no shadow yet."""
    with record.open_record(record.SHADOW) as rec:
        return start_day_of(rec)


def seed(live_book: Book, asof: str) -> None:
    """Start: the live book's strategy part and its cash (portfolio.api.seed). Only for a record with no shadow yet."""
    with record.open_record(record.SHADOW, readonly=False) as rec:
        portfolio_api.seed(rec, live_book, asof, is_date)


def _shares(qty: object) -> int:
    """qty as whole shares; ValueError for a part of a share or anything that is no number."""
    if isinstance(qty, bool) or not isinstance(qty, (int, float)) or qty != qty // 1:
        raise ValueError(f"qty {qty!r} is no whole number of shares")
    return int(qty)


def pending(folder: Path, asof: str, carry: int) -> list[portfolio_api.Pending]:
    """The orders of the portfolio's earlier signal files (folder/signals) in file order, for the portfolio layer to fill on asof. A
    file of the carry window that cannot be read, and any file whose orders do not read, is a ValueError: they would never be filled."""
    out = []
    for f in sorted(f for f in (folder / "signals").glob("signals_*.json") if "superseded" not in f.name):
        sig = read_json_or_none(f)
        day = f.stem.removeprefix("signals_")
        if not sig and is_date(day) and day < asof and (date.fromisoformat(asof) - date.fromisoformat(day)).days <= carry:
            raise ValueError(f"{f} cannot be read, so its orders would never be filled: restore the file, or move it out of the "
                             "folder to drop its orders")
        if not sig:
            continue
        try:
            out += [portfolio_api.Pending(sig["asOf"], sig["executionDate"], a["ticker"], a["side"], _shares(a["qty"]), a["bucket"]) for a in sig["actions"]]
        except (KeyError, TypeError, ValueError) as e:
            why = f"no {e}" if isinstance(e, KeyError) else str(e)
            raise ValueError(f"{f}: its orders do not read ({why}): restore the file, or move it out of the folder to drop its orders") from None
    return out


def apply(cfg: dict, md, asof: str, run_id: str, warn: Callable[[str], None], name: str = record.SHADOW,  # noqa: ANN001 - MarketData
          folder: Path | None = None) -> Book:
    """The portfolio's day before its session: the store's corporate actions since its last simulated day and its earlier signals
    (folder/signals) filled at asOf's Open (portfolio.api.simulate); returns its book as of the end of asOf. name and folder default
    to the shadow's (record SHADOW, root(cfg)); a paper portfolio of the live run passes its own."""
    folder = folder if folder is not None else root(cfg)
    carry = carry_over_days(cfg)
    orders = pending(folder, asof, carry)
    with record.open_record(name, readonly=False) as rec:
        return portfolio_api.simulate(rec, portfolio_api.store_actions(md, name), asof, run_id, orders, cfg["costs"], carry, action_grace_days(), warn)
