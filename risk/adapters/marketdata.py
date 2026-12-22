"""The market data store, read-only through marketdata.api, cut at the session (MarketData.as_of): raw closes, the last close
before the session, ADV in rupees, the live cap buckets, the surveillance lists and the weekly rebalance dates."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from types import MappingProxyType

import pandas as pd

from marketdata.api import MarketData
from risk.core.ports import Surveillance

BAND = "BAND"  # the price band list (stage: the band in percent); every other list names stocks under surveillance
NO_LISTS = Surveillance(asof=None, exit_lists=MappingProxyType({}), entry_blocked=frozenset(), band_pct=MappingProxyType({}), age_days=None)


@dataclass(frozen=True)
class Prices:
    """For the tickers asked: the session's raw close (left out when the store has no row for it), the last raw close before the
    session (however long ago: left out only when the stock never traded before it) and ADV (median of close x volume over the
    last adv_days rows up to the session, inside the window read)."""

    closes: Mapping[str, float]
    last: Mapping[str, float]
    adv_value: Mapping[str, float]


def open_market(home=None) -> MarketData:  # noqa: ANN001 - a Path or None, as MarketData.open takes it
    """The store, read-only (its configured home when home is None)."""
    return MarketData.open(home)


def prices(view: MarketData, tickers: Iterable[str], asof: str, adv_days: int) -> Prices:
    """Prices of tickers on asof from view (cut at asof). The window read is adv_days x 3 + 30 calendar days, so a stock that did
    not trade on some sessions still has up to adv_days rows; a ticker with no close in it (suspended for months) gets its last
    close from a read of its whole history, so a holding is valued at its last traded close, never at its average cost."""
    names = sorted(set(tickers))
    if not names:
        return Prices(MappingProxyType({}), MappingProxyType({}), MappingProxyType({}))
    start = (date.fromisoformat(asof) - timedelta(days=adv_days * 3 + 30)).isoformat()
    bars = view.bars(names, start=start, end=asof, adjust="raw")
    bars = _traded(bars)
    today = bars[bars.date == asof]
    before = bars[bars.date < asof].groupby("symbol").tail(1)
    stale = sorted(set(names) - set(bars.symbol))
    if stale:  # no close in the window: the last one in the whole history
        older = _traded(view.bars(stale, start=None, end=asof, adjust="raw"))
        before = pd.concat([before, older[older.date < asof].groupby("symbol").tail(1)])
    window = bars.groupby("symbol").tail(adv_days)
    adv = (window.close * window.volume).groupby(window.symbol).median()
    return Prices(_floats(today.symbol, today.close), _floats(before.symbol, before.close), _floats(adv.index, adv))


def buckets(view: MarketData, rules: Mapping, tickers: Iterable[str]) -> Mapping[str, str]:
    """ticker -> its live cap bucket on the view's day (rules: the metadata config's filter block); a ticker in none is left out."""
    wanted = set(tickers)
    return MappingProxyType({t: name for name, symbols in view.universe("live", dict(rules)).items() for t in symbols if t in wanted})


def surveillance(view: MarketData, asof: str) -> Surveillance:
    """The newest stored lists on or before asof: each list but BAND by name (exit lists and entry blocks: a name on any of them),
    BAND as ticker -> band percent; age_days is trading days from the lists' day to asof (0 on the day). No lists: NO_LISTS."""
    rows = view.surveillance()
    if rows.empty:
        return NO_LISTS
    day = str(rows.date.max())
    rows = rows[rows.date == day]  # a stored day holds every list, so a list with only older rows was empty that day
    on = rows[rows.list != BAND]
    lists = {str(name): frozenset(map(str, group.symbol)) for name, group in on.groupby("list")}
    band = rows[rows.list == BAND]
    band_pct = {str(s): float(v) for s, v in zip(band.symbol, pd.to_numeric(band.stage, errors="coerce"), strict=True) if pd.notna(v)}
    age = len(view.calendar().sessions_between(day, asof)) if day < asof else 0
    return Surveillance(day, MappingProxyType(lists), frozenset().union(*lists.values()), MappingProxyType(band_pct), age)


def rebalance_days(view: MarketData, start: str, asof: str) -> frozenset[str]:
    """The calendar's weekly rebalance dates (each ISO week's last Monday-Friday trading day) from start's week through asof."""
    cal = view.calendar()
    end = date.fromisoformat(asof)
    monday = date.fromisoformat(start) - timedelta(days=date.fromisoformat(start).weekday())
    out = set()
    while monday <= end:
        day = cal.live_rebalance_date(monday)
        if day is not None and day <= end:
            out.add(day.isoformat())
        monday += timedelta(days=7)
    return frozenset(out)


def _traded(bars: pd.DataFrame) -> pd.DataFrame:
    # a missing or zero close is no trade (a placeholder row): it must not price a holding nor count as a zero-value ADV day
    return bars[bars.close.notna() & (bars.close > 0)]


def _floats(keys: Iterable, values: Iterable) -> Mapping[str, float]:
    return MappingProxyType({str(k): float(v) for k, v in zip(keys, values, strict=True)})
