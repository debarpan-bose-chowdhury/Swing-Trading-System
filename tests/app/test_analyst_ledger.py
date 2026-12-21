"""The Ledger stage is the portfolio's daily sync run as an analyst stage (its rules are tested in tests/portfolio): what it hands
the sync, and that the sync's lines and status are the stage's."""

import argparse
import logging
import unittest
from datetime import datetime
from unittest.mock import patch

from app.analyst import ledger
from app.analyst.common import Report
from app.shared.clock import IST

NOW = datetime(2026, 9, 25, 16, 30, tzinfo=IST)


class LedgerStageTests(unittest.TestCase):
    def test_the_stage_runs_the_portfolio_sync_with_its_report(self):
        broker, md, report = object(), object(), Report("ledger")

        def sync(now, log, rep, force, broker, md):
            rep.lines.append("Fetched: tradebook")
            rep.partial = True

        with patch.object(ledger, "run_sync", side_effect=sync) as run_sync:
            ledger.run({}, NOW, logging.getLogger("t"), report, argparse.Namespace(force=True), broker=broker, md=md)
        run_sync.assert_called_once_with(NOW, unittest.mock.ANY, report, force=True, broker=broker, md=md)
        self.assertEqual((report.lines, report.status()), (["Fetched: tradebook"], "partial"))

    def test_without_a_store_the_stage_opens_the_analysts_own(self):
        with patch.object(ledger, "run_sync") as run_sync, patch.object(ledger.market, "open_market", return_value="store") as opened:
            ledger.run({}, NOW, logging.getLogger("t"), Report("ledger"), argparse.Namespace(force=False))
        opened.assert_called_once_with()
        self.assertEqual(run_sync.call_args.kwargs["md"], "store")
