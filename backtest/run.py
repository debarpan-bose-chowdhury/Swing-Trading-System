"""Backtest CLI on the event-driven engine (backtest/engine). Run from the repo root: python -m backtest.run --check

  python -m backtest.run [--check] [--overlay FILE ...] [--set KEY=V ...] [--strategy NAME] [--start D] [--end D]
                         [--open-holdout] [--reopen-holdout REASON] [--losses] [--compare [OVERLAY ...]] [--fixes] [--workers N]

Exit codes as in the app: 0 ok, 1 failed or refused (a bad command line too; a flag of the old CLI says what replaced it),
2 busy, 3 gate not met (run the upstream stage first).

- --check validates every config section, the compat and compare overlays and the app configs, and says where the holdout
  starts (read-only: it never pins the start). No network, no writes.
- A run simulates one config (backtest.json, then each --overlay in order, then each --set) with the strategy named by
  strategy.name (or --strategy) and writes backtest/data/runs/run_<label>_<start>_<end>_<confighash>.json and the same name .html
  (backtest/engine/report.py: the JSON report and one self-contained HTML page). The label is strategy.label, else strategy.name:
  the holdout key, the manifest's strategy (strategyClass keeps strategy.name) and the strategy the report names under its verdict.
  --strategy NAME that changes the class away from strategy.name drops an overlay's label, so the label becomes NAME.
- The holdout (evaluation.holdoutFile, backtest/holdout.json) is the last evaluation.holdoutDays of data, its start pinned the
  first time a run needs it. Without --open-holdout a run ends the day before it, and the data the engine gets is cut there,
  so nothing on or after the holdout start can be read. --open-holdout runs through the data's end, scores the holdout against
  the taxed Nifty 50 TRI and records the opening; a second opening of the same strategy needs --reopen-holdout "<reason>".
  With no TRI imported --open-holdout is refused (before anything is pinned or recorded): the opening is never spent against
  the price index.
- --compare runs one case per overlay (default: backtest/config/compare/pit_0, pit_50, pit_100 and today) in a process pool.
- --fixes (design 16.1) runs compat, compat with each result-changing fix switched to its default alone (ledger.paise,
  ledger.delistGraceSessions, strategy.singlePath, engine.compat = the Calendar clock) and the full default, all point-in-time with
  0% write-off, one start, ending before the holdout start, in a process pool; prints the table and writes it as runs/fixes_*.json.
- The write-off share of a held name whose series ended is ledger.writeOffShare (the compare overlays set 0, 0.5 and 1).
- An imported Nifty 50 TRI must cover the run's first and last session (up to prep.BENCHMARK_MAX_GAP sessions short at either end);
  otherwise the run is refused before anything is opened or recorded, and --check fails, so a stale TRI cannot skew a verdict.
"""

import argparse
import importlib.metadata
import json
import multiprocessing
import platform
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from app.analyst import regime
from app.market.store import Store
from app.market.tradingcal import Calendar
from app.risk import evaluator
from app.strategy import registry
from backtest import checks, config, diagnose, pit, prep, surv_proxy, tax, workers, xcheck
from backtest.dividends import Dividends
from backtest.engine import analyzer, clock, evaluation, loop, report
from backtest.engine.broker import Broker
from backtest.engine.execution import CircuitLock, Models, SqrtSlippage, VolumeCap
from backtest.engine.feed import Feed
from backtest.engine.ledger import Ledger
from backtest.engine.report import PRICE_BENCH_LABEL, SPLIT_LABEL, TODAY_LABEL

ENGINE_VERSION = "1"
MANIFEST_KEYS = ("gitCommit", "configHash", "dataHash", "strategy", "strategyClass", "strategyVersion", "engineVersion", "python", "packages",
                 "start", "end", "wallSeconds")
PACKAGES = ("numpy", "pandas", "pyarrow")
COMPAT_OVERLAY = "backtest/config/compat.json"
DEFAULT_COMPARE = tuple(f"backtest/config/compare/{n}.json" for n in ("pit_0", "pit_50", "pit_100", "today"))


class Refused(Exception):
    """A run the CLI refuses as asked (exit 1, the message alone)."""


# --- config -------------------------------------------------------------------------------------------------------------
def load_config(overlays=(), sets=(), strategy: str | None = None) -> dict:
    """backtest.json, then each overlay deep-merged in order (a later file wins), then each --set; not validated yet.

    `strategy` (--strategy NAME) sets strategy.name last. When it changes the class away from the config's strategy.name, the
    config's strategy.label (an overlay's, e.g. simple.json's "simple") is dropped, so the run's label, holdout key and file name
    become NAME: a label names the class it was set with. To run a class under another label, put both strategy.name and
    strategy.label in an overlay (--set edits only risk.* and analyst.* keys)."""
    cfg = config.apply_set(config.apply_overlay(config.load(sections=()), list(overlays)), list(sets))
    if strategy:
        s = cfg.get("strategy", {})
        if s.get("name") != strategy:
            s = {k: v for k, v in s.items() if k != "label"}
        cfg["strategy"] = {**s, "name": strategy}
    return cfg


def single_path(cfg: dict) -> bool:
    """strategy.singlePath, forced false only for the compat engine on today's names (the old engine's per-bucket window there)."""
    return False if cfg["engine"]["compat"] and cfg["universe"]["mode"] == "today" else cfg["strategy"]["singlePath"]


def build_strategy(cfg: dict, risk: dict, analyst: dict):
    s = {**cfg["strategy"], "singlePath": single_path(cfg), "restartAfter": config.restart_after(cfg)}
    return registry.strategy_for({"strategy": s, "risk": risk, "analyst": analyst})


def execution_models(cfg: dict, risk: dict) -> Models:
    """The realism models of cfg["execution"] for the risk config's costs and buckets (validated against those buckets)."""
    config.validate(cfg, ("execution",), buckets=list(risk["buckets"]))
    ex = cfg["execution"]
    sl = ex["slippage"]
    slippage = SqrtSlippage(risk["costs"], sl["k"]) if sl["model"] == "sqrt" else None  # fixed: fill_action's own per-bucket bps
    cap = VolumeCap({b: p / 100 for b, p in ex["volumeCapPct"].items()}) if ex["volumeCapPct"] else None
    bands = ex.get("circuitBandPct")
    # Circuit locks (design section 8): no per-name band history is stored, so every name uses its bucket's default band.
    circuit = CircuitLock(dict(bands), lambda ticker: None) if bands else None
    return Models(risk["costs"], slippage, cap, circuit)


def holdout_of(cfg: dict) -> evaluation.Holdout:
    ev = cfg["evaluation"]
    return evaluation.Holdout(Path(ev["holdoutFile"]), ev["holdoutDays"])


def index_frame(cfg: dict) -> pd.DataFrame:
    """The benchmark index (Date, OHLC, ...) read alone from app/data, as prep.load_pit reads it (ascending). Writes nothing."""
    return pit.read_series(Store(Path(cfg["paths"]["appData"]) / "market" / "indices", cutoff=""), pit.INDEX_KEY)


def benchmark_path(cfg: dict) -> Path:
    return Path(cfg["paths"]["data"]) / prep.BENCHMARK_FILE


def tri_dates(cfg: dict) -> list[str] | None:
    """The imported TRI's dates (ascending), None when no TRI is imported."""
    path = benchmark_path(cfg)
    return sorted(pd.read_parquet(path, columns=["Date"]).Date.astype(str)) if path.exists() else None


def tri_gap(tri: list[str], index: list[str], start: str, end: str) -> str | None:
    """Why the TRI does not cover the run's span, or None when it does. The span is the index's rows from start to end (the run's
    sessions); up to prep.BENCHMARK_MAX_GAP of them may fall before the TRI's first row or after its last (the import allows such a
    gap inside the series too). A TRI that stops short would give a benchmark CAGR over a shorter period than the strategy's."""
    span = [d for d in index if start <= d <= end]
    if not span:
        return None  # no sessions: the run itself refuses that range
    if not tri:
        return f"the imported Nifty 50 TRI is empty but the run spans {span[0]} to {span[-1]}"
    early, late = sum(d < tri[0] for d in span), sum(d > tri[-1] for d in span)
    if early <= prep.BENCHMARK_MAX_GAP and late <= prep.BENCHMARK_MAX_GAP:
        return None
    short = [f"{n} session(s) {where}" for n, where in ((early, f"before its first row {tri[0]}"), (late, f"after its last row {tri[-1]}"))
             if n > prep.BENCHMARK_MAX_GAP]
    return (f"the imported Nifty 50 TRI ({tri[0]} to {tri[-1]}) does not cover the run's span {span[0]} to {span[-1]}: "
            f"{' and '.join(short)} (at most {prep.BENCHMARK_MAX_GAP} allowed); re-run prep --benchmark with a TRI file that covers "
            "the data, or choose --start/--end inside the TRI")


def run_start(cfg: dict, start: str | None, index: pd.DataFrame, analyst: dict) -> str:
    """The run's first day: the explicit start, else window.start, else the first known regime of `index`."""
    return start or cfg["window"]["start"] or first_known_regime(index, analyst)


def _day_before(d: str) -> str:
    return (date.fromisoformat(d) - timedelta(1)).isoformat()


# --- one run ------------------------------------------------------------------------------------------------------------
@dataclass
class Plan:
    """What the parent decided before simulating: the config, the span and the holdout. Picklable, for the compare pool."""

    cfg: dict
    start: str | None  # explicit first day (None: window.start, else the first known regime)
    end: str | None  # last day to simulate (None: the data's end; only with the holdout open)
    holdout_start: str
    opened: bool = False
    opening: int | None = None  # the number this opening will be recorded as
    reason: str | None = None
    label: str = "run"
    prior_openings: int = 0  # holdout openings already recorded for the strategy (shown on a locked run's label)


def prepare(cfg: dict, start: str | None, end: str | None, open_holdout: bool = False, reopen_reason: str | None = None,
            label: str = "run") -> Plan:
    """Validate what a run uses, apply the lock, check the TRI covers the span, then pin the holdout start. Raises Refused (or
    HoldoutError) before any simulation; a refused run writes nothing. An opening needs an imported TRI: the pass rule is "beats
    the Nifty 50 TRI", so the one-time opening is never spent against the price index."""
    config.validate(cfg, config.RUN_SECTIONS)
    idx = index_frame(cfg)
    dates = list(idx.Date)
    if not dates:
        raise prep.MissingInput(f"no {pit.INDEX_KEY} index under {cfg['paths']['appData']}/market; run the Ticker Data stages first")
    holdout = holdout_of(cfg)
    hstart, _ = holdout.peek_start(dates[-1])  # pinned below, once nothing refuses the run
    end = end or cfg["window"]["end"]
    if open_holdout and end is not None and end < hstart:
        raise Refused(f"--open-holdout with the end {end} before the holdout start {hstart} opens nothing")
    if not open_holdout and reopen_reason:
        raise Refused("--reopen-holdout needs --open-holdout")
    if not open_holdout and end is not None and end >= hstart:
        raise Refused(f"the end {end} is on or after the holdout start {hstart}: the holdout is locked; add --open-holdout to open it "
                      f"(each opening is recorded in {holdout.path})")
    if open_holdout and tri_dates(cfg) is None:
        raise Refused("--open-holdout needs the Nifty 50 TRI: none is imported, so the holdout would be scored against the price index "
                      "and the one-time opening spent on the weaker benchmark; import the TRI first with "
                      "`python -m backtest.prep --benchmark FILE`")
    _check_tri(cfg, idx, start, end or (dates[-1] if open_holdout else _day_before(hstart)), None if open_holdout else hstart)
    holdout.start(dates[-1])
    if open_holdout:
        opening = holdout.check_open(config.strategy_label(cfg), reopen_reason)  # HoldoutError: before any simulation
        return Plan(cfg, start, end, hstart, True, opening, reopen_reason, label)
    return Plan(cfg, start, end or _day_before(hstart), hstart, label=label, prior_openings=holdout.openings(config.strategy_label(cfg)))


def _check_tri(cfg: dict, index: pd.DataFrame, start: str | None, end: str, before: str | None) -> None:
    """Refuse (before any holdout check, opening or simulation) a run whose imported TRI does not cover its span. The index is cut
    before `before` (the holdout start of a locked run), as the run's own data is. No TRI: nothing to check (price-index fallback)."""
    tri = tri_dates(cfg)
    if tri is None:
        return
    if before is not None:
        index = index[index.Date < before].reset_index(drop=True)
    if index.empty:
        return  # simulate refuses an empty index
    first = run_start(cfg, start, index, config.app_configs(cfg)[1])
    why = tri_gap(tri, list(index.Date), first, end)
    if why:
        raise Refused(why)


def cut_data(data: pit.PitData, before: str) -> pit.PitData:
    """The data with every row dated on or after `before` removed (series and index); a series left empty is dropped."""
    series = {}
    for t, df in data.series.items():
        n = int(np.searchsorted(data.dates[t], before, side="left"))
        if n:
            series[t] = df.iloc[:n]
    out = pit.PitData(series, data.index[data.index.Date < before].reset_index(drop=True), data.buckets)
    if data.membership is not None:
        out.add_pit({}, data.membership)
    return out


def first_known_regime(index: pd.DataFrame, analyst: dict) -> str:
    """The first weekly row whose active regime is known: the earliest day anything can be selected."""
    close = pd.Series(index.Close.to_numpy(float), index=pd.DatetimeIndex(index.Date))
    h = regime.regime_history(close, analyst["regime"]["persistenceWeeks"], regime.windows_of(analyst), **regime.shape_of(analyst))
    known = h[h.active_regime != "Unknown"]
    if known.empty:
        raise Refused(f"the index ({len(close)} rows to {index.Date.iloc[-1]}) never gives a known regime: nothing can be selected")
    return str(known.date.iloc[0])


def _check_min_rows(data: pit.PitData, analyst: dict, first: str) -> None:
    """regime.minRows index rows on or before the first session, else a clear error now instead of a failure mid-run."""
    need, have = analyst["regime"]["minRows"], int((data.index.Date <= first).sum())
    if have < need:
        ok = f"start on or after {data.index.Date.iloc[need - 1]}" if len(data.index) >= need else f"the index has only {len(data.index)} rows"
        raise Refused(f"regime.minRows: the index has {have} rows up to the first session {first} (index closes the clock carried over "
                      f"a gap included), need {need}; {ok}")


def _dividends(cfg: dict, before: str | None) -> Dividends:
    """backtest/data/dividends.csv cut before `before` (a locked run); found False (no file) puts the "no dividends file" label on the report."""
    divs = Dividends.load(Path(cfg["paths"]["data"]) / "dividends.csv")
    if before is not None:
        divs.cut(before)
    return divs


def benchmark(cfg: dict, nav: pd.DataFrame, before: str | None) -> tuple[pd.Series, str]:
    """(benchmark closes indexed by ISO date, "tri" or "price"): the imported Nifty 50 TRI (cut before `before`), else the run's own
    price-index closes."""
    path = benchmark_path(cfg)
    if path.exists():
        df = pd.read_parquet(path)
        s = pd.Series(df.Close.to_numpy(float), index=df.Date.astype(str).to_numpy())
        return (s[s.index < before] if before else s), "tri"
    return pd.Series(nav.bench_close.to_numpy(float), index=nav.date.astype(str).to_numpy()), "price"


@dataclass
class Outcome:
    """Everything build_result reads: one finished simulation and its context."""

    plan: Plan
    risk: dict
    analyst: dict
    strategy_version: str
    result: loop.Result
    data_hash: str
    bench: pd.Series
    bench_kind: str
    calendar_closed: list[str]  # index rows in the range on days the NSE calendar calls closed
    has_dividends: bool
    single_path: bool
    bench_gaps: list[str] = field(default_factory=list)  # trading days the index had no row for (its previous close was carried)


def simulate(plan: Plan, keep: list | None = None) -> dict:
    """One case: build the engine on the (cut) data, run it and return the result dict (build_result). Runs in a worker for compare.

    keep: when a list, (loop.Result, data, risk) is appended (for the loss report)."""
    t0 = time.perf_counter()
    cfg = plan.cfg
    risk, analyst = config.app_configs(cfg)
    models = execution_models(cfg, risk)
    strategy = build_strategy(cfg, risk, analyst)
    full = prep.load_pit(cfg)
    data = full if plan.opened else cut_data(full, plan.holdout_start)  # Review Focus 4: nothing on or after the holdout start
    if list(risk["buckets"]) != list(data.buckets):
        raise ValueError(f"risk buckets {risk['buckets']} differ from the universe buckets {list(data.buckets)}")
    if data.index.empty:
        raise Refused(f"no index rows before the holdout start {plan.holdout_start}")
    data_hash = data.data_hash()  # the stored data, before the clock carries index closes over its gaps
    feed, cal = Feed(data), Calendar(risk["paths"]["calendar"])
    start = run_start(cfg, plan.start, data.index, analyst)
    sessions = clock.sessions(cal, feed, start, plan.end, compat=cfg["engine"]["compat"])  # may add carried rows to data.index
    if not sessions:
        raise Refused(f"no sessions between {start} and {plan.end or 'the end of the data'} (the index runs "
                      f"{data.index.Date.iloc[0]} to {data.index.Date.iloc[-1]})")
    _check_min_rows(data, analyst, sessions[0])
    closed = [d for d in checks.calendar_check(cal, list(data.index.Date))["notTrading"] if sessions[0] <= d <= sessions[-1]]
    divs = _dividends(cfg, None if plan.opened else plan.holdout_start)
    print(f"[{plan.label}] {config.strategy_label(cfg)} {sessions[0]} .. {sessions[-1]}: {len(sessions)} sessions", flush=True)
    r = loop.run(feed, strategy, Broker(config.carry_over_days(cfg, risk), models, risk["liquidity"]["advDays"]),
                 Ledger(cfg["capital"]["inr"], paise=cfg["ledger"]["paise"]), sessions, divs, surv_proxy.surveillance_for(data, cfg), cal,
                 delist_grace=cfg["ledger"]["delistGraceSessions"], haircut=cfg["ledger"]["writeOffShare"], progress=_progress(plan.label))
    if r.nav.empty or r.nav.nav.isna().any():
        raise ValueError(f"strategy {cfg['strategy']['name']} records no NAV (its decisions' nav_row has no 'nav' on "
                         f"{r.nav.date[r.nav.nav.isna()].iloc[0] if len(r.nav) else sessions[0]})")
    if keep is not None:
        keep.append((r, data, risk))
    bench, kind = benchmark(cfg, r.nav, None if plan.opened else plan.holdout_start)
    out = build_result(Outcome(plan, risk, analyst, str(strategy.version), r, data_hash, bench, kind, closed, divs.found, single_path(cfg),
                               [d for d in sessions if d in feed.carried]))  # warm-up days are carried too, but are not sessions
    out["manifest"]["wallSeconds"] = round(time.perf_counter() - t0, 3)
    return out


# --- the result ---------------------------------------------------------------------------------------------------------
def git_commit() -> str:
    """HEAD's commit, with "-dirty" appended when the work tree has changes (git status --porcelain is not empty; git-ignored
    files such as backtest/data do not count). "unknown" when git cannot say; a failed status check keeps the bare commit."""
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=Path(__file__).resolve().parent, capture_output=True, text=True, check=True,
                              timeout=10).stdout.strip()

    try:
        sha = git("rev-parse", "HEAD")
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if not sha:
        return "unknown"
    try:
        dirty = bool(git("status", "--porcelain"))
    except (OSError, subprocess.SubprocessError):
        dirty = False
    return sha + ("-dirty" if dirty else "")


def _version(name: str) -> str:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def holdout_label(plan: Plan, opening: int | None = None) -> str:
    if not plan.opened:
        return (f"Holdout locked: simulated up to {plan.end}, the day before the holdout start {plan.holdout_start} "
                f"(opened {plan.prior_openings} time(s) so far for strategy '{config.strategy_label(plan.cfg)}'; open it with --open-holdout; "
                "every opening is recorded)")
    reason = f"; reason: {plan.reason}" if plan.reason else ""
    return f"HOLDOUT OPENED: opening {opening or plan.opening} for strategy '{config.strategy_label(plan.cfg)}' (holdout from {plan.holdout_start}){reason}"


def _labels(o: Outcome) -> list[str]:
    cfg, r = o.plan.cfg, o.result
    ra, ex, lg = config.restart_after(cfg), cfg["execution"], cfg["ledger"]
    sl = ex["slippage"]
    labels = [holdout_label(o.plan),
              TODAY_LABEL if cfg["universe"]["mode"] == "today" else report.PIT_LABEL,
              *report.LABELS,
              (f"Owner restarts a flat-locked ladder: {len(r.restarts)} restart(s), each after {ra}+ sessions and a BULL/TREND recovery "
               "(not the live rule: live waits for a manual restartFrom)") if ra
              else "Live ladder: a flat-lock is never restarted (no manual restartFrom in a backtest)",
              "Tax schedule confirmed" if cfg["tax"]["confirmed"] else "Tax schedule is a DRAFT until backtest.json tax.confirmed is true",
              "Surveillance: PROVISIONAL price-behaviour proxy" if cfg["surv"]["proxy"] else "Surveillance NOT modelled (entries allowed, nothing flagged)",
              f"Engine {ENGINE_VERSION}: " + ("compat sessions (the index's own dates)" if cfg["engine"]["compat"] else "NSE calendar sessions")
              + f"; cash rounded to paise {'per fill' if lg['paise'] else 'once a session (compat)'}; delisting grace "
              f"{lg['delistGraceSessions']} session(s); write-off of a name that stopped trading {lg['writeOffShare']:.0%}; selection "
              + ("single path" if o.single_path else "per-bucket window (compat)"),
              f"Realism: slippage {sl['model']}" + (f" (k {sl['k']} bps)" if sl["model"] == "sqrt" else " (per-bucket bps)")
              + f"; volume cap {ex['volumeCapPct'] or 'off'}" + (" % of the session's volume" if ex["volumeCapPct"] else "")
              + (f"; circuit locks on (band {ex['circuitBandPct']} % per bucket)" if ex.get("circuitBandPct") else "; circuit locks off"),
              SPLIT_LABEL,
              report.WINDOWS_LABEL,
              PRICE_BENCH_LABEL if o.bench_kind == "price" else report.TRI_BENCH_LABEL,
              report.VS_BENCH_LABEL,
              report.VERDICT_TAX_LABEL]
    if not o.has_dividends:
        labels.append(report.NO_DIVIDENDS_LABEL)
    if o.bench_gaps:
        labels.append(f"index gaps: the Nifty index has no row for {len(o.bench_gaps)} trading day(s); the previous close was used: "
                      f"{', '.join(o.bench_gaps[:10])}" + (" ..." if len(o.bench_gaps) > 10 else ""))
    if o.calendar_closed:
        labels.append(f"calendar: {len(o.calendar_closed)} index row(s) in the range on days the NSE calendar calls closed, "
                      + ("simulated (compat follows the index's dates)" if cfg["engine"]["compat"] else "not simulated")
                      + f": {', '.join(o.calendar_closed[:10])}" + (" ..." if len(o.calendar_closed) > 10 else ""))
    return labels


def _holdout_block(o: Outcome, post: pd.Series, schedule: list[dict], days: int) -> dict:
    """Strategy post-tax CAGR on the holdout span against a taxed buy-and-hold of the benchmark bought with the strategy's post-tax
    value at the holdout start. excess None (fewer than two holdout values) counts as a failed holdout in the verdict."""
    p = o.plan
    w = post[post.index >= p.holdout_start]
    block = {"start": p.holdout_start, "opening": p.opening, "reason": p.reason, "span": [w.index[0], w.index[-1]] if len(w) else None,
             "cagr": None, "benchCagr": None, "excess": None}
    if len(w) >= 2:
        b = tax.buy_and_hold_after_tax(o.bench, w.index[0], w.index[-1], schedule, capital=float(w.iloc[0]))
        cs, cb = analyzer.cagr(w, days), analyzer.cagr(b, days)
        block.update(cagr=evaluator.num(cs) if cs is not None else None, benchCagr=evaluator.num(cb) if cb is not None else None,
                     excess=evaluator.num(cs - cb) if cs is not None and cb is not None else None)
    return block


def build_result(o: Outcome) -> dict:
    """The run's report (backtest.engine.report.build, schemaVersion 2): the runner computes the tax, the post-tax curve, the rolling
    windows, the holdout block and the verdict; the report formats them with the manifest, labels, metrics, curves, fills and trades."""
    cfg, r, plan = o.plan.cfg, o.result, o.plan
    nav, fills = r.nav, r.fills
    rf, days, capital, schedule = o.risk["evaluator"]["riskFreeRatePct"], evaluator.days_of(o.risk), cfg["capital"]["inr"], cfg["tax"]["schedule"]
    taxes = tax.assess(tax.lots(fills), schedule)
    post = tax.post_tax_curve(nav, taxes)
    start, end = str(nav.date.iloc[0]), str(nav.date.iloc[-1])
    ev = cfg["evaluation"]
    win = evaluation.windows(post[post.index < plan.holdout_start], o.bench, schedule, ev["windowYears"], ev["stepYears"], days=days)
    hold = _holdout_block(o, post, schedule, days) if plan.opened else "not opened"
    excess = None if not plan.opened else (hold["excess"] if hold["excess"] is not None else 0.0)
    manifest = {"gitCommit": git_commit(), "configHash": config.config_hash(cfg, o.risk, o.analyst), "dataHash": o.data_hash,
                "strategy": config.strategy_label(cfg), "strategyClass": cfg["strategy"]["name"], "strategyVersion": o.strategy_version,
                "engineVersion": ENGINE_VERSION,
                "python": platform.python_version(), "packages": {p: _version(p) for p in PACKAGES}, "start": start, "end": end,
                "wallSeconds": None}
    return report.build(r, config={"backtest": cfg, "risk": o.risk, "analyst": o.analyst}, manifest=manifest, labels=_labels(o),
                        taxes=taxes, post_tax=post, bench=o.bench, bench_kind=o.bench_kind, windows_df=win,
                        verdict=evaluation.verdict(win, excess, ev["windowPassShare"]), holdout=hold, holdout_start=plan.holdout_start,
                        rf=rf, days=days, capital=capital, extra_warnings={f"INDEX_ROW_ON_CLOSED_DAY:{d}": 1 for d in o.calendar_closed})


def write(cfg: dict, result: dict, suffix: str = "") -> Path:
    """The report as backtest/data/runs/run_<label>_<start>_<end>_<confighash><suffix>.json (label: strategy.label, else strategy.name)
    and the same name .html; returns the JSON path."""
    m = result["manifest"]
    path = Path(cfg["paths"]["data"]) / "runs" / f"run_{config.strategy_label(cfg)}_{m['start']}_{m['end']}_{m['configHash'][:8]}{suffix}.json"
    report.write_json(result, path)
    report.write_html(result, path.with_suffix(".html"))
    return path


def record_opening(plan: Plan, result: dict) -> None:
    """Record an opened holdout in the holdout file (parent process, before anything is printed or written)."""
    h = result["holdout"]
    n = holdout_of(plan.cfg).record(config.strategy_label(plan.cfg), result["manifest"]["strategyVersion"], result["manifest"]["configHash"],
                                    {k: h[k] for k in ("span", "cagr", "benchCagr", "excess")} | {"verdict": result["verdict"]},
                                    reason=plan.reason)
    if n != plan.opening:  # another run recorded in between: the label and block carry the number actually recorded
        h["opening"] = n
        result["labels"][0] = holdout_label(plan, n)
        result["headline"] = report.verdict_line(result)


def _pct(x) -> str:
    return "-" if x is None else f"{x:.2%}"


def summary(result: dict) -> str:
    m, post, v = result["manifest"], result["metrics"]["postTax"], result["verdict"]
    won = sum(1 for w in result["windows"] if w["won"])
    return (f"run: {m['strategy']} {m['start']} .. {m['end']}  post-tax CAGR {_pct(post['cagr'])}  maxDD {_pct(post['maxDrawdown'])}  "
            f"excess vs {result['benchmark']} {_pct(post['vsBenchmark']['excessCagr'])}  windows {won}/{len(result['windows'])} won  "
            f"verdict: windows {v['windows']}, holdout {v['holdout']}\nrun: {result['labels'][0]}")


def run_one(cfg: dict, start: str | None, end: str | None, open_holdout: bool = False, reopen_reason: str | None = None,
            losses: bool = False) -> Path:
    """One run, written to backtest/data/runs/. losses: also <run>_trades.csv and <run>_losses.txt (the loss report)."""
    plan = prepare(cfg, start, end, open_holdout, reopen_reason)
    kept: list = []
    result = simulate(plan, kept)
    if plan.opened:
        record_opening(plan, result)
    path = write(cfg, result, "_holdout" if plan.opened else "")
    print(summary(result))
    if losses:
        r, data, risk = kept[0]
        df, text = diagnose.report(r, data, risk["costs"], cfg["capital"]["inr"])
        text = f"independent accounting check: {xcheck.account(r, data, risk['costs'], cfg['capital']['inr'])}\n{text}"
        stem = path.with_suffix("")
        df.to_csv(f"{stem}_trades.csv", index=False)
        Path(f"{stem}_losses.txt").write_text(text, encoding="utf-8")
        print(text)
    print(f"run: wrote {path}\nrun: wrote {path.with_suffix('.html')}")
    return path


# --- compare ------------------------------------------------------------------------------------------------------------
def _clock(seconds: float) -> str:
    m, sec = divmod(int(seconds), 60)
    return f"{m // 60}:{m % 60:02d}:{sec:02d}"


def _progress(label: str):
    """A loop.run progress callback: one line per 5% with the simulated date, elapsed time and an ETA."""
    t0, last = time.perf_counter(), [-1]

    def show(done: int, total: int, asof: str) -> None:
        pct = done * 100 // total
        if pct == last[0] or (pct % 5 and done != total):
            return
        last[0] = pct
        elapsed = time.perf_counter() - t0
        print(f"[{label}] {pct:3d}%  {asof}  elapsed {_clock(elapsed)}  eta {_clock(elapsed * (total - done) / done)}", flush=True)
    return show


def _case(plan: Plan) -> tuple[str, dict]:
    return plan.label, simulate(plan)


def _run_cases(what: str, plans: list[Plan], workers_n: int | None) -> dict[str, dict]:
    """{label: result} of each plan, in a process pool (one native thread each) when more than one worker is asked for
    (workers_n, else compute.workers)."""
    n = min(workers_n or plans[0].cfg["compute"]["workers"], len(plans))
    print(f"{what}: {len(plans)} cases on {n} process(es); a progress line is printed per 5% of each case", flush=True)
    got: dict[str, dict] = {}
    if n <= 1:
        return dict(_case(p) for p in plans)
    workers.limit_threads()
    with ProcessPoolExecutor(n, mp_context=multiprocessing.get_context("spawn"), initializer=workers.init_worker) as pool:  # no fork of a threaded parent
        for fut in as_completed([pool.submit(_case, p) for p in plans]):
            label, res = fut.result()
            got[label] = res
    return got


def compare(overlays: list[str], sets: list[str], strategy: str | None, cases: list[str] | None, start: str | None, end: str | None,
            workers_n: int | None = None) -> tuple[str, list[Path]]:
    """One case per overlay in `cases` (default DEFAULT_COMPARE), each over backtest.json + `overlays` + the case + `sets`. The
    cases run in a process pool (one native thread each) when workers_n > 1; the parent writes every result and returns the table."""
    plans = []
    for ov in cases or DEFAULT_COMPARE:
        cfg = load_config([*overlays, ov], sets, strategy)
        plans.append(prepare(cfg, start, end, label=Path(ov).stem))
    labels = [p.label for p in plans]
    if len(set(labels)) != len(labels):
        raise Refused(f"--compare: two overlays share a file name ({labels}); the results would overwrite each other")
    got = _run_cases("compare", plans, workers_n)
    paths = [write(p.cfg, got[p.label], f"_{p.label}") for p in plans]
    lines = [f"{'case':<16}{'postTaxCagr':>12}{'maxDD':>9}{'sharpe':>8}{'excess':>9}{'windows':>9}{'exits':>7}{'writtenOffInr':>15}"
             f"{'restarts':>9}{'fills':>7}"]
    for p in plans:
        r = got[p.label]
        post, dl = r["metrics"]["postTax"], r["delisted"]
        won = f"{sum(1 for w in r['windows'] if w['won'])}/{len(r['windows'])}"
        lines.append(f"{p.label:<16}{_fmt(post['cagr']):>12}{_fmt(post['maxDrawdown']):>9}{_fmt(post['sharpe']):>8}{_fmt(post['vsBenchmark']['excessCagr']):>9}"
                     f"{won:>9}{len(dl):>7}{sum(v['qty'] * (v['lastClose'] - v['price']) for v in dl):>15,.0f}{len(r['restarts']):>9}{len(r['fills']):>7}")
    idle = [p for p in plans if not got[p.label]["fills"]]
    if idle:
        capital = idle[0].cfg["capital"]["inr"]
        lines.append(f"WARNING: 0 fills in {', '.join(p.label for p in idle)}: those figures are cash. With Rs {capital:,.0f} of "
                     "capital the orders can fall under the live minimum order size (risk.sizing.minNewOrderInr) once the drawdown "
                     "ladder caps investment; see doc/backtest/guide.md section 10, the row on a run that sits in cash. To see the "
                     "run without that, lower the minimums for it, e.g. --set risk.sizing.minNewOrderInr=3000 "
                     "--set risk.sizing.minAdjustmentInr=1500")
    return "\n".join(lines), paths


def _fmt(x) -> str:
    return "-" if x is None else f"{x:.3f}"


# --- the per-fix table (design 16.1) ------------------------------------------------------------------------------------
# Each result-changing fix and the config switch that turns it on (engine.compat is also the Calendar clock's switch).
FIX_SWITCHES = (("paise", ("ledger", "paise")), ("delist_grace", ("ledger", "delistGraceSessions")),
                ("single_path", ("strategy", "singlePath")), ("calendar_clock", ("engine", "compat")))
FIXES_UNIVERSE = {"universe": {"mode": "pit"}, "ledger": {"writeOffShare": 0.0}}  # the verdict case: point-in-time, 0% write-off


def _flat(d: dict, prefix: str = "") -> dict:
    out = {}
    for k, v in d.items():
        if isinstance(v, dict):
            out |= _flat(v, f"{prefix}{k}.")
        elif not k.startswith("_"):
            out[f"{prefix}{k}"] = v
    return out


def fix_cases(overlays=(), sets=(), strategy: str | None = None) -> list[tuple[str, dict, dict]]:
    """The six cases of the per-fix table as [(case, config, what the case sets on top of backtest.json + overlays + sets)]:
    compat (compat.json), compat with each fix switched to its default value (the value the default config has) one at a time,
    and the full default; all on the point-in-time universe with 0% write-off."""
    base = config.deep_merge(load_config(overlays, sets, strategy), FIXES_UNIVERSE)
    compat_file = json.loads(Path(COMPAT_OVERLAY).read_text(encoding="utf-8"))
    compat = config.deep_merge(config.deep_merge(base, compat_file), FIXES_UNIVERSE)
    universe = _flat(FIXES_UNIVERSE)
    cases = [("compat", compat, _flat(compat_file) | universe)]
    for case, (block, key) in FIX_SWITCHES:
        cases.append((case, config.deep_merge(compat, {block: {key: base[block][key]}}), _flat(compat_file) | universe
                      | {f"{block}.{key}": base[block][key]}))
    cases.append(("default", base, universe))
    return cases


def fixes(overlays: list[str], sets: list[str], strategy: str | None, start: str | None, end: str | None,
          workers_n: int | None = None) -> tuple[str, Path, list[Path]]:
    """Design 16.1's table: run every fix_cases case over one span (one start, an end before the holdout start: the holdout is
    never opened) and tabulate final NAV, post-tax CAGR, post-tax max drawdown, round trips, fills and the change in final NAV
    against compat. Each case is a normal run and writes its own files (suffix _fixes_<case>); the table is also written as
    backtest/data/runs/fixes_<start>_<end>_<default confighash>.json. Returns (table text, table JSON path, run JSON paths)."""
    cases = fix_cases(overlays, sets, strategy)
    plans = [prepare(cfg, start, end, label=case) for case, cfg, _ in cases]
    if start is None:  # one start for every case, from the index cut before the holdout start (as a locked run reads it)
        cfg0 = plans[0].cfg
        idx = index_frame(cfg0)
        first = run_start(cfg0, None, idx[idx.Date < plans[0].holdout_start].reset_index(drop=True), config.app_configs(cfg0)[1])
        for p in plans:
            p.start = first
    got = _run_cases("fixes", plans, workers_n)
    paths = [write(p.cfg, got[p.label], f"_fixes_{p.label}") for p in plans]
    base_nav = got["compat"]["curves"]["navPreTax"][-1]
    rows = []
    for (case, cfg, sets_), path in zip(cases, paths, strict=True):
        r = got[case]
        nav, post = r["curves"]["navPreTax"][-1], r["metrics"]["postTax"]
        rows.append({"case": case, "sets": sets_, "sameConfigAsCompat": case != "compat" and cfg == cases[0][1],
                     "start": r["manifest"]["start"], "end": r["manifest"]["end"], "sessions": r["window"]["sessions"], "finalNav": nav,
                     "postTaxCagr": post["cagr"], "postTaxMaxDrawdown": post["maxDrawdown"], "trades": len(r["trades"]),
                     "fills": len(r["fills"]), "changeInr": round(nav - base_nav, 2), "changePct": nav / base_nav - 1, "file": str(path)})
    m = got["default"]["manifest"]
    out = Path(plans[0].cfg["paths"]["data"]) / "runs" / f"fixes_{m['start']}_{m['end']}_{m['configHash'][:8]}.json"
    report.write_json({"holdoutStart": plans[0].holdout_start, "cases": rows}, out)
    lines = [f"fixes: {m['start']} .. {m['end']} (holdout from {plans[0].holdout_start}, not opened), point-in-time universe, 0% write-off",
             f"{'case':<16}{'finalNav':>16}{'postTaxCagr':>12}{'maxDD':>9}{'trades':>8}{'fills':>7}{'vsCompatInr':>16}{'vsCompat%':>11}"]
    for x in rows:
        lines.append(f"{x['case']:<16}{x['finalNav']:>16,.2f}{_pct(x['postTaxCagr']):>12}{_pct(x['postTaxMaxDrawdown']):>9}{x['trades']:>8}"
                     f"{x['fills']:>7}{x['changeInr']:>+16,.2f}{x['changePct']:>+11.3%}")
    lines.append("what each case sets (over backtest.json, your overlays and sets):")
    for x in rows:
        same = " (the same config as compat: this fix is already on there, so the row must not differ)" if x["sameConfigAsCompat"] else ""
        lines.append(f"  {x['case']}: " + ", ".join(f"{k}={json.dumps(v)}" for k, v in x["sets"].items()) + same)
    return "\n".join(lines), out, paths


# --- check and main -----------------------------------------------------------------------------------------------------
def check(overlays=(), sets=(), strategy: str | None = None) -> int:
    """Validate everything a run and a compare would use; report where the holdout starts. No network, no writes."""
    notes = []
    try:
        cfg = load_config(overlays, sets, strategy)
        config.validate(cfg)
        for ov in (COMPAT_OVERLAY, *DEFAULT_COMPARE):
            try:
                config.validate(config.apply_overlay(cfg, ov))
            except ValueError as e:
                raise ValueError(f"{ov}: {e}") from e
        risk, analyst = config.app_configs(cfg)
        regime.windows_of(analyst)
        execution_models(cfg, risk)
        build_strategy(cfg, risk, analyst)
        if not cfg["tax"]["confirmed"]:
            notes.append("tax schedule is a draft: set tax.confirmed once you have verified it")
        idx = index_frame(cfg)
        dates = list(idx.Date)
        if dates:
            hs, pinned = holdout_of(cfg).peek_start(dates[-1])
            notes.append(f"holdout from {hs} ({'pinned in' if pinned else 'not pinned yet; the first run pins it in'} "
                         f"{cfg['evaluation']['holdoutFile']}); runs without --open-holdout end on {_day_before(hs)}")
        else:
            notes.append(f"no {pit.INDEX_KEY} index under {cfg['paths']['appData']}/market: the holdout start is not computed here")
        if not benchmark_path(cfg).exists():
            notes.append("no Nifty 50 TRI imported: runs compare with the price index and --open-holdout is refused (run prep --benchmark)")
        elif dates:  # the widest span a run uses: an opened run's, from the default start to the end of the data (or window.end)
            _check_tri(cfg, idx, None, cfg["window"]["end"] or dates[-1], None)
            notes.append(f"Nifty 50 TRI covers the runs' span (up to {prep.BENCHMARK_MAX_GAP} sessions short allowed at either end)")
    except Exception as e:
        print(f"run: check FAILED: {e!r}", file=sys.stderr)
        return 1
    print("run: check ok" + "".join(f"\n  {n}" for n in notes))
    return 0


# Flags of the old CLI, refused with what to use instead (argparse alone would exit 2, the code that means "busy").
REMOVED_FLAGS = {
    "--single": "--single was removed: one run is the only mode now; drop the flag",
    "--universe": "--universe was removed: the point-in-time universe is the default; for today's names use "
                  "--overlay backtest/config/compare/today.json",
    "--no-auto-restart": "--no-auto-restart was removed: put {\"ladder\": {\"autoRestart\": {\"enabled\": false}}} in a file and "
                         "pass it with --overlay FILE (--set edits only the live risk and analyst configs)",
}


class _UsageError(Exception):
    """A command line argparse rejects: main prints it with the usage and exits 1, not argparse's 2 (2 means busy)."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        raise _UsageError(message)


def main(argv: list[str] | None = None) -> int:
    p = _Parser(prog="backtest.run", description="Backtest on the event-driven engine.")
    p.add_argument("--check", action="store_true", help="validate the config, overlays and app configs only (no network, no writes)")
    p.add_argument("--overlay", action="append", default=[], metavar="FILE",
                   help="deep-merge a partial backtest.json over the config (repeatable, merged in order), e.g. backtest/config/compat.json")
    p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                   help="in-memory edit of a live config key after the overlays, e.g. --set risk.sizing.minNewOrderInr=3000 (repeatable)")
    p.add_argument("--strategy", metavar="NAME", help="the strategy to run (default strategy.name in backtest.json); when it changes "
                   "the class, the run's label is NAME, not an overlay's strategy.label")
    p.add_argument("--start", help="first simulated day (default: window.start, else the first known regime)")
    p.add_argument("--end", help="last simulated day (default: the day before the holdout start; with --open-holdout the end of the data)")
    p.add_argument("--open-holdout", action="store_true", help="run through the end of the data and score the locked holdout (recorded)")
    p.add_argument("--reopen-holdout", metavar="REASON", help="with --open-holdout: the reason for opening it again for this strategy")
    p.add_argument("--losses", action="store_true", help="also write the trade-by-trade loss report next to the run file")
    p.add_argument("--compare", nargs="*", metavar="OVERLAY",
                   help="one case per overlay in parallel processes (default: backtest/config/compare/pit_0, pit_50, pit_100, today)")
    p.add_argument("--fixes", action="store_true",
                   help="the per-fix table: compat, compat with each fix (paise, delisting grace, single path, calendar clock) on alone, "
                        "and the default, on the point-in-time universe before the holdout start, in parallel processes")
    p.add_argument("--workers", type=int, help="--compare, --fixes: parallel processes (default compute.workers; 1 = one after another)")
    given = sys.argv[1:] if argv is None else argv
    removed = [hint for flag, hint in REMOVED_FLAGS.items() if any(a == flag or a.startswith(flag + "=") for a in given)]
    try:
        if removed:
            raise _UsageError("; ".join(removed))
        args = p.parse_args(argv)
    except _UsageError as e:
        p.print_usage(sys.stderr)
        print(f"run: {e}", file=sys.stderr)
        return 1
    if args.check:
        return check(args.overlay, args.set, args.strategy)
    try:
        if args.fixes:
            if args.open_holdout or args.reopen_holdout:
                raise Refused("--fixes with --open-holdout is refused: the per-fix table ends before the holdout start and never opens it")
            if args.compare is not None or args.losses:
                raise Refused("--fixes runs its own cases: drop --compare and --losses")
            table, out, paths = fixes(args.overlay, args.set, args.strategy, args.start, args.end, args.workers)
            print(table + "\n" + "\n".join(f"run: wrote {p}\nrun: wrote {p.with_suffix('.html')}" for p in paths) + f"\nrun: wrote {out}")
            return 0
        if args.compare is not None:
            if args.open_holdout or args.reopen_holdout:
                raise Refused("--compare with --open-holdout is refused: a holdout is opened by one run at a time "
                              "(run that case alone: --overlay <case> --open-holdout)")
            if args.losses:
                raise Refused("--losses is for a single run, not --compare")
            table, paths = compare(args.overlay, args.set, args.strategy, args.compare, args.start, args.end, args.workers)
            print(table + "\n" + "\n".join(f"run: wrote {p}\nrun: wrote {p.with_suffix('.html')}" for p in paths))
            return 0
        run_one(load_config(args.overlay, args.set, args.strategy), args.start, args.end, args.open_holdout, args.reopen_holdout, args.losses)
        return 0
    except prep.MissingInput as e:
        print(f"run: {e}", file=sys.stderr)
        return 3
    except (Refused, evaluation.HoldoutError) as e:
        print(f"run: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"run: FAILED: {e!r}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
