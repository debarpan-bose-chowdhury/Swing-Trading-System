"""Shared fixtures: make_store (a temp market data store written through marketdata, for every stage that reads prices), the price
row builders it takes, and status_sessions (which status() reads ran inside a reading() session)."""

import tempfile
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from app.adapters.market import COLS, INDEX_NAMES
from marketdata.api import MarketData
from marketdata.config import load_config
from marketdata.core.models import BAR_COLS, Action, Instrument
from marketdata.storage.duckdb_store import Store as MarketStore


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
