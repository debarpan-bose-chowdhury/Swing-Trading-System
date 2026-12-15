import json
import logging
from pathlib import Path
from unittest.mock import patch

import numpy as np

from backtest import prep
from marketdata.core.models import Action
from tests.backtest.helpers import TreeCase, bars, repo_config, weekdays


class PrepTests(TreeCase):
    def setUp(self):
        super().setUp()
        self.days = weekdays("2024-01-01", 40)
        self.bucket("LargeCap", ["AAA", "BBB"])
        close = np.full(40, 100.0)
        close[:20] = 102.0  # the close before the dividend's ex-date: the adjusted series steps there by 2 / 102
        self.put("AAA", bars("AAA", self.days, close))
        self.put("BBB", bars("BBB", self.days, 50.0))
        self.put("^NSEI", bars("^NSEI", self.days, 10000.0), index=True)
        self.cfg = repo_config()
        self.cfg["paths"]["data"] = "backtest/data"
        self.log = logging.getLogger("t")

    def test_the_removed_stages_say_what_replaced_them(self):
        for flag, hint in (("--dividends", "python -m marketdata backfill"), ("--benchmark", "python -m marketdata import-tri FILE")):
            with self.subTest(flag), patch("sys.stderr") as err:
                self.assertEqual(prep.main([flag, "x.csv"] if flag == "--benchmark" else [flag]), 1)
            self.assertIn(hint, "".join(c.args[0] for c in err.write.call_args_list))
        self.assertFalse(Path("backtest/data").exists())

    def test_scan_writes_report_and_anomalies(self):
        self.market.write(actions=[Action("AAA", self.days[20], "dividend", None, 2.0, "test")])
        rep = prep.run_scan(self.cfg)
        self.assertEqual(rep["withHistory"], 2)
        self.assertTrue(rep["dividendsLoaded"])
        self.assertEqual(rep["anomalies"], {"DIV_STEP": 1})  # the store's dividend matches the step its adjustment makes
        self.assertEqual(json.loads(Path("backtest/data/data_report.json").read_text())["dataHash"], rep["dataHash"])
        self.assertTrue(Path("backtest/data/anomalies.csv").exists())
        self.assertEqual(prep.run_scan(self.cfg)["dataHash"], rep["dataHash"])  # deterministic

    def test_scan_without_dividends_says_so(self):
        rep = prep.run_scan(self.cfg)
        self.assertFalse(rep["dividendsLoaded"])
        self.assertEqual(rep["anomalies"], {})

    def test_scan_without_a_store_is_exit_3(self):
        with patch.dict("os.environ", {"MARKETDATA_HOME": str(self.root / "nothing")}), patch("backtest.config.load", return_value=self.cfg):
            self.assertEqual(prep.main(["--scan"]), 3)

    def test_check_never_writes(self):
        with patch("backtest.config.load", return_value=self.cfg):
            self.assertEqual(prep.main(["--check"]), 0)
        self.assertFalse(Path("backtest/data").exists())
