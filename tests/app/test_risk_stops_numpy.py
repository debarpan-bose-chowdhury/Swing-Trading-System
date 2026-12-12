"""The numpy stop path gives the same numbers as the pandas engine it replaced (kept here verbatim as ref_*)."""

import unittest

import numpy as np
import pandas as pd

from app.risk import stops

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


def series(rng: np.random.Generator, n: int, nan: bool = False) -> pd.DataFrame:
    """n business days with random gaps (skipped days, no NaN rows), a random walk, occasional adjustment factors."""
    pool = pd.bdate_range("2020-01-01", periods=n * 2)
    days = sorted(rng.choice(len(pool), size=n, replace=False))
    close = 100.0 * np.exp(np.cumsum(rng.normal(0, 0.03, n)))
    spread = close * rng.uniform(0.005, 0.06, n)
    high, low = close + spread * rng.uniform(0, 1, n), close - spread * rng.uniform(0, 1, n)
    factor = np.where(rng.uniform(size=n) < 0.7, 1.0, rng.uniform(0.4, 1.0, n))
    df = pd.DataFrame({"Date": [pool[i].date().isoformat() for i in days], "Open": close, "High": high, "Low": low,
                       "Close": close, "AdjClose": close * factor, "Volume": 1000})
    if nan and n > 3:
        for col in ("High", "Low", "AdjClose"):
            df.loc[rng.choice(n, size=max(1, n // 50)), col] = np.nan
    return df


def starts(rng: np.random.Generator, df: pd.DataFrame) -> list[str]:
    """Before the first row, on the first row, inside (a row and a non-row day), on the last row and after it."""
    d = df.Date.tolist()
    inside = d[int(rng.integers(len(d)))]
    return ["2019-06-01", d[0], inside, inside[:8] + "00", d[-1], "2099-01-01"]


class NumpyPathEqualsReference(unittest.TestCase):
    def assert_same(self, df: pd.DataFrame, start: str) -> None:
        ref = ref_stop_path(df, start, K, LO, HI, PERIOD)
        got = stops.stop_path(df, start, K, LO, HI, PERIOD)
        self.assertIsInstance(got, stops.StopPath)
        self.assertTrue(np.array_equal(got.dates, ref.Date.to_numpy()))
        for name, col in (("close", "C"), ("hwm", "hwm"), ("atr", "atr"), ("stop", "stop")):
            self.assertTrue(np.allclose(getattr(got, name), ref[col].to_numpy(float), rtol=0, atol=1e-12, equal_nan=True), name)
            self.assertTrue(np.array_equal(getattr(got, name), ref[col].to_numpy(float), equal_nan=True), name)  # bit-identical
        if len(ref):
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
            df = series(rng, int(rng.integers(1, 401)), nan=True)
            for start in starts(rng, df):
                with self.subTest(n=len(df), start=start):
                    self.assert_same(df, start)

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
