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


class LedgerStageEndToEnd(unittest.TestCase):
    """The real stage over the real sync (fake broker and corporate actions, a real record in a temporary home): the status block,
    a quiet non-trading day that needs no secrets, and a record another writer holds as busy (exit 2)."""

    def setUp(self):
        import json
        import os
        import tempfile
        from pathlib import Path

        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name).resolve()
        repo = Path.cwd()
        (root / "app/config").mkdir(parents=True)
        for f in ("analyst.json", "config.json"):
            (root / "app/config" / f).write_text((repo / "app/config" / f).read_text(encoding="utf-8"), encoding="utf-8")
        (root / "seed.csv").write_text("ticker,qty,entry_date,entry_price\n", encoding="utf-8")
        (root / "flows.csv").write_text("date,type,amount_inr,note\n2026-09-01,OPENING,100000,start\n", encoding="utf-8")
        (root / "portfolio.json").write_text(json.dumps({"seedFile": str(root / "seed.csv"), "cashFlowsFile": str(root / "flows.csv"),
                                                          "costsFile": str(root / "app/config/analyst.json")}), encoding="utf-8")
        self.home = root / "pf"
        os.chdir(root)
        self.addCleanup(os.chdir, repo)
        env = patch.dict(os.environ, {"PORTFOLIO_CONFIG": str(root / "portfolio.json"), "PORTFOLIO_HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)

    def run_stage(self, now, broker, secrets=False):
        import contextlib
        import io

        from app.analyst import common
        from tests.portfolio.test_sync import FakeMarket

        keys = {"return_value": {}} if secrets else {"side_effect": AssertionError("secrets read")}
        with patch("app.stage.datetime") as dt, patch("app.shared.mailer.send") as send, \
                patch.object(ledger.market, "open_market", return_value=object()), \
                patch("portfolio.adapters.marketdata.StoreActions", return_value=FakeMarket()), \
                patch("portfolio.adapters.marketdata.broker_secrets", **keys), \
                patch("portfolio.adapters.angelone.AngelOne", return_value=broker), \
                contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as cm:  # fmt: skip
            dt.now.return_value = now
            common.run_stage("ledger", ledger.run, argv=[])
            raise SystemExit(0)
        return cm.exception.code, send

    def test_a_sync_day_records_the_holdings_and_reports(self):
        import json

        from portfolio.api import open_portfolio
        from tests.portfolio.test_sync import FakeBroker, hold

        code, send = self.run_stage(datetime(2026, 9, 25, 16, 30, tzinfo=IST), FakeBroker(holdings=[hold("AAA-EQ", 10, 100.0)]), secrets=True)
        self.assertEqual(code, 0)
        status = json.loads((self.root / "app/data/analyst/analyst_status.json").read_text(encoding="utf-8"))["ledger"]
        self.assertEqual(status["status"], "ok")
        self.assertIn("UNSEEDED AAA", send.call_args.args[2])
        with open_portfolio("live", self.home) as p:
            self.assertEqual({t: q.qty for t, q in p.book().positions("own").items()}, {"AAA": 10})

    def test_a_weekend_is_quiet_and_needs_no_secrets(self):
        code, send = self.run_stage(datetime(2026, 9, 26, 16, 30, tzinfo=IST), object())
        self.assertEqual(code, 0)
        send.assert_not_called()

    def test_a_record_another_writer_holds_is_busy(self):
        from app.fileio import exclusive_lock
        from portfolio.store.sqlite import LOCK
        from tests.portfolio.test_sync import FakeBroker

        with exclusive_lock(self.home / LOCK):
            code, send = self.run_stage(datetime(2026, 9, 25, 16, 30, tzinfo=IST), FakeBroker(), secrets=True)
        self.assertEqual(code, 2)
        send.assert_not_called()
