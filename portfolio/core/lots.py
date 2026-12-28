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
    part: str = "strategy"
    short: bool = False  # a short position closed by a buy (a derivative or an intraday sale first): the buy_* side came last

    @property
    def closed_day(self) -> str:
        """The day the P&L was realised: the sale's, or for a short the buy that closed it."""
        return self.buy_day if self.short else self.sell_day


def piece_pnl(qty: int, buy_price: float, buy_cps: float, sell_price: float, sell_cps: float) -> float:
    """Realised P&L after both sides' charges (the expression the backtest's tax used before 28 Dec 2026, kept bit for bit)."""
    return (sell_price - buy_price) * qty - (buy_cps + sell_cps) * qty


def anniversary(d: date) -> date:
    """Same day one year later (29 Feb becomes 28 Feb)."""
    try:
        return d.replace(year=d.year + 1)
    except ValueError:
        return d.replace(year=d.year + 1, day=28)


def holding_is_long(entry: str, exit_: str) -> bool:
    """Held more than 12 months."""
    return date.fromisoformat(exit_) > anniversary(date.fromisoformat(entry))


def reduce_fifo(lots: deque[Lot], qty: int, ticker: str, sell_key: str, sell_price: float, sell_cps: float, sell_day: str,
                part: str = "strategy") -> list[Piece]:
    """Take qty shares from the oldest lots (emptied lots leave the deque). ValueError for qty below 1 or above what the lots hold."""
    if qty < 1:
        raise ValueError(f"{ticker}: a sale needs a quantity of 1 or more, got {qty}")
    if qty > sum(lot.qty for lot in lots):
        raise ValueError(f"{ticker}: a sale of {qty} exceeds the {sum(lot.qty for lot in lots)} held")
    out, left = [], qty
    while left > 0:
        lot = lots[0]
        take = min(left, lot.qty)
        pnl = piece_pnl(take, lot.price, lot.cps, sell_price, sell_cps)
        out.append(Piece(lot.lot_id, sell_key, ticker, take, lot.price, lot.acquired, lot.cps, sell_price, sell_day, sell_cps, pnl,
                         holding_is_long(lot.acquired, sell_day), part))
        lot.qty -= take
        left -= take
        if lot.qty == 0:
            lots.popleft()
    return out


def cover_fifo(lots: deque[Lot], qty: int, ticker: str, buy_key: str, buy_price: float, buy_cps: float, buy_day: str,
               part: str = "own") -> list[Piece]:
    """Close qty of a short position (lots: the sales that opened it, oldest first) with a buy: one realised piece per sale
    touched, short=True, its sell side the opening sale. ValueError for qty below 1 or above the short."""
    if qty < 1:
        raise ValueError(f"{ticker}: a buy that closes a short needs a quantity of 1 or more, got {qty}")
    if qty > sum(lot.qty for lot in lots):
        raise ValueError(f"{ticker}: a buy of {qty} exceeds the {sum(lot.qty for lot in lots)} sold short")
    out, left = [], qty
    while left > 0:
        lot = lots[0]
        take = min(left, lot.qty)
        out.append(Piece(lot.lot_id, buy_key, ticker, take, buy_price, buy_day, buy_cps, lot.price, lot.acquired, lot.cps,
                         piece_pnl(take, buy_price, buy_cps, lot.price, lot.cps), False, part, True))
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
    for i in range(total - sum(each)):  # shares the holding's floor adds: one each to the oldest lots
        each[i] += 1
    i = len(each) - 1
    while sum(each) > total:  # lots each just below a whole share, rounded up: take the excess back from the newest
        if each[i] > 0:
            each[i] -= 1
        else:
            i -= 1
    return each, max(exact - total, 0.0)


def split(lots: deque[Lot], ratio: float) -> float:
    """Rescale every lot by ratio (old shares to new: a 1:5 split is 5.0): whole shares, same acquired day, same total cost and
    charges. A lot that a reverse split (ratio below 1) leaves with no share hands its cost and charges to the oldest lot that
    keeps shares, so the holding's total cost stays. Returns the fraction of a share left over (paid in cash by the company).
    ValueError for a ratio of 0 or less."""
    if not ratio > 0:
        raise ValueError(f"a split ratio must be above 0, got {ratio}")
    new, fraction = _spread(lots, ratio)
    cost = [(lot.price * lot.qty, lot.cps * lot.qty) for lot in lots]
    keep = next((i for i, q in enumerate(new) if q > 0), None)
    if keep is not None:
        gone = [c for c, q in zip(cost, new, strict=True) if q == 0]
        cost[keep] = (cost[keep][0] + sum(g[0] for g in gone), cost[keep][1] + sum(g[1] for g in gone))
    for lot, q, (value, charges) in zip(list(lots), new, cost, strict=True):
        if q > 0:
            lot.price, lot.cps = value / q, charges / q
        lot.qty = q
    for lot in [lot for lot in lots if lot.qty == 0]:
        lots.remove(lot)
    return fraction


def bonus(lots: deque[Lot], ratio: float, day: str, key: str) -> tuple[Lot | None, float]:
    """A bonus issue (ratio as a split: 1 bonus share per 1 held is 2.0): one zero-cost lot of the whole new shares, dated day,
    appended as the newest lot. Returns (that lot, or None when it rounds to no share, and the fraction of a share left).
    ValueError for a ratio of 1 or less."""
    if not ratio > 1:
        raise ValueError(f"a bonus ratio must be above 1 (old shares to new), got {ratio}")
    exact = sum(lot.qty for lot in lots) * (ratio - 1)
    q = math.floor(exact + 1e-9)
    lot = Lot(key, q, 0.0, 0.0, day, "STORE_ACTION") if q > 0 else None
    if lot:
        lots.append(lot)
    return lot, max(exact - q, 0.0)
