"""`python -m evaluator health`: the Evaluator's own health, in the health contract (health/core/model.py, schema health/1).

ready: the settings load and check (evaluator/config.json with any EVALUATOR_CONFIG overlay), and the portfolio answers the lot facts
the tax rule asks for (its cost model's STT rate). works (--dry-run): the fixed sample (evaluator/sample/health.json: a buy and a sale
a year and a half apart, and a NAV curve) must give the expected tax and CAGR. The Evaluator runs on no schedule and keeps no
record (it writes nothing), so it has no fresh or intact check, and ci mode is the same as Beast mode."""

import json
from collections.abc import Mapping
from pathlib import Path

import pandas as pd

from evaluator import api

SAMPLE = Path(__file__).with_name("sample") / "health.json"
CODES = {"ok": 0, "degraded": 0, "unknown": 3, "failed": 1}
ORDER = ("ok", "degraded", "unknown", "failed")


def checks(env: Mapping[str, str], dry_run: bool) -> list[dict]:
    out = []
    try:
        cfg = api.settings(env)
        out.append(_check("settings", "ready", "ok", f"{len(cfg['tax']['schedule'])} tax rows, benchmark {cfg['evaluator']['benchmark']}"))
    except (ValueError, OSError) as e:
        return [_check("settings", "ready", "failed", str(e))]
    try:
        from evaluator.adapters import portfolio

        out.append(_check("portfolio lot facts", "ready", "ok", f"delivery STT {portfolio.stt_pct():g} per side"))
    except Exception as e:  # noqa: BLE001 - a portfolio that does not answer is the check's verdict
        out.append(_check("portfolio lot facts", "ready", "failed", f"{type(e).__name__}: {e}"))
    if dry_run:
        out.append(_works(cfg))
    return out


def _works(cfg: Mapping) -> dict:
    try:
        doc = json.loads(SAMPLE.read_text(encoding="utf-8"))
        fills = pd.DataFrame(doc["fills"])
        tax = sum(r["taxInr"] for r in api.tax_by_year(fills, stt_pct=doc["sttPct"], cfg=cfg).values())
        nav = pd.Series(doc["nav"]["values"], index=doc["nav"]["dates"])
        got = {"taxInr": round(tax, 2), "cagr": api.metrics(nav, None, cfg=cfg)["cagr"]}
    except Exception as e:  # noqa: BLE001 - any failure of the dry run is the check's verdict
        return _check("sample figures", "works", "failed", f"{SAMPLE.name}: {type(e).__name__}: {e}")
    ok = got == doc["expect"]
    return _check("sample figures", "works", "ok" if ok else "failed",
                  f"tax Rs {got['taxInr']:,.2f}, CAGR {got['cagr']}" + ("" if ok else f", expected {doc['expect']}"), got)


def _check(name: str, tier: str, status: str, detail: str, data: dict | None = None) -> dict:
    return {"name": name, "tier": tier, "status": status, "detail": " ".join(str(detail).split())[:300], "data": data or {}}


def report(env: Mapping[str, str], ci: bool, dry_run: bool) -> dict:
    """The whole report."""
    return {"schema": "health/1", "layer": "evaluator", "mode": "ci" if ci else "beast", "checks": checks(env, dry_run), "paths": []}


def exit_code(doc: dict) -> int:
    """The repo's exit code for the report's worst check: ok and degraded 0, failed 1, could not tell 3."""
    return CODES[max((c["status"] for c in doc["checks"]), key=ORDER.index)]


def lines(doc: dict) -> list[str]:
    """The report for people: one line per check."""
    return [f"evaluator health: {c['status']} {c['tier']} {c['name']}: {c['detail']}" for c in doc["checks"]]
