"""Market regime from the index close: daily raw regime, weekly rebalance dates, persistence (active/pending)."""

from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from app.market.store import Store
from app.market.tradingcal import Calendar

UNKNOWN_EXTRA = 9  # with the default 200-day average the first 209 observations are Unknown (slowest window + 9)
DEFAULT_WINDOWS = (50, 200, 63)  # fast SMA, slow SMA, momentum days
DEFAULT_MOMENTUM_THRESHOLD = 0.0  # regime.momentumThreshold: the momentum-days return must exceed it for BULL
HISTORY_COLS = ["date", "raw_regime", "active_regime", "pending_regime", "pending_remaining_days"]


def index_close(cfg: dict) -> pd.Series:
    """Close of regime.index from both storage tiers (fresh wins on a duplicate date), ascending by date."""
    key = cfg["regime"]["index"].lstrip("^")
    store = Store(Path(cfg["paths"]["market"]) / "indices", cutoff="")
    df = pd.concat([store.read_archive(key), store.read_fresh(key)], ignore_index=True)
    df = df.drop_duplicates("Date", keep="last").dropna(subset=["Close"]).sort_values("Date")
    if len(df) < cfg["regime"]["minRows"]:
        raise ValueError(f"index {cfg['regime']['index']} has {len(df)} rows, need at least {cfg['regime']['minRows']}")
    return pd.Series(df.Close.to_numpy(dtype=float), index=pd.to_datetime(df.Date))


def windows_of(cfg: dict) -> tuple[int, int, int]:
    """(fast SMA, slow SMA, momentum days) from the regime block; a missing key keeps its default."""
    r = cfg["regime"]
    return r.get("smaFast", DEFAULT_WINDOWS[0]), r.get("smaSlow", DEFAULT_WINDOWS[1]), r.get("momentumDays", DEFAULT_WINDOWS[2])


def shape_of(cfg: dict) -> dict:
    """Keyword arguments of raw_regimes / regime_history from the regime block (momentumThreshold, unknownExtra); a missing key keeps its default."""
    r = cfg["regime"]
    return {"momentum_threshold": r.get("momentumThreshold", DEFAULT_MOMENTUM_THRESHOLD), "unknown_extra": r.get("unknownExtra", UNKNOWN_EXTRA)}


def raw_regimes(close: pd.Series, windows: tuple[int, int, int] = DEFAULT_WINDOWS, momentum_threshold: float = DEFAULT_MOMENTUM_THRESHOLD,
                unknown_extra: int = UNKNOWN_EXTRA) -> pd.Series:
    """BULL / TREND / WEAK / BEAR for every date (Unknown for the first max(slow, momentum) + unknown_extra observations, 209 by default)."""
    fast, slow, mom = windows
    above_slow = close > close.rolling(slow).mean()
    above_fast = close > close.rolling(fast).mean()
    up = close.pct_change(mom) > momentum_threshold
    raw = np.select([above_slow & above_fast & up, above_slow, above_fast], ["BULL", "TREND", "WEAK"], "BEAR").astype(object)
    raw[:max(slow, mom) + unknown_extra] = "Unknown"
    return pd.Series(raw, index=close.index)


def rebalance_dates(index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """Last Monday-Friday date present in each ISO week (weekend special sessions are ignored)."""
    days = index[index.weekday < 5]
    iso = days.isocalendar()
    return pd.DatetimeIndex(pd.Series(days, index=days).groupby([iso.year.to_numpy(), iso.week.to_numpy()]).max().sort_values())


def live_rebalance_date(cal: Calendar, today: date) -> date | None:
    """Last Monday-Friday NSE trading day of today's ISO week, None when the week has none."""
    monday = today - timedelta(days=today.weekday())
    week = [monday + timedelta(days=n) for n in range(5)]
    return next((d for d in reversed(week) if cal.is_trading_day(d)), None)


def scheduled(day: date | str, schedule: str) -> bool:
    """Is the weekly rebalance date `day` one the portfolio is rebalanced on? weekly: every one; monthly: the last one of its month."""
    d = date.fromisoformat(day) if isinstance(day, str) else day
    return schedule == "weekly" or (d + timedelta(days=7)).month != d.month


def weekly_state(raw: pd.Series, persistence: int) -> pd.DataFrame:
    """Active / pending regime per rebalance date from the weekly raw regimes.

    BEAR activates at once; any other regime activates on its `persistence`-th consecutive week. The raw regime
    is always the pending one; the countdown is zero while it equals the active regime.
    """
    active, prev, run, rows = "Unknown", None, 0, []
    for day, r in raw.items():
        run = run + 1 if r == prev else 1
        prev = r
        if r == "BEAR" or run >= persistence:
            active = r
        left = 0 if r == active else max(0, persistence - run) * 7
        rows.append((day.date().isoformat(), r, active, r, left))
    return pd.DataFrame(rows, columns=HISTORY_COLS)


def regime_history(close: pd.Series, persistence: int, windows: tuple[int, int, int] = DEFAULT_WINDOWS, **shape) -> pd.DataFrame:
    raw = raw_regimes(close, windows, **shape)
    return weekly_state(raw[rebalance_dates(close.index)], persistence)
