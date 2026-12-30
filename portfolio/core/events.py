"""The events of the portfolio record. Every change to a portfolio is one event, appended once and never changed.

An event names its portfolio (`live`, `shadow`, or a backtest's own), the part it belongs to (`strategy` or `own`), its IST day,
its kind and a payload, the source of the fact and a key unique within the portfolio (a broker fill id, `SEED-<ticker>`, ...), so
that writing it twice adds nothing. `validate` checks the payload of each kind; `canonical` is the exact text the store hashes.
"""

import json
import math
import numbers
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from types import MappingProxyType
from typing import Literal

from portfolio.core.instruments import is_derivative

Kind = Literal["Buy", "Sell", "Split", "Bonus", "Demerger", "Dividend", "CashFlow", "Move", "WriteOff", "Correct", "Intent", "Reverse", "Valued", "GoLive"]
KINDS = ("Buy", "Sell", "Split", "Bonus", "Demerger", "Dividend", "CashFlow", "Move", "WriteOff", "Correct", "Intent", "Reverse", "Valued", "GoLive")
PARTS = ("strategy", "own")
SOURCES = ("FILL", "SEED", "BROKER_AVG", "ESTIMATED", "UNKNOWN", "STORE_ACTION", "MANUAL", "SIMULATED", "CONVERTED")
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
        object.__setattr__(self, "payload", _frozen({k: (float(v) if k in FLOAT_FIELDS and _real(v) else v) for k, v in dict(self.payload).items()}))

    def __reduce__(self):  # a read-only mapping can't be pickled: rebuild from plain values (backtest and HPO workers pickle)
        return (Event, (self.portfolio, self.part, self.day, self.kind, self.key, _thawed(self.payload), self.source, self.run_id))

    def __deepcopy__(self, memo: dict) -> "Event":
        return self  # immutable all the way down

    def get(self, name: str, default: object = None) -> object:
        return self.payload.get(name, default)


FLOAT_FIELDS = frozenset({"price", "charges", "cashDelta", "cashAdjust", "ratio", "perShare", "amount", "closeValue", "lastClose", "haircut",
                          "positionsValue", "nav", "flow", "twrIndex"})


def _real(v) -> bool:
    return isinstance(v, numbers.Real) and not isinstance(v, bool)


def _plain(v):
    """numpy and pandas scalars as plain int or float, so checks and json treat them as Python numbers."""
    if isinstance(v, bool) or not isinstance(v, numbers.Number):
        return v
    return int(v) if isinstance(v, numbers.Integral) else float(v)


def _frozen(v):
    """A read-only copy all the way down: mappings become read-only mappings, lists become tuples, numbers plain."""
    if isinstance(v, Mapping):
        return MappingProxyType({k: _frozen(x) for k, x in v.items()})
    if isinstance(v, (list, tuple)):
        return tuple(_frozen(x) for x in v)
    return _plain(v)


def thawed(v):  # noqa: ANN201 - any plain value
    """The payload (or a part of it) as plain dicts and lists again."""
    return _thawed(v)


def _thawed(v):
    if isinstance(v, Mapping):
        return {k: _thawed(x) for k, x in v.items()}
    if isinstance(v, tuple):
        return [_thawed(x) for x in v]
    return v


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


def _symbol(v) -> bool:
    return _text(v) and v == v.strip()  # "AAA " would be a second holding


# kind -> {field: (check, what it must be)}; fields not listed are allowed (optional extras such as time, bucket, reason)
_FIELDS = {
    "Buy": {"ticker": (_symbol, "a symbol"), "qty": (_count, "a whole number above 0"),
            "price": (lambda v: _num(v) and v >= 0, "a number above 0"),  # 0 only for a contract (checked in validate)
            "charges": (lambda v: _num(v) and v >= 0, "a number of 0 or more"), "cashDelta": (_num, "a number")},
    "Split": {"ticker": (_symbol, "a symbol"), "ratio": (lambda v: _pos(v) and v != 1, "a number above 0, not 1")},
    "Bonus": {"ticker": (_symbol, "a symbol"), "ratio": (lambda v: _num(v) and v > 1, "a number above 1")},
    "Demerger": {"ticker": (_symbol, "a symbol"), "ratio": (lambda v: _num(v) and v > 1, "a number above 1"),
                 "valuePerShare": (lambda v: _num(v) and v >= 0, "a number of 0 or more")},
    "Dividend": {"ticker": (_symbol, "a symbol"), "perShare": (_pos, "a number above 0")},
    "CashFlow": {"type": (lambda v: v in FLOW_TYPES, f"one of {FLOW_TYPES}"), "amount": (_num, "a number")},
    "Move": {"ticker": (_symbol, "a symbol"), "qty": (_count, "a whole number above 0"), "to": (lambda v: v in PARTS, f"one of {PARTS}"),
             "closeValue": (lambda v: _num(v) and v >= 0, "a number of 0 or more")},
    "WriteOff": {"ticker": (_symbol, "a symbol"), "lastClose": (_pos, "a number above 0"),
                 "haircut": (lambda v: _num(v) and 0 <= v <= 1, "a number from 0 to 1")},
    "Correct": {"target": (_text, "the key of an ESTIMATED sell")},
    "Intent": {"ticker": (_symbol, "a symbol"), "side": (lambda v: v in SIDES, f"one of {SIDES}"), "qty": (_count, "a whole number above 0"),
               "executionDate": (_iso, "an ISO date"), "expires": (_iso, "an ISO date")},
    "GoLive": {"strategy": (_text, "the strategy's name"), "version": (lambda v: v is None or _text(v), "a version or null")},
    "Reverse": {"keys": (lambda v: isinstance(v, (list, tuple)) and bool(v) and all(_text(k) for k in v), "a list of event keys")},
    "Valued": {"closes": (lambda v: isinstance(v, Mapping) and all(_text(k) and _pos(x) for k, x in v.items()), "ticker -> close above 0"),
               "positionsValue": (_num, "a number"), "nav": (_num, "a number"), "flow": (_num, "a number"), "twrIndex": (_num, "a number")},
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
    if e.kind in ("Buy", "Sell") and e.get("price") == 0 and not is_derivative(e.get("ticker")):  # an option can expire worthless
        raise ValueError(f"{where}: price: must be a number above 0, got 0")
    if e.kind == "CashFlow" and e.get("type") != "OTHER" and e.get("amount") < 0:  # the type says which way the money goes
        raise ValueError(f"{where}: amount: must be a number of 0 or more for {e.get('type')}, got {e.get('amount')!r}")
    if e.kind == "CashFlow" and e.part != "strategy":
        raise ValueError(f"{where}: part: cash flows belong to the strategy part (the own part holds no cash)")
    if e.kind == "Move" and e.get("to") == e.part:
        raise ValueError(f"{where}: to: a move goes to the other part than {e.part!r}")
    if e.kind == "Intent" and e.get("executionDate") > e.get("expires"):
        raise ValueError(f"{where}: expires: {e.get('expires')} is before the execution date {e.get('executionDate')}")
    if e.kind == "Buy" and e.get("cashDelta") > 0:  # a tiny sale's charges may exceed its value, so a Sell's sign is not checked
        raise ValueError(f"{where}: cashDelta: a Buy moves cash out (0 or less)")
    if e.kind == "Correct" and not _num(e.get("cashAdjust", 0.0)):
        raise ValueError(f"{where}: cashAdjust: must be a number")
    if e.kind == "Correct" and e.get("price") is None and e.get("day") is None:
        raise ValueError(f"{where}: a correction names a new price, a new day or both")
    if e.kind == "Correct" and ((e.get("price") is not None and not (_num(e.get("price")) and e.get("price") >= 0))
                                or (e.get("day") is not None and not _iso(e.get("day")))):
        raise ValueError(f"{where}: price must be a number above 0 (0 only for a contract) and day an ISO date")


def canonical(e: Event) -> str:
    """The event as compact JSON with sorted keys: the same event always gives the same text (the store hashes it)."""
    body = {"portfolio": e.portfolio, "part": e.part, "day": e.day, "kind": e.kind, "key": e.key, "payload": _thawed(e.payload),
            "source": e.source, "run_id": e.run_id}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
