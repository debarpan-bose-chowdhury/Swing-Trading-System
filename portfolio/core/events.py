"""The events of the portfolio record. Every change to a portfolio is one event, appended once and never changed.

An event names its portfolio (`live`, `shadow`, or a backtest's own), the part it belongs to (`strategy` or `own`), its IST day,
its kind and a payload, the source of the fact and a key unique within the portfolio (a broker fill id, `SEED-<ticker>`, ...), so
that writing it twice adds nothing. `validate` checks the payload of each kind; `canonical` is the exact text the store hashes.
"""

import json
import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from types import MappingProxyType
from typing import Literal

Kind = Literal["Buy", "Sell", "Split", "Bonus", "Dividend", "CashFlow", "Move", "WriteOff", "Correct", "Intent", "Reverse", "Valued"]
KINDS = ("Buy", "Sell", "Split", "Bonus", "Dividend", "CashFlow", "Move", "WriteOff", "Correct", "Intent", "Reverse", "Valued")
PARTS = ("strategy", "own")
SOURCES = ("FILL", "SEED", "BROKER_AVG", "ESTIMATED", "UNKNOWN", "STORE_ACTION", "MANUAL", "SIMULATED")
FLOW_TYPES = ("OPENING", "DEPOSIT", "WITHDRAWAL", "OTHER")
SIDES = ("BUY", "SELL")


@dataclass(frozen=True)
class Event:
    portfolio: str
    part: str
    day: str
    kind: Kind
    key: str
    payload: Mapping[str, object] = field(default_factory=dict)
    source: str = "MANUAL"
    run_id: str = ""

    def __post_init__(self):
        object.__setattr__(self, "payload", MappingProxyType(dict(self.payload)))

    def get(self, name: str, default: object = None) -> object:
        return self.payload.get(name, default)


def _iso(v) -> bool:
    try:
        return isinstance(v, str) and date.fromisoformat(v).isoformat() == v
    except ValueError:
        return False


def _num(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _pos(v) -> bool:
    return _num(v) and v > 0


def _count(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v > 0


def _text(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


# kind -> {field: (check, what it must be)}; fields not listed are allowed (optional extras such as time, bucket, reason)
_FIELDS = {
    "Buy": {"ticker": (_text, "a symbol"), "qty": (_count, "a whole number above 0"), "price": (_pos, "a number above 0"),
            "charges": (lambda v: _num(v) and v >= 0, "a number of 0 or more"), "cashDelta": (_num, "a number")},
    "Split": {"ticker": (_text, "a symbol"), "ratio": (lambda v: _pos(v) and v != 1, "a number above 0, not 1")},
    "Bonus": {"ticker": (_text, "a symbol"), "ratio": (lambda v: _num(v) and v > 1, "a number above 1")},
    "Dividend": {"ticker": (_text, "a symbol"), "perShare": (_pos, "a number above 0")},
    "CashFlow": {"type": (lambda v: v in FLOW_TYPES, f"one of {FLOW_TYPES}"), "amount": (_num, "a number")},
    "Move": {"ticker": (_text, "a symbol"), "qty": (_count, "a whole number above 0"), "to": (lambda v: v in PARTS, f"one of {PARTS}"),
             "closeValue": (lambda v: _num(v) and v >= 0, "a number of 0 or more")},
    "WriteOff": {"ticker": (_text, "a symbol"), "lastClose": (_pos, "a number above 0"),
                 "haircut": (lambda v: _num(v) and 0 <= v < 1, "a number from 0 to below 1")},
    "Correct": {"target": (_text, "the key of an ESTIMATED sell")},
    "Intent": {"ticker": (_text, "a symbol"), "side": (lambda v: v in SIDES, f"one of {SIDES}"), "qty": (_count, "a whole number above 0"),
               "executionDate": (_iso, "an ISO date"), "expires": (_iso, "an ISO date")},
    "Reverse": {"keys": (lambda v: isinstance(v, (list, tuple)) and bool(v) and all(_text(k) for k in v), "a list of event keys")},
    "Valued": {"positionsValue": (_num, "a number"), "nav": (_num, "a number"), "flow": (_num, "a number"), "twrIndex": (_num, "a number")},
}
_FIELDS["Sell"] = _FIELDS["Buy"]


def validate(e: Event) -> None:
    """Raise ValueError naming the event's key and the first field that is missing or wrong."""
    where = f"event {e.key!r}"
    if not _text(e.key):
        raise ValueError(f"{where}: key: must not be empty")
    if e.kind not in KINDS:
        raise ValueError(f"{where}: kind: {e.kind!r} is not one of {KINDS}")
    if e.part not in PARTS:
        raise ValueError(f"{where}: part: {e.part!r} is not one of {PARTS}")
    if e.source not in SOURCES:
        raise ValueError(f"{where}: source: {e.source!r} is not one of {SOURCES}")
    if not _iso(e.day):
        raise ValueError(f"{where}: day: {e.day!r} is not an ISO date")
    if e.kind == "CashFlow" and e.get("type") == "DIVIDEND":
        raise ValueError(f"{where}: type: DIVIDEND is not a cash flow; dividends come from the market data store")
    for name, (check, what) in _FIELDS[e.kind].items():
        if not check(e.get(name)):
            raise ValueError(f"{where}: {name}: must be {what}, got {e.get(name)!r}")
    if e.kind == "Correct" and e.get("price") is None and e.get("day") is None:
        raise ValueError(f"{where}: a correction names a new price, a new day or both")
    if e.kind == "Correct" and ((e.get("price") is not None and not _pos(e.get("price"))) or (e.get("day") is not None and not _iso(e.get("day")))):
        raise ValueError(f"{where}: price must be a number above 0 and day an ISO date")


def canonical(e: Event) -> str:
    """The event as compact JSON with sorted keys: the same event always gives the same text (the store hashes it)."""
    body = {"portfolio": e.portfolio, "part": e.part, "day": e.day, "kind": e.kind, "key": e.key, "payload": dict(e.payload),
            "source": e.source, "run_id": e.run_id}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
