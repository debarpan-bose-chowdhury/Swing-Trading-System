"""The Evaluator's metrics and tax against the old report on the golden run (stored in golden.json): the figures the backtest
reports were carried over unchanged when they moved to evaluator/ on 28 Dec 2026."""

import pandas as pd

from evaluator import api as evaluator
from portfolio.api import fifo_pieces
from portfolio.sim import FILL_COLS
from tests.backtest.engine.test_golden import STORED, stored
from tests.backtest.helpers import Engine, repo_config


class AgainstOldReport(Engine):
    def test_matches_old_report_where_both_exist(self):
        """golden.json's oldEngine block holds the old engine's static NAV and fills and, under oldReport, the old report's figures on
        them: the Evaluator's metrics and tax give the same figures on the same run."""
        old = STORED["oldEngine"]["static"]
        old_nav, old_fills, rep = stored(old["nav"]), stored(old["fills"]), old["oldReport"]
        bt = repo_config()
        self.assertTrue(len(fifo_pieces(old_fills)) > 5)
        taxes = evaluator.tax_by_year(old_fills, stt_pct=0.0)  # the old report left STT deducted: compare like for like
        post = evaluator.post_tax_curve(old_nav, taxes)

        new, _ = self.new()  # the tax accepts the loop's Result (fills in the portfolio's FILL_COLS)
        self.assertEqual(list(new.fills.columns), FILL_COLS)
        evaluator.post_tax_curve(new.nav, evaluator.tax_by_year(new.fills))

        bench = pd.Series(old_nav.bench_close.to_numpy(float), index=old_nav.date)
        pre = evaluator.metrics(old_nav, bench, old_fills)
        after = evaluator.metrics(post, bench, old_fills)
        b = evaluator.metrics(bench, None)
        for mine, theirs in ((pre, rep["preTax"]), (after, rep["postTax"]), (b, rep["benchmark"])):
            for k in ("cagr", "maxDrawdown", "sharpe"):
                self.assertIsNotNone(theirs[k])
                self.assertLessEqual(abs(mine[k] - theirs[k]), 1e-12, k)
        self.assertAlmostEqual(pre["exposure"], rep["exposure"]["timeInMarket"], places=4)
        self.assertEqual(evaluator.stress(old_nav, bt["stress"]), rep["stress"])
