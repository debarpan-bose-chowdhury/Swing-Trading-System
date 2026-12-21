"""The strategy's NAV history file (nav_actual.csv, nav_shadow.csv) and the NAV and index rule (from the portfolio core). Cash and
external flows come from the portfolio record (app.shared.record)."""

from pathlib import Path

import pandas as pd

from app.risk.common import read_table
from app.shared.files import write_csv
from portfolio.core.valuation import JUMP, nav_row  # noqa: F401 - re-exported: the NAV and index rule lives in the portfolio core

NAV_COLS = ["date", "positions_value", "cash", "nav", "flow", "twr_index", "bench_close", "active_regime", "rung"]


def read_nav(path: Path) -> pd.DataFrame:
    df = read_table(path, NAV_COLS)
    for c in NAV_COLS[1:6] + ["bench_close"]:
        df[c] = pd.to_numeric(df[c])
    df["rung"] = pd.to_numeric(df.rung)
    return df


def upsert_nav(path: Path, row: dict) -> None:
    """Add or replace the row of row['date'] (a rerun never duplicates)."""
    df = read_table(path, NAV_COLS)
    df = df[df.date != row["date"]]
    out = pd.concat([df, pd.DataFrame([row], columns=NAV_COLS).astype(str)], ignore_index=True).sort_values("date")
    write_csv(out, path)
