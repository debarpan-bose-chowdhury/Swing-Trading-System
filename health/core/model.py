"""The health contract: what every layer's `python -m <layer> health --json` prints, and how the health layer reads it.

A report is one JSON object:

    {"schema": "health/1", "layer": "marketdata", "mode": "beast",
     "checks": [{"name": "store fresh", "tier": "fresh", "status": "ok", "detail": "bars stored through 2026-12-24", "data": {}}],
     "paths": ["C:\\\\MarketData"]}

- status: ok, degraded (works, but something needs a look), failed (the layer can't do its job), unknown (could not tell).
- tier: ready (config, homes, named credentials, environment), fresh (the layer's scheduled jobs ran on time and ended well,
  judged from its own run record), intact (its records and accepted files verify), works (one small job on the layer's fixed
  sample, only with --dry-run). The machine tier is the health layer's own (free disk under each path a layer names).
- mode: beast (the real machine) or ci (no homes, no data, no scheduled tasks: only ready and works checks).
- paths: the folders whose drive the machine check measures (a layer's homes); none in ci mode.
- data: a few named figures, plain values only. detail: one line.
A report breaking any of these is read as a failed layer that names the rule it broke (parse raises Malformed)."""

import enum
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

SCHEMA = "health/1"
TIERS = ("ready", "fresh", "intact", "works")
MACHINE = "machine"
MODES = ("beast", "ci")
MAX_DETAIL = 300
MAX_CHECKS = 100
MAX_BYTES = 1_000_000
_REPORT_KEYS = {"schema", "layer", "mode", "checks", "paths"}
_CHECK_KEYS = {"name", "tier", "status", "detail", "data"}


class Status(enum.Enum):
    """A check's verdict, in order of how bad it is: the worst one decides."""

    OK = "ok"
    DEGRADED = "degraded"
    UNKNOWN = "unknown"
    FAILED = "failed"

    @property
    def rank(self) -> int:
        """0 for ok up to 3 for failed."""
        return _RANK[self]


_RANK = {Status.OK: 0, Status.DEGRADED: 1, Status.UNKNOWN: 2, Status.FAILED: 3}


def worst(statuses: Sequence[Status]) -> Status:
    """The worst of statuses; ok when there are none."""
    return max(statuses, key=lambda s: s.rank, default=Status.OK)


@dataclass(frozen=True)
class Check:
    """One named check: its tier, verdict, one line of detail and a few figures."""

    name: str
    tier: str
    status: Status
    detail: str
    data: Mapping[str, object] = field(default_factory=dict)

    def to_dict(self) -> dict:
        """The check as the contract's JSON object."""
        return {"name": self.name, "tier": self.tier, "status": self.status.value, "detail": self.detail, "data": dict(self.data)}


@dataclass(frozen=True)
class LayerReport:
    """One layer's answer."""

    layer: str
    mode: str
    checks: tuple[Check, ...]
    paths: tuple[str, ...] = ()

    @property
    def status(self) -> Status:
        """The worst of the layer's checks."""
        return worst([c.status for c in self.checks])

    def to_dict(self) -> dict:
        """The report as the contract's JSON object."""
        return {"schema": SCHEMA, "layer": self.layer, "mode": self.mode, "checks": [c.to_dict() for c in self.checks],
                "paths": list(self.paths)}


class Malformed(ValueError):
    """A report that breaks the contract: the message names the rule."""


def parse(text: str, layer: str, mode: str, dry_run: bool) -> LayerReport:
    """The report a layer printed, checked against the contract and against what was asked (its name, the mode, and whether a dry
    run was asked: works checks come with one and only with one)."""
    if len(text) > MAX_BYTES:
        raise Malformed(f"over {MAX_BYTES:,} characters")
    try:
        doc = json.loads(text, object_pairs_hook=_once, parse_constant=_no_constant)
    except Malformed:
        raise
    except ValueError as e:
        raise Malformed(f"not JSON ({e})") from None
    except RecursionError:
        raise Malformed("not JSON (nested too deeply)") from None
    if not isinstance(doc, dict):
        raise Malformed("not a JSON object")
    _keys(doc, _REPORT_KEYS, "report")
    if doc["schema"] != SCHEMA:
        raise Malformed(f"schema: {doc['schema']!r}, expected {SCHEMA!r}")
    if doc["layer"] != layer:
        raise Malformed(f"layer: {doc['layer']!r}, expected {layer!r}")
    if doc["mode"] != mode:
        raise Malformed(f"mode: {doc['mode']!r}, expected {mode!r}")
    checks = doc["checks"]
    if not isinstance(checks, list) or not checks:
        raise Malformed("checks: a non-empty list expected")
    if len(checks) > MAX_CHECKS:
        raise Malformed(f"checks: {len(checks)}, at most {MAX_CHECKS}")
    parsed = tuple(_check(c, i, mode) for i, c in enumerate(checks))
    works = [c for c in parsed if c.tier == "works"]
    if dry_run and not works:
        raise Malformed("checks: a dry run was asked, but no works check came back")
    if not dry_run and works:
        raise Malformed(f"checks: works check {works[0].name!r} without a dry run")
    names = [c.name for c in parsed]
    if len(set(names)) != len(names):
        raise Malformed(f"checks: a name repeats ({sorted({n for n in names if names.count(n) > 1})[0]!r})")
    paths = doc["paths"]
    if not isinstance(paths, list) or not all(isinstance(p, str) and p for p in paths):
        raise Malformed("paths: a list of folder names expected")
    if mode == "ci" and paths:
        raise Malformed("paths: none in ci mode")
    return LayerReport(layer, mode, parsed, tuple(paths))


def _once(pairs: list[tuple[str, object]]) -> dict:
    """A JSON object's pairs as a dict; a key given twice is refused, not read from the last."""
    doc = dict(pairs)
    if len(doc) != len(pairs):
        keys = [k for k, _ in pairs]
        raise Malformed(f"{next(k for k in keys if keys.count(k) > 1)}: given twice in one object")
    return doc


def _no_constant(name: str) -> None:
    raise Malformed(f"not JSON ({name} is no number)")


def _check(c: object, i: int, mode: str) -> Check:
    where = f"checks[{i}]"
    if not isinstance(c, dict):
        raise Malformed(f"{where}: not a JSON object")
    _keys(c, _CHECK_KEYS, where)
    name, tier, status, detail, data = c["name"], c["tier"], c["status"], c["detail"], c["data"]
    if not isinstance(name, str) or not name.strip():
        raise Malformed(f"{where}.name: a non-empty string expected")
    if tier not in TIERS:
        raise Malformed(f"{where}.tier: {tier!r}, one of {', '.join(TIERS)}")
    if mode == "ci" and tier in ("fresh", "intact"):
        raise Malformed(f"{where}.tier: {tier} checks need the real machine, not ci mode")
    if not isinstance(status, str) or status not in {s.value for s in Status}:
        raise Malformed(f"{where}.status: {status!r}, one of {', '.join(s.value for s in Status)}")
    if not isinstance(detail, str) or "\n" in detail or len(detail) > MAX_DETAIL:
        raise Malformed(f"{where}.detail: one line of at most {MAX_DETAIL} characters expected")
    if not isinstance(data, dict) or not all(isinstance(k, str) and (v is None or type(v) in (str, int, float, bool)) for k, v in data.items()):
        raise Malformed(f"{where}.data: an object of plain values expected")
    return Check(name, tier, Status(status), detail, data)


def _keys(doc: dict, expected: set[str], where: str) -> None:
    missing, extra = expected - doc.keys(), doc.keys() - expected
    if missing:
        raise Malformed(f"{where}: missing {', '.join(sorted(missing))}")
    if extra:
        raise Malformed(f"{where}: unknown key {', '.join(sorted(extra))}")
