"""`python -m news health`: the news layer's own health, in the health contract (health/core/model.py, schema health/1).

ready: both sources are wired in. works (--dry-run): the judgement on the fixed sample in news/sample/health.json, with the sources
answered from the sample, so no network. The news layer stores nothing and runs on no schedule, so it has no fresh or intact check."""

import json
from pathlib import Path

from news import api
from news.core.models import Claim, Item

SAMPLE = Path(__file__).with_name("sample") / "health.json"
CODES = {"ok": 0, "degraded": 0, "unknown": 3, "failed": 1}
ORDER = ("ok", "degraded", "unknown", "failed")


def checks(dry_run: bool) -> list[dict]:
    """The news layer's checks."""
    sources = sorted(api.SOURCES)
    out = [_check("sources", "ready", "ok" if sources == ["google", "nse"] else "failed", f"sources wired in: {', '.join(sources) or 'none'}")]
    if dry_run:
        out.append(_works())
    return out


def _works() -> dict:
    try:
        doc = json.loads(SAMPLE.read_text(encoding="utf-8"))
        claim = Claim(**doc["claim"])
        items = [Item(**i) for i in doc["items"]]
        verdict = api.verify(claim, {"sample": lambda c: items})
    except Exception as e:  # noqa: BLE001 - any failure of the dry run is the check's verdict, not a crash of the health command
        return _check("sample judgement", "works", "failed", f"{SAMPLE.name}: {type(e).__name__}: {e}")
    got, want = (verdict.kind, verdict.confirmed), (doc["expect"]["kind"], doc["expect"]["confirmed"])
    return _check("sample judgement", "works", "ok" if got == want else "failed",
                  f"{claim.symbol} {claim.day}: {verdict.kind} ({verdict.confidence:.2f}), expected {want[0]}", {"confidence": verdict.confidence})


def _check(name: str, tier: str, status: str, detail: str, data: dict | None = None) -> dict:
    return {"name": name, "tier": tier, "status": status, "detail": detail, "data": data or {}}


def report(ci: bool, dry_run: bool) -> dict:
    """The whole report: the news layer names no folder for the machine check."""
    return {"schema": "health/1", "layer": "news", "mode": "ci" if ci else "beast", "checks": checks(dry_run), "paths": []}


def exit_code(doc: dict) -> int:
    """The repo's exit code for the report's worst check: ok and degraded 0, failed 1, could not tell 3."""
    return CODES[max((c["status"] for c in doc["checks"]), key=ORDER.index)]


def lines(doc: dict) -> list[str]:
    """The report for people: one line per check."""
    return [f"news health: {c['status']} {c['tier']} {c['name']}: {c['detail']}" for c in doc["checks"]]
