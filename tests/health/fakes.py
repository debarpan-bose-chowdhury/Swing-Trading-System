"""Fakes for the health core's ports, and a valid report to vary."""

import json

from health.core.ports import Answer, LayerSpec, Volume


def spec(name: str = "marketdata", module: str | None = None) -> LayerSpec:
    return LayerSpec(name, module or name, name, 60.0, 600.0)


def check(name: str = "store", tier: str = "ready", status: str = "ok", detail: str = "fine", data: dict | None = None) -> dict:
    return {"name": name, "tier": tier, "status": status, "detail": detail, "data": data or {}}


def report(layer: str = "marketdata", mode: str = "beast", checks: list | None = None, paths: list | None = None, **extra) -> dict:
    return {"schema": "health/1", "layer": layer, "mode": mode, "checks": [check()] if checks is None else checks,
            "paths": [] if paths is None else paths, **extra}


CODES = {"ok": 0, "degraded": 0, "failed": 1, "unknown": 3}


def answer(doc: dict, code: int | None = None, stderr: str = "") -> Answer:
    worst = max((c["status"] for c in doc["checks"]), key=["ok", "degraded", "unknown", "failed"].index)
    return Answer(json.dumps(doc), CODES[worst] if code is None else code, stderr)


class Probe:
    """Answers from a table: layer name -> Answer; records each ask."""

    def __init__(self, answers: dict):
        self.answers, self.asked = answers, []

    def ask(self, spec: LayerSpec, mode: str, dry_run: bool) -> Answer:
        self.asked.append((spec.name, mode, dry_run))
        return self.answers[spec.name]


class Disk:
    """Folders -> (drive key, free GiB); anything else does not exist."""

    def __init__(self, drives: dict):
        self.drives = drives

    def volume(self, path: str) -> Volume | None:
        if path not in self.drives:
            return None
        key, free_gb = self.drives[path]
        return Volume(key, key, int(free_gb * 1024**3))
