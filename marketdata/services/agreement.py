"""The agreement check: do two sources give the same bars for the same stock-days? Used by the daily sample check and by verify.

Pure pandas; it only compares and never returns rows for storage.
"""

import math
from dataclasses import dataclass

import numpy as np
import pandas as pd

PRICE_COLS = ("open", "high", "low", "close")
KEY = ["symbol", "date"]
MISMATCH_COLS = ("symbol", "date", "column", "a", "b", "rel_diff")


@dataclass(frozen=True, eq=False)
class AgreementReport:
    """matched: stock-days in both frames; agreeing: those where every compared column agrees; share: agreeing / matched (NaN when
    nothing matched); mismatches: one row per disagreeing value (MISMATCH_COLS)."""

    matched: int
    agreeing: int
    share: float
    mismatches: pd.DataFrame


def _rel_diff(a: pd.Series, b: pd.Series) -> np.ndarray:
    """|a - b| over the larger of |a| and |b| (so the check is symmetric); 0 where both are 0 or both are null, inf where one is null."""
    x, y = a.to_numpy(np.float64), b.to_numpy(np.float64)
    scale = np.maximum(np.abs(x), np.abs(y))
    with np.errstate(invalid="ignore", divide="ignore"):
        diff = np.where(scale > 0, np.abs(x - y) / scale, 0.0)
    both_null, one_null = np.isnan(x) & np.isnan(y), np.isnan(x) ^ np.isnan(y)
    return np.where(both_null, 0.0, np.where(one_null, np.inf, diff))


def compare(a: pd.DataFrame, b: pd.DataFrame, price_tol: float = 0.005, volume_tol: float = 0.05) -> AgreementReport:
    """Compare the stock-days (symbol, date) present in both a and b: open, high, low and close within price_tol, volume within
    volume_tol. The relative difference is symmetric, |a - b| / max(|a|, |b|), so compare(a, b) and compare(b, a) agree. Only columns
    present in both frames are compared. A (symbol, date) repeated on one side is compared once, keeping its first row."""
    tols = dict.fromkeys(PRICE_COLS, price_tol) | {"volume": volume_tol}
    cols = [c for c in tols if c in a.columns and c in b.columns]
    a, b = a.drop_duplicates(KEY), b.drop_duplicates(KEY)
    both = a[KEY + cols].merge(b[KEY + cols], on=KEY, suffixes=("_a", "_b"))
    bad = []
    for col in cols:
        x, y = pd.to_numeric(both[f"{col}_a"]), pd.to_numeric(both[f"{col}_b"])
        diff = _rel_diff(x, y)
        hit = diff > tols[col]
        bad.append(pd.DataFrame({"symbol": both.symbol[hit], "date": both.date[hit], "column": col, "a": x[hit], "b": y[hit], "rel_diff": diff[hit]}))
    mismatches = pd.concat(bad, ignore_index=True) if bad else pd.DataFrame(columns=list(MISMATCH_COLS))
    matched = len(both)
    agreeing = matched - len(mismatches[KEY].drop_duplicates())
    return AgreementReport(matched, agreeing, agreeing / matched if matched else math.nan, mismatches[list(MISMATCH_COLS)])
