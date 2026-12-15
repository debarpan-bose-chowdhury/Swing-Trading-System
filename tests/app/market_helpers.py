"""Shared fixtures: make_store (a temp market data store written through marketdata, for every stage that reads prices), and the old
market pipeline's fake Yahoo, config and data builders (its tests go with app/market)."""

import json
import logging
import os
import tempfile
import unittest
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from app.market import registry
from app.market.common import COLS
from app.market.fetcher import EXTRA, Fetcher
from app.market.store import Store
from app.shared.clock import IST
from app.shared.market import INDEX_NAMES
from app.shared.runs import Report
from marketdata.api import MarketData
from marketdata.config import load_config
from marketdata.core.models import BAR_COLS, Action, Instrument
from marketdata.storage.duckdb_store import Store as MarketStore

LOG = logging.getLogger("test.market")
NOW = datetime(2026, 9, 29, 21, 14, tzinfo=IST)  # Tuesday, after the 20:00 session cut-off
TODAY = "2026-09-29"
CUTOFF = "2025-09-29"


def weekdays(start: str, end: str) -> list[str]:
    d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
    return [(d0 + timedelta(n)).isoformat() for n in range((d1 - d0).days + 1) if (d0 + timedelta(n)).weekday() < 5]


def bars(ticker: str, days: list[str], close: float = 100.0, **cols) -> pd.DataFrame:
    df = pd.DataFrame(
        {"Ticker": ticker, "Date": days, "Open": close, "High": close + 1, "Low": close - 1, "Close": close,
         "AdjClose": close, "Volume": 1000, "Dividends": 0.0, "Splits": 0.0}
    )
    for k, v in cols.items():
        df[k] = v
    return df


LISTED = "2000-01-01"  # every stock make_store writes is listed then (the old bucket files' InceptionDate)


def make_store(tmp_path: Path, frames, *, holidays: Iterable[str] = (), special: Iterable[str] = (), caps: pd.DataFrame | None = None,
               lists: pd.DataFrame | None = None, actions: Iterable[Action] = (), gaps: Iterable[str] = (),
               running: datetime | None = None) -> MarketData:  # fmt: skip
    """A temp DuckDB store written through marketdata, opened read-only, as a backfill and the daily updates would leave it.

    frames: price rows in today's COLS (a frame or a list of them); a Ticker that is an app index key (^NSEI) is that index, any other
    a stock. They are stored as raw prices (AdjClose is not stored: the store adjusts on read from actions). holidays, special: the
    calendar's. caps: symbol, date, market_cap. lists: surveillance rows date, list, symbol, stage. actions: first seen on their
    ex-date. gaps: days whose surveillance list could not be recovered. running: an update still writing (run 2, marked running as
    Store.start_run leaves it, its last write at this time); None: none. Every stock named anywhere is an instrument listed 2000-01-01.
    The backfill mark and config historyStart are the first stock bar's day and config indices the indices written, so status is ok
    when the stock bars leave no session out."""
    frames = [frames] if isinstance(frames, pd.DataFrame) else list(frames)
    rows = pd.concat([f[COLS] for f in frames], ignore_index=True) if frames else pd.DataFrame(columns=COLS)
    rows = rows.astype({"Ticker": str, "Date": str})
    index = rows.Ticker.isin(INDEX_NAMES)
    stocks = sorted({*rows.Ticker[~index], *(caps.symbol if caps is not None else ()), *(lists.symbol if lists is not None else ()),
                     *(a.symbol for a in actions)})  # fmt: skip
    first = rows.Date[~index].min() if (~index).any() else rows.Date.min()
    home = Path(tempfile.mkdtemp(prefix="marketdata-", dir=tmp_path))
    store = MarketStore.open(home, read_only=False)
    try:
        with store.hold(), store.write(None, 1) as w:
            w.set_calendar({**dict.fromkeys(holidays, "holiday"), **dict.fromkeys(special, "special")})
            w.upsert_instruments([Instrument(symbol=s, kind="equity", listed=LISTED) for s in stocks])
            w.upsert_instruments([Instrument(symbol=INDEX_NAMES[k], kind="index") for k in sorted(set(rows.Ticker[index]))])
            w.upsert_bars(_bars(rows[~index].assign(Ticker=rows.Ticker[~index])), "test")
            w.upsert_bars(_bars(rows[index].assign(Ticker=rows.Ticker[index].map(INDEX_NAMES))), "test", kind="index")
            for a in actions:
                w.upsert_actions([a], a.ex_date)
            if caps is not None:
                w.upsert_caps(caps[["symbol", "date", "market_cap"]], "test")
            if lists is not None:
                w.upsert_surveillance(lists[["date", "list", "symbol", "stage"]], "test")
            for day in gaps:
                w.log_issue("gap", f"surveillance: the list for {day} can't be recovered", date=day, source="test")
            if isinstance(first, str):
                w.set_mark("backfillFrom", first)
        store.finish_run(1, "ok")
    finally:
        store.close()
    if running is not None:
        store = MarketStore.open(home, read_only=False, now=lambda: running)
        try:
            store.start_run(2)
        finally:
            store.close()
    cfg = load_config(env={})
    cfg["historyStart"] = first if isinstance(first, str) else cfg["historyStart"]
    cfg["indices"] = sorted(INDEX_NAMES[k] for k in set(rows.Ticker[index]))
    return MarketData.open(home, cfg)


@contextmanager
def status_sessions(md: MarketData) -> Iterator[list[bool]]:
    """While the block runs, each status() call on md (or a view of it) appends whether a reading() session was open around it: a gate
    that reads the status must read it in the snapshot of the reads it guards (review 2 I-B)."""
    cls, depth, seen = type(md), [0], []
    reading, status = cls.reading, cls.status

    @contextmanager
    def counted(self):
        with reading(self):
            depth[0] += 1
            try:
                yield self
            finally:
                depth[0] -= 1

    def watched(self, *args, **kw):
        seen.append(depth[0] > 0)
        return status(self, *args, **kw)

    with patch.object(cls, "reading", counted), patch.object(cls, "status", watched):
        yield seen


def _bars(df: pd.DataFrame) -> pd.DataFrame:
    """COLS rows as the store's BAR_COLS: prev_close the previous row's close, value close x volume."""
    df = df.sort_values(["Ticker", "Date"], kind="stable")
    close = df.Close.astype(float)
    return pd.DataFrame({"symbol": df.Ticker, "date": df.Date, "open": df.Open.astype(float), "high": df.High.astype(float),
                         "low": df.Low.astype(float), "close": close, "prev_close": close.groupby(df.Ticker).shift(),
                         "volume": df.Volume.astype("int64"), "value": close * df.Volume, "open_interest": np.nan})[list(BAR_COLS)]  # fmt: skip


class Yahoo:
    """Stand-in for Fetcher._yf. data: yahoo symbol -> long frame. script: per-call Exception / DataFrame / None."""

    def __init__(self, data: dict | None = None):
        self.data, self.script, self.calls = data or {}, [], []

    def __call__(self, fx, symbols, **kw):
        self.calls.append((list(symbols), kw))
        step = self.script.pop(0) if self.script else None
        if isinstance(step, Exception):
            raise step
        if isinstance(step, pd.DataFrame):
            return step
        frames = [self.data[s] for s in symbols if s in self.data] or [pd.DataFrame(columns=COLS + EXTRA)]
        df = pd.concat(frames, ignore_index=True)
        if "start" in kw:
            df = df[(df.Date >= kw["start"]) & (df.Date < kw["end"])]
        return df.reset_index(drop=True)

    def symbols(self) -> list[str]:
        return [s for call, _ in self.calls for s in call]


def make_cfg(root: Path) -> dict:
    return {
        "paths": {
            "market": "market", "upstreamStorage": "storage", "upstreamHealth": "health.json",
            "logs": "logs", "calendar": "cal.json", "indices": "indices.json",
        },
        "fetch": {"batchSize": 2, "batchGapSeconds": 0, "hourlyRequestBudget": 2000, "blockPauseMinutes": 60,
                  "maxBlockPausesPerRun": 3, "maxRetries": 3, "backoffSeconds": [2, 4, 8], "nullRefetchPasses": 2,
                  "sessionFinalAfterIST": "20:00"},
        "validator": {"rejectShareRollback": 0.20},
        "updator": {"lookbackDays": 30, "deadTickerNoDataDays": 5, "dailyRunTime": "21:00"},
        "archiver": {"cutoffDays": 365, "cron": "0 22 2 1,4,7,10 *", "parquet": {"compression": "zstd"}},
        "lock": {"staleAfterHours": 6},
        "mail": {"smtpHost": "smtp.test", "smtpPort": 587, "sender": "a@test", "recipients": ["b@test"]},
    }


class Env(unittest.TestCase):
    """Temp dirs, calendar/indices files, no real sleeping, and a scriptable fake Yahoo."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        previous = os.getcwd()
        os.chdir(self.root)  # config paths are relative to the working directory, like /app in the container
        self.addCleanup(os.chdir, previous)
        self.cfg = make_cfg(self.root)
        self.market = Path(self.cfg["paths"]["market"])
        self.set_calendar()
        self.set_indices([])
        self.sleeps: list[float] = []
        patcher = patch("app.market.fetcher.time.sleep", side_effect=self.sleeps.append)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.yahoo = Yahoo()
        patcher = patch.object(Fetcher, "_yf", autospec=True, side_effect=self.yahoo)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.report = Report("test")
        self.store = Store(self.market, CUTOFF)
        self.idx_store = Store(self.market / "indices", CUTOFF)

    def set_calendar(self, holidays=(), special=()) -> None:
        Path(self.cfg["paths"]["calendar"]).write_text(json.dumps({"holidays": list(holidays), "specialSessions": list(special)}))

    def set_indices(self, indices: list[str]) -> None:
        Path(self.cfg["paths"]["indices"]).write_text(json.dumps({"indices": indices}))

    def write_upstream(self, symbols: list[str], day: str = TODAY, healthy: bool = True, checked: str | None = None) -> None:
        storage = Path(self.cfg["paths"]["upstreamStorage"])
        storage.mkdir(parents=True, exist_ok=True)
        pd.DataFrame({"Symbol": symbols, "MarketCap": 1, "InceptionDate": "2000-01-01"}).to_csv(storage / f"LargeCap_{day}.csv", index=False)
        Path(self.cfg["paths"]["upstreamHealth"]).write_text(json.dumps(
            {"status": "healthy" if healthy else "unhealthy", "checkedAt": checked or f"{TODAY}T19:45:00+05:30", "missing": []}))

    def set_registry(self, symbols: list[str], **overrides) -> None:
        reg = registry.load(self.market / "registry.csv")
        registry.refresh(reg, dict.fromkeys(symbols, "2026-09-01"))
        for col, val in overrides.items():
            reg[col] = val
        registry.save(reg, self.market / "registry.csv")

    def registry(self) -> pd.DataFrame:
        return registry.load(self.market / "registry.csv")

    def stored(self, ticker: str, days: list[str], close: float = 100.0, store: Store | None = None, **cols) -> None:
        (store or self.store).upsert(ticker.lstrip("^"), bars(ticker, days, close, **cols))

    def yahoo_has(self, symbol: str, days: list[str], close: float = 100.0, **cols) -> pd.DataFrame:
        self.yahoo.data[symbol] = bars(symbol, days, close, **cols)
        return self.yahoo.data[symbol]

    def fetcher(self) -> Fetcher:
        return Fetcher(self.cfg, LOG)
