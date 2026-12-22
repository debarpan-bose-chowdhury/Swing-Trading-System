"""Shared helpers for the Risk Manager stages: config, lock, status file, logging, run_stage, price history, state files."""

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any, Protocol

import pandas as pd
import pyarrow.compute as pc

from app import fileio, stage
from app.cli import Gate
from app.shared import market
from app.shared.clock import iso
from app.shared.files import read_json_or_none, run_lock, safe_path, write_csv
from app.strategy.values import merge_part

CONFIG_PATH = "app/config/risk.json"
REGIMES = ("BULL", "TREND", "WEAK", "BEAR", "Unknown")
SESSION_FINAL = "20:00"  # a session is final after this IST time (the market data store's final cut-off)
RETRY_MINUTES = 60
# Defaults of the exposed numbers (Parameter Exposure S1): a missing config key falls back to the value that used to be hardcoded.
NO_TRADE_FLOOR_PCT = 0.025  # sizing.noTradeBand.floorPct: the no-trade band never goes below this share of NAV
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


# --- config ------------------------------------------------------------------------------------------------------
def _num(v, lo: float = 0, hi: float | None = None, open_lo: bool = False) -> bool:
    ok = isinstance(v, (int, float)) and not isinstance(v, bool)
    return ok and (v > lo if open_lo else v >= lo) and (hi is None or v <= hi)


def _int(v, minimum: int) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= minimum


def load_config(stage: str = "run", values: dict | None = None) -> dict:
    """risk.json with the risk part of a strategy's values file inserted (app.strategy.values.merge_part: a key in both raises),
    validated for the stage."""
    cfg = fileio.read_json(safe_path(CONFIG_PATH))
    if values:
        cfg = merge_part(cfg, values, "risk")
    cfg["paths"] = {k: str(safe_path(v)) for k, v in cfg["paths"].items()}
    validate(cfg, stage)
    return cfg


def validate(cfg: dict, stage: str) -> None:
    """Config rules from the TDD ("Validation at load"). Raises ValueError naming the first violation. The account's limits (name
    caps, cash buffer, minimum orders, heat, drawdown, liquidity, surveillance rules) are account.json's, checked by risk.core.account.

    Adds cfg["buckets"] (cap buckets, highest first) and cfg["costs"] (the Analyst's cost model, read-only).
    """
    meta = fileio.read_json(cfg["paths"]["metadataConfig"])
    analyst = fileio.read_json(cfg["paths"]["analystConfig"])
    cfg["buckets"], cfg["costs"] = [b["name"] for b in meta["filter"]["capBuckets"]], analyst["costs"]
    cfg["rebalanceSchedule"] = analyst["rebalance"]["schedule"]
    buckets = cfg["buckets"]
    if stage == "run" and cfg["placeholders"]:
        raise ValueError("risk.json still has placeholders: true; replace the example values and set it to false")
    sz = cfg["sizing"]
    pcts = [sz["riskPerPositionPct"], sz["noTradeBand"]["relative"], sz["noTradeBand"]["absolutePct"]]
    if not all(_num(p, 0, 1, open_lo=True) for p in pcts):
        raise ValueError("sizing: riskPerPositionPct and noTradeBand percentages must be in (0, 1]")
    if not _num(sz["noTradeBand"].get("floorPct", NO_TRADE_FLOOR_PCT), 0, 1):
        raise ValueError("sizing.noTradeBand.floorPct must be in [0, 1]")
    st = cfg["stops"]
    if not (_int(st["atrPeriod"], 2) and _num(st["atrMultiplier"], 0, open_lo=True) and st["bucketFallback"] in buckets):
        raise ValueError("stops: atrPeriod an integer of 2 or more, atrMultiplier > 0, bucketFallback a bucket name")
    if st["atrMethod"] != "sma" or st["priceBasis"] != "AdjClose":
        raise ValueError("stops.atrMethod and stops.priceBasis: only sma and AdjClose are implemented (changing them has no effect)")
    if set(st["clampPct"]) != set(buckets) or not all(0 < lo < hi < 1 for lo, hi in st["clampPct"].values()):
        raise ValueError("stops.clampPct needs one [lo, hi] per bucket with 0 < lo < hi < 1")
    caps = cfg["exposure"]["regimeCap"]
    if not set(caps) <= set(REGIMES) or not all(_num(v, 0, 1) for v in caps.values()):
        raise ValueError(f"exposure.regimeCap: only {REGIMES} with values in [0, 1]")
    sv = cfg["surveillance"]
    if not (_int(sv["maxRetries"], 0) and isinstance(sv["backoffSeconds"], list) and all(_num(v) for v in sv["backoffSeconds"])):
        raise ValueError("surveillance: maxRetries an integer >= 0 and backoffSeconds a list of numbers >= 0 (the list fetch's retries)")
    tax = cfg["tax"]
    if not (all(_num(v) for k, v in tax["rates"].items() if k != "asOf") and _int(tax["deferral"]["windowDays"], 1) and _int(tax["deferral"]["trendDays"], 1)):
        raise ValueError("tax: rates must be numbers of 0 or more and deferral.windowDays and trendDays integers of 1 or more")
    g = cfg["gate"]
    m = re.fullmatch(r"(\w{3}) \d{2}:\d{2}", g["targetsWaitUntil"])
    if not (_num(g["maxMissingShare"], 0, 1) and _int(g["maxLedgerLagTradingDays"], 0) and m and m.group(1) in WEEKDAYS
            and re.fullmatch(r"\d{2}:\d{2}", g["retryUntil"])):
        raise ValueError("gate: maxMissingShare in [0, 1], maxLedgerLagTradingDays integer, targetsWaitUntil like 'Sun 22:00', retryUntil like '08:00'")
    ev = cfg["evaluator"]
    if not (_int(ev.get("tradingDaysPerYear", TRADING_DAYS_PER_YEAR), 1) and _int(cfg["shadow"].get("carryOverDays", CARRY_OVER_DAYS), 0)):
        raise ValueError("evaluator.tradingDaysPerYear >= 1 and shadow.carryOverDays >= 0 must be integers")
    if ev["benchmark"] not in market.INDEX_NAMES or not _num(ev["riskFreeRatePct"]):
        raise ValueError(f"evaluator.benchmark must be one of {sorted(market.INDEX_NAMES)} and riskFreeRatePct a number of 0 or more")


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


def _call(run, cfg: dict, now: datetime, log: logging.Logger, report: Report, args) -> None:
    """Run a risk stage; a read the market data update held past lock.readerWaitSeconds is a gate (exit 3), retried like data not
    ready yet. No market data store (market.NoStore) is a failure whose console line is its message."""
    with market.busy_as(Gate):
        run(cfg, now, log, report, args)


COMPONENT = stage.Component(
    "risk", load_config=load_config, config_file=lambda: str(safe_path(CONFIG_PATH)), logs=lambda cfg: Path(cfg["paths"]["logs"]),
    call=_call, check=lambda cfg: market.check_config(), lock=lambda cfg: run_lock(cfg, "risk"), report=Report,
    finish=write_status, force=True)
run_stage = partial(stage.run_stage, COMPONENT)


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


def iso_week(d: str) -> str:
    y, w, _ = date.fromisoformat(d).isocalendar()
    return f"{y}-W{w:02d}"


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
