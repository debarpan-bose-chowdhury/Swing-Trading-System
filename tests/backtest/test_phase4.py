"""Dividends file and surveillance proxy (the FIFO tax tests moved to tests/evaluator/test_tax.py on 28 Dec 2026)."""

import json
import unittest
from pathlib import Path

import numpy as np

from backtest import config, dividends, pit, surv_proxy
from backtest.engine import risk_facts
from marketdata.core.calendar import Calendar
from tests.backtest.helpers import bars, weekdays

REPO = Path(__file__).resolve().parents[2]


def fill(date, ticker, side, qty, price, charges, entry=""):
    return {"trade_date": date, "ticker": ticker, "bucket": "LargeCap", "side": side, "qty": qty, "price": price, "charges": charges, "book_entry_date": entry}


class DividendTests(unittest.TestCase):
    def test_no_table_means_no_dividends(self):
        d = dividends.Dividends(None, found=False)
        self.assertEqual((d.by_date, d.found), ({}, False))


class SurvProxyTests(unittest.TestCase):
    def setUp(self):
        days = weekdays("2024-01-01", 80)
        calm = bars("CALM", days, np.linspace(100, 110, 80))
        close = np.full(80, 100.0)
        locks = [30, 35, 40, 45]  # four limit-like days: a 5% move on a flat range
        for i in locks:
            close[i:] *= 1.05
        locked = bars("LOCK", days, close)
        locked["High"], locked["Low"] = locked.Close, locked.Close * 0.999
        thin = bars("THIN", days, 100.0, volume=10)
        self.days = days
        self.data = pit.PitData({"CALM": calm, "LOCK": locked, "THIN": thin}, calm.assign(Ticker="^NSEI"), {"LargeCap": ["CALM", "LOCK", "THIN"]})
        self.p = {"proxy": True, "circuit": {"movePct": 0.04, "rangePct": 0.01, "window": 20, "minHits": 3}, "thin": {"window": 20, "minValueInr": 5000.0}}

    def test_flags_repeated_circuit_days_and_thin_names(self):
        proxy = surv_proxy.Proxy(self.data, self.p)
        asm, t2t = proxy.flagged(self.days[50])
        self.assertEqual(asm, ["LOCK"])
        self.assertEqual(t2t, ["THIN"])
        self.assertEqual(proxy.flagged(self.days[20])[0], [])  # not enough hits yet

    def test_output_works_with_the_risk_managers_surveillance_rules(self):
        """The proxy's dict as the review reads it (backtest.engine.risk_facts): ASM blocks entries, T2T is an exit list."""
        s = surv_proxy.Proxy(self.data, self.p)(self.days[50])
        self.assertTrue(s["entries"])
        lists = risk_facts.surveillance(s, self.days[50], Calendar({}))
        self.assertEqual(lists.age_days, 0)
        self.assertIn("LOCK", lists.entry_blocked)
        self.assertNotIn("CALM", lists.entry_blocked)
        self.assertIn("THIN", lists.exit_lists["T2T"])
        self.assertNotIn("CALM", lists.exit_lists["T2T"] | lists.exit_lists["GSM"])

    def test_off_means_not_modelled(self):
        self.assertIs(surv_proxy.surveillance_for(self.data, {"surv": {"proxy": False}}), surv_proxy.no_surveillance)

    def test_calibration_finds_thresholds_that_reproduce_the_listed_names(self):
        snaps = {d: {"asm": {"LOCK"}, "t2t": {"THIN"}} for d in self.days[46:54]}  # the window still holds three lock days
        grid = {"movePct": [0.04, 0.5], "rangePct": [0.01], "circuitWindow": [20], "minHits": [3], "thinWindow": [20], "minValueInr": [100.0, 5000.0]}
        out = surv_proxy.calibrate(self.data, snaps, grid)
        self.assertEqual((out["asm"].iloc[0].movePct, out["asm"].iloc[0].f1), (0.04, 1.0))
        self.assertEqual((out["t2t"].iloc[0].minValueInr, out["t2t"].iloc[0].f1), (5000.0, 1.0))

    def test_config_refuses_an_enabled_proxy_with_unset_thresholds(self):
        c = json.loads((REPO / "backtest/config/backtest.json").read_text())
        c["surv"]["proxy"] = True
        with self.assertRaises(ValueError):
            config.validate(c)


if __name__ == "__main__":
    unittest.main()
