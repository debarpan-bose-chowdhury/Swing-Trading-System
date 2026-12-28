"""The app's way into the market data store (marketdata's read API): one MarketData a process, a ticker's or an index's rows in today's
COLS, the live cap buckets (their rules are market data's), the calendar, and whether the store holds a session yet and no update is writing it. Prices are the
store's: Close split-adjusted, AdjClose split- and dividend-adjusted, both as known on the asked day.

Two errors reach the stages: Busy (marketdata's: the update held the store past lock.readerWaitSeconds), which a stage treats as a
gate (busy_as), and NoStore (no store yet), which no retry fixes."""

import functools
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime

import pandas as pd

from marketdata.api import COMPAT_COLS, MarketData, live_bucket_names, load_config, session_span
from marketdata.api import Busy as Busy
from marketdata.api import Calendar as Calendar
from marketdata.api import rebalance_dates as rebalance_dates

COLS = list(COMPAT_COLS)  # today's price row columns: Ticker, Date, Open, High, Low, Close, AdjClose, Volume
INDEX_NAMES = {"^NSEI": "NIFTY 50", "^NSEBANK": "NIFTY BANK", "^BSESN": "SENSEX"}  # an app config's index key -> the store's name
BUSY = "the market data update is still writing the store"  # a read the update held past lock.readerWaitSeconds


class NoStore(Exception):
    """No market data store yet: the message names its path and the backfill that makes it."""


@functools.cache
def open_market() -> MarketData:
    """The process's MarketData (MARKETDATA_HOME, else marketdata's config), read-only. It holds no connection between calls. No store
    there raises NoStore."""
    cfg = load_config()
    try:
        return MarketData.open(cfg=cfg)
    except FileNotFoundError as e:  # with the config loaded, only the store file can be missing
        raise NoStore(str(e)) from None


@contextmanager
def busy_as(gate: type[Exception]) -> Iterator[None]:
    """Raise gate(BUSY) for a read the update held past lock.readerWaitSeconds: the stage retries it like data not ready yet."""
    try:
        yield
    except Busy:
        raise gate(BUSY) from None


def check_config() -> dict:
    """marketdata's config, loaded (a stage's --check: no store is opened)."""
    return load_config()


def calendar(md: MarketData) -> Calendar:
    """The trading calendar the store holds."""
    return md.calendar()


def history(md: MarketData, ticker: str, since: str | None, asof: str) -> pd.DataFrame:
    """One ticker's rows in COLS from since (None: its first) through asof, ascending by Date, adjusted as known on asof."""
    return md.as_of(asof).frame_compat(ticker, since)


def index_history(md: MarketData, key: str, since: str | None = None, asof: str | None = None) -> pd.DataFrame:
    """One index's rows in COLS (AdjClose = Close; Ticker = key) from since through asof (None: open). key: an app config key such as
    ^NSEI, or the store's name."""
    view = md if asof is None else md.as_of(asof)
    df = view.index(INDEX_NAMES.get(key, key), since)
    return pd.DataFrame({"Ticker": key, "Date": df.date, "Open": df.open, "High": df.high, "Low": df.low, "Close": df.close,
                         "AdjClose": df.close, "Volume": df.volume.astype("int64")})[COLS]  # fmt: skip


def tri(md: MarketData, name: str, asof: str) -> pd.Series:
    """A total return index's values by ISO date, through asof (the store's name, e.g. NIFTY 50); empty when the store holds none."""
    df = md.tri(name, None, asof)
    return pd.Series(df.value.to_numpy(float), index=df.date.astype(str).to_numpy(), dtype=float)


def bucket_symbols(md: MarketData, asof: str) -> dict[str, list[str]]:
    """bucket -> symbols of the live cap buckets on asof (market data's liveBuckets rules), from the newest market-cap snapshot on or
    before it."""
    return md.as_of(asof).universe("live")


def bucket_names() -> list[str]:
    """The live cap buckets' names, highest first (market data's liveBuckets)."""
    return live_bucket_names()


def _running(st) -> list[str]:
    """One line when an update or backfill is still writing the store (marketdata's Status.running), else none."""
    r = st.running
    if not r:
        return []
    return [f"a market data update or backfill is still running (run {r['run_id']}, started {r['started']} UTC): its steps store one by one"]


def running(md: MarketData, now: datetime) -> list[str]:
    """Why the store can't be read yet, one line; [] when it can: an update or backfill still writing it (a run in progress, or the
    update holding it past lock.readerWaitSeconds). The gate of a stage that needs no new session."""
    try:
        return _running(md.status(now))
    except Busy:
        return [BUSY]


def missing(md: MarketData, day: str, now: datetime) -> list[str]:
    """Why the store can't serve day's final session yet, one line each; [] when it can. An update or backfill still running (its
    steps store one by one, so bars may be in and actions, caps or lists not yet) and final sessions not stored (stock bars or the
    benchmark) are named; history a backfill must fix, a day not stored yet, and an update still writing after lock.readerWaitSeconds
    each count too."""
    try:
        st = md.status(now)
    except Busy:
        return [BUSY]
    lines = _running(st)
    if st.stale:
        lines.append(f"market data is missing {len(st.stale)} final session(s): {session_span(st.stale)}; run python -m marketdata update")
    lines += st.history
    last = st.newest_stored.get("bars")
    if not st.stale and (last is None or last < day):
        lines.append(f"market data holds stock bars through {last or 'no session'}, not {day} yet")
    return lines
