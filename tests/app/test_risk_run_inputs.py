"""decide() takes its state, NAV history and untracked list as arguments and reads none of them from disk."""

import tempfile
from pathlib import Path

import pandas as pd

from app.risk import ladder, nav
from app.risk import run as risk_run
from app.risk.common import TABLES
from tests.app.risk_helpers import FRIDAY, NOW, THURSDAY, Env


def empty_state() -> dict:
    return {name: pd.DataFrame(columns=cols, dtype=str) for name, (_, cols) in TABLES.items()} | {"ladder": None}


def empty_nav() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype=float) for c in nav.NAV_COLS}).astype({"date": str, "active_regime": str})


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
        pf.state, pf.nav_file = self.root / "no-state", self.root / "no-nav" / "nav.csv"
        self.cfg["paths"]["analyst"] = str(self.empty)  # no analyst_status.json to read
        before = files(self.root) | files(self.empty)
        regimes = ({"raw": "BULL", "active": "BULL"}, ["BULL"])
        out = risk_run.decide(ctx, pf, st, navs, None, 20000.0, regimes, NOW, "test-run", untracked)
        self.assertEqual(files(self.root) | files(self.empty), before)
        self.assertFalse(pf.state.exists())
        self.assertFalse(pf.nav_file.exists())
        return out

    def test_decide_reads_nothing_from_disk(self):
        out = self.decide(empty_state(), empty_nav(), ["X"])
        self.assertEqual(out["signal"]["untracked"], ["X"])
        self.assertEqual(out["signal"]["asOf"], FRIDAY)
        self.assertEqual(list(self.empty.iterdir()), [])

    def test_decide_uses_the_ladder_state_and_nav_history_passed_in(self):
        st = empty_state()
        st["ladder"] = ladder.new_state(THURSDAY, 1.0) | {"peakIndex": 1.25}
        navs = pd.DataFrame([{"date": THURSDAY, "positions_value": 0.0, "cash": 700000.0, "nav": 700000.0, "flow": 0.0, "twr_index": 1.0,
                              "bench_close": 20000.0, "active_regime": "BULL", "rung": 0}], columns=nav.NAV_COLS)
        out = self.decide(st, navs, [])
        self.assertEqual(out["signal"]["nav"]["peakIndex"], 1.25)
        self.assertEqual(out["nav_row"]["twr_index"], 1.0)
        self.assertEqual(out["signal"]["untracked"], [])
