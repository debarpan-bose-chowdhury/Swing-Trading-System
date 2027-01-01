"""The MarketPort contract (core.context.MarketPort), checked: one set of rules every market-data port must meet, so a strategy reads
the same shapes in the daily run (the Engine's port) and in a backtest (its point-in-time port). Each port's own suite calls
check_market_port on a store it built; the numbers each port gives (split-adjusted prices, carried index gaps) are that suite's own.

    from strategy_sdk.contract import check_market_port
    check_market_port(port, day="2026-09-25", tickers=["AAA", "BBB"], index="NIFTY 50", universe="cap_buckets")

ContractBroken names the first rule a port breaks."""

import math
from collections.abc import Sequence
from datetime import date, timedelta

import pandas as pd

from strategy_sdk.core.context import BARS
from strategy_sdk.core.errors import LookaheadRefused

FIELDS = ("open", "high", "low", "close", "adj_close", "volume", "value")  # what panel() serves (MarketPort.panel)


class ContractBroken(AssertionError):
    """A market-data port breaks a MarketPort rule (the message names it)."""


def _need(ok: bool, rule: str) -> None:
    if not ok:
        raise ContractBroken(rule)


def _iso_days(index: pd.Index, day: str, what: str, start: str | None = None) -> None:
    """index: ISO day text, ascending, each once, none after day (none before start)."""
    days = [str(d) for d in index]
    for d in days:
        try:
            ok = date.fromisoformat(d).isoformat() == d
        except ValueError:
            ok = False
        _need(ok, f"{what}: index label {d!r} is not ISO day text")
    _need(days == sorted(set(days)), f"{what}: index is not ascending with each day once")
    _need(not days or days[-1] <= day, f"{what}: a row after {day} ({days[-1]})")
    _need(start is None or not days or days[0] >= start, f"{what}: a row before its start {start} ({days[0] if days else ''})")


def _refuses(read, what: str) -> None:  # noqa: ANN001 - a callable
    try:
        read()
    except LookaheadRefused:
        return
    except Exception as error:
        raise ContractBroken(f"{what}: a read past the day is refused with {type(error).__name__}, not LookaheadRefused") from error
    raise ContractBroken(f"{what}: a read past the day is not refused with LookaheadRefused")


def check_market_port(port, day: str, tickers: Sequence[str], index: str, universe: str | None = None) -> None:  # noqa: ANN001 - a MarketPort
    """Every MarketPort rule on port as of day: tickers (at least one the store holds a bar of, on or before day) and index are names
    the port serves; universe is the one universe kind it builds (None: not checked). ContractBroken names the first rule broken."""
    names = list(tickers)
    after = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    for field in FIELDS:
        frame = port.panel(field, names, None, day)
        _need(isinstance(frame, pd.DataFrame), f"panel {field}: not a DataFrame")
        _need(list(frame.columns) == names, f"panel {field}: columns are not the tickers asked, in order")
        _iso_days(frame.index, day, f"panel {field}")
        _need(all(pd.api.types.is_float_dtype(t) for t in frame.dtypes), f"panel {field}: a column that is not float")
        if len(frame) > 1:
            start = str(frame.index[len(frame) // 2])
            _iso_days(port.panel(field, names, start, day).index, day, f"panel {field} from {start}", start)
        _refuses(lambda f=field: port.panel(f, names, None, after), f"panel {field}")
    any_rows = False
    for t in names:
        rows = port.bars(t, None, day)
        _need(isinstance(rows, pd.DataFrame) and sorted(rows.columns) == sorted(BARS), f"bars {t}: columns are not {list(BARS)}")
        if len(rows):
            any_rows = True
            _iso_days(rows.index, day, f"bars {t}")
            _need(not rows.close.isna().any(), f"bars {t}: a row with no close (bars are only the days the stock has a row)")
        _refuses(lambda t=t: port.bars(t, None, after), f"bars {t}")
    _need(any_rows, "bars: none of the tickers has a row on or before the day")
    closes = port.index_closes(index, None, day)
    _need(isinstance(closes, pd.Series) and len(closes) > 0, f"index_closes {index}: not a series with rows")
    _iso_days(closes.index, day, f"index_closes {index}")
    _need(all(math.isfinite(float(v)) for v in closes.to_numpy()), f"index_closes {index}: a close that is not a finite number")
    _refuses(lambda: port.index_closes(index, None, after), f"index_closes {index}")
    first = port.first_day()
    _need(first is None or (isinstance(first, str) and first <= day), f"first_day: {first!r} is not ISO day text on or before {day}")
    _need(first == str(closes.index[0]), f"first_day: {first!r} is not the index's first close {closes.index[0]}")
    symbols = port.symbols()
    _need(all(isinstance(s, str) for s in symbols), "symbols: a symbol that is not text")
    if universe is not None:
        groups = port.universe(universe, {}, day)
        _need(all(isinstance(g, str) and all(isinstance(t, str) for t in ts) for g, ts in groups.items()),
              f"universe {universe}: not group -> ticker names")
