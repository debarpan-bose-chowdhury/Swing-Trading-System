"""tests.examples.parity_run, the same-trades check on a market data store, end to end on the synthetic store."""

import contextlib
import io
import json
from pathlib import Path
from unittest.mock import patch

from tests.backtest.engine.test_runner import Runner
from tests.examples import parity_run
from tests.examples.parity import Diff, Twin


class ParityRun(Runner):
    def run_it(self, settings: str) -> tuple[int, dict, str]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = parity_run.main(["--settings", settings, "--start", self.days[400], "--out", "."])
        return code, json.loads(Path(f"parity_{settings}.json").read_text(encoding="utf-8")), out.getvalue()

    def test_both_settings_make_todays_trades_and_write_nothing_else(self):
        for settings in ("regime_weekly", "vol_adjusted_monthly"):
            code, report, printed = self.run_it(settings)
            self.assertEqual((code, report["differences"]), (0, []), printed)
            self.assertGreater(report["sessions"], 100)
            self.assertGreater(report["orders"], 0)
            self.assertIn("0 differences", printed)
        self.assertEqual(self.runs(), [])
        self.assertEqual(json.loads(self.hfile.read_text())["strategies"], {})

    def test_a_difference_exits_1_and_is_listed(self):
        real = Twin.compare

        def off_by_one(twin, day, old, new, held):
            real(twin, day, old, new, held)
            if old.orders and not twin.diffs:
                twin.diffs.append(Diff(day, "orders", 1, 2))

        with patch.object(Twin, "compare", off_by_one):
            code, report, printed = self.run_it("regime_weekly")
        self.assertEqual(code, 1)
        self.assertEqual(len(report["differences"]), 1)
        self.assertIn("orders: old 1 new 2", printed)
