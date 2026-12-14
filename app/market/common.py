"""Shared helpers for the Ticker Data System stages (migrator, updator, archiver).

The generic helpers now live in app.shared; they are re-exported here until app/market is removed.
"""

import json
import sys
from datetime import datetime
from pathlib import Path

from app.shared.clock import IST as IST
from app.shared.clock import iso as iso
from app.shared.clock import shift as shift
from app.shared.files import REPLACE_ATTEMPTS as REPLACE_ATTEMPTS
from app.shared.files import atomic as atomic
from app.shared.files import newest_dated as newest_dated
from app.shared.files import read_json as read_json
from app.shared.files import read_symbols as read_symbols
from app.shared.files import safe_path as safe_path
from app.shared.files import write_csv as write_csv
from app.shared.runs import Busy as Busy
from app.shared.runs import Report as Report
from app.shared.runs import run_lock as run_lock
from app.shared.runs import setup_logging as setup_logging

CONFIG_PATH = "app/config/market.json"
COLS = ["Ticker", "Date", "Open", "High", "Low", "Close", "AdjClose", "Volume"]


def load_config() -> dict:
    cfg = json.loads(safe_path(CONFIG_PATH).read_text(encoding="utf-8"))
    cfg["paths"] = {k: str(safe_path(v)) for k, v in cfg["paths"].items()}
    return cfg


def check_stage(stage: str) -> int:
    """`--check`: confirm the config and calendar load, with no network, lock, log file or data writes.

    Importing the stage module (which `python -m` already did) proves its dependencies are installed.
    """
    from app.market.tradingcal import Calendar  # local import: only needed here

    try:
        cfg = load_config()
        missing = [k for k in ("market", "logs", "calendar") if k not in cfg["paths"]]
        if missing:
            raise KeyError(f"paths missing from {CONFIG_PATH}: {', '.join(missing)}")
        Calendar(cfg["paths"]["calendar"])
    except Exception as e:
        print(f"{stage}: check FAILED: {e!r}", file=sys.stderr)
        return 1
    print(f"{stage}: check ok")
    return 0


def require_parquet_engine() -> None:
    """Fail fast, before any network fetch, when no parquet engine is installed."""
    try:
        import pyarrow  # noqa: F401
    except ImportError as e:
        raise RuntimeError("pyarrow is required for parquet storage; run `pip install -e .`") from e


def run_stage(stage: str, run, argv: list[str] | None = None) -> None:
    """Common entry point: lock, run, then reject file + status.json + digest. Exit 2 if busy, 1 on failure.

    With `--check` on the command line the stage only validates its environment (see check_stage).
    """
    if "--check" in (sys.argv[1:] if argv is None else argv):
        sys.exit(check_stage(stage))

    from app.shared import mailer  # local import keeps smtplib out of the other modules

    cfg, now = load_config(), datetime.now(IST)
    log = setup_logging(stage, cfg, now.date())
    report = Report(stage)
    try:
        with run_lock(cfg, log):
            try:
                require_parquet_engine()
                run(cfg, now, log, report)
            except Exception as e:
                log.exception("%s failed", stage)
                report.error = repr(e)
            if not report.quiet:
                rej = report.rejected()
                if len(rej):
                    write_csv(rej, Path(cfg["paths"]["logs"]) / "rejects" / f"{now.date()}_{stage}.csv")
                now = datetime.now(IST)
                atomic(
                    Path(cfg["paths"]["market"]) / "status.json",
                    lambda tmp: tmp.write_text(json.dumps(report.summary(now), indent=2), encoding="utf-8"),
                )
                mailer.send(cfg, *report.digest(now), log)
    except Busy:
        log.error("busy: another stage holds the run lock")
        sys.exit(2)
    if report.error:
        sys.exit(1)
