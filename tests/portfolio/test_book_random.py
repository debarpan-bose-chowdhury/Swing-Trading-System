"""Random event streams keep the book's invariants after every session."""

import json
import random

from portfolio.core.book import Book
from portfolio.core.events import Event
from portfolio.core.money import Rounding

TICKERS = ("A", "B", "C")


def test_invariants_hold_for_random_streams():
    rng = random.Random(7)
    for rounding in (Rounding.PER_FILL, Rounding.PER_SESSION):
        b = Book("p", 1_000_000.0, rounding)
        cash_moves, flows = 1_000_000.0, 0.0
        n = 0
        for day_no in range(400):
            day = f"20{20 + day_no // 300:02d}-{1 + (day_no // 25) % 12:02d}-{1 + day_no % 25:02d}"
            for _ in range(rng.randint(0, 6)):
                n += 1
                t, part = rng.choice(TICKERS), rng.choice(("strategy", "strategy", "own"))
                price = round(rng.uniform(5, 500), 2)
                if rng.random() < 0.6 or b.held(t, part) <= 0:
                    qty = rng.randint(1, 50)
                    delta = -(qty * price + 1.0)
                    kind = "Buy"
                else:
                    qty = rng.randint(1, b.held(t, part))
                    delta = qty * price - 1.0
                    kind = "Sell"
                b.apply(Event("p", part, day, kind, f"f{n}", {"ticker": t, "qty": qty, "price": price, "charges": 1.0, "cashDelta": delta}, "FILL"))
                if part == "strategy":
                    cash_moves += delta
            b.close_session()
            if rng.random() < 0.1:
                n += 1
                amount = round(rng.uniform(1, 1000), 2)
                b.apply(Event("p", "strategy", day, "CashFlow", f"c{n}", {"type": "DEPOSIT", "amount": amount}, "MANUAL"))
                cash_moves += amount
                flows += amount
            for part in ("strategy", "own"):
                for t, p in b.positions(part).items():
                    assert p.qty > 0 and sum(lot.qty for lot in p.lots) == p.qty, (day, t, part)
            assert abs(b.cash - cash_moves) < 0.01 * (n + 1), day
            assert abs(sum(a for _, a in b.flows) - flows) < 1e-6
            if day_no % 40 == 0:
                snap = b.snapshot()
                assert Book.restore(json.loads(json.dumps(snap))).snapshot() == snap
        assert n > 500 and b.pieces
