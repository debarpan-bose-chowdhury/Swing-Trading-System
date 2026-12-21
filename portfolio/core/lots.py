"""Lots: every buy is its own lot (quantity, price, buy charges per share, the day it was acquired). A sale reduces the oldest
lots first, the rule Indian tax applies to shares held in demat (CBDT Circular 768, 1998), and gives one realised piece per lot
it touches. A split rescales every lot and keeps its date and total cost; a bonus issue adds a zero-cost lot dated the ex-date
(the cost of bonus shares is nil and their holding starts on allotment).
"""

import math
from collections import deque
from dataclasses import dataclass
from datetime import date


@dataclass
class Lot:
    lot_id: str
    qty: int
    price: float
    cps: float  # buy charges per share
    acquired: str
    source: str


@dataclass(frozen=True)
class Piece:
    """One lot's share of one sale: the realised P&L after both sides' charges, and whether it was held long term."""

    lot_id: str
    sell_key: str
    ticker: str
    qty: int
    buy_price: float
    buy_day: str
    buy_cps: float
    sell_price: float
    sell_day: str
    sell_cps: float
    pnl: float
    long: bool


def anniversary(d: date) -> date:
    """Same day one year later (29 Feb becomes 28 Feb)."""
    try:
        return d.replace(year=d.year + 1)
    except ValueError:
        return d.replace(year=d.year + 1, day=28)


def holding_is_long(entry: str, exit_: str) -> bool:
    """Held more than 12 months."""
    return date.fromisoformat(exit_) > anniversary(date.fromisoformat(entry))


def reduce_fifo(lots: deque[Lot], qty: int, ticker: str, sell_key: str, sell_price: float, sell_cps: float, sell_day: str) -> list[Piece]:
    """Take qty shares from the oldest lots (emptied lots leave the deque). ValueError when the lots hold fewer than qty."""
    if qty > sum(lot.qty for lot in lots):
        raise ValueError(f"{ticker}: a sale of {qty} exceeds the {sum(lot.qty for lot in lots)} held")
    out, left = [], qty
    while left > 0:
        lot = lots[0]
        take = min(left, lot.qty)
        pnl = (sell_price - lot.price) * take - (lot.cps + sell_cps) * take  # backtest/tax.py's expression, kept bit for bit
        out.append(Piece(lot.lot_id, sell_key, ticker, take, lot.price, lot.acquired, lot.cps, sell_price, sell_day, sell_cps, pnl,
                         holding_is_long(lot.acquired, sell_day)))
        lot.qty -= take
        left -= take
        if lot.qty == 0:
            lots.popleft()
    return out


def _spread(lots: deque[Lot], ratio: float) -> tuple[list[int], float]:
    """Whole new quantities per lot for ratio x the holding: the holding is floored as a whole (as a depository credits it),
    each lot floored, and the shares left over go one each to the oldest lots. Returns (quantities, fraction of a share left)."""
    exact = sum(lot.qty for lot in lots) * ratio
    total = math.floor(exact + 1e-9)
    each = [math.floor(lot.qty * ratio + 1e-9) for lot in lots]
    for i in range(total - sum(each)):
        each[i] += 1
    return each, max(exact - total, 0.0)


def split(lots: deque[Lot], ratio: float) -> float:
    """Rescale every lot by ratio (old shares to new: a 1:5 split is 5.0): whole shares, same acquired day, same total cost and
    charges. Returns the fraction of a share left over (paid in cash by the company)."""
    new, fraction = _spread(lots, ratio)
    for lot, q in zip(list(lots), new, strict=True):
        if q > 0:
            lot.price, lot.cps = lot.price * lot.qty / q, lot.cps * lot.qty / q
        lot.qty = q
    for lot in [lot for lot in lots if lot.qty == 0]:
        lots.remove(lot)
    return fraction


def bonus(lots: deque[Lot], ratio: float, day: str, key: str) -> tuple[Lot | None, float]:
    """A bonus issue (ratio as a split: 1 bonus share per 1 held is 2.0): one zero-cost lot of the whole new shares, dated day,
    appended as the newest lot. Returns (that lot, or None when it rounds to no share, and the fraction of a share left)."""
    exact = sum(lot.qty for lot in lots) * (ratio - 1)
    q = math.floor(exact + 1e-9)
    lot = Lot(key, q, 0.0, 0.0, day, "STORE_ACTION") if q > 0 else None
    if lot:
        lots.append(lot)
    return lot, max(exact - q, 0.0)
