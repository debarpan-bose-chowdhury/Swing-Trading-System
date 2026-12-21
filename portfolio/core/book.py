"""The book: the state of one portfolio, moved forward one event at a time. Pure: no I/O.

Per part (`strategy`, `own`) it keeps the open positions; the strategy part also keeps cash and the external flows. A position
holds its lots (oldest first, for tax and the journal) and, next to them, the running average cost and the day the holding
started, computed exactly as the old ledger did (`avg = (q * avg + q2 * p) / (q + q2)` on a buy, unchanged by a sale), so every
decision a strategy takes from them is the one it took before.

Book-keeping rules (the old backtest ledger's, kept bit for bit; tests/backtest/engine/test_golden.py is the proof):
- a Buy or Sell moves cash by its cashDelta at once (PER_FILL then rounds cash to paise); its shares reach the positions when the
  session closes, BUYs before SELLs (`close_session`), which sets `last_fill` and returns cash before rounding;
- `held` counts the session's pending fills;
- a Sell above the holding is capped at settle, with an OVERSELL flag;
- dividends and write-offs need no pending fill and round cash at once under both policies; a write-off settles at once;
- the own part holds no cash: its fills move shares only.
Reverse voids earlier events; voiding a Buy or Sell rebuilds the book from its log (kept only when keep_log is set: live and shadow).
"""

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field

from portfolio.core import lots as lotmod
from portfolio.core.events import Event, thawed, validate
from portfolio.core.lots import Lot, Piece
from portfolio.core.money import Rounding, cents

ENTRY_SOURCE = {"FILL": "FILLS", "SIMULATED": "FILLS", "SEED": "SEED", "UNKNOWN": "UNKNOWN", "BROKER_AVG": "BROKER_AVG",
                "ESTIMATED": "FILLS", "MANUAL": "FILLS", "STORE_ACTION": "FILLS"}
TRADES = ("Buy", "Sell")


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
    def __init__(self, portfolio: str, cash: float = 0.0, rounding: Rounding = Rounding.PER_FILL, keep_log: bool = False):
        self.portfolio, self.rounding, self.keep_log = portfolio, Rounding(rounding), keep_log
        self._cash = cents(cash)
        self._start_cash = self._cash
        self.parts = {"strategy": _Part(), "own": _Part()}
        self.pending: list[Event] = []
        self.pieces: list[Piece] = []
        self.last_fill: dict[tuple[str, str], str] = {}  # (ticker, side) -> day of its last settled fill (strategy part)
        self.sell_opened: dict[str, str] = {}  # sell key -> the day its holding started ("" when nothing was held)
        self.flows: list[tuple[str, float]] = []  # (day, external flow into the strategy part)
        self.income: list[tuple[str, str, str, float]] = []  # (day, part, ticker, dividend amount)
        self.intents: dict[str, Event] = {}
        self.valuations: dict[str, Event] = {}  # day -> the day's Valued event
        self.corrected: set[str] = set()  # ESTIMATED sells corrected by a Correct event
        self.voided: set[str] = set()
        self.log: list[Event] = []
        self.flags: list[str] = []  # the last close_session's flags

    # --- reading -----------------------------------------------------------------------------------------------
    @property
    def cash(self) -> float:
        return self._cash

    def cash_of(self, part: str = "strategy") -> float:
        return self._cash if part == "strategy" else 0.0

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
        """Intents not voided whose window (execution date to expiry) has not passed by day."""
        return [e for e in self.intents.values() if e.get("expires") >= day]

    # --- writing -----------------------------------------------------------------------------------------------
    def apply(self, e: Event) -> list[str]:
        """Move the book forward by one event; returns its flags (OVERSELL:<t>, SPLIT_FRACTION:<t>, ...)."""
        validate(e)
        if e.portfolio != self.portfolio:
            raise ValueError(f"event {e.key!r}: portfolio {e.portfolio!r} is not this book's {self.portfolio!r}")
        if self.keep_log:
            self.log.append(e)
        return getattr(self, f"_{e.kind.lower()}")(e)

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

    _sell = _buy

    def _settle(self, e: Event) -> list[str]:
        t, part, qty, price = e.get("ticker"), e.part, int(e.get("qty")), float(e.get("price"))
        positions, flags = self.parts[part].positions, []
        p = positions.get(t)
        if e.kind == "Buy":
            if p is None:
                p = positions[t] = Position(0, 0.0, "UNKNOWN" if e.source == "UNKNOWN" else e.day, ENTRY_SOURCE[e.source])
            elif e.source == "BROKER_AVG":
                p.entry_source = "BROKER_AVG"
            p.avg = (p.qty * p.avg + qty * price) / (p.qty + qty)
            p.qty += qty
            p.lots.append(Lot(e.key, qty, price, float(e.get("charges")) / qty, e.day, e.source))
        else:
            self.sell_opened[e.key] = p.opened if p else ""
            if p is None:
                return [f"OVERSELL:{t}"]
            sold = min(qty, p.qty)
            if qty > p.qty:
                flags.append(f"OVERSELL:{t}")
            self.pieces += lotmod.reduce_fifo(p.lots, sold, t, e.key, price, float(e.get("charges")) / qty, e.day)
            p.qty -= sold
            if p.qty <= 0:
                del positions[t]
        if part == "strategy":
            self.last_fill[(t, e.kind.upper())] = e.day
        return flags

    def _no_pending(self, e: Event) -> None:
        if self.pending:
            raise RuntimeError(f"event {e.key!r}: {e.kind} comes before the session's fills (close the session first)")

    def _dividend(self, e: Event) -> list[str]:
        self._no_pending(e)
        t, flags = e.get("ticker"), []
        for part in ("strategy", "own"):
            p = self.position(t, part)
            if p:
                amount = p.qty * float(e.get("perShare"))
                self.income.append((e.day, part, t, amount))
                if part == "strategy":
                    self._cash = cents(self._cash + amount)
        return flags

    def _scale(self, e: Event, fn) -> list[str]:
        self._no_pending(e)
        t, flags = e.get("ticker"), []
        for part in ("strategy", "own"):
            p = self.position(t, part)
            if not p:
                continue
            old = p.qty
            fraction = fn(p, part)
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
        return self._scale(e, lambda p, part: lotmod.split(p.lots, float(e.get("ratio"))))

    def _bonus(self, e: Event) -> list[str]:
        return self._scale(e, lambda p, part: lotmod.bonus(p.lots, float(e.get("ratio")), e.day, f"{e.key}:{part}")[1])

    def _cashflow(self, e: Event) -> list[str]:
        kind, amount = e.get("type"), float(e.get("amount"))
        signed = -amount if kind == "WITHDRAWAL" else amount
        self._cash = cents(self._cash + signed)
        if kind != "OPENING":
            self.flows.append((e.day, signed))
        return []

    def _move(self, e: Event) -> list[str]:
        self._no_pending(e)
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
        d.avg = (d.qty * d.avg + qty * p.avg) / (d.qty + qty)
        d.qty += qty
        d.lots = deque(sorted([*d.lots, *moved], key=lambda lot: lot.acquired))
        p.qty -= qty
        if p.qty == 0:
            del self.parts[src].positions[t]
        value = float(e.get("closeValue"))
        self.flows.append((e.day, value if dst == "strategy" else -value))
        return []

    def _writeoff(self, e: Event) -> list[str]:
        """Delisting: the whole strategy holding is sold at the last close less the haircut, without charges, at once."""
        self._no_pending(e)
        t = e.get("ticker")
        p = self.position(t)
        if p is None:
            return []
        price = round(float(e.get("lastClose")) * (1 - float(e.get("haircut"))), 4)
        self.sell_opened[e.key] = p.opened
        self.pieces += lotmod.reduce_fifo(p.lots, p.qty, t, e.key, price, 0.0, e.day) if p.qty else []
        qty = p.qty
        del self.parts["strategy"].positions[t]
        self.last_fill[(t, "SELL")] = e.day
        self._cash = cents(self._cash + qty * price)
        return []

    def _correct(self, e: Event) -> list[str]:
        target = e.get("target")
        hit = [i for i, pc in enumerate(self.pieces) if pc.sell_key == target]
        if not hit:
            raise ValueError(f"event {e.key!r}: no sale {target!r} to correct")
        for i in hit:
            pc = self.pieces[i]
            price = float(e.get("price") or pc.sell_price)
            day = e.get("day") or pc.sell_day
            pnl = (price - pc.buy_price) * pc.qty - (pc.buy_cps + pc.sell_cps) * pc.qty
            self.pieces[i] = Piece(pc.lot_id, pc.sell_key, pc.ticker, pc.qty, pc.buy_price, pc.buy_day, pc.buy_cps, price, day, pc.sell_cps,
                                   pnl, lotmod.holding_is_long(pc.buy_day, day))
        if e.part == "strategy":
            self._cash = cents(self._cash + float(e.get("cashAdjust", 0.0)))
        self.corrected.add(target)
        return []

    def _intent(self, e: Event) -> list[str]:
        self.intents[e.key] = e
        return []

    def _valued(self, e: Event) -> list[str]:
        self.valuations[e.day] = e
        return []

    def _reverse(self, e: Event) -> list[str]:
        keys = set(e.get("keys"))
        trades = keys & {x.key for x in self.log if x.kind in TRADES} if self.keep_log else set()
        if not self.keep_log and any(k not in self.intents and not any(v.key == k for v in self.valuations.values()) for k in keys):
            raise ValueError(f"event {e.key!r}: this book keeps no log, so it can only void intents and valuations")
        self.voided |= keys
        for k in keys:
            self.intents.pop(k, None)
        for day, v in list(self.valuations.items()):
            if v.key in keys:
                del self.valuations[day]
        if trades:
            self._rebuild()
        return []

    def _rebuild(self) -> None:
        """Fold the log again without the voided events (a forced rerun voided a day's fills)."""
        log, voided = self.log, self.voided
        fresh = fold(Book(self.portfolio, self._start_cash, self.rounding, keep_log=True), [x for x in log if x.key not in voided])
        fresh.log, fresh.voided = log, voided
        self.__dict__.update(fresh.__dict__)

    # --- snapshot ----------------------------------------------------------------------------------------------
    def snapshot(self) -> dict:
        """The state as plain JSON-ready values (no pending fills: take it between sessions)."""
        if self.pending:
            raise RuntimeError("snapshot between sessions only: close the session first")
        pos = {part: {t: {"qty": p.qty, "avg": p.avg, "opened": p.opened, "entrySource": p.entry_source,
                          "lots": [vars(lot).copy() for lot in p.lots]} for t, p in sorted(pt.positions.items())}
               for part, pt in self.parts.items()}
        return {"portfolio": self.portfolio, "rounding": str(self.rounding), "cash": self._cash, "startCash": self._start_cash,
                "positions": pos, "pieces": [vars(pc).copy() for pc in self.pieces],
                "lastFill": [[t, s, d] for (t, s), d in sorted(self.last_fill.items())], "sellOpened": dict(self.sell_opened),
                "flows": [list(f) for f in self.flows], "income": [list(i) for i in self.income],
                "intents": [_event_dict(x) for x in self.intents.values()], "valuations": [_event_dict(x) for x in self.valuations.values()],
                "corrected": sorted(self.corrected), "voided": sorted(self.voided)}

    @classmethod
    def restore(cls, state: dict, keep_log: bool = False, log: Iterable[Event] = ()) -> "Book":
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
        b.valuations = {x["day"]: Event(**x) for x in state["valuations"]}
        b.corrected, b.voided = set(state["corrected"]), set(state["voided"])
        b.log = list(log)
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

