"""The book: the state of one portfolio, moved forward one event at a time. Pure: no I/O.

Per part (`strategy`, `own`) it keeps the open positions; the strategy part also keeps cash and the external flows. A position
holds its lots (oldest first, for tax and the journal) and, next to them, the running average cost and the day the holding
started, computed exactly as the old ledger did (`avg = (q * avg + q2 * p) / (q + q2)` on a buy, unchanged by a sale), so every
decision a strategy takes from them is the one it took before.

Book-keeping rules (the old backtest ledger's, kept bit for bit; tests/backtest/engine/test_golden.py is the proof):
- a Buy or Sell moves cash by its cashDelta at once (PER_FILL then rounds cash to paise); its shares reach the positions when the
  session closes, BUYs before SELLs (`close_session`), which sets `last_fill` and returns cash before rounding;
- `held` counts the session's pending fills;
- a Sell above `held` raises at apply when refuse_oversell is set (the backtest, as the old ledger's apply); otherwise (live) it is
  capped at settle, with an OVERSELL flag;
- a demerger leaves the share count and lowers each lot's cost by its price ratio: the rest of the cost belongs to the new company's
  shares, which the broker credits later (they join the own part as any holding not seen before). In the strategy part the value that
  left is an external flow, so the return index does not read it as a loss;
- an action that reaches the record after later trades counts the shares of the evening before its ex-date, sold or moved since or
  not (`_evening`, `_late`, `_repaid`); only a split learned late leaves a sale made since in the old shares' units;
- dividends, splits, bonus issues, demergers, moves, write-offs and corrections need settled positions: under PER_SESSION a pending fill makes
  them raise (the old ledger's rule); under PER_FILL they close the session first (the live sync books a day's moves after its fills);
- dividends and write-offs round cash at once under both policies; a write-off settles at once;
- the own part holds no cash: its fills move shares only;
- a contract or an intraday trade (portfolio.core.instruments) may go short: a sale beyond what is held opens a short position
  (quantity below 0, its lots the sales that opened it) and a buy closes it oldest sale first, each piece marked short; a
  delivery share never goes short (an OVERSELL flag, as before). A reversal that leaves a later contract or intraday sale with
  nothing held opens a short instead of being refused. A Correct reprices the pieces of an ESTIMATED trade and any lot it
  still holds open.
Reverse voids earlier events. An intent or a valuation is simply dropped; any other kind rebuilds the book from its base
(the start, or the snapshot it was restored from) and its log, kept only when keep_log is set (live and shadow). A reversal that
leaves a later sale without shares (or shorter of them than it was) is refused, and the book is left as it was.
"""

from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from math import prod

from portfolio.core import lots as lotmod
from portfolio.core.events import Event, thawed, validate
from portfolio.core.instruments import can_short, is_derivative
from portfolio.core.lots import Lot, Piece
from portfolio.core.money import Rounding, cents

ENTRY_SOURCE = {"FILL": "FILLS", "SIMULATED": "FILLS", "SEED": "SEED", "UNKNOWN": "UNKNOWN", "BROKER_AVG": "BROKER_AVG",
                "ESTIMATED": "FILLS", "MANUAL": "FILLS", "STORE_ACTION": "FILLS", "CONVERTED": "FILLS"}
SETTLED_KINDS = ("Dividend", "Split", "Bonus", "Demerger", "Move", "WriteOff", "Correct")
# A reconciliation's fills (portfolio.core.reconcile) come after the day's real fills have settled, so they close the session
# first, as a SETTLED kind does: the replay of the log then settles in the order the sync did.
ADJUSTMENT_SOURCES = ("BROKER_AVG", "UNKNOWN", "ESTIMATED")
LIGHT_KINDS = ("Intent", "Valued")  # dropped by a reversal without a rebuild
SNAPSHOT_LAYOUT = 2  # 1 (not named in the snapshot) came before, or with only some of, these lists:
SINCE_LAYOUT_2 = ("layout", "splits", "moves", "oversold", "strategies")


@dataclass
class Position:
    qty: int
    avg: float
    opened: str  # the day the current holding started (UNKNOWN for a holding found with no known buy)
    entry_source: str
    lots: deque[Lot] = field(default_factory=deque)


@dataclass
class _Part:
    positions: dict[str, Position] = field(default_factory=dict)


class Book:
    def __init__(self, portfolio: str, cash: float = 0.0, rounding: Rounding = Rounding.PER_FILL, keep_log: bool = False,
                 refuse_oversell: bool = False):
        self.portfolio, self.rounding, self.keep_log, self.refuse_oversell = portfolio, Rounding(rounding), keep_log, refuse_oversell
        self._cash = cents(cash)
        self._start_cash = self._cash
        self.parts = {"strategy": _Part(), "own": _Part()}
        self.pending: list[Event] = []
        self.pieces: list[Piece] = []
        self.last_fill: dict[tuple[str, str], str] = {}  # (ticker, side) -> day of its last settled fill (strategy part)
        self.sell_opened: dict[str, str] = {}  # sell key -> the day its holding started ("" when nothing was held)
        self.flows: list[tuple[str, float]] = []  # (day, external flow into the strategy part)
        self.income: list[tuple[str, str, str, float]] = []  # (day, part, ticker, dividend amount)
        self.splits: list[tuple[str, str, int, int]] = []  # (ticker, ex-date, shares before it, the same shares after it), both parts
        self.moves: list[tuple] = []  # (ticker, day, from, to, key, the ticker's last sale before it, [[lot, shares], ...])
        self.oversold: list[tuple] = []  # (ticker, day, part, sale key, shares beyond what was held, price, charges per share)
        self.intents: dict[str, Event] = {}
        self.intent_left: dict[str, int] = {}  # intent key -> shares its strategy-part fills have not yet covered
        self.valuations: dict[str, Event] = {}  # day -> the day's Valued event
        self.corrected: set[str] = set()  # ESTIMATED sells corrected by a Correct event
        self.voided: set[str] = set()
        self.log: list[Event] = []
        self.flags: list[str] = []  # the last close_session's flags
        self.estimated: dict[str, str] = {}  # key of an ESTIMATED trade -> its part (what a Correct may target)
        self.strategies: list[tuple[str, str, str | None]] = []  # (day, strategy, version) each time the strategy part's strategy changed
        self._base: dict | None = None  # the snapshot this book was restored from (None: it starts empty)

    # --- reading -----------------------------------------------------------------------------------------------
    @property
    def cash(self) -> float:
        return self._cash

    def positions(self, part: str = "strategy") -> dict[str, Position]:
        return self.parts[part].positions

    def position(self, ticker: str, part: str = "strategy") -> Position | None:
        return self.parts[part].positions.get(ticker)

    def held(self, ticker: str, part: str = "strategy") -> int:
        """Shares held now, this session's pending fills included."""
        p = self.position(ticker, part)
        q = p.qty if p else 0
        return q + sum(int(e.get("qty")) * (1 if e.kind == "Buy" else -1) for e in self.pending if e.part == part and e.get("ticker") == ticker)

    def open_intents(self, day: str) -> list[Event]:
        """Intents not voided, not fully filled, whose window (execution date to expiry) has not passed by day. A BUY intent
        is open from its signal day until a newer listing of its ticker (one whose signal day is on or before day) replaces it."""
        newest = {}
        for e in self.intents.values():
            if e.get("side") == "BUY" and e.day <= day and (e.get("ticker") not in newest or (e.day, e.key) > newest[e.get("ticker")]):
                newest[e.get("ticker")] = (e.day, e.key)
        return [e for e in self.intents.values() if e.get("expires") >= day and self.intent_left.get(e.key, 0) > 0
                and (e.get("side") != "BUY" or newest.get(e.get("ticker"), (None, None))[1] == e.key)]

    def buy_intent(self, ticker: str, day: str) -> Event | None:
        """The strategy's BUY intent that governs ticker on day: the newest (by signal day) whose execution date is on or before
        day. Each signal day lists the whole buy, so an older listing is replaced, never added to."""
        found = [e for e in self.intents.values() if e.part == "strategy" and e.get("side") == "BUY" and e.get("ticker") == ticker
                 and e.get("executionDate") <= day]
        return max(found, key=lambda e: (e.day, e.key)) if found else None

    def dropped_on(self, intent: Event) -> str | None:
        """The first rebalance day after the intent's own (a Valued event marked `rebalance`: the day a buy list is published),
        or None. A later listing of the ticker would be a newer intent, so the first rebalance day after the governing one is the
        day it left the list. A daily valuation with no new list (no `rebalance`) leaves the window open."""
        later = sorted(d for d, v in self.valuations.items() if d > intent.day and v.get("rebalance") is True)
        return later[0] if later else None

    # --- writing -----------------------------------------------------------------------------------------------
    def apply(self, e: Event) -> list[str]:
        """Move the book forward by one event; returns its flags (OVERSELL:<t>, SPLIT_FRACTION:<t>, ...)."""
        validate(e)
        if e.portfolio != self.portfolio:
            raise ValueError(f"event {e.key!r}: portfolio {e.portfolio!r} is not this book's {self.portfolio!r}")
        if e.kind == "Reverse":
            return self._reverse(e)
        pre: list[str] = []
        if (e.kind in SETTLED_KINDS or (e.kind in ("Buy", "Sell") and e.source in ADJUSTMENT_SOURCES)) and self.pending:
            if self.rounding is not Rounding.PER_FILL:
                raise RuntimeError(f"event {e.key!r}: {e.kind} comes before the session's fills (close the session first)")
            self.close_session()
            pre = self.flags
        flags = getattr(self, f"_{e.kind.lower()}")(e)
        if self.keep_log:
            self.log.append(e)
        return pre + flags

    def close_session(self) -> float:
        """Settle the session's fills into the positions (BUYs first, then SELLs, each in arrival order) and round cash.
        Returns cash before that rounding (the figure the old engine handed the strategy). Without pending fills: rounds only."""
        flags: list[str] = []
        for e in sorted(self.pending, key=lambda x: x.kind != "Buy"):
            flags += self._settle(e)
        self.pending = []
        before = self._cash
        self._cash = cents(before)
        self.flags = flags
        return before

    def _move_cash(self, e: Event) -> None:
        if e.part == "strategy":
            self._cash += float(e.get("cashDelta"))
            if self.rounding is Rounding.PER_FILL:
                self._cash = cents(self._cash)

    def _buy(self, e: Event) -> list[str]:
        self._move_cash(e)
        self.pending.append(e)
        return []

    def _sell(self, e: Event) -> list[str]:
        held = self.held(e.get("ticker"), e.part)
        if self.refuse_oversell and int(e.get("qty")) > held:
            raise ValueError(f"SELL of {int(e.get('qty'))} {e.get('ticker')} exceeds the {held} held")
        return self._buy(e)

    def _settle(self, e: Event) -> list[str]:
        t, part, qty, price = e.get("ticker"), e.part, int(e.get("qty")), float(e.get("price"))
        positions, flags = self.parts[part].positions, []
        p = positions.get(t)
        cps = float(e.get("charges")) / qty
        if e.kind == "Buy" and p is not None and p.qty < 0:  # a buy closes a short, oldest sale first; any rest opens a long
            covered = min(qty, -p.qty)
            if e.source == "ESTIMATED":
                self.estimated[e.key] = part
            self.pieces += lotmod.cover_fifo(p.lots, covered, t, e.key, price, cps, e.day, part)
            p.qty += covered
            if p.qty == 0:
                del positions[t]
            if qty > covered:
                positions[t] = Position(qty - covered, price, e.day, ENTRY_SOURCE[e.source],
                                        deque([Lot(e.key, qty - covered, price, cps, e.day, e.source)]))
        elif e.kind == "Buy":
            if e.source == "ESTIMATED":  # a contract's gap or expiry: corrected from the contract note
                self.estimated[e.key] = part
            if p is None:
                p = positions[t] = Position(0, 0.0, "UNKNOWN" if e.source == "UNKNOWN" else e.day, ENTRY_SOURCE[e.source])
            elif e.source == "BROKER_AVG":
                p.entry_source = "BROKER_AVG"
            p.avg = (p.qty * p.avg + qty * price) / (p.qty + qty)
            p.qty += qty
            p.lots.append(Lot(e.key, qty, price, cps, e.day, e.source))
        elif can_short(t) and (p is None or p.qty <= 0 or qty > p.qty):  # a contract or an intraday trade: the rest goes short
            self.sell_opened[e.key] = p.opened if p and p.qty > 0 else e.day
            if e.source == "ESTIMATED":
                self.estimated[e.key] = part
            short = qty
            if p is not None and p.qty > 0:
                self.pieces += lotmod.reduce_fifo(p.lots, p.qty, t, e.key, price, cps, e.day, part)
                short -= p.qty
                p = None
            if p is None:
                p = positions[t] = Position(0, 0.0, e.day, ENTRY_SOURCE[e.source])
            p.avg = (-p.qty * p.avg + short * price) / (-p.qty + short)
            p.qty -= short
            p.lots.append(Lot(e.key, short, price, cps, e.day, e.source))
        else:
            self.sell_opened[e.key] = p.opened if p else ""
            if e.source == "ESTIMATED":
                self.estimated[e.key] = part
            if p is None or qty > p.qty:
                flags.append(f"OVERSELL:{t}")
                self.oversold.append((t, e.day, part, e.key, qty - (p.qty if p else 0), price, cps))
            if p is not None:
                sold = min(qty, p.qty)
                self.pieces += lotmod.reduce_fifo(p.lots, sold, t, e.key, price, cps, e.day, part)
                p.qty -= sold
                if p.qty <= 0:
                    del positions[t]
        if part == "strategy":
            self.last_fill[(t, e.kind.upper())] = e.day
            self._cover_intents(t, e.kind.upper(), qty, e.day)
        return flags

    def _cover_intents(self, t: str, side: str, qty: int, day: str) -> None:
        """A strategy-part fill covers the open intents of its ticker and side whose window holds its day, oldest first; a buy
        covers only the governing intent (buy_intent), since a newer listing replaces the older ones."""
        if side == "BUY":
            x = self.buy_intent(t, day)
            if x is not None and day <= x.get("expires"):
                self.intent_left[x.key] = max(0, self.intent_left.get(x.key, 0) - qty)
            return
        for x in self.intents.values():
            if qty <= 0:
                return
            left = self.intent_left.get(x.key, 0)
            if left and x.get("ticker") == t and x.get("side") == side and x.get("executionDate") <= day <= x.get("expires"):
                take = min(left, qty)
                self.intent_left[x.key] = left - take
                qty -= take

    def _evening(self, t: str, ex_date: str) -> dict[str, list[Lot]]:
        """Each part's lots of t as they stood on the evening before ex_date, in the shares of that evening, and after them the lots
        bought since: what was sold or moved to the other part since is put back. Copies: the book is not changed."""
        pool: dict[str, dict[str, Lot]] = {"strategy": {}, "own": {}}

        def put(part: str, lot: Lot) -> None:
            if lot.lot_id in pool[part]:
                pool[part][lot.lot_id].qty += lot.qty
            else:
                pool[part][lot.lot_id] = lot

        for pc in self.pieces:
            if pc.ticker == t and pc.sell_day >= ex_date and not pc.short:  # a piece keeps no source: a fill, unless its lot is still held
                put(pc.part, Lot(pc.lot_id, self._as_on(t, pc.qty, ex_date, pc.sell_day), pc.buy_price, pc.buy_cps, pc.buy_day, "FILL"))
        for part in self.parts:
            p = self.position(t, part)
            for lot in p.lots if p else ():
                put(part, Lot(lot.lot_id, self._as_on(t, lot.qty, ex_date), lot.price, lot.cps, lot.acquired, lot.source))
                pool[part][lot.lot_id].source = lot.source
        for ticker, day, src, dst, _, _, moved in reversed(self.moves):
            for lot_id, qty in reversed(moved) if ticker == t and day >= ex_date else ():
                if (lot := pool[dst].get(lot_id)) is not None:
                    back = self._as_on(t, qty, ex_date, day)
                    lot.qty -= back
                    pool[src] = {lot_id: Lot(lot_id, 0, lot.price, lot.cps, lot.acquired, lot.source), **pool[src]}  # a move takes the first lot
                    pool[src][lot_id].qty += back
        return {part: sorted((lot for lot in lots.values() if lot.qty > 0), key=lambda lot: lot.acquired) for part, lots in pool.items()}

    def earning(self, t: str, part: str, ex_date: str) -> int:
        """The part's shares of t that earn a dividend: held the evening before ex_date, sold or moved on or after it or not, counted as
        they were that evening (a split booked since is taken back out). Shares bought on the ex-date earn none."""
        return round(sum(lot.qty for lot in self._evening(t, ex_date)[part] if lot.acquired < ex_date))

    def _as_on(self, t: str, qty: int, day: str, sold: str | None = None) -> float:
        """qty shares of t held since before day, counted as on the evening before it: without the splits booked since with an ex-date
        from day on (up to the day they were sold). Bonus shares are lots of their own, dated their ex-date, so they need none of this."""
        return qty * prod(before / after for x, split_day, before, after in self.splits
                          if x == t and split_day >= day and (sold is None or split_day <= sold))

    def _late(self, e: Event, act: Callable[["Book"], list[str]]) -> list[str]:
        """Apply act (a bonus or a demerger) to the lots of the evening before its ex-date. When shares were sold or moved since (the
        action reached the record late), the ticker alone is told again in a small book: that evening's lots, the action, then
        the buys, sales and moves after it. Money already booked for those stays as it is.
        shortcut: not when a split came in between (never within ten days in 18 years of the store); act then takes today's lots."""
        t, x = e.get("ticker"), e.day
        gone = [pc for pc in self.pieces if pc.ticker == t and pc.sell_day >= x and not pc.short]
        moves, over = ([r for r in rows if r[0] == t and r[1] >= x] for rows in (self.moves, self.oversold))
        if not (gone or moves or over) or any(s[0] == t and s[1] >= x for s in self.splits):
            return act(self)
        small, todo = Book(self.portfolio), []
        order = {k: i for i, k in enumerate(dict.fromkeys(pc.sell_key for pc in self.pieces if pc.ticker == t))}
        for part, lots in self._evening(t, x).items():
            old, since = [lot for lot in lots if lot.acquired < x], [lot for lot in lots if lot.acquired >= x]
            todo += [((lot.acquired, 0, 0), lot, part) for lot in since]
            if not old:
                continue
            p, n = self.position(t, part), sum(lot.qty for lot in old)
            untouched = p is not None and not since and not moves  # a sale leaves the average as it was
            avg = p.avg if untouched else sum(lot.qty * lot.price for lot in old) / n
            starts = [*(self.sell_opened.get(pc.sell_key, "") for pc in gone if pc.part == part), *([p.opened] if p else [])]
            opened = "UNKNOWN" if starts[:1] == ["UNKNOWN"] else min((d for d in starts if "" < d < x), default=old[0].acquired)
            small.parts[part].positions[t] = Position(n, avg, opened, p.entry_source if p else ENTRY_SOURCE[old[0].source], deque(old))
        flags = act(small)
        self._cash = cents(self._cash + small._cash)
        self.flows += small.flows
        sales: dict[str, list] = {}  # key -> day, part, price, charges per share, quantity
        for key, day, part, price, cps, qty in [*((pc.sell_key, pc.sell_day, pc.part, pc.sell_price, pc.sell_cps, pc.qty) for pc in gone),
                                                *((key, day, part, price, cps, qty) for _, day, part, key, qty, price, cps in over)]:
            sales.setdefault(key, [day, part, price, cps, 0])[4] += qty
        todo += [((s[0], 1, order.get(key, len(order))), key, s) for key, s in sales.items()]
        todo += [((m[1], 1, order.get(m[5], -1) + 0.5), m, None) for m in moves]
        for _, what, how in sorted(todo, key=lambda row: row[0]):
            if isinstance(what, Lot):
                small._settle(Event(self.portfolio, how, what.acquired, "Buy", what.lot_id, {
                    "ticker": t, "qty": what.qty, "price": what.price, "charges": what.cps * what.qty}, what.source))
            elif isinstance(what, str):
                day, part, price, cps, qty = how
                small._settle(Event(self.portfolio, part, day, "Sell", what, {"ticker": t, "qty": qty, "price": price, "charges": cps * qty}, "FILL"))
            else:
                _, day, src, dst, key, _, moved = what
                small._move(Event(self.portfolio, src, day, "Move", key, {
                    "ticker": t, "qty": sum(q for _, q in moved), "to": dst, "closeValue": 0.0}, "MANUAL"))
        for part in self.parts:
            self.parts[part].positions.pop(t, None)
            self.parts[part].positions.update(small.parts[part].positions)
        told = {id(pc) for pc in gone}
        self.pieces = [pc for pc in self.pieces if id(pc) not in told] + small.pieces
        self.moves = [m for m in self.moves if m not in moves] + small.moves
        self.oversold = [o for o in self.oversold if o not in over] + small.oversold
        self.sell_opened.update(small.sell_opened)
        return flags

    def _repaid(self, e: Event, act: Callable[[], list[str]]) -> list[str]:
        """Run act (a split or bonus), then pay the dividends already booked with a later ex-date on the shares it makes them."""
        t = e.get("ticker")
        paid: dict[tuple[str, float], dict[str, tuple[int, float]]] = {}  # (ex-date, rupees a share) -> part -> its row in income, amount
        for i, (day, part, ticker, amount) in enumerate(self.income):
            if ticker == t and day > e.day and (shares := self.earning(t, part, day)):
                paid.setdefault((day, round(amount / shares, 6)), {})[part] = (i, amount)
        flags = act()
        for (day, rate), rows in paid.items():
            for part in ("strategy", "own"):
                i, amount = rows.get(part, (len(self.income), 0.0))
                right = self.earning(t, part, day) * rate
                if abs(right - amount) < 0.005:
                    continue
                self.income[i:i + 1] = [(day, part, t, right)]  # a part that held nothing until now gets a row of its own
                if part == "strategy":
                    self._cash = cents(self._cash + right - amount)
        return flags

    def _dividend(self, e: Event) -> list[str]:
        t, flags = e.get("ticker"), []
        for part in ("strategy", "own"):
            qty = self.earning(t, part, e.day)
            if qty:
                amount = qty * float(e.get("perShare"))
                self.income.append((e.day, part, t, amount))
                if part == "strategy":
                    self._cash = cents(self._cash + amount)
        return flags

    def _scale(self, e: Event, fn) -> list[str]:
        """A split or bonus on the lots bought before its ex-date: a lot bought on or after it is already in the new shares (the
        action reached the record a day or more late, after that day's fills)."""
        t, flags = e.get("ticker"), []
        for part in ("strategy", "own"):
            p = self.position(t, part)
            if not p:
                continue
            before = deque(lot for lot in p.lots if lot.acquired < e.day)
            if not before:
                continue
            old = p.qty
            fraction = fn(before, part)
            p.lots = deque([*before, *(lot for lot in p.lots if lot.acquired >= e.day)])
            p.qty = sum(lot.qty for lot in p.lots)
            if p.qty:
                p.avg = p.avg * old / p.qty
            else:
                del self.parts[part].positions[t]
            if fraction > 1e-9:
                flags.append(f"SPLIT_FRACTION:{t}")
                close = e.get("close")
                if part == "strategy" and close:
                    self._cash = cents(self._cash + fraction * float(close))
        return flags

    def _split(self, e: Event) -> list[str]:
        def shares() -> int:
            return sum(lot.qty for part in self.parts for p in [self.position(e.get("ticker"), part)] if p for lot in p.lots if lot.acquired < e.day)

        def scale() -> list[str]:
            before = shares()
            flags = self._scale(e, lambda lots, part: lotmod.split(lots, float(e.get("ratio"))))
            if before and (after := shares()):
                self.splits.append((e.get("ticker"), e.day, before, after))
            return flags

        return self._repaid(e, scale)

    def _bonus(self, e: Event) -> list[str]:
        def issue(book: Book) -> list[str]:
            return book._scale(e, lambda lots, part: lotmod.bonus(lots, float(e.get("ratio")), e.day, f"{e.key}:{part}")[1])

        return self._repaid(e, lambda: self._late(e, issue))

    def _demerger(self, e: Event) -> list[str]:
        return self._late(e, lambda book: book._part_off(e))

    def _part_off(self, e: Event) -> list[str]:
        t, ratio = e.get("ticker"), float(e.get("ratio"))
        for part in ("strategy", "own"):
            p = self.position(t, part)
            lots = [lot for lot in p.lots if lot.acquired < e.day] if p else []
            if not lots:
                continue
            left = sum(lot.qty * lot.price for lot in lots) * (1 - 1 / ratio)  # the cost that goes to the new shares
            for lot in lots:
                lot.price /= ratio
            p.avg -= left / p.qty
            if part == "strategy":
                self.flows.append((e.day, -round(self._as_on(t, sum(lot.qty for lot in lots), e.day)) * float(e.get("valuePerShare"))))
        return []

    def _cashflow(self, e: Event) -> list[str]:
        kind, amount = e.get("type"), float(e.get("amount"))
        signed = -amount if kind == "WITHDRAWAL" else amount
        self._cash = cents(self._cash + signed)
        if kind != "OPENING":
            self.flows.append((e.day, signed))
        return []

    def _move(self, e: Event) -> list[str]:
        t, qty, src, dst = e.get("ticker"), int(e.get("qty")), e.part, e.get("to")
        p = self.position(t, src)
        if p is None or p.qty < qty:
            raise ValueError(f"event {e.key!r}: the {src} part holds {p.qty if p else 0} {t}, fewer than the {qty} to move")
        moved: deque[Lot] = deque()
        left = qty
        while left:
            lot = p.lots[0]
            take = min(left, lot.qty)
            moved.append(Lot(lot.lot_id, take, lot.price, lot.cps, lot.acquired, lot.source))
            lot.qty -= take
            left -= take
            if lot.qty == 0:
                p.lots.popleft()
        d = self.position(t, dst)
        if d is None:
            d = self.parts[dst].positions[t] = Position(0, 0.0, p.opened, p.entry_source)
        elif p.opened != "UNKNOWN" and (d.opened == "UNKNOWN" or p.opened < d.opened):
            d.opened = p.opened  # the holding now starts with the older shares
        d.avg = (d.qty * d.avg + qty * p.avg) / (d.qty + qty)
        d.qty += qty
        d.lots = deque(sorted([*d.lots, *moved], key=lambda lot: lot.acquired))
        p.qty -= qty
        if p.qty == 0:
            del self.parts[src].positions[t]
        last = next((pc.sell_key for pc in reversed(self.pieces) if pc.ticker == t), "")
        self.moves.append((t, e.day, src, dst, e.key, last, [[lot.lot_id, lot.qty] for lot in moved]))
        value = float(e.get("closeValue"))
        self.flows.append((e.day, value if dst == "strategy" else -value))
        return []

    def _writeoff(self, e: Event) -> list[str]:
        """Delisting: the whole strategy holding is sold at the last close less the haircut, without charges, at once."""
        t, part = e.get("ticker"), e.part
        p = self.position(t, part)
        if p is None:
            return []
        price = round(float(e.get("lastClose")) * (1 - float(e.get("haircut"))), 4)
        self.sell_opened[e.key] = p.opened
        self.pieces += lotmod.reduce_fifo(p.lots, p.qty, t, e.key, price, 0.0, e.day, part) if p.qty else []
        qty = p.qty
        del self.parts[part].positions[t]
        if part == "strategy":
            self.last_fill[(t, "SELL")] = e.day
            self._cash = cents(self._cash + qty * price)
        return []

    def _correct(self, e: Event) -> list[str]:
        target = e.get("target")
        if target not in self.estimated:
            raise ValueError(f"event {e.key!r}: {target!r} is not an ESTIMATED trade of this portfolio")
        part = self.estimated[target]
        given = e.get("price")
        if given == 0 and not any(is_derivative(pc.ticker) for pc in self.pieces if pc.sell_key == target) and not any(
                lot.lot_id == target for t, p in self.positions(part).items() if is_derivative(t) for lot in p.lots):
            raise ValueError(f"event {e.key!r}: a price of 0 is for a contract only")
        for p in self.positions(part).values():  # an estimated trade still open (a long or a short it opened) gets the real price
            if given is not None and any(lot.lot_id == target for lot in p.lots):
                for lot in p.lots:
                    if lot.lot_id == target:
                        lot.price = float(given)
                p.avg = sum(lot.price * lot.qty for lot in p.lots) / sum(lot.qty for lot in p.lots)
        hit = [i for i, pc in enumerate(self.pieces) if pc.sell_key == target]
        for i in hit:
            pc = self.pieces[i]
            if pc.short:  # the estimate was the buy that closed a short (a contract's expiry): its price and day change
                price, day = float(pc.buy_price if given is None else given), e.get("day") or pc.buy_day
                self.pieces[i] = Piece(pc.lot_id, pc.sell_key, pc.ticker, pc.qty, price, day, pc.buy_cps, pc.sell_price, pc.sell_day,
                                       pc.sell_cps, lotmod.piece_pnl(pc.qty, price, pc.buy_cps, pc.sell_price, pc.sell_cps), False, pc.part, True)
                continue
            price = float(pc.sell_price if given is None else given)
            day = e.get("day") or pc.sell_day
            self.pieces[i] = Piece(pc.lot_id, pc.sell_key, pc.ticker, pc.qty, pc.buy_price, pc.buy_day, pc.buy_cps, price, day, pc.sell_cps,
                                   lotmod.piece_pnl(pc.qty, pc.buy_price, pc.buy_cps, price, pc.sell_cps), lotmod.holding_is_long(pc.buy_day, day),
                                   pc.part)
        if part == "strategy":
            self._cash = cents(self._cash + float(e.get("cashAdjust", 0.0)))
        self.corrected.add(target)
        return []

    def _golive(self, e: Event) -> list[str]:
        self.strategies.append((e.day, str(e.get("strategy")), e.get("version")))
        return []

    def live_strategy(self) -> tuple[str, str, str | None] | None:
        """(since, strategy, version) of the strategy that runs the strategy part now, or None before any go-live."""
        return self.strategies[-1] if self.strategies else None

    def _intent(self, e: Event) -> list[str]:
        self.intents[e.key] = e
        self.intent_left[e.key] = int(e.get("qty"))
        return []

    def _valued(self, e: Event) -> list[str]:
        self.valuations[e.day] = e
        return []

    def _reverse(self, e: Event) -> list[str]:
        keys = list(dict.fromkeys(e.get("keys")))
        light = {x.key for x in self.intents.values()} | {v.key for v in self.valuations.values()}
        logged = {x.key: x for x in self.log}
        unknown = [k for k in keys if k not in light and k not in logged]
        if unknown:
            raise ValueError(f"event {e.key!r}: nothing to reverse under {unknown}" + ("" if self.keep_log else " (this book keeps no log)"))
        heavy = [k for k in keys if k in logged and logged[k].kind not in LIGHT_KINDS]
        if heavy:
            rebuilt = self._rebuilt(self.voided | set(keys), e)
            rebuilt.log.append(e)
            self.__dict__.update(rebuilt.__dict__)
            return []
        self.voided |= set(keys)
        for k in keys:
            self.intents.pop(k, None)
            self.intent_left.pop(k, None)
        for day, v in list(self.valuations.items()):
            if v.key in keys:
                del self.valuations[day]
        if self.keep_log:
            self.log.append(e)
        return []

    def _rebuilt(self, voided: set[str], reverse: Event) -> "Book":
        """A new book folded from this one's base and log without the voided events; ValueError (naming the reversal and the sale)
        when that leaves a later sale without shares, or with fewer than it has now. This book is not changed."""
        base = Book.restore(self._base, keep_log=True) if self._base else Book(self.portfolio, self._start_cash, self.rounding, True,
                                                                                    self.refuse_oversell)
        base.refuse_oversell = self.refuse_oversell
        day = None
        for x in self.log:
            if x.key in voided:
                continue
            if day is not None and x.day != day and base.pending:
                base.close_session()
            day = x.day
            if x.kind != "Reverse":
                base.apply(x)
        if base.pending:
            base.close_session()
        self._dependent(base, reverse)
        base.voided, base._base, base.log = voided, self._base, list(self.log)  # the log keeps every event, voided ones too
        return base

    def _dependent(self, rebuilt: "Book", reverse: Event) -> None:
        """Looked at once the whole log is told: a bonus that reached the record late can still explain a sale before it."""
        before = {o[3]: o[4] for o in self.oversold}
        over = sorted({f"OVERSELL:{o[0]}" for o in rebuilt.oversold if o[4] > before.get(o[3], 0)})
        if over:
            raise ValueError(f"event {reverse.key!r}: reversing {list(reverse.get('keys'))} leaves a later sale without shares ({', '.join(over)})")

    # --- snapshot ----------------------------------------------------------------------------------------------
    def snapshot(self) -> dict:
        """The state as plain JSON-ready values (no pending fills: take it between sessions)."""
        if self.pending:
            raise RuntimeError("snapshot between sessions only: close the session first")
        pos = {part: {t: {"qty": p.qty, "avg": p.avg, "opened": p.opened, "entrySource": p.entry_source,
                          "lots": [vars(lot).copy() for lot in p.lots]} for t, p in sorted(pt.positions.items())}
               for part, pt in self.parts.items()}
        return {"layout": SNAPSHOT_LAYOUT, "portfolio": self.portfolio, "rounding": str(self.rounding), "cash": self._cash, "startCash": self._start_cash,
                "positions": pos, "pieces": [vars(pc).copy() for pc in self.pieces],
                "lastFill": [[t, s, d] for (t, s), d in sorted(self.last_fill.items())], "sellOpened": dict(self.sell_opened),
                "flows": [list(f) for f in self.flows], "income": [list(i) for i in self.income],
                "intents": [_event_dict(x) for x in self.intents.values()],
                "intentLeft": dict(self.intent_left), "valuations": [_event_dict(x) for x in self.valuations.values()],
                "corrected": sorted(self.corrected), "voided": sorted(self.voided), "estimated": dict(self.estimated),
                "strategies": [list(s) for s in self.strategies],
                **{k: [list(r) for r in rows] for k in ("splits", "moves", "oversold") if (rows := getattr(self, k))}}

    @classmethod
    def restore(cls, state: dict, keep_log: bool = False, log: Iterable[Event] = ()) -> "Book":
        """The book of a snapshot; log is what was applied after it (a reversal rebuilds from the snapshot and that log)."""
        b = cls(state["portfolio"], state["startCash"], Rounding(state["rounding"]), keep_log)
        b._cash = state["cash"]
        for part, ps in state["positions"].items():
            b.parts[part].positions = {t: Position(p["qty"], p["avg"], p["opened"], p["entrySource"], deque(Lot(**lot) for lot in p["lots"]))
                                       for t, p in ps.items()}
        b.pieces = [Piece(**pc) for pc in state["pieces"]]
        b.last_fill = {(t, s): d for t, s, d in state["lastFill"]}
        b.sell_opened = dict(state["sellOpened"])
        b.flows = [(d, a) for d, a in state["flows"]]
        b.income = [tuple(i) for i in state["income"]]
        b.intents = {x["key"]: Event(**x) for x in state["intents"]}
        b.intent_left = dict(state["intentLeft"])
        b.valuations = {x["day"]: Event(**x) for x in state["valuations"]}
        b.corrected, b.voided = set(state["corrected"]), set(state["voided"])
        b.estimated = dict(state["estimated"])
        b.strategies = [tuple(s) for s in state.get("strategies", [])]  # snapshots from before go-live dates were recorded have none
        b.splits, b.moves, b.oversold = ([tuple(r) for r in state.get(k, [])] for k in ("splits", "moves", "oversold"))  # left out while there is none
        b.log = list(log)
        b._base = state
        return b


def _event_dict(e: Event) -> dict:
    return {"portfolio": e.portfolio, "part": e.part, "day": e.day, "kind": e.kind, "key": e.key, "payload": thawed(e.payload),
            "source": e.source, "run_id": e.run_id}


def fold(book: Book, events: Iterable[Event]) -> Book:
    """Apply events in order, closing the session whenever the day moves on and at the end (how a stored log is replayed)."""
    day = None
    for e in events:
        if day is not None and e.day != day and book.pending:
            book.close_session()
        day = e.day
        book.apply(e)
    if book.pending:
        book.close_session()
    return book

