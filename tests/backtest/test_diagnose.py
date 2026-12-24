"""Loss report and independent cross-checks on the synthetic world, run through the engine in compat."""

import unittest
from unittest.mock import patch

import pandas as pd

from app.analyst import regime
from app.report import evaluator
from backtest import diagnose, tax, xcheck
from backtest import run as runner
from backtest.engine import analyzer
from tests.backtest.engine.test_runner import Runner
from tests.backtest.helpers import CAPITAL, LIVE_SETTINGS, Engine


class Diagnose(Engine):
    def setUp(self):
        super().setUp()
        self.r, _ = self.new()
        self.c = self.risk["costs"]

    def test_every_fill_has_a_reason(self):
        self.assertEqual(len(self.r.reasons), len(self.r.fills))
        self.assertTrue(all(self.r.reasons))

    def test_the_lots_explain_the_nav_change(self):
        df = diagnose.trades(self.r, self.data, self.c)
        self.assertGreater(len(df), 5)
        rec = diagnose.reconcile(self.r, df, CAPITAL)
        self.assertLess(abs(rec["unexplained"]), 1.0, rec)  # fills and closes are the whole story

    def test_report_has_the_tables(self):
        _, text = diagnose.report(self.r, self.data, self.c, CAPITAL)
        for part in ("by exitReason", "by bucket", "by regime and ladder rung", "unexplained"):
            self.assertIn(part, text)


class Account(Engine):
    def test_nav_rebuilt_from_fills_matches_the_engine(self):
        r, _ = self.new()
        got = xcheck.account(r, self.data, self.risk["costs"], CAPITAL)
        self.assertGreater(got["days"], 100)
        self.assertLess(got["maxNavGapInr"], 1.0, got)
        self.assertLess(got["maxChargeGapInr"], 0.01, got)

    def test_independent_charges_match_the_app(self):
        from app.analyst import costs
        c = self.risk["costs"]
        for n in (500.0, 9000.0, 50000.0, 2e6):
            self.assertAlmostEqual(xcheck.charges(c, "BUY", n), costs.buy_charges(c, n), places=6)
            self.assertAlmostEqual(xcheck.charges(c, "SELL", n), costs.sell_charges(c, n), places=6)


class Momentum(Engine):
    def test_plain_momentum_runs_and_stays_positive(self):
        close = pd.Series(self.data.index.Close.to_numpy(float), index=pd.DatetimeIndex(self.data.index.Date))
        history = regime.regime_history(close, self.cfg["regime"]["persistenceWeeks"], regime.windows_of(self.cfg), **regime.shape_of(self.cfg))
        nav = xcheck.momentum(self.data, history, self.cfg["composition"], self.risk["costs"], self.start, self.end, CAPITAL,
                              xcheck.Spec("t", top_n=2, lookback=60, skip=5, min_adv_cr=0.0))
        self.assertEqual(len(nav), len([d for d in self.days if self.start <= d <= self.end]))
        self.assertTrue((nav > 0).all())
        self.assertAlmostEqual(nav.iloc[0], CAPITAL, delta=CAPITAL * 0.02)
        with patch.object(xcheck.config, "live_settings", return_value=LIVE_SETTINGS):  # live.json's evaluator (the cwd is a temp tree)
            got = xcheck.stats(nav)
        m = analyzer.metrics(nav, None, LIVE_SETTINGS["evaluator"]["riskFreeRatePct"], None, days=evaluator.days_of(LIVE_SETTINGS))
        self.assertEqual(got, {k: m[k] for k in ("cagr", "vol", "sharpe", "maxDrawdown")})  # the report's own metrics
        self.assertIsInstance(nav.index, pd.DatetimeIndex)


class OnTheEngine(Runner):
    """The loss report on a run of the event-driven engine (backtest.run.simulate)."""

    def test_diagnose_lots_equal_tax_lots(self):
        kept: list = []
        runner.simulate(runner.validate(self.cfg, self.days[400], None), kept)
        r, data, risk = kept[0]
        df = diagnose.trades(r, data, risk["costs"])
        pieces = tax.lots(r.fills)
        closed = df[df.exitReason != "OPEN"].reset_index(drop=True)
        self.assertGreater(len(pieces), 5)
        mine = closed[["ticker", "buyDate", "sellDate", "qty", "buyPrice", "sellPrice", "net"]]
        theirs = pieces[["ticker", "buy_date", "sell_date", "qty", "buy_price", "sell_price", "pnl"]].set_axis(mine.columns, axis=1)
        pd.testing.assert_frame_equal(mine, theirs, check_dtype=False)  # the same pieces, and net is the tax P&L exactly
        self.assertEqual(list(closed.exitReason), [r.reasons[i] for i in pieces.sell_row])
        self.assertEqual(list(closed.buyReason), [r.reasons[i] for i in pieces.buy_row])
        self.assertEqual(list(closed.bucket), list(r.fills.bucket.iloc[pieces.sell_row]))
        held = r.fills.assign(q=r.fills.qty.where(r.fills.side == "BUY", -r.fills.qty)).groupby("ticker").q.sum()
        still = df[df.exitReason == "OPEN"].groupby("ticker").qty.sum()
        self.assertEqual(still.to_dict(), held[held > 0].to_dict())  # what is still held is OPEN
        rec = diagnose.reconcile(r, df, self.cfg["capital"]["inr"])
        self.assertLess(abs(rec["unexplained"]), 1.0, rec)

    def test_an_open_position_without_a_row_up_to_the_end_is_an_error(self):
        kept: list = []
        runner.simulate(runner.validate(self.cfg, self.days[400], None), kept)
        r, data, risk = kept[0]
        held = r.fills.assign(q=r.fills.qty.where(r.fills.side == "BUY", -r.fills.qty)).groupby("ticker").q.sum()
        t = held[held > 0].index[0]
        with patch.object(data, "cut", lambda ticker, day: 0 if ticker == t else type(data).cut(data, ticker, day)):
            with self.assertRaisesRegex(ValueError, f"{t} is still held on .* but has no price row on or before it"):
                diagnose.trades(r, data, risk["costs"])

    def test_reasons_out_of_step_with_the_fills_are_refused(self):
        kept: list = []
        runner.simulate(runner.validate(self.cfg, self.days[400], None), kept)
        r, data, risk = kept[0]
        r.reasons.pop()
        with self.assertRaisesRegex(ValueError, "row-aligned"):
            diagnose.trades(r, data, risk["costs"])


if __name__ == "__main__":
    unittest.main()
