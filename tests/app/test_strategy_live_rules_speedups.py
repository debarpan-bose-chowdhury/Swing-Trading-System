"""LiveRules' speed-ups give the same output as the code they replaced (kept here verbatim as ref_*): the NAV history frame built
column by column, the selection window's column lookup, and the regime history that keeps the weeks it already computed."""

import unittest

import numpy as np
import pandas as pd
import pytest

from app.analyst import common as analyst_common
from app.analyst import regime
from app.risk import common as risk_common
from app.risk import nav
from app.strategy.live_rules import LiveRules

pytestmark = pytest.mark.slow  # an equivalence oracle (A-4): CI runs it, -m "not slow" leaves it out

RISK, ANALYST = risk_common.load_config("run"), analyst_common.load_config()


# --- the code before the speed-ups, copied unchanged --------------------------------------------------------------
def ref_navs(nav_rows: list[dict]) -> pd.DataFrame:
    if nav_rows:
        return pd.DataFrame(nav_rows, columns=nav.NAV_COLS)
    return pd.DataFrame({c: pd.Series(dtype=float) for c in nav.NAV_COLS}).astype({"date": str, "active_regime": str})


def ref_window(self, adj: pd.DataFrame, value: pd.DataFrame, names) -> tuple[pd.DataFrame, pd.DataFrame]:
    cols = sorted(c for c in names if c in adj.columns)
    if self.single_path:
        a = adj.iloc[-self.rows:][cols].dropna(how="all")
    else:
        k = 2 * self.rows
        while True:
            a = adj.iloc[-k:][cols].dropna(how="all")
            if len(a) >= self.rows or k >= len(adj):
                break
            k *= 4
        a = a.iloc[-self.rows:]
    return a, value.loc[a.index, cols]


def ref_weekly_state(raw: pd.Series, persistence: int) -> pd.DataFrame:
    active, prev, run, rows = "Unknown", None, 0, []
    for day, r in raw.items():
        run = run + 1 if r == prev else 1
        prev = r
        if r == "BEAR" or run >= persistence:
            active = r
        left = 0 if r == active else max(0, persistence - run) * 7
        rows.append((day.date().isoformat(), r, active, r, left))
    return pd.DataFrame(rows, columns=regime.HISTORY_COLS)
# -------------------------------------------------------------------------------------------------------------------


def value_of(rng: np.random.Generator, kind: str):
    """A cell of one of the kinds a NAV row can hold, plus kinds pandas infers otherwise."""
    return {
        "f": lambda: round(float(rng.normal(1e5, 3e4)), 2), "F": lambda: np.float64(rng.normal(1e5, 3e4)), "nan": lambda: float("nan"),
        "i": lambda: int(rng.integers(0, 5)), "I": lambda: np.int64(rng.integers(0, 5)), "n": lambda: None,
        "s": lambda: str(rng.choice(["BULL", "BEAR", "TREND", "Unknown"])), "b": lambda: bool(rng.integers(2)),
        "i32": lambda: np.int32(rng.integers(0, 5)), "big": lambda: 2**70, "d": lambda: {"x": 1},
    }[kind]()


COMMON = {"date": ["s"], "positions_value": ["f", "F"], "cash": ["f", "F"], "nav": ["f"], "flow": ["f"], "twr_index": ["f", "F"],
          "bench_close": ["f", "n", "nan"], "active_regime": ["s"], "rung": ["i", "I"]}
ODD = ["f", "i", "s", "n", "b", "i32", "big", "d", "nan"]


def outcome(fn, *args):
    try:
        return fn(*args), None
    except Exception as e:  # noqa: BLE001 - the reference's exception type is part of what must match
        return None, type(e)


class NavFrameEqualsReference(unittest.TestCase):
    def check(self, rows: list[dict]) -> None:
        lr = LiveRules(RISK, ANALYST, None)
        pd.testing.assert_frame_equal(lr._navs(), ref_navs([]), check_exact=True)
        for r in rows:
            lr._add_nav(r)
            got, want = lr._navs(), ref_navs(lr.nav_rows)
            pd.testing.assert_frame_equal(got, want, check_exact=True, check_index_type=True)
            self.assertEqual(list(got.dtypes), list(want.dtypes))
        self.assertEqual(lr.nav_rows, rows)

    def test_rows_as_decide_writes_them(self):
        rng = np.random.default_rng(31)
        for _ in range(60):
            rows = []
            for i in range(int(rng.integers(1, 40))):
                rows.append({c: (f"2020-01-{i:05d}" if c == "date" else value_of(rng, str(rng.choice(kinds)))) for c, kinds in COMMON.items()})
            with self.subTest(n=len(rows)):
                self.check(rows)

    def test_odd_cells_fall_back_to_pandas_inference(self):
        rng = np.random.default_rng(37)
        for _ in range(150):
            col = str(rng.choice(nav.NAV_COLS))
            rows = []
            for i in range(int(rng.integers(1, 12))):
                r = {c: (f"2020-01-{i:05d}" if c == "date" else value_of(rng, str(rng.choice(kinds)))) for c, kinds in COMMON.items()}
                if rng.random() < 0.5:
                    r[col] = value_of(rng, str(rng.choice(ODD)))
                if rng.random() < 0.1:
                    del r[col]  # a missing key: NaN in the frame
                if rng.random() < 0.1:
                    r["extra"] = 1  # a key outside NAV_COLS: left out
                rows.append(r)
            with self.subTest(col=col, n=len(rows)):
                self.check(rows)


class WindowEqualsReference(unittest.TestCase):
    def test_window_equals_reference(self):
        rng = np.random.default_rng(53)
        for _ in range(60):
            n, k = int(rng.integers(1, 400)), int(rng.integers(1, 40))
            names = [f"T{i:03d}" for i in range(k)]
            idx = pd.bdate_range("2019-01-01", periods=n)
            adj = pd.DataFrame(rng.normal(100, 5, (n, k)), index=idx, columns=names)
            adj = adj.mask(rng.random((n, k)) < 0.3)  # names with gaps and rows with no price at all
            value = adj * 1e6
            members = set(rng.choice(names + ["GONE", "NEW"], size=int(rng.integers(0, k + 2)), replace=False).tolist())
            shifted = value.set_axis(value.index + pd.Timedelta(days=int(rng.integers(0, 2))))  # another index: the general lookup
            longer = pd.concat([value.iloc[:1].set_axis(value.index[:1] - pd.Timedelta(days=30)), value])
            duplicated = (adj.iloc[np.r_[0, 0:n]], value.iloc[np.r_[0, 0:n]])  # a repeated date
            for single in (True, False):
                lr = LiveRules(RISK, ANALYST, None, single)
                for name, (x, v) in {"same": (adj, value), "shifted": (adj, shifted), "longer": (adj.reindex(longer.index), longer),
                                     "duplicated": duplicated}.items():
                    with self.subTest(n=n, k=k, single=single, panels=name):
                        got, want = outcome(lr._window, x, v, members), outcome(ref_window, lr, x, v, members)
                        self.assertEqual(got[1], want[1])
                        if want[1] is None:
                            for g, w in zip(got[0], want[0], strict=True):
                                pd.testing.assert_frame_equal(g, w, check_exact=True)


def closes(rng: np.random.Generator, n: int) -> pd.Series:
    """An index close series: weekdays with random holidays, a few weekend special sessions, bull and bear legs, a NaN or two."""
    days = pd.bdate_range("2015-01-01", periods=int(n * 1.2))
    days = days[rng.random(len(days)) > 0.05]
    weekend = pd.DatetimeIndex([d + pd.Timedelta(days=int(rng.integers(1, 3))) for d in days[rng.random(len(days)) < 0.01]])
    days = days.union(weekend[weekend.weekday >= 5])[:n]
    drift = np.repeat(rng.choice([0.002, -0.003, 0.0], size=len(days) // 40 + 1), 40)[:len(days)]
    c = 10000 * np.exp(np.cumsum(drift + rng.normal(0, 0.01, len(days))))
    c[rng.random(len(days)) < 0.003] = np.nan
    return pd.Series(c, index=days)


class RegimeHistoryEqualsReference(unittest.TestCase):
    def test_weekly_state_equals_reference(self):
        rng = np.random.default_rng(61)
        for _ in range(100):
            n = int(rng.integers(0, 120))
            raw = pd.Series(rng.choice(["BULL", "TREND", "WEAK", "BEAR", "Unknown"], size=n).astype(object),
                            index=pd.date_range("2020-01-03", periods=n, freq="7D"))
            for p in (1, 2, 4):
                pd.testing.assert_frame_equal(regime.weekly_state(raw, p), ref_weekly_state(raw, p), check_exact=True)
                cut = int(rng.integers(0, n + 1))  # split in two, the second part carrying on from the first's state
                a, state = regime.weekly_rows(raw.iloc[:cut], p)
                b, _ = regime.weekly_rows(raw.iloc[cut:], p, state)
                self.assertEqual(a + b, regime.weekly_rows(raw, p)[0])

    def test_kept_weeks_equal_a_fresh_history_session_by_session(self):
        rng = np.random.default_rng(67)
        cfg = ANALYST["regime"]
        kept, regimes = 0, set()
        for _ in range(6):
            close = closes(rng, int(rng.integers(260, 900)))
            lr = LiveRules(RISK, ANALYST, None)
            ends = np.cumsum(rng.integers(1, 9, size=len(close)))
            ends = [int(e) for e in ends[ends <= len(close)]]
            ends += [int(rng.integers(1, len(close) + 1)) for _ in range(5)]  # out of order: back in time, then forward again
            changed = close.copy()
            changed.iloc[int(rng.integers(len(close) // 2))] *= 1.0001  # a different series with the same dates
            for i, n in enumerate(ends):
                c = (changed if i % 37 == 36 else close).iloc[:n]
                with self.subTest(n=n):
                    kept += bool(lr._regime_cache and lr._regime_cache[0] and n >= lr._regime_cache[0])
                    want = regime.regime_history(c, cfg["persistenceWeeks"], regime.windows_of(ANALYST), **regime.shape_of(ANALYST))
                    pd.testing.assert_frame_equal(lr._regime_history(c), want, check_exact=True)
                    regimes |= set(want.active_regime)
        self.assertGreater(kept, 300)  # not vacuous: most calls start from kept weeks
        self.assertGreaterEqual(regimes, {"BULL", "BEAR", "Unknown"})

    def test_an_unsorted_index_is_computed_afresh(self):
        close = closes(np.random.default_rng(71), 400)
        lr = LiveRules(RISK, ANALYST, None)
        lr._regime_history(close.iloc[:300])
        shuffled = close.iloc[::-1]
        want = regime.regime_history(shuffled, ANALYST["regime"]["persistenceWeeks"], regime.windows_of(ANALYST), **regime.shape_of(ANALYST))
        pd.testing.assert_frame_equal(lr._regime_history(shuffled), want, check_exact=True)
        self.assertIsNone(lr._regime_cache)


if __name__ == "__main__":
    unittest.main()
