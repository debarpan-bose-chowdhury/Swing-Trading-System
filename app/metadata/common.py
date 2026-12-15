"""Shared helpers for the ticker-metadata pipeline stages."""

import csv
import io
import json
import os
from datetime import date, datetime
from functools import partial
from pathlib import Path

from app import stage
from app.fileio import read_json, write_text_atomic

CONFIG_PATH = "app/config/config.json"
ROW_FIELDS = ["Symbol", "MarketCap", "InceptionDate"]
DATE_FORMATS = ("%d-%b-%Y", "%Y-%m-%d")


def load_config() -> dict:
    return read_json(os.environ.get("CONFIG_PATH", CONFIG_PATH))


def parse_date(text: str) -> date | None:
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(text.strip(), fmt).date()
        except ValueError:
            continue
    return None


def write_rows(path: Path, rows: list[dict]) -> None:
    """Write rows as a CSV of ROW_FIELDS, atomically (app.fileio)."""
    text = io.StringIO(newline="")
    writer = csv.DictWriter(text, fieldnames=ROW_FIELDS)
    writer.writeheader()
    writer.writerows(rows)
    write_text_atomic(path, text.getvalue())


def read_rows(path: Path) -> list[dict]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def is_healthy(cfg: dict) -> bool:
    """Missing health.json counts as healthy (first run); unreadable or non-healthy blocks."""
    path = Path(cfg["paths"]["health"])
    if not path.exists():
        return True
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("status") == "healthy"
    except (ValueError, AttributeError):
        return False


def _check(cfg: dict) -> None:
    missing = [k for k in ("rawData", "storage", "health") if k not in cfg["paths"]]
    if missing:
        raise KeyError(f"paths missing from the config: {', '.join(missing)}")


# No lock, status file or digest; a stage takes (cfg, today, log), today being the IST date.
COMPONENT = stage.Component(
    "metadata", load_config=lambda name: load_config(), config_file=lambda: os.environ.get("CONFIG_PATH", CONFIG_PATH),
    logs=lambda cfg: Path(cfg["paths"]["health"]).parent / "logs", call=lambda run, cfg, now, log, report, args: run(cfg, now.date(), log),
    check=_check)
run_stage = partial(stage.run_stage, COMPONENT)
check_stage = partial(stage.check_stage, COMPONENT)
