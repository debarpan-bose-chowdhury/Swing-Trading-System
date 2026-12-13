"""Today's live trading rules as a strategy: weekly targets on rebalance days, then the live app.risk.run.decide() once per
session with its state and NAV history kept here, in memory.

Targets (regime and per-bucket picks) are what backtest/targets.py builds and `python -m app.analyst.signals --as-of` agrees
with, computed from the View's as-of data: the regime history from index_closes(), the picks from panels() and members().
Selection window: single_path=True (default, Design 16.1) slices the last rows of the session's panel and keeps the bucket's
members; single_path=False is today's static-universe window, the last rows of the bucket's own dates (the compat profile).

Not reproduced, as in backtest/targets.py: the live data-quality gates (maxMissingShare, bucket-file age), the registry's
active flag, and the delta/holdings fields decide() does not read.
"""

import logging
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from app.analyst import regime, selector
from app.market.common import IST
from app.market.tradingcal import scheduled
from app.risk import nav
from app.risk import run as risk_run
from app.risk.common import TABLES, Context, Portfolio
from app.strategy.base import Decision, Order, View

LOG = logging.getLogger("app.strategy.live_rules")
NO_PATH = Path("-")  # decide() reads and writes no file; the Portfolio's paths are never used
UNKNOWN = {"raw": "Unknown", "active": "Unknown"}


class LiveRules:
    """The default strategy. risk_cfg / analyst_cfg are the live configs (backtest overrides applied); restart_after is the
    simulated owner's restart of a flat-locked ladder in sessions (None = never, the live behaviour)."""

    name = "live_rules"
    version = "1"

    def __init__(self, risk_cfg: dict, analyst_cfg: dict, restart_after: int | None, single_path: bool = True):
        self.risk, self.cfg, self.restart_after, self.single_path = risk_cfg, analyst_cfg, restart_after, single_path
        self.rows = selector.rows_needed(analyst_cfg)
        self.state = {name: pd.DataFrame(columns=cols, dtype=str) for name, (_, cols) in TABLES.items()} | {"ladder": None}
        self.nav_rows: list[dict] = []
        self.restarts: list[str] = []  # sessions on which the simulated owner restarted a flat-locked ladder
        self._sessions = 0  # on_session calls so far
        self._lock: tuple[str, int] | None = None  # (flatLockedSince, the session number of that day)
        self._last_good: str | None = None
        self._hist_key, self._hist, self._active = None, pd.DataFrame(columns=regime.HISTORY_COLS), []

    # --- regime and targets ------------------------------------------------------------------------------------------
    def _history(self, view: View) -> pd.DataFrame:
        """The weekly regime rows dated on or before the session, as the Friday analyst run writes them: a week's row exists
        once its last Monday-Friday trading day (the calendar's) has closed. Recomputed at most twice a week."""
        d = date.fromisoformat(view.asof)
        week = d.isocalendar()[:2]
        final = d.weekday() >= 5 or view.cal.live_rebalance_date(d) == d
        key = view.asof if final else week  # Monday to Thursday of one week see the same rows
        if key != self._hist_key:
            close = view.index_closes()
            h = (regime.regime_history(close, self.cfg["regime"]["persistenceWeeks"], regime.windows_of(self.cfg), **regime.shape_of(self.cfg))
                 if len(close) else pd.DataFrame(columns=regime.HISTORY_COLS))
            if not final and len(h) and date.fromisoformat(h.date.iloc[-1]).isocalendar()[:2] == week:
                h = h.iloc[:-1]  # this week's row is not written before its last session
            self._hist_key, self._hist, self._active = key, h, list(h.active_regime)
        return self._hist

    def regimes(self, view: View) -> tuple[dict, list[str]]:
        """({raw, active} of the newest weekly row, the active regimes of all rows oldest first), as app.risk.run.regime_now reads them."""
        h = self._history(view)
        if not len(h):
            return dict(UNKNOWN), []
        row = h.iloc[-1]
        return {"raw": row.raw_regime, "active": row.active_regime}, list(self._active)

    def _window(self, adj: pd.DataFrame, value: pd.DataFrame, names) -> tuple[pd.DataFrame, pd.DataFrame]:
        cols = sorted(c for c in names if c in adj.columns)
        if self.single_path:
            a = adj.iloc[-self.rows:][cols].dropna(how="all")
        else:
            # the last `rows` rows of adj[cols].dropna(how="all"): dropna keeps or drops each row on its own, so a tail holding at least
            # `rows` kept rows (or the whole panel) gives the same rows; only that tail is copied, not the whole history every week
            k = 2 * self.rows
            while True:
                a = adj.iloc[-k:][cols].dropna(how="all")
                if len(a) >= self.rows or k >= len(adj):
                    break
                k *= 4
            a = a.iloc[-self.rows:]
        return a, value.loc[a.index, cols]

    def targets(self, view: View) -> dict | None:
        """The targets dict for the session, None when it is not a weekly row date (live: the Gate)."""
        h = self._history(view)
        if not len(h) or h.date.iloc[-1] != view.asof:
            return None
        closes = len(view.index_closes())
        if closes < self.cfg["regime"]["minRows"]:
            raise ValueError(f"index has {closes} rows, need at least {self.cfg['regime']['minRows']}")
        row, cfg = h.iloc[-1], self.cfg
        active, members = row.active_regime, view.members()
        adj, value = view.panels()
        buckets = {}
        for b in self.risk["buckets"]:
            strategy = cfg["strategies"].get(active, {}).get(b)
            picks, reserve = [], []
            if strategy and strategy["top_n"] > 0 and cfg["composition"].get(b, 0) > 0:
                a, v = self._window(adj, value, members[b])
                picks, reserve, _ = selector.pick(a, v, view.asof, strategy, active, cfg["selector"])
            buckets[b] = {"strategy": strategy, "selected": picks, **({"reserve": reserve} if picks and reserve else {})}
        return {"schemaVersion": 1, "status": "ok", "rebalanceDate": view.asof,
                "regime": {"index": cfg["regime"]["index"], "raw": row.raw_regime, "active": active, "pending": row.pending_regime,
                           "pendingRemainingDays": int(row.pending_remaining_days), "persistenceWeeks": cfg["regime"]["persistenceWeeks"]},
                "composition": cfg["composition"], "buckets": buckets}

    # --- one session -------------------------------------------------------------------------------------------------
    def _restart_due(self, history: list[str]) -> bool:
        """A flat-locked ladder, at least restart_after sessions since the lock, and the regime recovered (ladder.reRisk)."""
        lad = self.state["ladder"]
        if not lad or not lad.get("flatLocked") or not lad.get("flatLockedSince"):
            return False
        if self._lock is None or self._lock[0] != lad["flatLockedSince"] or self._sessions - self._lock[1] < self.restart_after:
            return False
        rr = self.risk["ladder"]["reRisk"]
        return len(history) >= rr["consecutiveWeeks"] and all(r in rr["regimes"] for r in history[-rr["consecutiveWeeks"]:])

    def _navs(self) -> pd.DataFrame:
        if self.nav_rows:
            return pd.DataFrame(self.nav_rows, columns=nav.NAV_COLS)
        return pd.DataFrame({c: pd.Series(dtype=float) for c in nav.NAV_COLS}).astype({"date": str, "active_regime": str})

    def on_session(self, view: View) -> Decision:
        asof = view.asof
        d = date.fromisoformat(asof)
        self._sessions += 1
        rebalance = bool(view.rebalance) and scheduled(d, self.cfg["rebalance"]["schedule"])
        T = self.targets(view) if rebalance else None
        regimes = self.regimes(view)
        cfg = self.risk
        if self.restart_after is not None and self._restart_due(regimes[1]):
            cfg = {**cfg, "ladder": {**cfg["ladder"], "restartFrom": asof}}
            self.restarts.append(asof)
        ctx = Context(cfg, asof, view.cal, view.store, LOG, view.members(), last_good=self._last_good, surv=view.surveillance,
                      rebalance=rebalance, targets=T)
        now = datetime(d.year, d.month, d.day, 21, 0, tzinfo=IST)
        pf = Portfolio("backtest", NO_PATH, NO_PATH, NO_PATH, view.book(), view.cash)
        out = risk_run.decide(ctx, pf, dict(self.state), self._navs(), None, view.bench_close(), regimes, now, f"backtest-{asof}", [])
        # what save_state / upsert_nav and the next load would give back: tables as text, '' for missing
        self.state = {name: out["state"][name].fillna("").astype(str) for name in TABLES} | {"ladder": out["state"]["ladder"]}
        lad = self.state["ladder"]
        if lad and lad.get("flatLocked") and lad.get("flatLockedSince") == asof:
            self._lock = (asof, self._sessions)
        self.nav_rows.append(out["nav_row"])
        self._last_good = asof
        sig = out["signal"]
        orders = [Order(a["ticker"], a["bucket"], a["side"], int(a["qty"]), a["reason"], a["priority"]) for a in sig["actions"]]
        return Decision(orders, out["nav_row"], list(sig["warnings"]), sig)
