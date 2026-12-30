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


def test_nested_payload_is_frozen():
    e = Event("live", "strategy", "2026-01-05", "Reverse", "r", {"keys": ["a"], "reason": "rerun"}, "MANUAL")
    with pytest.raises(AttributeError):
        e.payload["keys"].append("b")  # type: ignore[union-attr]
    assert canonical(e) == canonical(Event("live", "strategy", "2026-01-05", "Reverse", "r", {"keys": ("a",), "reason": "rerun"}, "MANUAL"))


def test_pickle_and_deepcopy_roundtrip():
    import copy
    import pickle

    e = Event("live", "strategy", "2026-01-05", "Valued", "v", {"closes": {"A": 10.0}, "positionsValue": 1.0, "nav": 2.0, "flow": 0.0,
                                                                 "twrIndex": 1.0}, "MANUAL")
    for got in (pickle.loads(pickle.dumps(e)), copy.deepcopy(e)):
        assert got == e and canonical(got) == canonical(e)


def test_numpy_numbers_become_plain():
    np = pytest.importorskip("numpy")
    e = ev(qty=np.int64(10), price=np.float64(100.5), cashDelta=np.float64(-1006.0))
    validate(e)
    assert type(e.payload["qty"]) is int and type(e.payload["price"]) is float


def test_money_fields_are_always_float_in_canonical_text():
    assert canonical(ev(price=100, cashDelta=-1001)) == canonical(ev(price=100.0, cashDelta=-1001.0))


def test_writeoff_haircut_may_be_whole():
    validate(Event("live", "strategy", "2026-01-05", "WriteOff", "w", {"ticker": "X", "lastClose": 10.0, "haircut": 1.0}, "SIMULATED"))


def test_cross_field_rules():
    with pytest.raises(ValueError, match="strategy part"):
        validate(Event("live", "own", "2026-01-05", "CashFlow", "c", {"type": "DEPOSIT", "amount": 1.0}, "MANUAL"))
    with pytest.raises(ValueError, match="other part"):
        validate(Event("live", "own", "2026-01-05", "Move", "m", {"ticker": "A", "qty": 1, "to": "own", "closeValue": 1.0}, "MANUAL"))
    with pytest.raises(ValueError, match="before the execution date"):
        validate(Event("live", "strategy", "2026-01-05", "Intent", "i", {"ticker": "A", "side": "BUY", "qty": 1, "executionDate": "2026-01-06",
                                                                           "expires": "2026-01-05"}, "MANUAL"))
    with pytest.raises(ValueError, match="cashDelta"):
        validate(ev(cashDelta=5.0))
    validate(Event("live", "strategy", "2026-01-05", "Sell", "s", {"ticker": "A", "qty": 1, "price": 1.0, "charges": 20.0, "cashDelta": -19.0},
                   "FILL"))  # a tiny sale's charges may exceed its value


def test_a_name_with_a_space_round_it_and_money_against_its_type_are_refused():
    with pytest.raises(ValueError, match="ticker"):
        validate(Event("live", "strategy", "2026-12-29", "Dividend", "D", {"ticker": "AAA ", "perShare": 1.0}))
    flow = lambda kind, amount: Event("live", "strategy", "2026-12-29", "CashFlow", "C", {"type": kind, "amount": amount})
    for kind in ("OPENING", "DEPOSIT", "WITHDRAWAL"):
        with pytest.raises(ValueError, match="amount"):
            validate(flow(kind, -5.0))
    validate(flow("OTHER", -5.0))  # a charge or a correction, either way
