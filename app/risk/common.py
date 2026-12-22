"""Shared helpers of the live stage and the strategy: status file, price history, state files, the Context and Account. The
configs are elsewhere: a strategy's in app.strategy.configs, the live stage's (app/config/live.json) in app.live.common."""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

import pandas as pd
import pyarrow.compute as pc

from app import fileio
from app.shared import market
from app.shared.clock import iso
from app.shared.files import read_json_or_none, safe_path, write_csv

SESSION_FINAL = "20:00"  # a session is final after this IST time (the market data store's final cut-off)
RETRY_MINUTES = 60
# Defaults of the exposed numbers (Parameter Exposure S1): a missing config key falls back to the value that used to be hardcoded.
CARRY_OVER_DAYS = 7  # shadow.carryOverDays: a signal whose Open was missing is retried for this long
TRADING_DAYS_PER_YEAR = 252  # evaluator.tradingDaysPerYear
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
TABLES = {  # state/*.csv layouts (all strings on disk): name -> (file, columns)
    "positions": ("positions.csv", ["ticker", "bucket", "track_start", "track_source", "last_seen"]),
    "cooldown": ("cooldown.csv", ["ticker", "trigger_date", "release_after"]),
    "deferred": ("deferred_drops.csv", ["ticker", "drop_date", "anniversary", "entry_date"]),
}


def write_json(path: Path, obj) -> None:
    fileio.write_text_atomic(safe_path(path), json.dumps(obj, indent=2))


def is_date(v) -> bool:
    try:
        date.fromisoformat(str(v))
        return True
    except ValueError:
        return False


# --- run lock, status, logging -----------------------------------------------------------------------------------
def risk_dir(cfg: dict) -> Path:
    return Path(cfg["paths"]["risk"])


@dataclass
class Report:
    """What one run did; its `block` becomes this stage's entry in risk_status.json and the digest email."""

    stage: str
    block: dict = field(default_factory=dict)
    lines: list = field(default_factory=list)  # digest lines
    keep: tuple = ()  # block keys carried over from the previous status when this run did not set them (lastGoodAsOf)
    partial: bool = False
    error: str | None = None
    quiet: bool = False  # nothing to persist or send

    def status(self) -> str:
        return "failed" if self.error else "partial" if self.partial else "ok"

    def digest(self, now: datetime) -> tuple[str, str]:
        lines = [f"Run date: {iso(now.date())}", *self.lines]
        if self.error:
            lines.append(f"FATAL: {self.error}")
        return f"[Risk] {self.stage} {self.status().upper()} {iso(now.date())}", "\n".join(lines)


def write_status(cfg: dict, report: Report, now: datetime) -> None:
    path = risk_dir(cfg) / "risk_status.json"
    data = read_json_or_none(path) or {}
    block = {"status": report.status(), "runDate": iso(now.date()), "finishedAt": now.isoformat(timespec="seconds"), **report.block}
    for k in report.keep:
        block.setdefault(k, data.get(report.stage, {}).get(k))
    data[report.stage] = block
    write_json(path, data)


# --- dates and trading days --------------------------------------------------------------------------------------
def next_trading_day(cal: market.Calendar, day: date) -> date:
    day += timedelta(days=1)
    while not cal.is_trading_day(day):
        day += timedelta(days=1)
    return day


def add_trading_days(cal: market.Calendar, day: date, n: int) -> date:
    for _ in range(n):
        day = next_trading_day(cal, day)
    return day


def trading_days_between(cal: market.Calendar, a: str, b: str) -> int:
    """Trading days in (a, b]."""
    return len(cal.days(date.fromisoformat(a) + timedelta(days=1), date.fromisoformat(b))) if a < b else 0


# --- tables and price history ------------------------------------------------------------------------------------
def read_table(path: Path, cols: list[str]) -> pd.DataFrame:
    if not path.exists():
        return pd.DataFrame(columns=cols, dtype=str)
    df = pd.read_csv(path, dtype=str, keep_default_na=False)
    return df.reindex(columns=cols, fill_value="")


class Tiers(Protocol):
    """Price rows in COLS in two tiers, as the backtest's point-in-time store keeps them."""

    def read_fresh(self, ticker: str) -> pd.DataFrame: ...
    def read_archive(self, ticker: str) -> pd.DataFrame: ...


def history(store: Tiers, ticker: str, since: str, asof: str) -> pd.DataFrame:
    """Rows from both tiers up to asof (archive read only when the fresh tier starts after `since`): Context's reader for a
    two-tier store. The live run reads the market data store with app.shared.market.history instead."""
    df = store.read_fresh(ticker)
    if df.empty or df.Date.min() > since:
        df = pd.concat([store.read_archive(ticker), df], ignore_index=True)
    if not _ascending_through(df.Date, asof):  # else the filter, drop_duplicates and sort_values keep every row in place
        df = df[df.Date <= asof].drop_duplicates("Date", keep="last").sort_values("Date")
    return df.reset_index(drop=True)


def _ascending_through(dates: pd.Series, asof: str) -> bool:
    """Whether the dates are text without a missing one, strictly ascending, and none is after asof (text too)."""
    if not isinstance(asof, str) or not (dates.dtype == object or isinstance(dates.dtype, pd.StringDtype)):
        return False  # e.g. a numeric or categorical column, which the general path may refuse
    if len(dates) < 2:
        return not len(dates) or (isinstance(dates.iloc[0], str) and dates.iloc[0] <= asof)
    if isinstance(dates.dtype, pd.StringDtype) and dates.dtype.storage == "pyarrow":  # compared in Arrow, without a Python object per row
        a = dates.array.__arrow_array__()
        return a.null_count == 0 and bool(pc.all(pc.greater(a[1:], a[:-1])).as_py()) and bool(pc.less_equal(a[-1], asof).as_py())
    v = dates.to_numpy()
    try:
        return isinstance(v[0], str) and bool((v[1:] > v[:-1]).all()) and v[-1] <= asof
    except TypeError:  # a missing date (NaN, None) or one that is not text: the general path decides
        return False


def no_limits() -> None:
    """No risk manager's limits (a run without one wired in): a strategy sizes uncapped and with no minimum."""
    return None


@dataclass
class Context:
    """Everything one Run knows about the world at asOf (shared by the actual and the shadow portfolio)."""

    cfg: dict
    asof: str
    cal: market.Calendar
    store: Any  # read by reader: the market data store (live) or a two-tier store (the backtest)
    log: logging.Logger
    buckets_of: dict  # bucket -> symbols of the live cap buckets on asOf
    last_good: str | None = None
    rebalance: bool = False  # asOf is the last Monday-Friday trading day of its ISO week
    targets: dict | None = None  # the rebalance-day target file, when it applies
    regime: dict = field(default_factory=lambda: {"raw": "Unknown", "active": "Unknown"})
    surv: dict | None = None
    warnings: list = field(default_factory=list)
    cache: dict = field(default_factory=dict)
    reader: Callable[[Any, str, str, str], pd.DataFrame] = history  # (store, ticker, since, asof) -> rows in COLS
    record: Any = None  # the live portfolio record (portfolio.api.Portfolio), read-only; None before its first sync
    limits: Callable[[], Any] = no_limits  # the risk manager's room: View.limits (app.strategy.base.LimitsLike) or no_limits

    def warn(self, text: str) -> None:
        if text not in self.warnings:
            self.warnings.append(text)

    def hist(self, ticker: str, since: str | None = None) -> pd.DataFrame:
        since = since or iso(date.fromisoformat(self.asof) - timedelta(days=120))
        got = self.cache.get(ticker)
        if got is None or got[0] > since:
            got = self.cache[ticker] = (since, self.reader(self.store, ticker, since, self.asof))
        return got[1]

    def bucket(self, ticker: str, stored: str | None) -> str:
        """The live cap bucket holding the ticker on asOf, else the stored bucket, else the fallback (with a warning)."""
        for b in self.cfg["buckets"]:
            if ticker in self.buckets_of.get(b, ()):
                return b
        if stored:
            return stored
        self.warn(f"BUCKET_FALLBACK:{ticker}")
        return self.cfg["stops"]["bucketFallback"]


@dataclass
class Account:
    """The actual or the shadow strategy account: where the risk run keeps its state, and the book and cash it reads from the
    portfolio record (the strategy part) for the day."""

    name: str
    state: Path
    navs: pd.DataFrame  # its NAV history up to the day (the record's Valued events)
    signals: Path
    book: pd.DataFrame
    cash: float


def load_state(folder: Path) -> dict:
    """The strategy's state tables (the drawdown ladder's state is gone: the risk manager replays its cap from the NAV history)."""
    return {name: read_table(folder / file, cols) for name, (file, cols) in TABLES.items()}


def save_state(folder: Path, st: dict) -> None:
    for name, (file, _) in TABLES.items():
        write_csv(st[name], folder / file)
