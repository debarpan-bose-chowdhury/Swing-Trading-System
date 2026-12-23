"""Test doubles for the SDK: a complete minimal strategy, a calendar, a market port over in-memory frames, and holdings."""

from dataclasses import dataclass
from datetime import date

import pandas as pd

from marketdata.core.calendar import Calendar as MarketCalendar
from strategy_sdk import ExitPlan, Param, Ranked, RankRow, RunPlan, Strategy, Target, Targets, Universe
from strategy_sdk.core.context import SessionContext

DAYS = [d.date().isoformat() for d in pd.bdate_range("2026-01-01", "2026-03-31")]


class Calendar(MarketCalendar):
    """The market data layer's own calendar, with `days` as its sessions from Oct 2025 to Jun 2026: a weekday not in `days` is a
    holiday, a weekend day in `days` a special session (outside that span the real rules apply: weekdays open)."""

    def __init__(self, days: list[str] = DAYS):
        span = pd.date_range("2025-10-01", "2026-06-30").date
        listed = set(days)
        status = {}
        for d in span:
            iso = d.isoformat()
            if iso in listed:
                status[iso] = "trading" if d.weekday() < 5 else "special"
            elif d.weekday() < 5:
                status[iso] = "holiday"
        super().__init__(status)


class Market:
    """Panels by field over DAYS; index closes; a universe by kind. leak=True returns one row after `end` (a faulty adapter)."""

    def __init__(self, panels: dict[str, pd.DataFrame] | None = None, index: pd.Series | None = None, universes=None, leak=False):
        self.panels = panels or {}
        self.index = index if index is not None else pd.Series(dtype=float)
        self.universes = universes or {}
        self.leak = leak
        self.calls = []

    def panel(self, field_name, tickers, start, end):
        self.calls.append(("panel", field_name, start, end))
        f = self.panels[field_name]
        if tickers is not None:
            f = f.reindex(columns=list(tickers))  # as the store does: a column per symbol asked, NaN without bars
        out = f[(f.index <= end) & ((f.index >= start) if start else True)]
        return pd.concat([out, f[f.index > end].iloc[:1]]) if self.leak else out

    def bars(self, ticker, start, end):
        self.calls.append(("bars", ticker, start, end))
        cols = {f: self.panels[f][ticker] for f in ("open", "high", "low", "close", "adj_close", "volume") if f in self.panels
                and ticker in self.panels[f].columns}
        f = pd.DataFrame(cols).dropna(how="all")
        out = f[(f.index <= end) & ((f.index >= start) if start else True)]
        return pd.concat([out, f[f.index > end].iloc[:1]]) if self.leak else out

    def index_closes(self, name, start, end):
        s = self.index
        out = s[(s.index <= end) & ((s.index >= start) if start else True)]
        return pd.concat([out, s[s.index > end].iloc[:1]]) if self.leak else out

    def universe(self, kind, rules, day):
        return self.universes[kind]

    def symbols(self):
        return {t for f in self.panels.values() for t in f.columns} | {t for u in self.universes.values() for ts in u.values() for t in ts}


@dataclass(frozen=True)
class Holding:
    ticker: str
    qty: int
    avg_cost: float = 100.0
    opened: str = "2026-01-02"
    close: float | None = 100.0
    value: float = 0.0


def panel(tickers=("AAA", "BBB", "CCC"), days=DAYS, start=100.0, step=1.0) -> pd.DataFrame:
    """Rising closes: each ticker starts at start + its position and gains step a day."""
    return pd.DataFrame({t: [start + i + n * step for n in range(len(days))] for i, t in enumerate(tickers)}, index=list(days))


def context(day="2026-02-02", market=None, holdings=(), cash=100000.0, nav=100000.0, **kw) -> SessionContext:
    market = market or Market({"close": panel()}, pd.Series([1.0] * len(DAYS), index=DAYS))
    return SessionContext(day, Calendar(), market, "test", tuple(holdings), cash, nav, **kw)


def next_session(ctx) -> str:
    """The session after ctx.day: where a daily run's orders execute (EXECUTE_DAY)."""
    return ctx.calendar.execution_date(date.fromisoformat(ctx.day)).isoformat()


class Minimal(Strategy):
    """Every section filled in, as simply as possible: equal weights on the top 2 by 20-day return."""

    name = "minimal"
    version = "1.2.3"
    params = {"top_n": Param.int(1, 5, default=2), "lookback_days": Param.int(5, 40, step=5, default=20)}
    warmup_days = 20

    def schedule(self, ctx):
        return RunPlan(True, True, next_session(ctx))

    def universe(self, ctx):
        return Universe(dict.fromkeys(ctx.prices().columns, "All"), source="test")

    def score(self, ctx, universe):
        px = ctx.prices(tickers=sorted(universe.members), days=self.p.lookback_days + 1)
        return px.iloc[-1] / px.iloc[0] - 1

    def rank(self, ctx, scores, universe):
        order = scores.sort_values(ascending=False)
        return Ranked(tuple(RankRow(t, "All", float(s), i + 1, "new" if i < self.p.top_n else "out") for i, (t, s) in enumerate(order.items())))

    def exits(self, ctx):
        return ExitPlan()

    def weights(self, ctx, ranked, exits):
        picked = ranked.picked() if ranked else ()
        return Targets(tuple(Target(r.ticker, r.group, weight=1 / len(picked), stop=1.0) for r in picked))
