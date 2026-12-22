"""Today's live trading rules as a strategy: weekly targets on rebalance days, then the live app.risk.run.decide() once per
session with its state and NAV history kept here, in memory.

Targets (regime and per-bucket picks) are what `python -m app.analyst.signals --as-of` builds for the date, computed from the
View's as-of data: the regime history from index_closes(), the picks from panels() and members().
Selection window: single_path=True (default, ADR 7) slices the last rows of the session's panel and keeps the bucket's
members; single_path=False is today's static-universe window, the last rows of the bucket's own dates (the compat profile).

Not reproduced: the live data-quality gates (maxMissingShare, bucket-file age), the registry's active flag, and the
delta/holdings fields decide() does not read.
"""

import copy
import logging
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from app.analyst import common as analyst_common
from app.analyst import regime, selector
from app.risk import common as risk_common
from app.risk import nav
from app.risk import run as risk_run
from app.risk.common import TABLES, Account, Context
from app.shared.market import rebalance_dates
from app.strategy import live_rules_tunables
from app.strategy.base import Decision, Order, View
from app.strategy.tunable import LinearConstraint, TunableParam, read_value, write_paths

LOG = logging.getLogger(__name__)
NO_PATH = Path("-")  # decide() reads and writes no file; the Account's paths are never used
UNKNOWN = {"raw": "Unknown", "active": "Unknown"}
STR = pd.Series(["x"]).dtype  # the dtype pandas infers for a column of text


def _kind(v) -> str:
    """How pandas infers a column made of this one value: f float64, i int64, s text, n None; o anything else."""
    t = type(v)
    return "f" if t in (float, np.float64) else "i" if t in (int, np.int64) else "s" if t is str else "n" if v is None else "o"


def _column(values: list, kinds: set[str]):
    """The column pd.DataFrame(rows) infers from `values` whose value kinds are `kinds`; None when that is not one of the
    cases below (the caller then lets pandas infer it)."""
    if kinds <= {"f", "n"} and "f" in kinds:
        return np.array(values, dtype=np.float64)  # None becomes NaN, as the inference makes it
    if kinds == {"i"} and all(-2**63 <= v < 2**63 for v in values):
        return np.array(values, dtype=np.int64)
    if kinds == {"s"}:
        return pd.array(values, dtype=STR)
    if kinds == {"n"}:
        return np.array(values, dtype=object)
    return None


class LiveRules:
    """The default strategy. risk_cfg / analyst_cfg are the live configs (backtest overrides applied); restart_after is the
    simulated owner's restart of a flat-locked ladder in sessions (None = never, the live behaviour)."""

    name = "live_rules"
    version = "1.0.0"
    # the settings this strategy owns (its values file, app.strategy.values), as (config, dotted path)
    STRATEGY_KEYS: tuple[tuple[str, str], ...] = (
        ("risk", "stops"), ("risk", "sizing.riskPerPositionPct"), ("risk", "sizing.noTradeBand"), ("risk", "cooldown"),
        ("risk", "exposure"), ("risk", "tax.deferral"),
        ("analyst", "strategies"), ("analyst", "selector"), ("analyst", "regime"), ("analyst", "composition"), ("analyst", "rebalance"))

    def __init__(self, risk_cfg: dict, analyst_cfg: dict, restart_after: int | None, single_path: bool = True):
        self.risk, self.cfg, self.restart_after, self.single_path = risk_cfg, analyst_cfg, restart_after, single_path
        self.rows = selector.rows_needed(analyst_cfg)
        self.state = {name: pd.DataFrame(columns=cols, dtype=str) for name, (_, cols) in TABLES.items()} | {"ladder": None}
        self.nav_rows: list[dict] = []
        self._nav_cols: dict[str, list] = {c: [] for c in nav.NAV_COLS}  # nav_rows by column
        self._nav_kinds: dict[str, set[str]] = {c: set() for c in nav.NAV_COLS}  # the _kind of every value in each column
        self.restarts: list[str] = []  # sessions on which the simulated owner restarted a flat-locked ladder
        self._sessions = 0  # on_session calls so far
        self._lock: tuple[str, int] | None = None  # (flatLockedSince, the session number of that day)
        self._last_good: str | None = None
        self._hist_key, self._hist, self._active = None, pd.DataFrame(columns=regime.HISTORY_COLS), []
        self._regime_cache = None  # _regime_history's kept weeks: (closes they cover, those closes, their dates, rows, state after)

    # --- tunable settings (used by the HPO engine; a live run never calls these) ---------------------------------------
    @classmethod
    def tunables(cls) -> tuple[tuple[TunableParam, ...], tuple[LinearConstraint, ...]]:
        """The settings a study may tune, with their hard limits, and the constraints between them."""
        return live_rules_tunables.PARAMS, live_rules_tunables.CONSTRAINTS

    @classmethod
    def _paths(cls, param: TunableParam, analyst: dict) -> tuple[str, ...]:
        """The paths a setting's value is read from."""
        return param.paths

    @classmethod
    def read_params(cls, risk: dict, analyst: dict) -> dict:
        """The value of every tunable setting in the configs (read_value of its paths: KeyError if missing, ValueError if they disagree)."""
        cfgs = {"risk": risk, "analyst": analyst}
        return {p.key: read_value(cfgs[p.target], cls._paths(p, analyst)) for p in cls.tunables()[0]}

    @classmethod
    def _write(cls, values: dict, cfgs: dict) -> None:
        """Write each given setting's paths in the (copied) configs."""
        by_key = {p.key: p for p in cls.tunables()[0]}
        for key, value in values.items():
            p = by_key[key]
            write_paths(cfgs[p.target], p.paths, float(value) if p.kind == "float" else value)  # 0 and 0.0 are one try

    @classmethod
    def apply_params(cls, values: dict, risk: dict, analyst: dict) -> tuple[dict, dict]:
        """(risk, analyst): copies of the configs with the given settings written (the rest keep their values), regime.minRows raised to
        what the slowest regime window needs, then checked against the constraints and the app's own validators. ValueError names
        an unknown setting, a value outside its limits or off its grid, a broken constraint or the validator's complaint."""
        params, constraints = cls.tunables()
        by_key = {p.key: p for p in params}
        unknown = sorted(set(values) - set(by_key))
        if unknown:
            raise ValueError(f"{cls.name}: unknown settings {', '.join(unknown)}")
        for key, value in values.items():
            p = by_key[key]
            if not p.contains(value):
                raise ValueError(f"{cls.name}: {key}={value!r} is outside {p.low}..{p.high} step {p.step}")
        cfgs = {"risk": copy.deepcopy(risk), "analyst": copy.deepcopy(analyst)}
        try:
            cls._write(values, cfgs)
            r = cfgs["analyst"]["regime"]
            longest = max(r.get("smaSlow", 200), r.get("momentumDays", 63)) + r.get("unknownExtra", regime.UNKNOWN_EXTRA) + 1
            r["minRows"] = max(r["minRows"], longest)  # data sufficiency follows the regime windows
            now = cls.read_params(cfgs["risk"], cfgs["analyst"])
            for c in constraints:
                if not c.holds(now):
                    raise ValueError(f"{cls.name}: constraint {c} not met (total {c.total(now):g})")
            analyst_common.validate(cfgs["analyst"])
            risk_common.validate(cfgs["risk"], "run")
        except KeyError as e:
            raise ValueError(f"{cls.name}: config has no {e}") from e
        return cfgs["risk"], cfgs["analyst"]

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
            h = self._regime_history(close) if len(close) else pd.DataFrame(columns=regime.HISTORY_COLS)
            if not final and len(h) and date.fromisoformat(h.date.iloc[-1]).isocalendar()[:2] == week:
                h = h.iloc[:-1]  # this week's row is not written before its last session
            self._hist_key, self._hist, self._active = key, h, list(h.active_regime)
        return self._hist

    def _regime_history(self, close: pd.Series) -> pd.DataFrame:
        """regime.regime_history(close) for this config, without running the weekly state through every week again.

        Each weekly row reads only the closes up to its own date, so the rows of the ISO weeks before close's last one are kept
        from the previous call when close starts with the closes that call saw (checked value by value), and only the newer weeks
        are computed; the last week, which may still gain sessions, is computed every time. Anything else is computed afresh."""
        persistence, windows, shape = self.cfg["regime"]["persistenceWeeks"], regime.windows_of(self.cfg), regime.shape_of(self.cfg)
        idx = close.index
        if not (isinstance(idx, pd.DatetimeIndex) and idx.is_monotonic_increasing and idx.is_unique):
            self._regime_cache = None
            return regime.regime_history(close, persistence, windows, **shape)
        values, stamps = close.to_numpy(), idx.asi8
        k, seen, seen_at, rows, state = self._regime_cache or (0, None, None, [], regime.START)
        if k and not (len(values) >= k and np.array_equal(values[:k], seen, equal_nan=True) and np.array_equal(stamps[:k], seen_at)):
            k, rows, state = 0, [], regime.START
        raw = regime.raw_regimes(close, windows, **shape)
        last = idx[-1].normalize()
        m = max(k, int(idx.searchsorted(last - pd.Timedelta(days=last.weekday()))))  # the first close of the last ISO week
        new, state = regime.weekly_rows(raw[rebalance_dates(idx[k:m])], persistence, state)
        rows = rows + new
        self._regime_cache = (m, values[:m].copy(), stamps[:m].copy(), rows, state)
        tail, _ = regime.weekly_rows(raw[rebalance_dates(idx[m:])], persistence, state)
        return pd.DataFrame(rows + tail, columns=regime.HISTORY_COLS)

    def regimes(self, view: View) -> tuple[dict, list[str]]:
        """({raw, active} of the newest weekly row, the active regimes of all rows oldest first), as app.risk.run.regime_now reads them."""
        h = self._history(view)
        if not len(h):
            return dict(UNKNOWN), []
        row = h.iloc[-1]
        return {"raw": row.raw_regime, "active": row.active_regime}, list(self._active)

    def _window(self, adj: pd.DataFrame, value: pd.DataFrame, names) -> tuple[pd.DataFrame, pd.DataFrame]:
        have = set(adj.columns)
        cols = sorted(c for c in names if c in have)
        k = self.rows
        if self.single_path:
            a = adj.iloc[-k:][cols].dropna(how="all")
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
        if value.index.equals(adj.index) and adj.index.is_unique:  # a's rows lie in the last k rows: look them up there only
            return a, value.iloc[-k:][cols].loc[a.index]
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

    def _add_nav(self, row: dict) -> None:
        self.nav_rows.append(row)
        for c in nav.NAV_COLS:
            self._nav_cols[c].append(row.get(c))
            self._nav_kinds[c].add(_kind(row.get(c)) if c in row else "o")

    def _navs(self) -> pd.DataFrame:
        """pd.DataFrame(self.nav_rows, columns=NAV_COLS), built column by column with the dtype pandas would infer when every
        column is of one of _column's kinds (the same frame, without inferring each value again every session)."""
        if self.nav_rows:
            cols = {c: _column(self._nav_cols[c], self._nav_kinds[c]) for c in nav.NAV_COLS}
            if any(v is None for v in cols.values()):
                return pd.DataFrame(self.nav_rows, columns=nav.NAV_COLS)
            return pd.DataFrame(cols, columns=nav.NAV_COLS)
        return pd.DataFrame({c: pd.Series(dtype=float) for c in nav.NAV_COLS}).astype({"date": str, "active_regime": str})

    def on_session(self, view: View) -> Decision:
        asof = view.asof
        d = date.fromisoformat(asof)
        self._sessions += 1
        rebalance = bool(view.rebalance) and view.cal.scheduled(d, self.cfg["rebalance"]["schedule"])
        T = self.targets(view) if rebalance else None
        regimes = self.regimes(view)
        cfg = self.risk
        if self.restart_after is not None and self._restart_due(regimes[1]):
            cfg = {**cfg, "ladder": {**cfg["ladder"], "restartFrom": asof}}
            self.restarts.append(asof)
        ctx = Context(cfg, asof, view.cal, view.store, LOG, view.members(), last_good=self._last_good, surv=view.surveillance,
                      rebalance=rebalance, targets=T)
        navs = self._navs()
        pf = Account("backtest", NO_PATH, navs, NO_PATH, view.book(), view.cash)
        out = risk_run.decide(ctx, pf, dict(self.state), navs, None, view.bench_close(), regimes, f"backtest-{asof}", [])
        # what save_state and the next load would give back: tables as text, '' for missing
        self.state = {name: out["state"][name].fillna("").astype(str) for name in TABLES} | {"ladder": out["state"]["ladder"]}
        lad = self.state["ladder"]
        if lad and lad.get("flatLocked") and lad.get("flatLockedSince") == asof:
            self._lock = (asof, self._sessions)
        self._add_nav(out["nav_row"])
        self._last_good = asof
        sig, stops = out["signal"], out["stops"]
        orders = [Order(a["ticker"], a["bucket"], a["side"], int(a["qty"]), a["reason"], a["priority"], _buy_stop(a, stops))
                  for a in sig["actions"]]
        return Decision(orders, out["nav_row"], list(sig["warnings"]), sig, stops)


def _buy_stop(action: dict, stops: dict[str, float]) -> float | None:
    """A buy's raw-price stop: the sizer's entry stop for a new name, the held stop for a top-up (else the sizer's stop width
    below the reference price); None for a sell."""
    if action["side"] != "BUY":
        return None
    d = action["detail"]
    if "stopPriceAtEntry" in d:
        return d["stopPriceAtEntry"]
    return stops.get(action["ticker"], action["refPriceInr"] * (1 - d["stopWidthPct"]))
