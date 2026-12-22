"""The backtest speed-ups in the live risk code give the same output as the code they replaced (kept here verbatim as ref_*):
history()'s skip of filter/dedup/sort on rows that need none, stop_path's Arrow date cut, and the sizer's last_atr."""

import unittest

import numpy as np
import pandas as pd
import pytest

from app.shared.market import COLS
from app.strategy import context
from app.strategy.live_rules import stops
from tests.app.strategy.test_live_rules_stops_numpy import as_production, series

pytestmark = pytest.mark.slow  # an equivalence oracle (A-4): CI runs it, -m "not slow" leaves it out


# --- the code before the speed-ups, copied unchanged --------------------------------------------------------------
def ref_history(store, ticker: str, since: str, asof: str) -> pd.DataFrame:
    df = store.read_fresh(ticker)
    if df.empty or df.Date.min() > since:
        df = pd.concat([store.read_archive(ticker), df], ignore_index=True)
    df = df[df.Date <= asof].drop_duplicates("Date", keep="last").sort_values("Date")
    return df.reset_index(drop=True)


def ref_dates_from(col: pd.Series, start: str) -> tuple[np.ndarray, np.ndarray]:
    dates = col.to_numpy()
    keep = dates >= start
    return dates[keep], keep


def ref_last_atr(df: pd.DataFrame, period: int):
    a = stops.adjusted(df)
    return stops.atr(a, period).iloc[-1], a.C.iloc[-1]
# -------------------------------------------------------------------------------------------------------------------


class Tiers:
    """A two-tier store (read_fresh / read_archive) over fixed frames."""

    def __init__(self, fresh: pd.DataFrame, archive: pd.DataFrame):
        self.fresh, self.archive = fresh, archive

    def read_fresh(self, _key):
        return self.fresh

    def read_archive(self, _key):
        return self.archive


def bars(rng: np.random.Generator, n: int, start: int = 0) -> pd.DataFrame:
    days = [d.date().isoformat() for d in pd.bdate_range("2019-01-01", periods=start + n)][start:]
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.02, n)))
    return pd.DataFrame({"Ticker": "X", "Date": days, "Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c,
                         "AdjClose": c * 0.9, "Volume": rng.integers(1, 10**6, n)})[COLS]


def outcome(fn, *args):
    try:
        return fn(*args), None
    except Exception as e:  # noqa: BLE001 - the reference's exception type is part of what must match
        return None, type(e)


class HistoryEqualsReference(unittest.TestCase):
    def assert_same(self, store: Tiers, since: str, asof: str) -> None:
        want, want_err = outcome(ref_history, store, "X", since, asof)
        got, got_err = outcome(context.history, store, "X", since, asof)
        self.assertEqual(got_err, want_err)
        if want_err is None:
            pd.testing.assert_frame_equal(got, want, check_exact=True, check_index_type=True)
            self.assertIs(type(got.index), type(want.index))
            self.assertEqual(list(got.dtypes), list(want.dtypes))

    def cases(self, rng: np.random.Generator):
        """(fresh, archive) pairs: the engine's typed slices, the untyped empty tier, object frames, duplicates, out of order,
        missing dates, a single row and none."""
        n = int(rng.integers(0, 60))
        full = bars(rng, n)
        cut = int(rng.integers(0, n + 1))
        untyped = pd.DataFrame(columns=COLS)
        yield full.iloc[cut:], full.iloc[:cut]  # typed tiers, as AsOfStore slices them
        yield full.iloc[cut:], untyped  # a listing with no archive row: concat turns the columns to object
        yield full, untyped
        yield untyped, full.iloc[:cut]
        yield untyped, untyped
        yield as_production(full.drop(columns="Ticker")), untyped
        if n > 2:
            dup = pd.concat([full.iloc[:cut], full.iloc[max(0, cut - 3):]], ignore_index=True)  # overlapping tiers: duplicate dates
            yield dup, untyped
            yield full.iloc[cut:], full.iloc[: min(n, cut + 2)]  # archive overlaps fresh
            yield full.sample(frac=1.0, random_state=int(rng.integers(1 << 30))).reset_index(drop=True), untyped  # out of order
            holes = full.copy()
            holes.loc[int(rng.integers(n)), "Date"] = np.nan  # a missing date in the text column
            yield holes, untyped
            obj = full.astype({"Date": object})
            obj.loc[int(rng.integers(n)), "Date"] = None
            yield obj, untyped
            yield full.astype({"Date": object}), full.iloc[:0].astype({"Date": object})
        if n:
            yield full.iloc[:1], untyped
            nan_one = full.iloc[:1].copy()
            nan_one.loc[nan_one.index[0], "Date"] = np.nan
            yield nan_one, untyped

    def test_history_equals_reference(self):
        rng = np.random.default_rng(20261213)
        checked = 0
        for _ in range(40):
            for fresh, archive in self.cases(rng):
                dates = sorted(set(fresh.Date.dropna()) | set(archive.Date.dropna())) or ["2019-03-01"]
                for since in ("1990-01-01", dates[len(dates) // 2], "2099-01-01"):
                    for asof in ("1990-01-01", dates[0], dates[len(dates) // 2], dates[-1], "2099-01-01"):
                        with self.subTest(n=len(fresh), since=since, asof=asof):
                            self.assert_same(Tiers(fresh, archive), since, asof)
                            checked += 1
        self.assertGreater(checked, 3000)

    def test_multi_chunk_text_dates_from_concat(self):
        rng = np.random.default_rng(3)
        full = bars(rng, 300)
        fresh, archive = full.iloc[200:], full.iloc[:200]
        joined = pd.concat([archive, fresh], ignore_index=True)
        self.assertGreater(joined.Date.array.__arrow_array__().num_chunks, 1)  # the Arrow path sees chunked dates
        for since, asof in (("2019-01-01", full.Date.iloc[-1]), ("2019-01-01", full.Date.iloc[250]), ("2019-01-01", "2099-01-01")):
            self.assert_same(Tiers(fresh, archive), since, asof)

    def test_a_non_text_asof_or_column_takes_the_general_path(self):
        full = bars(np.random.default_rng(5), 20)
        self.assertTrue(context._ascending_through(full.Date, "2030-01-01"))
        self.assertFalse(context._ascending_through(full.Date, pd.Timestamp("2030-01-01")))
        self.assertFalse(context._ascending_through(full.Date.astype("category"), "2030-01-01"))
        for dates in (full.Date.iloc[:0].astype(float), full.Date.iloc[:1].astype("category")):
            self.assert_same(Tiers(full.iloc[:len(dates)].assign(Date=dates), pd.DataFrame(columns=COLS)), "1990-01-01", "2030-01-01")


class StopPathDatesEqualReference(unittest.TestCase):
    def test_dates_from_equals_reference(self):
        rng = np.random.default_rng(29)
        for _ in range(300):
            n = int(rng.integers(0, 50))
            days = bars(rng, n).Date
            starts = ["1990-01-01", "2099-01-01", *(days.iloc[[0, n // 2, -1]].tolist() if n else [])]
            cols = [days, days.astype(object), pd.concat([days.iloc[: n // 2], days.iloc[n // 2:]], ignore_index=True)]
            if n:
                holes = days.copy()
                holes.iloc[int(rng.integers(n))] = np.nan
                cols += [holes, holes.astype(object)]
            for col in cols:
                for start in starts:
                    with self.subTest(n=n, dtype=str(col.dtype), start=start):
                        want, want_err = outcome(ref_dates_from, col, start)
                        got, got_err = outcome(stops._dates_from, col, start)
                        self.assertEqual(got_err, want_err)
                        if want_err is None:
                            self.assertEqual(got[0].dtype, want[0].dtype)
                            self.assertEqual(got[1].dtype, want[1].dtype)
                            self.assertEqual(got[0].tolist(), want[0].tolist())
                            self.assertTrue(all(type(a) is type(b) for a, b in zip(got[0], want[0], strict=True)))
                            self.assertTrue(np.array_equal(got[1], want[1]))


class LastAtrEqualsReference(unittest.TestCase):
    def assert_same(self, df: pd.DataFrame) -> None:
        for period in (1, 5, 20):
            want, got = ref_last_atr(df, period), stops.last_atr(df, period)
            for w, g in zip(want, got, strict=True):
                self.assertIs(type(g), type(w))
                self.assertTrue(g == w or (np.isnan(w) and np.isnan(g)), (g, w))

    def test_float_frames(self):
        rng = np.random.default_rng(41)
        for _ in range(300):
            self.assert_same(series(rng, int(rng.integers(1, 400))))

    def test_float_frames_with_nan_and_zero_cells(self):
        rng = np.random.default_rng(43)
        for _ in range(200):
            df = series(rng, int(rng.integers(4, 300)), nan=("High", "Low", "Close", "AdjClose"))
            if rng.random() < 0.3:
                df.loc[int(rng.integers(len(df))), "Close"] = 0.0
            self.assert_same(df)

    def test_object_and_int_frames_take_the_pandas_route(self):
        rng = np.random.default_rng(47)
        for _ in range(100):
            raw = series(rng, int(rng.integers(1, 300)))
            self.assert_same(as_production(raw))
            ints = raw.assign(High=raw.High.round().astype("int64"), Low=raw.Low.round().astype("int64"))
            self.assert_same(ints)


if __name__ == "__main__":
    unittest.main()
