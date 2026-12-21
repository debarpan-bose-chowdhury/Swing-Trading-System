"""Events: what each kind must carry, and the canonical text the hash chain is built on."""

import json

import pytest

from portfolio.core.events import Event, canonical, validate
from portfolio.core.money import Rounding, cents


def ev(kind="Buy", part="strategy", day="2026-01-05", source="FILL", **payload) -> Event:
    base = {"Buy": {"ticker": "TCS", "qty": 10, "price": 100.0, "charges": 1.0, "cashDelta": -1001.0}}.get(kind, {})
    return Event("live", part, day, kind, f"k-{kind}", {**base, **payload}, source)


def test_buy_needs_positive_qty_price_and_cash_delta():
    validate(ev())
    for bad in ({"qty": 0}, {"qty": 2.5}, {"price": 0.0}, {"price": float("nan")}, {"cashDelta": "x"}, {"charges": -1.0}):
        with pytest.raises(ValueError, match="k-Buy"):
            validate(ev(**bad))


def test_part_and_source_checked():
    with pytest.raises(ValueError, match="part"):
        validate(ev(part="mine"))
    with pytest.raises(ValueError, match="source"):
        validate(ev(source="GUESS"))


def test_day_must_be_iso():
    with pytest.raises(ValueError, match="day"):
        validate(ev(day="05/01/2026"))


def test_cashflow_type_checked():
    validate(Event("live", "strategy", "2026-01-05", "CashFlow", "c1", {"type": "OPENING", "amount": 100000.0, "note": ""}, "MANUAL"))
    with pytest.raises(ValueError, match="dividends come from the market data store"):
        validate(Event("live", "strategy", "2026-01-05", "CashFlow", "c2", {"type": "DIVIDEND", "amount": 10.0, "note": ""}, "MANUAL"))
    with pytest.raises(ValueError, match="type"):
        validate(Event("live", "strategy", "2026-01-05", "CashFlow", "c3", {"type": "BONUS", "amount": 10.0, "note": ""}, "MANUAL"))


def test_unknown_kind_refused():
    with pytest.raises(ValueError, match="kind"):
        validate(Event("live", "strategy", "2026-01-05", "Gift", "g", {}, "MANUAL"))


def test_canonical_is_stable_across_dict_order():
    a = Event("live", "strategy", "2026-01-05", "Buy", "k", {"ticker": "A", "qty": 1, "price": 0.1, "charges": 0.0, "cashDelta": -0.1}, "FILL")
    b = Event("live", "strategy", "2026-01-05", "Buy", "k", {"cashDelta": -0.1, "charges": 0.0, "price": 0.1, "qty": 1, "ticker": "A"}, "FILL")
    assert canonical(a) == canonical(b)
    assert json.loads(canonical(a))["payload"]["price"] == 0.1  # floats keep their shortest exact form


def test_payload_is_read_only():
    e = ev()
    with pytest.raises(TypeError):
        e.payload["qty"] = 5  # type: ignore[index]


def test_rounding_policy_and_cents():
    assert Rounding("per_fill") is Rounding.PER_FILL and Rounding("per_session") is Rounding.PER_SESSION
    assert cents(1.005) == round(1.005, 2) and cents(-2.344) == -2.34
