"""Run plumbing for the stages: the run lock, logging and the run report."""

import logging
import os
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from app.shared.clock import IST, iso
from app.shared.files import safe_path

# Columns of an empty reject frame: the price row columns plus Reason (same as app.market.common.COLS + ["Reason"]).
_REJECT_COLS = ["Ticker", "Date", "Open", "High", "Low", "Close", "AdjClose", "Volume", "Reason"]


class Busy(Exception):
    """Another stage holds the run lock."""


@contextmanager
def run_lock(cfg: dict, log: logging.Logger):
    path = safe_path(Path(cfg["paths"]["market"]) / ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and time.time() - path.stat().st_mtime > cfg["lock"]["staleAfterHours"] * 3600:
        log.warning("Taking over a stale run lock")
        path.unlink(missing_ok=True)
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise Busy from None
    with os.fdopen(fd, "w") as f:
        f.write(f"{os.getpid()} {datetime.now(IST).isoformat(timespec='seconds')}")
    try:
        yield
    finally:
        path.unlink(missing_ok=True)


def setup_logging(stage: str, cfg: dict, today: date) -> logging.Logger:
    log_file = Path(cfg["paths"]["logs"]) / f"market_{stage}_{today}.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger(f"market.{stage}")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    for handler in (logging.StreamHandler(sys.stdout), logging.FileHandler(log_file, encoding="utf-8")):
        handler.setFormatter(fmt)
        logger.addHandler(handler)
    return logger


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
        return pd.concat(self.rejects, ignore_index=True) if self.rejects else pd.DataFrame(columns=list(_REJECT_COLS))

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
