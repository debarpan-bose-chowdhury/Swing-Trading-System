"""The market regime from an index's closes: a raw regime every day (BULL, TREND, WEAK or BEAR, Unknown until the slowest window
has filled) and its weekly persistence. BEAR becomes active at once; any other regime after `persistence` weeks in a row. A week's row
is dated on the index's last Monday to Friday close of that ISO week and exists once that week's last session has closed."""

from datetime import date

import numpy as np
import pandas as pd

UNKNOWN = "Unknown"
START = (UNKNOWN, None, 0)  # the weekly state before the first week: (active regime, previous raw regime, weeks it has run)
COLUMNS = ("date", "raw", "active", "pending", "pending_days")


def raw_regimes(close: pd.Series, fast: int, slow: int, momentum_days: int, threshold: float, unknown_extra: int) -> pd.Series:
    """BULL (above both averages and rising over momentum_days), TREND (above the slow one), WEAK (above the fast one) or BEAR, for
    every close; Unknown for the first max(slow, momentum_days) + unknown_extra closes."""
    above_slow = close > close.rolling(slow).mean()
    above_fast = close > close.rolling(fast).mean()
    up = close.pct_change(momentum_days) > threshold
    raw = np.select([above_slow & above_fast & up, above_slow, above_fast], ["BULL", "TREND", "WEAK"], "BEAR").astype(object)
    raw[:max(slow, momentum_days) + unknown_extra] = UNKNOWN
    return pd.Series(raw, index=close.index)


def week_ends(index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """The last Monday to Friday date of each ISO week in the index (a weekend special session is ignored)."""
    days = index[index.weekday < 5]
    iso = days.isocalendar()
    return pd.DatetimeIndex(pd.Series(days, index=days).groupby([iso.year.to_numpy(), iso.week.to_numpy()]).max().sort_values())


def weekly_rows(raw: pd.Series, persistence: int, state: tuple = START) -> list[tuple]:
    """One row (COLUMNS) per weekly raw regime: the active regime and, while the raw one differs, the days left before it would
    take over."""
    active, prev, run = state
    rows = []
    for day, r in raw.items():
        run = run + 1 if r == prev else 1
        prev = r
        if r == "BEAR" or run >= persistence:
            active = r
        left = 0 if r == active else max(0, persistence - run) * 7
        rows.append((day.date().isoformat(), r, active, r, left))
    return rows


def rows_as_of(close: pd.Series, day: str, final: bool, persistence: int, windows: tuple[int, int, int], threshold: float,
               unknown_extra: int) -> list[tuple]:
    """The weekly rows known after `day`'s close. close: the index's closes up to the day (a DatetimeIndex). final: the day ends
    its week (the calendar's last Monday to Friday session of the week, or a weekend); before that, this week's row is not written."""
    if not len(close):
        return []
    raw = raw_regimes(close, *windows, threshold, unknown_extra)
    rows = weekly_rows(raw[week_ends(close.index)], persistence)
    if not final and rows and date.fromisoformat(rows[-1][0]).isocalendar()[:2] == date.fromisoformat(day).isocalendar()[:2]:
        rows = rows[:-1]
    return rows
