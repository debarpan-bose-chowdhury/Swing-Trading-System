"""Shared helpers for the Ticker Data System stages (migrator, updator, archiver)."""

import json
import logging
import os
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pandas as pd

from app import fileio, stage
from app.stage import IST as IST  # defined once in app.stage; app/ imports it from here

CONFIG_PATH = "app/config/market.json"
COLS = ["Ticker", "Date", "Open", "High", "Low", "Close", "AdjClose", "Volume"]


def safe_path(path: str | Path) -> Path:
    """Resolve path and require it to stay inside the working directory (/app in the container)."""
    base = os.path.realpath(os.getcwd())
    full = os.path.realpath(os.path.join(base, path))
    if os.path.commonpath([full, base]) != base:
        raise ValueError(f"path escapes the working directory: {path}")
    return Path(full)


def load_config() -> dict:
    cfg = fileio.read_json(safe_path(CONFIG_PATH))
    cfg["paths"] = {k: str(safe_path(v)) for k, v in cfg["paths"].items()}
    return cfg


def write_csv(df: pd.DataFrame, path: Path, **kw) -> None:
    """Write df as CSV, without the index, atomically (app.fileio), to a path inside the working directory."""
    fileio.write_text_atomic(safe_path(path), df.to_csv(index=False, **kw))


def read_json_or_none(path: Path) -> Any:
    """The parsed file, None when it is missing or unreadable."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def newest_dated(folder: str | Path, prefix: str, on_or_before: str | None = None) -> tuple[str, Path] | None:
    """(date, path) of the newest `{prefix}_{YYYY-MM-DD}.csv` in folder dated on or before the date (any date when None)."""
    files = sorted((f.stem.rsplit("_", 1)[1], f) for f in Path(folder).glob(f"{prefix}_*.csv"))
    files = [x for x in files if on_or_before is None or x[0] <= on_or_before]
    return files[-1] if files else None


def read_symbols(path: Path) -> list[str]:
    """Sorted unique non-empty Symbol column of a bucket file."""
    return sorted(set(pd.read_csv(path, dtype=str, keep_default_na=False)["Symbol"]) - {""})


def iso(d: date) -> str:
    return d.isoformat()


def shift(day: str, days: int) -> str:
    return iso(date.fromisoformat(day) + timedelta(days=days))


def run_lock(cfg: dict, folder: str) -> AbstractContextManager[None]:
    """The run lock of the stages that write cfg["paths"][folder] (app.fileio.exclusive_lock): `<folder>/.lock`."""
    return fileio.exclusive_lock(safe_path(Path(cfg["paths"][folder]) / ".lock"), stale_after_hours=cfg["lock"]["staleAfterHours"])


@dataclass
class Report:
    """What one run did; becomes status.json, the reject file and the digest email."""

    stage: str
    rejects: list = field(default_factory=list)  # DataFrames with a Reason column
    failed: dict = field(default_factory=dict)  # ticker -> reason
    inactive: list = field(default_factory=list)
    rebuilt: dict = field(default_factory=dict)  # ticker -> reason
    updated: set = field(default_factory=set)
    notes: list = field(default_factory=list)
    registry_refreshed: bool | None = None
    last_trading_day: str | None = None
    error: str | None = None
    quiet: bool = False  # nothing to report (e.g. migration already done)

    def rejected(self) -> pd.DataFrame:
        return pd.concat(self.rejects, ignore_index=True) if self.rejects else pd.DataFrame(columns=COLS + ["Reason"])

    def status(self) -> str:
        return "failed" if self.error else "partial" if self.failed else "ok"

    def summary(self, now: datetime) -> dict:
        return {
            "status": self.status(),
            "stage": self.stage,
            "runDate": iso(now.date()),
            "finishedAt": now.isoformat(timespec="seconds"),
            "lastTradingDay": self.last_trading_day,
            "tickersUpdated": len(self.updated),
            "tickersFailed": sorted(self.failed),
            "tickersInactive": sorted(self.inactive),
            "rowsRejected": len(self.rejected()),
            "registryRefreshed": self.registry_refreshed,
        }

    def digest(self, now: datetime) -> tuple[str, str]:
        rej = self.rejected()
        lines = [f"Run date: {iso(now.date())}  Updated: {len(self.updated)}  Rejected rows: {len(rej)}"]
        if len(rej):
            lines.append("Rejections by rule: " + ", ".join(f"{k} {v}" for k, v in rej.Reason.value_counts().items()))
            lines.append("Top offending tickers: " + ", ".join(f"{k} ({v})" for k, v in rej.Ticker.value_counts().head(5).items()))
        for title, items in (
            ("Failed after retries", [f"{t}: {r}" for t, r in sorted(self.failed.items())]),
            ("Set inactive", sorted(self.inactive)),
            ("Split/dividend rebuilds", [f"{t}: {r}" for t, r in sorted(self.rebuilt.items())]),
            ("Notes", self.notes),
        ):
            if items:
                lines.append(f"{title}:\n  " + "\n  ".join(items))
        if self.error:
            lines.append(f"FATAL: {self.error}")
        return f"[Ticker Data] {self.stage} {self.status().upper()} {iso(now.date())}", "\n".join(lines)


def require_parquet_engine() -> None:
    """Fail fast, before any network fetch, when no parquet engine is installed."""
    try:
        import pyarrow  # noqa: F401 - imported only to see that it is installed
    except ImportError as e:
        raise RuntimeError("pyarrow is required for parquet storage; run `uv sync`") from e


def _check(cfg: dict) -> None:
    from app.market.tradingcal import Calendar  # local import: only needed here

    missing = [k for k in ("market", "logs", "calendar") if k not in cfg["paths"]]
    if missing:
        raise KeyError(f"paths missing from {CONFIG_PATH}: {', '.join(missing)}")
    Calendar(cfg["paths"]["calendar"])


def write_status(cfg: dict, report: Report, now: datetime) -> None:
    """The run's reject file (if any) and status.json."""
    rej = report.rejected()
    if len(rej):
        write_csv(rej, Path(cfg["paths"]["logs"]) / "rejects" / f"{now.date()}_{report.stage}.csv")
    fileio.write_text_atomic(Path(cfg["paths"]["market"]) / "status.json", json.dumps(report.summary(now), indent=2))


def prepare(cfg: dict, log: logging.Logger) -> None:
    """Before a market stage, under its lock: the Parquet engine, then any archive swap a crash interrupted (Store.recover). A
    swap the version before cut short (`.tmp/<key>/old_archive`) is not put right, only named, once per stage start."""
    from app.market.store import Store  # store imports this module

    require_parquet_engine()
    for root in (Path(cfg["paths"]["market"]), Path(cfg["paths"]["market"]) / "indices"):
        for key in Store(root, cutoff="").recover():
            log.warning("%s: put right an archive swap that a crash interrupted", key)
        legacy = sorted(p.parent.name for p in (root / ".tmp").glob("*/old_archive"))
        if legacy:
            log.warning("%s: an archive swap from before the upgrade was cut short for %s: move .tmp/<key>/old_archive back to "
                        "archive/<key> where that is missing, then delete .tmp", root, ", ".join(legacy))


COMPONENT = stage.Component(
    "market", load_config=lambda name: load_config(), config_file=lambda: CONFIG_PATH, logs=lambda cfg: Path(cfg["paths"]["logs"]),
    call=lambda run, cfg, now, log, report, args: run(cfg, now, log, report), check=_check, lock=lambda cfg: run_lock(cfg, "market"),
    report=Report, finish=write_status, prepare=prepare)
run_stage = partial(stage.run_stage, COMPONENT)
