"""What an owner's corporate action (python -m marketdata add-action) must be. No source replaces it and nothing questions it later, so a
slip would rewrite the price history, and a size that is no number stops every reader. add-action refuses one; check and status name
one stored before these rules (wrong_entries), and the stock's next right entry drops it."""

from collections.abc import Iterable
from datetime import date
from typing import NamedTuple

import pandas as pd

from marketdata.core.calendar import Calendar
from marketdata.core.models import OWNER_SOURCE, Action
from marketdata.storage.duckdb_store import Store

# Past these a size is a slip, not an action. The widest of 1,816 stored from 2007 to 2026 are a 1000:1
# consolidation (SELMC 2021-03-09, 0.001) and 1:100 splits (GOLDBEES 2019-12-19 and other gold funds), a 22:1 bonus (23) and a
# demerger that took 95% of the price (KESORAMIND 2025-03-10, 20). The smallest real one is a bonus of 1.0008 (GODREJIND 2015-01-05).
MOST = {"split": 1000.0, "bonus": 100.0, "demerger": 100.0}  # a split's holds both ways: 1:1000 and 1000:1
LEAST_CHANGE = 1e-4  # a ratio this near 1 changes no price


class Wrong(NamedTuple):
    """A stored owner entry the rules refuse; text: the entry and why, on one line."""

    day: str
    kind: str
    text: str


def wrong_entries(store: Store, ids: Iterable[int] | None = None) -> list[Wrong]:
    """The stored owner entries (of the instruments ids, else of all) that add-action would refuse now."""
    rows = store.action_frame(ids, None, None)
    rows = rows[rows.source == OWNER_SOURCE]
    if rows.empty:
        return []
    names, out = store.instruments().set_index("instrument_id").symbol, []
    for r in rows.itertuples(index=False):
        symbol, size = names[r.instrument_id], r.amount if r.kind == "dividend" else r.ratio
        try:
            a = Action(symbol, r.ex_date, r.kind, *((None, size) if r.kind == "dividend" else (size, None)), r.source)
            check_size(a, check_day(store, symbol, r.ex_date)[1])
        except ValueError as e:
            out.append(Wrong(r.ex_date, r.kind, f"{symbol} {r.ex_date} {r.kind} {size:g}: {e}"))
    return out


def check_day(store: Store, symbol: str, day: str) -> tuple[int, pd.Series]:
    """(the instrument_id symbol had on day, its stored closes before day, by date). Two instruments may share a symbol (GOLDBEES changed
    its ISIN with its 1:100 split): the one with the newest bar up to day is meant, as the writer maps it. ValueError when day is outside
    the stored history or no trading session: an action there adjusts nothing now, and one dated ahead would hit the prices the day they
    arrive. The stock itself need not have traded on the day (a share is often suspended over a consolidation); a special session is
    one (the calendar has it, or a bar)."""
    stocks = store.instruments("equity")
    ids = stocks.instrument_id[stocks.symbol == symbol].tolist()
    if not ids:
        raise ValueError(f"{symbol}: no such stock in the store")
    last = store.last_session("bars")
    if last is None or day > last:
        raise ValueError(f"{symbol} {day}: after the last stored session ({last}); add it once that day's update has run")
    bars = store.bars(ids, None, day)
    iid = int(bars.instrument_id[bars.date.idxmax()]) if len(bars) else ids[0]
    closes = bars[(bars.instrument_id == iid) & (bars.date < day)].set_index("date").close
    if closes.empty:
        raise ValueError(f"{symbol} {day}: the store holds no price of {symbol} before that day, so there is nothing to adjust")
    if not Calendar(store.calendar()).is_trading_day(day) and not store.bar_dates(day, day):
        raise ValueError(f"{symbol} {day}: not a trading session ({date.fromisoformat(day):%A}); give the ex-date")
    return iid, closes


def check_size(a: Action, closes: pd.Series) -> None:
    """ValueError when a's size can't be right (MOST, LEAST_CHANGE, and a dividend against the last close before its ex-date)."""
    where = f"{a.symbol} {a.ex_date}"
    if a.kind == "dividend":
        if a.amount >= closes.iloc[-1]:
            raise ValueError(f"{where}: a dividend of Rs {a.amount:g} is not below the last close before it, Rs {closes.iloc[-1]:g} on {closes.index[-1]}")
        return
    if abs(a.ratio - 1) < LEAST_CHANGE:
        raise ValueError(f"{where}: a {a.kind} of {a.ratio:g} changes nothing; give the new shares for each old one (a 1:5 split is 5)")
    if a.kind == "bonus" and a.ratio < 1:
        raise ValueError(f"{where}: a bonus adds shares, so its ratio is above 1 (one new share for two held is 1.5), got {a.ratio:g}")
    if max(a.ratio, 1 / a.ratio) > MOST[a.kind] * (1 + 1e-9):
        raise ValueError(f"{where}: a {a.kind} of {a.ratio:g} is beyond any real one (at most {MOST[a.kind]:g} to 1)")
