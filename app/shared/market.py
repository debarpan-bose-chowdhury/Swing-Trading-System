"""The app's way into the market data store (marketdata's read API): one MarketData a process, a ticker's or an index's rows in today's
COLS, the live cap buckets, the calendar, and whether the store holds a session yet. Prices are the store's: Close split-adjusted,
AdjClose split- and dividend-adjusted, both as known on the asked day."""

import functools
from datetime import datetime

import pandas as pd

from marketdata import config
from marketdata.api import COMPAT_COLS, MarketData
from marketdata.core.calendar import Calendar as Calendar
from marketdata.core.calendar import rebalance_dates as rebalance_dates
from marketdata.core.calendar import scheduled as scheduled
from marketdata.errors import Busy

COLS = list(COMPAT_COLS)  # today's price row columns: Ticker, Date, Open, High, Low, Close, AdjClose, Volume
INDEX_NAMES = {"^NSEI": "NIFTY 50", "^NSEBANK": "NIFTY BANK", "^BSESN": "SENSEX"}  # an app config's index key -> the store's name


@functools.cache
def open_market() -> MarketData:
    """The process's MarketData (MARKETDATA_HOME, else marketdata's config), read-only. It holds no connection between calls."""
    return MarketData.open()


def check_config() -> dict:
    """marketdata's config, loaded (a stage's --check: no store is opened)."""
    return config.load_config()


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


def bucket_symbols(md: MarketData, rules: dict, asof: str) -> dict[str, list[str]]:
    """bucket -> symbols of the live cap buckets on asof (rules: app/config/config.json's filter block), from the newest market-cap
    snapshot on or before it."""
    return md.as_of(asof).universe("live", rules)


def caps_date(md: MarketData, asof: str) -> str | None:
    """The day of the newest market-cap snapshot on or before asof (the day bucket_symbols reads), None when there is none."""
    return md.as_of(asof).status().newest_stored.get("caps")


def missing(md: MarketData, day: str, now: datetime) -> list[str]:
    """Why the store can't serve day's final session yet, one line each; [] when it can. Final sessions not stored (stock bars or the
    benchmark) are named; history a backfill must fix, a day not stored yet, and an update still writing after lock.readerWaitSeconds
    each count too."""
    try:
        st = md.status(now)
    except Busy:
        return ["the market data update is still writing the store"]
    lines = []
    if st.stale:
        lines.append(f"market data is missing {len(st.stale)} final session(s): {', '.join(st.stale)}; run python -m marketdata update")
    lines += st.history
    last = st.newest_stored.get("bars")
    if not st.stale and (last is None or last < day):
        lines.append(f"market data holds stock bars through {last or 'no session'}, not {day} yet")
    return lines
