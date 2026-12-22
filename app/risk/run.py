"""The old live entry point: `python -m app.risk.run` refuses (exit 1, one line, before any fetch or write; --check and --help still
work). The live run is `python -m app.live.run`, under the risk manager's review (risk plan Task 9); this module goes with
app/risk in the cleanup."""

import logging
import sys
from datetime import datetime
from functools import partial

from app import stage
from app.cli import FAILED
from app.live import common as live_common
from app.live.common import Report
from app.shared.clock import iso
from portfolio.api import check_cash_flows

run_stage = partial(stage.run_stage, live_common.component("risk"))  # live.json, as the live run reads it
MOVED = "the live run is now python -m app.live.run (it runs under the risk manager's review); nothing fetched or written"


def check_config(cfg: dict, now: datetime) -> None:
    """`--check`: the portfolio's cash-flow file read as its sync reads it (as app.live.run's check does)."""
    check_cash_flows(iso(now.date()))


def refuse(cfg: dict, now: datetime, log: logging.Logger, report: Report, args) -> None:
    """One error line naming the new entry point and exit 1 (run_stage's read-only path: no lock, log file, status or mail)."""
    log.error(MOVED)
    sys.exit(FAILED)


if __name__ == "__main__":
    run_stage("run", refuse, check_config=check_config, read_only=lambda args: True)
