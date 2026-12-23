"""The numpy stop path gives the same numbers as the pandas engine it replaced (kept here verbatim as ref_*)."""

import unittest
from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from app.shared.market import COLS
from app.strategy.live_rules import stops

pytestmark = pytest.mark.slow  # an equivalence oracle (A-4): CI runs it, -m "not slow" leaves it out

K, LO, HI, PERIOD = 3.5, 0.18, 0.28, 20


# --- the pandas engine before the numpy rewrite, copied unchanged -------------------------------------------------
def ref_adjusted(df: pd.DataFrame) -> pd.DataFrame:
    f = df.AdjClose / df.Close
    return pd.DataFrame({"Date": df.Date.to_numpy(), "H": (df.High * f).to_numpy(), "L": (df.Low * f).to_numpy(), "C": df.AdjClose.to_numpy()})


def ref_atr(a: pd.DataFrame, period: int) -> pd.Series:
    prev = a.C.shift().fillna(a.C)
    tr = np.maximum(np.maximum(a.H - a.L, (a.H - prev).abs()), (a.L - prev).abs())
    tr.iloc[:1] = np.nan
    return tr.rolling(period).mean()


def ref_stop_path(df: pd.DataFrame, start: str, k: float, lo: float, hi: float, period: int) -> pd.DataFrame:
    a = ref_adjusted(df)
    a["atr"] = ref_atr(a, period)
    a = a[a.Date >= start].reset_index(drop=True)
    a["hwm"] = a.C.cummax()
    width = np.maximum(lo * a.hwm, np.minimum(k * a.atr.fillna(np.inf), hi * a.hwm))
    a["stop"] = (a.hwm - width).cummax()
    return a


def ref_first_breach(path: pd.DataFrame, after: str | None, asof: str) -> dict | None:
    bars = path.iloc[1:]
    hit = bars[(bars.stop >= bars.C) & (bars.Date <= asof) & ((bars.Date > after) if after else (bars.Date == asof))]
    if hit.empty:
        return None
    row = hit.iloc[0]
    return {"breachDate": row.Date, "stopPrice": float(row.stop)}
# -------------------------------------------------------------------------------------------------------------------


def series(rng: np.random.Generator, n: int, nan: tuple[str, ...] = ()) -> pd.DataFrame:
    """n business days with random gaps (skipped days, no NaN rows), a random walk, occasional adjustment factors.

    `nan` names the columns that get a few NaN cells.
    """
    pool = pd.bdate_range("2020-01-01", periods=n * 2)
    days = sorted(rng.choice(len(pool), size=n, replace=False))
    close = 100.0 * np.exp(np.cumsum(rng.normal(0, 0.03, n)))
    spread = close * rng.uniform(0.005, 0.06, n)
    high, low = close + spread * rng.uniform(0, 1, n), close - spread * rng.uniform(0, 1, n)
    factor = np.where(rng.uniform(size=n) < 0.7, 1.0, rng.uniform(0.4, 1.0, n))
    df = pd.DataFrame({"Date": [pool[i].date().isoformat() for i in days], "Open": close, "High": high, "Low": low,
                       "Close": close, "AdjClose": close * factor, "Volume": 1000})
    if n > 3:
        for col in nan:
            df.loc[rng.choice(n, size=max(1, n // 50)), col] = np.nan
    return df


def as_production(df: pd.DataFrame) -> pd.DataFrame:
    """The frame the way app.strategy.context.history builds it: concat onto the empty pd.DataFrame(columns=COLS) that
    read_fresh/read_archive return, which leaves every column object dtype."""
    out = pd.concat([pd.DataFrame(columns=COLS), df.assign(Ticker="X")[COLS]], ignore_index=True)
    assert all(out[c].dtype == object for c in ("High", "Low", "Close", "AdjClose")), out.dtypes
    return out


def starts(rng: np.random.Generator, df: pd.DataFrame) -> list[str]:
    """Before the first row, on the first row, inside (a row and a calendar day between two rows), on the last row and
    after it."""
    d = df.Date.tolist()
    inside = d[int(rng.integers(len(d)))]
    nxt = [(date.fromisoformat(a) + timedelta(days=1)).isoformat() for a in d[:-1]]
    gaps = [g for g, b in zip(nxt, d[1:], strict=True) if g < b]  # the day after a row that is not itself a row
    between = [gaps[int(rng.integers(len(gaps)))]] if gaps else []
    return ["2019-06-01", d[0], inside, *between, d[-1], "2099-01-01"]


class NumpyPathEqualsReference(unittest.TestCase):
    def assert_same(self, df: pd.DataFrame, start: str) -> None:
        ref = ref_stop_path(df, start, K, LO, HI, PERIOD)
        got = stops.stop_path(df, start, K, LO, HI, PERIOD)
        self.assertIsInstance(got, stops.StopPath)
        self.assertTrue(np.array_equal(got.dates, ref.Date.to_numpy()))
        for name, col in (("close", "C"), ("hwm", "hwm"), ("atr", "atr"), ("stop", "stop")):
            self.assertTrue(np.allclose(getattr(got, name), ref[col].to_numpy(float), rtol=0, atol=1e-12, equal_nan=True), name)
            self.assertTrue(np.array_equal(getattr(got, name), ref[col].to_numpy(float), equal_nan=True), name)  # bit-identical
        if not len(ref):
            self.assertIsNone(stops.first_breach(got, None, "2099-01-01"))
        else:
            asof = ref.Date.iloc[-1]
            mid = ref.Date.iloc[len(ref) // 2]
            for after in (None, mid):
                self.assertEqual(stops.first_breach(got, after, asof), ref_first_breach(ref, after, asof))
            for day in (ref.Date.iloc[0], mid, asof):
                want, have = float(ref[ref.Date == day].stop.iloc[0]), stops.stop_at(got, day)
                self.assertTrue(have == want or (np.isnan(want) and np.isnan(have)), (have, want))
        self.assertIsNone(stops.stop_at(got, "1900-01-01"))

    def test_numpy_path_equals_reference(self):
        rng = np.random.default_rng(20261212)
        for _ in range(200):
            df = series(rng, int(rng.integers(1, 401)))
            for start in starts(rng, df):
                with self.subTest(n=len(df), start=start):
                    self.assert_same(df, start)

    def test_nan_bars_follow_the_reference_too(self):
        rng = np.random.default_rng(7)
        for _ in range(40):
            df = series(rng, int(rng.integers(1, 401)), nan=("High", "Low", "AdjClose"))
            for start in starts(rng, df):
                with self.subTest(n=len(df), start=start):
                    self.assert_same(df, start)

    def test_nan_close_cells_follow_the_reference(self):
        rng = np.random.default_rng(13)
        for _ in range(40):
            df = series(rng, int(rng.integers(1, 401)), nan=("Close",))
            for start in starts(rng, df):
                with self.subTest(n=len(df), start=start):
                    self.assert_same(df, start)

    def test_zero_rows_give_an_empty_path_like_the_reference(self):
        floats = pd.DataFrame({c: pd.Series(dtype=float) for c in COLS}).assign(Ticker=pd.Series(dtype=object), Date=pd.Series(dtype=object))
        for df in (pd.DataFrame(columns=COLS), floats):
            with self.subTest(dtypes=str(df.High.dtype)):
                self.assert_same(df, "2020-01-01")
                self.assertEqual(len(stops.stop_path(df, "2020-01-01", K, LO, HI, PERIOD).dates), 0)

    def test_object_dtype_frames_equal_reference(self):
        """Production hands in object-dtype frames (see as_production); NaN-free, they match the reference bit for bit."""
        rng = np.random.default_rng(17)
        for _ in range(100):
            df = as_production(series(rng, int(rng.integers(1, 401))))
            for start in starts(rng, df):
                with self.subTest(n=len(df), start=start):
                    self.assert_same(df, start)

    def test_object_dtype_nan_cells_give_the_float64_result(self):
        """Intended divergence from the old engine: its np.maximum on object columns skipped NaN, the new path propagates
        it, so dtype no longer changes the result. Live is unaffected: the ingest validator quarantines NaN numerics."""
        rng = np.random.default_rng(19)
        for _ in range(30):
            raw = series(rng, int(rng.integers(4, 401)), nan=("High", "Low"))
            obj = as_production(raw)
            flt = obj.astype(dict.fromkeys(("Open", "High", "Low", "Close", "AdjClose", "Volume"), float))
            for start in starts(rng, raw):
                with self.subTest(n=len(raw), start=start):
                    got = stops.stop_path(obj, start, K, LO, HI, PERIOD)
                    want = stops.stop_path(flt, start, K, LO, HI, PERIOD)
                    self.assertTrue(np.array_equal(got.dates, want.dates))
                    for name in ("close", "hwm", "atr", "stop"):
                        self.assertTrue(np.array_equal(getattr(got, name), getattr(want, name), equal_nan=True), name)
                    if len(want.dates):
                        asof = want.dates[-1]
                        for after in (None, want.dates[len(want.dates) // 2]):
                            self.assertEqual(stops.first_breach(got, after, asof), stops.first_breach(want, after, asof))

    def test_breach_scan_with_a_breach_on_every_kind_of_day(self):
        rng = np.random.default_rng(11)
        hits = 0
        for _ in range(100):
            df = series(rng, int(rng.integers(30, 200)))
            ref = ref_stop_path(df, df.Date.iloc[0], K, LO, HI, PERIOD)
            got = stops.stop_path(df, df.Date.iloc[0], K, LO, HI, PERIOD)
            for i in range(1, len(ref), 7):
                asof = ref.Date.iloc[i]
                for after in (None, ref.Date.iloc[max(0, i - 10)]):
                    want = ref_first_breach(ref, after, asof)
                    hits += want is not None
                    self.assertEqual(stops.first_breach(got, after, asof), want)
        self.assertGreater(hits, 20)  # the comparison is not vacuous


if __name__ == "__main__":
    unittest.main()
