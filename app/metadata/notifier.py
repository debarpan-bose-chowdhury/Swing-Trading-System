"""Notifier stage: verify today's files exist and have rows, and write health.json; unhealthy exits 3 (gate not met)."""

import json
import logging
from datetime import date, datetime
from pathlib import Path

from app.cli import Gate
from app.fileio import write_text_atomic
from app.metadata.common import read_rows, run_stage


def run(cfg: dict, today: date, log: logging.Logger) -> dict:
    raw, storage = Path(cfg["paths"]["rawData"]), Path(cfg["paths"]["storage"])
    expected = [raw / f"{today}.csv"] + [storage / f"{b['name']}_{today}.csv" for b in cfg["filter"]["capBuckets"]]
    missing = [str(p) for p in expected if not p.is_file()]
    empty = [str(p) for p in expected if p.is_file() and not read_rows(p)]
    health = {
        "status": "unhealthy" if missing or empty else "healthy",
        "checkedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "missing": missing,
        "empty": empty,
    }
    write_text_atomic(Path(cfg["paths"]["health"]), json.dumps(health, indent=2))
    if missing or empty:
        raise Gate(f"unhealthy: missing {missing}, no rows in {empty}")
    # Delivery to Ticker Data System / Artifact Handler is out of scope; log only.
    log.info("Healthy: fresh data available for Ticker Data System and Artifact Handler")
    return health


if __name__ == "__main__":
    run_stage("notifier", run)
