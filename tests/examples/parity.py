"""Same-trades check of examples/momentum_rotation against today's strategy (app.strategy.live_rules), session by session.

Twin is a backtest strategy: every session it runs LiveRules on the engine's View, then the SDK strategy on an SDK context built
from the same View (the same prices, holdings, cash, NAV, risk room and charges), and records every difference in orders,
quantities and stops. LiveRules' decision drives the engine, so both always decide from the same book. PitMarket is the
market-data port over the backtest's point-in-time data. params_from_configs turns live_rules' two configs into the sample's
settings. The old strategy is deleted with the cleanup step: this module goes with it, and its findings are kept in the PR."""

import json
import math
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from app.analyst import costs
from app.strategy.base import Decision as OldDecision
from app.strategy.live_rules import LiveRules
from strategy_sdk import StrategyCheckFailed, StrategyState, run_session
from strategy_sdk.core.context import SessionContext
from strategy_sdk.loader import load

REPO = Path(__file__).resolve().parents[2]
SAMPLE = REPO / "examples" / "momentum_rotation"
FIELDS = {"close": "Close", "open": "Open", "high": "High", "low": "Low", "volume": "Volume", "adj_close": "AdjClose"}


def home_with_sample(root: Path) -> Path:
    """A STRATEGY_HOME holding a copy of the sample (strategies live outside the repository): under root, or under PARITY_HOME
    when set (a folder that outlives the run, for a coverage report of the sample's copy)."""
    home = Path(os.environ.get("PARITY_HOME", root)) / "strategies"
    shutil.rmtree(home / "momentum_rotation", ignore_errors=True)
    shutil.copytree(SAMPLE, home / "momentum_rotation", ignore=shutil.ignore_patterns("__pycache__"))
    return home


def params_from_configs(risk: dict, analyst: dict) -> dict:
    """live_rules' risk and analyst configs as the sample's settings."""
    sel, reg, st = analyst["selector"], analyst["regime"], risk["stops"]
    bear = sel["bearScore"]
    windows = {"shortDays": 20, "longDays": 63, "hitDays": 20, "volDays": 20, "ddDays": 63, **bear.get("windows", {})}
    rankers = {"BEAR": "bearComposite", **sel.get("rankers", {})}
    p = {"schedule": analyst["rebalance"]["schedule"], "regime_persistence_weeks": reg["persistenceWeeks"], "regime_min_rows": reg["minRows"],
         "regime_sma_fast": reg.get("smaFast", 50), "regime_sma_slow": reg.get("smaSlow", 200), "regime_momentum_days": reg.get("momentumDays", 63),
         "regime_momentum_threshold": reg.get("momentumThreshold", 0.0), "regime_unknown_extra": reg.get("unknownExtra", 9),
         "momentum_skip_days": sel["momentumSkipDays"], "min_momentum": sel.get("minMomentum", 0.0), "trend_buffer": sel.get("trendBuffer", 0.0),
         "vol_adjust_days": sel.get("volAdjustDays", 0), "keep_rank": sel.get("keepRank", 0), "liquidity_days": sel["liquidity"]["windowDays"],
         "min_adv_cr": float(sel["liquidity"]["minAdvCr"]), "liquidity_statistic": sel["liquidity"]["statistic"],
         "bear_confirm_threshold": bear.get("confirmThreshold", 0.0),
         "risk_per_position": risk["sizing"]["riskPerPositionPct"], "band_relative": risk["sizing"]["noTradeBand"]["relative"],
         "band_absolute": risk["sizing"]["noTradeBand"]["absolutePct"], "band_floor": risk["sizing"]["noTradeBand"].get("floorPct", 0.025),
         "atr_period": st["atrPeriod"], "atr_multiplier": st["atrMultiplier"], "bucket_fallback": st["bucketFallback"],
         "cooldown_days": risk["cooldown"]["stopTradingDays"], "reentry_above_stop_close": risk["cooldown"]["reentryAboveStopClose"],
         "tax_deferral": risk["tax"]["deferral"]["enabled"], "tax_window_days": risk["tax"]["deferral"]["windowDays"],
         "tax_min_gain": risk["tax"]["deferral"]["minGainPct"], "tax_require_above_trend": risk["tax"]["deferral"]["requireAboveTrend"],
         "tax_trend_days": risk["tax"]["deferral"]["trendDays"]}
    for k in ("mom20", "mom63", "hit20", "vol20", "dd63"):
        p[f"bear_{k}"] = bear[k]
    for k in ("short", "long", "hit", "vol", "dd"):
        p[f"bear_{k}_days"] = windows[f"{k}Days"]
    for r in ("BULL", "TREND", "WEAK", "BEAR"):
        p[f"ranker_{r.lower()}"] = {"momentum": "momentum", "bearComposite": "bear_composite"}[rankers.get(r, "momentum")]
        p[f"cap_{r.lower()}"] = risk["exposure"]["regimeCap"].get(r, 1.0)
        for b in ("LargeCap", "MidCap", "SmallCap"):
            g = analyst["strategies"].get(r, {}).get(b) or {"top_n": 0, "lookback": 126, "stock_trend_ma": 0}
            key = f"{r.lower()}_{b.lower()}"
            p.update({f"{key}_top_n": g["top_n"], f"{key}_lookback": g["lookback"], f"{key}_trend_ma": g["stock_trend_ma"]})
    p["cap_unknown"] = risk["exposure"]["regimeCap"].get("Unknown", 1.0)
    for b in ("LargeCap", "MidCap", "SmallCap"):
        p[f"share_{b.lower()}"] = analyst["composition"].get(b, 0.0)
        p[f"stop_{b.lower()}_low"], p[f"stop_{b.lower()}_high"] = st["clampPct"][b]
    return p


class PitMarket:
    """The SDK's market-data port over one session's backtest View: the point-in-time panels, each stock's own rows, the regime
    index and the size groups, all cut at the session (the context refuses a later row)."""

    def __init__(self, view, data):
        self.view, self.data = view, data
        self._adj, self._value = view.panels()

    def _span(self, frame: pd.DataFrame, start, end) -> pd.DataFrame:
        idx = frame.index
        lo = 0 if start is None else int(idx.searchsorted(pd.Timestamp(start), side="left"))
        hi = int(idx.searchsorted(pd.Timestamp(end), side="right"))
        return frame.iloc[lo:hi]

    def panel(self, field_name, tickers, start, end):
        base = self._adj if field_name in ("adj_close", "close", "open", "high", "low", "volume") else self._value
        rows = self._span(base, start, end)
        cols = list(tickers) if tickers is not None else list(base.columns)
        if field_name in ("adj_close", "value"):
            out = rows.reindex(columns=cols)
        else:
            out = pd.DataFrame({t: self._field(t, FIELDS[field_name]).reindex(rows.index) for t in cols}, index=rows.index)
        out.index = out.index.strftime("%Y-%m-%d")
        return out

    def _field(self, ticker, column):
        s = self.data.series.get(ticker)
        if s is None:
            return pd.Series(dtype=float)
        return pd.Series(s[column].to_numpy(float), index=pd.DatetimeIndex(s.Date))

    def bars(self, ticker, start, end):
        s = self.data.series.get(ticker)
        if s is None:
            return pd.DataFrame(columns=list(FIELDS))
        dates = s.Date.to_numpy(str)
        if not (dates[1:] > dates[:-1]).all():  # as the live stage's reader: the last row of a date, in date order
            s = s.drop_duplicates("Date", keep="last").sort_values("Date")
            dates = s.Date.to_numpy(str)
        lo = 0 if start is None else int(dates.searchsorted(start, side="left"))
        hi = int(dates.searchsorted(end, side="right"))
        rows = s.iloc[lo:hi]
        return pd.DataFrame({k: rows[v].to_numpy(float) for k, v in FIELDS.items()}, index=pd.Index(rows.Date.to_numpy(str)))

    def index_closes(self, name, start, end):
        s = self.view.index_closes()
        s = s[s.index >= pd.Timestamp(start)] if start else s
        out = s.copy()
        out.index = out.index.strftime("%Y-%m-%d")
        return out

    def universe(self, kind, rules, day):
        return {b: sorted(ts) for b, ts in self.view.members().items()}

    def symbols(self):
        return set(self.data.series)


@dataclass(frozen=True)
class Held:
    ticker: str
    qty: int
    avg_cost: float
    opened: str
    close: float | None = None
    value: float = 0.0


@dataclass
class Diff:
    day: str
    what: str
    old: object
    new: object


@dataclass
class Twin:
    """LiveRules drives the engine; the SDK strategy decides beside it and every difference is kept in diffs."""

    risk: dict
    analyst: dict
    sdk: object  # the loaded sample (strategy_sdk.loader.Loaded.strategy)
    data: object = None  # the run's PitData (None: the one behind each session's View)
    diffs: list = field(default_factory=list)
    sessions: int = 0
    orders: int = 0
    state: StrategyState = field(default_factory=StrategyState)

    def __post_init__(self):
        self.old = LiveRules(self.risk, self.analyst, single_path=True)
        self.name, self.version = self.old.name, self.old.version
        c = self.analyst["costs"]
        self.charges = lambda side, n: costs.buy_charges(c, n) if side == "BUY" else costs.sell_charges(c, n)

    def __getattr__(self, name):  # anything else the engine asks the strategy for is LiveRules'
        return getattr(self.__dict__["old"], name)

    def on_session(self, view) -> OldDecision:
        old = self.old.on_session(view)
        self.sessions += 1
        self.orders += len(old.orders)
        book = view.book()
        holdings = tuple(Held(r.ticker, int(r.qty), float(r.avg_price), str(r.entry_date)) for r in book.itertuples())
        market = PitMarket(view, self.data if self.data is not None else view.store._data)
        ctx = SessionContext(view.asof, view.cal, market, "backtest", holdings, float(view.cash), float(old.nav_row["nav"]), "backtest",
                             view.limits(), self.state, charges=self.charges)
        try:
            new = run_session(self.sdk, ctx, None)
        except StrategyCheckFailed as e:
            self.diffs.append(Diff(view.asof, "failed", [_order(o) for o in old.orders], f"{e.check}: {e.detail}"))
            self.state.clear()
            self.state.update(old_state(self.old))  # carry on from today's strategy's memory, so later differences are their own
            return old
        self.compare(view.asof, old, new, {h.ticker for h in holdings})
        mine, theirs = {k: self.state.get(k) for k in STATE}, old_state(self.old)
        if mine != theirs:
            self.diffs.append(Diff(view.asof, "state", theirs, mine))
            self.state.clear()
            self.state.update(theirs)
        return old

    def compare(self, day, old, new, held):
        a = [_order(o) for o in old.orders]
        b = [(o.ticker, o.group, o.side, o.qty, o.reason, o.priority) for o in new.orders]
        if a != b:
            self.diffs.append(Diff(day, "orders", a, b))
        for o, n in zip(old.orders, new.orders, strict=False):
            if o.side == "BUY" and n.side == "BUY" and o.ticker == n.ticker and not _same(o.stop, n.stop):
                self.diffs.append(Diff(day, f"buy stop {o.ticker}", o.stop, n.stop))
        stops = {t: s for t, s in new.stops.items() if t in held}
        if set(stops) != set(old.stops) or any(not _same(old.stops[t], stops[t]) for t in old.stops):
            self.diffs.append(Diff(day, "stops", dict(old.stops), stops))


STATE = ("positions", "cooldown", "deferred", "last_good")


def old_state(old: LiveRules) -> dict:
    """LiveRules' memory (its three tables and the last session it ran) in the sample's form."""
    def table(name: str) -> dict:
        frame = old.state[name]
        return {r["ticker"]: {k: v for k, v in r.items() if k != "ticker"} for r in frame.to_dict("records")}

    return {"positions": table("positions"), "cooldown": table("cooldown"), "deferred": table("deferred"), "last_good": old._last_good}


def _order(o) -> tuple:
    return (o.ticker, o.bucket, o.side, o.qty, o.reason, o.priority)


def _same(a, b) -> bool:
    return (a is None and b is None) or (a is not None and b is not None and math.isclose(a, b, rel_tol=0, abs_tol=0))


SIMPLE_OVERRIDES = Path(__file__).parent / "fixtures" / "simple_overrides.json"  # today's simple overlay, kept for the comparison


def old_configs(settings: str) -> tuple[dict, dict]:
    """Today's (risk, analyst) configs for one of the sample's settings: LiveRules' defaults, with the simple overlay's overrides for
    vol_adjusted_monthly (tests/examples/fixtures/simple_overrides.json, the old backtest/config/simple.json)."""
    from app.strategy import configs  # noqa: PLC0415 - today's strategy, only for the comparison

    overrides = {"risk": {}, "analyst": {}}
    if settings == "vol_adjusted_monthly":
        overrides = json.loads(SIMPLE_OVERRIDES.read_text(encoding="utf-8"))["overrides"]
    return configs.build(configs.default_values(LiveRules), overrides)


def load_sample(home: Path, params: dict):
    return load("momentum_rotation", home, params).strategy
