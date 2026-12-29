"""The risk manager's facts for one backtest session (risk.core.ports.Facts), built from what the loop already holds: the SimLedger's
book and cash, the feed's raw bars and live cap buckets, the session's surveillance dict and the run's own NAV series. The backtest
imports risk.core only: risk.adapters read the live record and store, which a backtest never touches.

- nav and twr: the session's NAV row by portfolio.core.valuation.nav_row (the daily run's NAV row too), each held name
  valued at its last close on or before the session (its cost when it has none), with no external flow; twr is every earlier
  session's twr_index of this series plus today's point.
- holdings: the book's quantities, today's raw Close (None when the name has no bar today: risk warns NO_ROW and never prices a
  sale on it), the strategy's raw-price stop for it (None when it has none) and the price NAV values it at (its last close, else its cost).
- closes, adv_value and bucket: for the held names and every ticker the strategy proposes; adv_value is the median traded
  value (PitData.traded_value) of the last liquidity.advDays rows up to and including the session (the live adapter's rule); bucket is the feed's live cap
  bucket (the View's members(), the strategy's source too), left out for a name in none (risk then uses SmallCap's caps).
- surveillance: the session's surveillance dict (backtest/surv_proxy.py) as ports.Surveillance: age_days the trading days from the
  lists' day to the session (0 for the day's lists: the proxy, or the "not modelled" placeholder, which flags nothing), as the live
  adapter counts them; None only when it has no lists.
- charges: the run's cost model (backtest.config.setup: the portfolio's cost model with the config's costs applied, priced by
  portfolio.core.charges) as a ChargeModel.
"""

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from types import MappingProxyType

import numpy as np

from backtest.engine.feed import Feed
from marketdata.core.calendar import Calendar
from portfolio.core import charges as charge_model
from portfolio.core.valuation import nav_row
from portfolio.sim import SimLedger
from risk.core.ports import Facts, Holding, Surveillance


class Charges:
    """portfolio.core.charges' buy and sell charges for one order of a notional (risk.core.ports.ChargeModel)."""

    def __init__(self, cost_cfg: Mapping) -> None:
        self._cfg = cost_cfg

    def buy(self, notional: float) -> float:
        return charge_model.buy_charges(self._cfg, notional)

    def sell(self, notional: float) -> float:
        return charge_model.sell_charges(self._cfg, notional)


@dataclass
class Series:
    """The run's own NAV series for the drawdown and volatility caps: ((date, twr_index), ...) of the sessions done, the last
    one's NAV row (nav, twr_index) and the calendar's weekly rebalance days among them."""

    twr: list[tuple[str, float]] = field(default_factory=list)
    prev: dict | None = None
    rebalance: frozenset[str] = frozenset()

    def record(self, s: "Session") -> None:
        """Keep the session's point (once the session is done); its rebalance days are shared, not copied (a frozenset)."""
        self.twr.append((s.asof, s.row["twr_index"]))
        self.prev = s.row
        self.rebalance = s.rebalance_days


def surveillance(s: dict | None, asof: str, cal: Calendar) -> Surveillance:
    """The backtest's surveillance dict (data: asm {LT, ST: ticker -> stage}, gsm ticker -> stage, t2t tickers, bandPct ticker ->
    band) as the stored lists, read by the one rule (Surveillance.of); age in cal's trading days from the lists' day to asof
    (risk_facts' module docstring)."""
    data = (s or {}).get("data")
    if not data:
        return Surveillance.of(None, {}, None)
    asm: dict[str, int] = {}
    for term in data.get("asm", {}).values():
        for t, stage in term.items():
            asm[t] = max(asm.get(t, 0), stage)
    lists = {"ASM": asm, "GSM": data.get("gsm", {}), "T2T": dict.fromkeys(data.get("t2t", ()), ""), "BAND": data.get("bandPct", {})}
    day = data.get("asOf") or asof
    age = len(cal.sessions_between(day, asof)) if day < asof else 0
    return Surveillance.of(day, lists, age)


def _close(feed: Feed, t: str, asof: str) -> float | None:
    """Today's raw Close when it is a price (a finite number above 0), else None."""
    bar = feed.bar(t, asof)
    c = bar["Close"] if bar is not None else None
    return c if c is not None and math.isfinite(c) and c > 0 else None


def median_value(feed: Feed, t: str, asof: str, n: int) -> float | None:
    """Median traded value (PitData.traded_value) over t's last n traded rows (a finite Close above 0) up to and including asof; None without one.
    Reads the feed's cached arrays, and only as far back as n traded rows need (the window doubles while it holds fewer)."""
    a = feed.ohlcv(t)
    if a is None:
        return None
    i = int(np.searchsorted(feed.data.dates[t], asof, side="right"))
    k = n
    while True:
        lo = max(0, i - k)
        close, value = a["Close"][lo:i], a["Value"][lo:i]
        traded = np.isfinite(close) & (close > 0)
        if lo == 0 or traded.sum() >= n:
            break
        k *= 2
    value = value[traded][-n:]
    value = value[np.isfinite(value)]
    return float(np.median(value)) if len(value) else None


def buckets(members: Mapping[str, Iterable[str]], tickers: Iterable[str]) -> dict[str, str]:
    """ticker -> its live cap bucket (the first that holds it, in members' order); a name in none is left out."""
    wanted, out = set(tickers), {}
    for bucket, symbols in members.items():
        for t in wanted.intersection(symbols):
            out.setdefault(t, bucket)
    return out


@dataclass(frozen=True)
class Session:
    """One session's book as the review sees it, before the strategy decides: NAV row, held names with today's close and the price NAV values them at."""

    asof: str
    row: dict
    twr: tuple[tuple[str, float], ...]
    cash: float
    held: tuple[tuple[str, int, float | None, float], ...]  # (ticker, qty, today's close or None, NAV's price), in the book's order
    rebalance_days: frozenset[str]  # the calendar's weekly rebalance days among the run's sessions so far, today's included


def session(feed: Feed, ledger: SimLedger, asof: str, cash: float, series: Series, cal: Calendar) -> Session:
    """The book on asof: each name valued at its last close on or before asof (its cost when it has none), as the daily run's NAV row."""
    book = ledger.book()
    held, value = [], 0.0
    for t, qty, avg in zip(book.ticker, book.qty, book.avg_price, strict=True):
        bar = feed.bar(t, asof)
        last = bar["Close"] if bar is not None else feed.prev_close(t, asof)
        mark = float(avg) if last is None else last
        value += qty * mark
        held.append((t, int(qty), _close(feed, t, asof), mark))
    row, _ = nav_row(asof, value, cash, 0.0, series.prev)
    d = date.fromisoformat(asof)
    rebalance = series.rebalance | {asof} if cal.live_rebalance_date(d) == d else series.rebalance
    return Session(asof, row, (*series.twr, (asof, row["twr_index"])), cash, tuple(held), frozenset(rebalance))


def facts(feed: Feed, s: Session, members: Mapping[str, Iterable[str]], surv: Surveillance, stops: Mapping[str, float],
          proposed: Iterable[str], adv_days: int, charges: Charges) -> Facts:
    """The review's Facts for the session: stops are the strategy's raw-price stops by ticker; proposed the tickers it orders."""
    held = [t for t, *_ in s.held]
    names = sorted(set(held).union(proposed))
    closes = {t: c for t in names if (c := _close(feed, t, s.asof)) is not None}
    adv = {t: v for t in names if (v := median_value(feed, t, s.asof, adv_days)) is not None}
    holdings = tuple(Holding(t, q, c, stops.get(t), mark) for t, q, c, mark in s.held)
    return Facts(s.asof, s.row["nav"], s.cash, holdings, frozenset(), s.twr, s.rebalance_days, MappingProxyType(closes),
                 MappingProxyType(adv), MappingProxyType(buckets(members, names)), surv, charges)
