"""The Ledger stage (`python -m app.analyst.ledger`, Mon-Fri 16:30 IST with hourly retries): the portfolio's daily sync
(portfolio.api.run_sync) run as an analyst stage, so the scheduled task, its retries, analyst_status.json and the digest email
stay as they were. The record, its rules and its files are the portfolio's: `python -m portfolio status | verify | export`
(doc/portfolio/guide.md). It never places an order: the broker client is read-only.
"""

import logging
from datetime import datetime

from app.analyst.common import Report, run_stage
from app.shared import market
from app.shared.clock import iso
from app.shared.market import MarketData
from portfolio.api import check_inputs, run_sync


def run(cfg: dict, now: datetime, log: logging.Logger, report: Report, args, broker=None, md: MarketData | None = None) -> None:  # noqa: ANN001 - broker: a read-only Angel One client or a test's fake
    """The store is opened as every analyst stage opens it, so no store yet fails with the same line (run the backfill)."""
    run_sync(now, log, report, force=args.force, broker=broker, md=md or market.open_market())


def check_config(cfg: dict, now: datetime) -> None:
    """`--check`: the portfolio's config, home, seed and cash-flow files and cost model, read as the sync will read them; what only a
    sync needs (the broker secrets, by name) is a warning."""
    for note in check_inputs(iso(now.date())):
        logging.getLogger(__name__).warning("%s", note)


if __name__ == "__main__":
    run_stage("ledger", run, check_config=check_config)
