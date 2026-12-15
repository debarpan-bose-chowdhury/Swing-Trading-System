"""Parity of the market data store's loader with the old one, on the same input (plan decision 7, acceptance 3): a fake raw market
with a split and a dividend in every stock is written through marketdata, and the hand-computed adjusted frames (what Yahoo's files
held) through the old app/data stores; the old loader and backtest.data.load_pit give the same data hash, and the compat engine on
each gives the same run. Also: a locked run's cut, made by load_pit, load_dividends and load_tri, holds nothing on or after the
holdout start, and a split or dividend dated on or after it changes nothing in it, on fake data (the real holdout is never read)."""

import numpy as np
import pandas as pd

from backtest import data as bt_data
from backtest import run as runner
from backtest.dividends import Dividends
from marketdata.core.models import Action
from tests.backtest import old_loader
from tests.backtest.helpers import BUCKETS, Engine, Market, bt_config, bucket_caps, digest

SPLIT, DIVIDEND = 300, 480  # the days[] index of every stock's 1:2 split and of its dividend (inside the run's window 400..560)
DIVIDEND_SHARE = 1 / 32  # each dividend is this share of the close before its ex-date: every factor is exact in binary
PRICES = ["Open", "High", "Low", "Close"]


def run_digest(result) -> str:
    """The compat engine's run: NAV rows, fills, reasons, warnings and dividend credits."""
    return digest({"nav": result.nav.to_dict("list"), "fills": result.fills.to_dict("list"), "reasons": result.reasons,
                   "warnings": dict(result.warnings), "dividends": result.dividends})


class SameInput(Engine):
    def setUp(self):
        super().setUp()
        split_day, div_day = self.days[SPLIT], self.days[DIVIDEND]
        raw, adjusted, actions, divs = {"^NSEI": self.frames["^NSEI"]}, {"^NSEI": self.frames["^NSEI"]}, [], []
        for t, df in self.frames.items():
            if t.startswith("^"):
                continue
            pre = (df.Date < split_day).to_numpy()
            r = df.copy()
            r.loc[pre, PRICES + ["AdjClose"]] *= 2.0  # a 1:2 split: before it the raw prices are twice the split-adjusted ones
            r.loc[pre, "Volume"] = (df.Volume[pre] // 2).astype("int64")  # and half the shares
            amount = float(r.Close[r.Date < div_day].iloc[-1]) * DIVIDEND_SHARE
            split = np.where(pre, 0.5, 1.0)
            total = split * np.where((df.Date < div_day).to_numpy(), 1 - DIVIDEND_SHARE, 1.0)
            a = r.copy()  # by hand, as the old Yahoo files held it: prices split-adjusted, AdjClose split- and dividend-adjusted
            a[PRICES] = r[PRICES].to_numpy(float) * split[:, None]
            a["AdjClose"] = r.Close.to_numpy(float) * total
            a["Volume"] = np.rint(r.Volume.to_numpy(float) / split).astype("int64")
            raw[t], adjusted[t] = r, a
            actions += [Action(t, split_day, "split", 2.0, None, "test"), Action(t, div_day, "dividend", None, amount, "test")]
            divs.append((t, div_day, amount))
        self.md_raw = Market(self.root / "raw").write(list(raw.values()), caps=bucket_caps(BUCKETS, self.days[0]), actions=actions).open()
        old_loader.write("old", adjusted, BUCKETS, self.days[0])
        self.old = old_loader.load("old", list(BUCKETS))
        self.old_divs = Dividends(pd.DataFrame(divs, columns=["Ticker", "ExDate", "Amount"]))
        self.loaded = bt_data.load_pit(self.md_raw, bt_config("config"), None)
        self.loaded_divs = bt_data.load_dividends(self.md_raw, sorted(self.loaded.series), None)

    def test_marketdata_parity(self):
        new = self.loaded
        self.assertEqual(sorted(new.series), sorted(self.old.series))
        self.assertEqual(new.buckets, self.old.buckets)
        for t, df in self.old.series.items():
            pd.testing.assert_frame_equal(new.series[t], df, check_exact=True)
        pd.testing.assert_frame_equal(new.index, self.old.index, check_exact=True)
        self.assertNotEqual(self.old.series["L1"].Close.iloc[0], self.old.series["L1"].AdjClose.iloc[0])  # not vacuous: both adjustments act
        self.assertEqual(new.data_hash(), self.old.data_hash())
        self.assertEqual(dict(self.loaded_divs.by_date), dict(self.old_divs.by_date))
        old_run, _ = self.new(self.old, divs=self.old_divs)
        new_run, _ = self.new(new, divs=self.loaded_divs)
        self.assertGreater(len(old_run.fills), 5)
        self.assertTrue(old_run.dividends)  # a dividend was credited on a held name
        self.assertEqual(run_digest(new_run), run_digest(old_run))


class HoldoutCut(Engine):
    def setUp(self):
        super().setUp()
        self.before = self.days[560]
        tri = self.frames["^NSEI"].assign(Close=self.frames["^NSEI"].Close * 1.5)
        self.market.write(tri=tri, actions=[Action("L1", self.days[300], "dividend", None, 1.0, "test")])
        self.md = self.market.open()

    def later_actions(self) -> None:
        """A 1:2 split of L1 on the cut day and dividends on and after it."""
        self.market.write(actions=[Action("L1", self.before, "split", 2.0, None, "test"), Action("L1", self.before, "dividend", None, 1.0, "test"),
                                   Action("L1", self.days[700], "dividend", None, 1.0, "test")])  # fmt: skip

    def test_holdout_cut_unchanged(self):
        cfgs = {mode: bt_config("config", mode) for mode in ("today", "pit")}
        for cfg in cfgs.values():
            cfg["universe"].update(rankWindow=20, rankMinObs=10, scopeTop=6)
        full = {mode: bt_data.load_pit(self.md, cfg, None) for mode, cfg in cfgs.items()}
        cuts = {mode: bt_data.load_pit(self.md, cfg, self.before) for mode, cfg in cfgs.items()}
        divs = bt_data.load_dividends(self.md, ["L1"], self.before)
        self.later_actions()
        for mode, cfg in cfgs.items():
            cut = bt_data.load_pit(self.md, cfg, self.before)
            self.assertLess(max(df.Date.iloc[-1] for df in cut.series.values()), self.before, mode)
            self.assertLess(cut.index.Date.iloc[-1], self.before, mode)
            self.assertGreaterEqual(full[mode].index.Date.iloc[-1], self.before, mode)  # not vacuous: the store holds later rows
            for got in (cut, runner.cut_data(full[mode], self.before)):  # unchanged by the later actions; the run's own cut, the same
                self.assertEqual(sorted(got.series), sorted(cuts[mode].series), mode)
                for t, df in cuts[mode].series.items():
                    pd.testing.assert_frame_equal(got.series[t], df, check_exact=True)
                pd.testing.assert_frame_equal(got.index, cuts[mode].index, check_exact=True)
                self.assertEqual(got.data_hash(), cuts[mode].data_hash(), mode)
            if mode == "pit":
                self.assertTrue(len(full[mode].membership.table) and (full[mode].membership.table.date >= self.before).any())
                self.assertTrue((cut.membership.table.date < self.before).all())
                self.assertEqual(cut.membership.at(self.days[555]), full[mode].membership.at(self.days[555]))
            else:
                self.assertIsNone(cut.membership)
            moved = bt_data.load_pit(self.md, cfg, None).series["L1"]  # an opened run's prices: adjusted as of the store's newest day
            self.assertFalse((moved.Close.iloc[:300].to_numpy() == full[mode].series["L1"].Close.iloc[:300].to_numpy()).any(), mode)
        after = bt_data.load_dividends(self.md, ["L1"], self.before)
        self.assertEqual(sorted(after.by_date), [self.days[300]])
        self.assertEqual(dict(after.by_date), dict(divs.by_date))  # the in-sample dividend keeps its share basis
        self.assertEqual(len(bt_data.load_dividends(self.md, ["L1"], None).by_date), 3)
        tri = bt_data.load_tri(self.md, self.before)
        self.assertLess(tri.Date.iloc[-1], self.before)
        self.assertEqual(bt_data.load_tri(self.md, None).Date.iloc[-1], self.days[-1])

