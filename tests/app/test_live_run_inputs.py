"""decide() takes its state, NAV history and untracked list as arguments and reads none of them from disk."""

import tempfile
from pathlib import Path

import pandas as pd

from app.live import run as live_run
from app.shared.record import NAV_COLS
from app.strategy.context import TABLES
from tests.app.live_helpers import FRIDAY, THURSDAY, Env


def empty_state() -> dict:
    return {name: pd.DataFrame(columns=cols, dtype=str) for name, (_, cols) in TABLES.items()}


def empty_nav() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype=float) for c in NAV_COLS}).astype({"date": str, "active_regime": str})


def files(root: Path) -> set[Path]:
    return {p for p in root.rglob("*") if p.is_file()}


class DecideInputsTests(Env):
    def setUp(self):
        super().setUp()
        self.surveillance()
        empty = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(empty.cleanup)
        self.empty = Path(empty.name)

    def decide(self, st: dict, navs: pd.DataFrame, untracked: list[str]) -> dict:
        ctx = self.context()
        pf = self.portfolio(book=pd.DataFrame(columns=["ticker", "qty", "avg_price", "entry_date", "entry_source"]))
        pf.state = self.root / "no-state"
        self.cfg["paths"]["analyst"] = str(self.empty)  # no analyst_status.json to read
        before = files(self.root) | files(self.empty)
        regimes = ({"raw": "BULL", "active": "BULL"}, ["BULL"])
        out = live_run.decide(ctx, pf, st, navs, None, 20000.0, regimes, "test-run", untracked)
        self.assertEqual(files(self.root) | files(self.empty), before)
        self.assertFalse(pf.state.exists())
        return out

    def test_decide_reads_nothing_from_disk(self):
        out = self.decide(empty_state(), empty_nav(), ["X"])
        self.assertEqual(out["signal"]["untracked"], ["X"])
        self.assertEqual(out["signal"]["asOf"], FRIDAY)
        self.assertEqual(list(self.empty.iterdir()), [])

    def test_decide_uses_the_nav_history_passed_in(self):
        navs = pd.DataFrame([{"date": THURSDAY, "positions_value": 0.0, "cash": 650000.0, "nav": 650000.0, "flow": 0.0, "twr_index": 1.25,
                              "bench_close": 20000.0, "active_regime": "BULL", "rung": None}], columns=NAV_COLS)
        out = self.decide(empty_state(), navs, [])
        self.assertAlmostEqual(out["nav_row"]["twr_index"], 1.25 * 700000.0 / 650000.0)  # today's NAV on the history's last row
        self.assertIsNone(out["signal"]["nav"]["peakIndex"])  # the drawdown cap and its peak are the risk manager's
        self.assertIsNone(out["signal"]["ladder"])
        self.assertEqual(out["signal"]["untracked"], [])
