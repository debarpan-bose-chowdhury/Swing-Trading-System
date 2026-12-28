"""A Strategy SDK strategy in the backtest loop (design 6.8): the engine's View becomes the SDK's session context, the SDK's
decision becomes the engine's, and the NAV row the engine records is worked out here, by the engine, from its own book (a strategy
never computes NAV).

PitMarket is the market-data port over the run's point-in-time data, cut at the session (the context refuses any later row):
panels of adjusted closes and traded value, each stock's own bars, the regime index and the run's size groups. A session whose
checks fail places no orders; the engine records the failed check as a warning (CHECK_FAILED:<code>) and keeps the holdings' last
stops for the risk review, and the run goes on: the strategy decides again the next session."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING

import pandas as pd

from backtest.engine.orders import Decision, Order
from portfolio.core import charges as portfolio_charges
from portfolio.core.valuation import nav_row
from strategy_sdk.api import SessionRunner
from strategy_sdk.core.errors import LookaheadRefused, StrategyCheckFailed

if TYPE_CHECKING:  # the loop imports nothing of this module; the name is for the annotations only
    from backtest.engine.loop import View

FIELDS = {"close": "Close", "open": "Open", "high": "High", "low": "Low", "volume": "Volume", "adj_close": "AdjClose"}
INDEX_NAME = "NIFTY 50"  # the one index a run loads (backtest.data.INDEX_NAME: the benchmark), the only one ctx.index gives
UNIVERSE_KIND = "cap_buckets"  # the one universe a run loads: the market data layer's size groups on each day
SCHEMA_VERSION = 3  # the SDK's signal record: plan, facts, checks and warnings (schema 1 was live_rules')


def _iso_index(idx: pd.DatetimeIndex) -> pd.Index:
    return pd.Index(idx.strftime("%Y-%m-%d"), dtype=object)


class PitMarket:
    """The SDK's market-data port over one session's View and the run's PitData. The View's panels and index are cut at the session;
    the PitData holds the whole run, so every read here refuses an end after the session (LookaheadRefused), whatever its caller
    asks: the SDK's own context cuts too, and the two together keep a strategy from seeing a later row."""

    def __init__(self, view: "View", data) -> None:  # noqa: ANN001 - backtest.pit.PitData
        self.view, self.data = view, data
        self._adj, self._value = view.panels()

    def _until(self, end: str, what: str) -> None:
        if str(end) > self.view.asof:
            raise LookaheadRefused(f"{what}: asked up to {end}, after the session {self.view.asof}")

    def _span(self, frame: pd.DataFrame, start: str | None, end: str) -> pd.DataFrame:
        idx = frame.index
        lo = 0 if start is None else int(idx.searchsorted(pd.Timestamp(start), side="left"))
        return frame.iloc[lo:int(idx.searchsorted(pd.Timestamp(end), side="right"))]

    def panel(self, field_name: str, tickers, start: str | None, end: str) -> pd.DataFrame:  # noqa: ANN001 - a sequence of symbols
        self._until(end, f"panel {field_name}")
        base = self._value if field_name == "value" else self._adj
        if field_name not in FIELDS and field_name != "value":
            raise ValueError(f"no field {field_name!r}: {', '.join([*FIELDS, 'value'])}")
        rows = self._span(base, start, end)
        cols = list(tickers) if tickers is not None else list(base.columns)
        if field_name in ("adj_close", "value"):
            out = rows.reindex(columns=cols)
        else:
            out = pd.DataFrame({t: self._column(t, FIELDS[field_name]).reindex(rows.index) for t in cols}, index=rows.index)
        out.index = _iso_index(rows.index)
        return out

    def _column(self, ticker: str, column: str) -> pd.Series:
        s = self.data.series.get(ticker)
        if s is None:
            return pd.Series(dtype=float)
        s = _clean(s)
        return pd.Series(s[column].to_numpy(float), index=pd.DatetimeIndex(s.Date))

    def bars(self, ticker: str, start: str | None, end: str) -> pd.DataFrame:
        self._until(end, f"bars {ticker}")
        s = self.data.series.get(ticker)
        if s is None:
            return pd.DataFrame(columns=list(FIELDS))
        s = _clean(s)
        dates = s.Date.to_numpy(str)
        lo = 0 if start is None else int(dates.searchsorted(start, side="left"))
        rows = s.iloc[lo:int(dates.searchsorted(end, side="right"))]
        return pd.DataFrame({k: rows[v].to_numpy(float) for k, v in FIELDS.items()}, index=pd.Index(rows.Date.to_numpy(str), dtype=object))

    def index_closes(self, name: str, start: str | None, end: str) -> pd.Series:
        if name != INDEX_NAME:  # the engine loads one index: another name must not read as it
            raise ValueError(f"index {name!r}: a backtest has only {INDEX_NAME!r} (the benchmark it loads)")
        self._until(end, f"index {name}")
        s = self.view.index_closes()
        s = s[s.index >= pd.Timestamp(start)] if start else s
        out = s.copy()
        out.index = _iso_index(s.index)
        return out

    def first_day(self) -> str | None:
        """The run's first day of prices: its benchmark's first close."""
        s = self.view.index_closes()
        return _iso_index(s.index[:1])[0] if len(s) else None

    def universe(self, kind: str, rules: Mapping, day: str) -> dict[str, list[str]]:
        if kind != UNIVERSE_KIND or rules:  # the run's universe is the size groups it loaded (backtest.data): nothing else
            raise ValueError(f"universe {kind!r} with rules {dict(rules or {})!r}: a backtest builds only {UNIVERSE_KIND!r} with no rules "
                             "(its point-in-time size groups)")
        return {b: sorted(ts) for b, ts in self.view.members().items()}

    def symbols(self) -> set[str]:
        return set(self.data.series)


def _clean(s: pd.DataFrame) -> pd.DataFrame:
    """A stock's rows in date order, the last row of a date kept (as the live stage's reader)."""
    dates = s.Date.to_numpy(str)
    if len(dates) > 1 and not (dates[1:] > dates[:-1]).all():
        return s.drop_duplicates("Date", keep="last").sort_values("Date")
    return s


@dataclass(frozen=True)
class Held:
    """One holding of the engine's book as the SDK reads it."""

    ticker: str
    qty: int
    avg_cost: float
    opened: str
    close: float | None = None
    value: float = 0.0


class SdkStrategy:
    """The engine's strategy: an SDK runner, called once per session with the loop's View (backtest.engine.loop.View)."""

    def __init__(self, runner: SessionRunner, cost_cfg: Mapping) -> None:
        self.runner = runner
        self.name, self.version = runner.strategy.name, runner.strategy.version
        self.charges = portfolio_charges.Charges(cost_cfg).total
        self.last_nav: dict | None = None  # the last NAV row recorded (the next session's jump check reads it)
        self.stops: dict[str, float] = {}
        self.checks_failed = 0

    def context(self, view: "View"):  # noqa: ANN201 - strategy_sdk.core.context.SessionContext
        """The SDK context of the session, with the NAV row the engine records (positions at each holding's last close on or
        before the day, else its cost, plus the session's cash: the live stage's rule)."""
        market = PitMarket(view, view.data)
        book = view.book()
        holdings, value = [], 0.0
        for r in book.itertuples():
            bars = market.bars(r.ticker, None, view.asof)
            close = float(bars["close"].iloc[-1]) if len(bars) else float(r.avg_price)
            value += r.qty * close
            holdings.append(Held(r.ticker, int(r.qty), float(r.avg_price), str(r.entry_date), close, r.qty * close))
        prev = self.last_nav if self.last_nav and self.last_nav["date"] < view.asof else None
        row, jump = nav_row(view.asof, float(value), view.cash, 0.0, prev)
        row["bench_close"] = view.bench_close()
        ctx = self.runner.context(view.asof, view.cal, market, holdings, view.cash, row["nav"], view.limits(), self.charges)
        if jump:
            ctx.warn("NAV_JUMP")
        return ctx, row

    def on_session(self, view: "View") -> Decision:
        ctx, row = self.context(view)
        held = {h.ticker for h in ctx.holdings}
        try:
            d = self.runner.session(ctx)
        except StrategyCheckFailed as e:
            self.checks_failed += 1
            self.stops = {t: s for t, s in self.stops.items() if t in held}
            warnings = [*e.warnings, f"CHECK_FAILED:{e.check}"]
            signal = self._signal(view, None, e.facts, e.checks, warnings, [], f"{e.check}: {e.detail}", row["nav"])
            return self._record(Decision([], row | self._regime(e.facts), warnings, signal, dict(self.stops)))
        orders = [Order(o.ticker, o.group, o.side, o.qty, o.reason, o.priority, o.stop) for o in d.orders]
        self.stops = {t: s for t, s in d.stops.items() if t in held}
        warnings = [*d.warnings, *(() if d.plan.ready else (f"NOT_READY:{view.asof}",))]  # RunPlan.ready must stay true once reached
        signal = self._signal(view, d.plan, d.facts, d.checks, warnings, orders, "", row["nav"])
        return self._record(Decision(orders, row | self._regime(d.facts), warnings, signal, dict(self.stops)))

    def _record(self, decision: Decision) -> Decision:
        self.last_nav = decision.nav_row
        return decision

    @staticmethod
    def _regime(facts: Mapping) -> dict:
        regime = facts.get("regime")
        return {"active_regime": regime.get("active") if isinstance(regime, dict) else None, "rung": None}

    def _signal(self, view: "View", plan, facts: Mapping, checks, warnings: list, orders: list, failed: str,  # noqa: ANN001 - plan is a RunPlan or None
                nav: float) -> dict:
        execute_on = plan.execute_on if plan is not None and plan.execute_on else \
            view.cal.execution_date(date.fromisoformat(view.asof)).isoformat()
        return {"schemaVersion": SCHEMA_VERSION, "strategy": self.name, "version": self.version, "asOf": view.asof,
                "status": "failed" if failed else "ok", "failed": failed or None, "executionDate": execute_on,
                "executionAt": plan.execute_at if plan is not None else "open", "plan": plan.reason if plan is not None else None,
                "facts": dict(facts), "checks": [{"code": c.code, "passed": c.passed, "detail": c.detail} for c in checks],
                "warnings": list(warnings), "actions": [{"ticker": o.ticker, "bucket": o.bucket, "side": o.side, "qty": o.qty,
                                                         "reason": o.reason, "priority": o.priority, "stop": o.stop} for o in orders],
                "nav": {"navInr": nav}}
