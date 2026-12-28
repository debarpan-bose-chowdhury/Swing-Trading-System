"""Backtest CLI on the event-driven engine (backtest/engine). Run from the repo root: python -m backtest.run --check

  python -m backtest.run [--check] [--overlay FILE ...] [--set KEY=V ...] [--strategy NAME] [--settings NAME|FILE]
                         [--account FILE] [--start D] [--end D] [--open-holdout] [--reopen-holdout REASON] [--losses]
                         [--compare [OVERLAY ...]] [--workers N]

Exit codes as in the app: 0 ok, 1 failed or refused (a bad command line too), 2 busy, 3 gate not met (run the upstream stage
first).

- --check validates every config section, the compat and compare overlays and everything a run checks before it starts
  (validate: the strategy and its settings, the market data store and its index, the sessions), and says where the holdout starts
  (read-only: it never pins the start). No network, no writes; exit 3 when an upstream input is missing, as the run would.
- Every refusal comes before anything is written: validate() checks a run (for --compare every case) and only then pin() pins
  the holdout start.
- A run simulates one config (backtest.json, then each --overlay in order, then each --set) with the Strategy SDK strategy named
  by strategy.name (or --strategy), loaded from STRATEGY_HOME, built with its settings file (strategy.settings: a file in the
  strategy's settings folder, or a path) and strategy.params over it (--set params.<setting>=value; --set costs.<path>=value edits
  the cost model). It writes backtest/data/runs/run_<label>_<start>_<end>_<confighash>.json and the same name .html
  (backtest/engine/report.py: the JSON report and one self-contained HTML page). The label is strategy.label, else
  NAME.SETTINGS (momentum_rotation.regime_weekly): the holdout key, the manifest's strategy (strategyClass keeps strategy.name) and
  the strategy the report names under its verdict. --strategy NAME that changes the strategy away from strategy.name drops an
  overlay's label. With no --start the run starts on the strategy's first ready day (its schedule's RunPlan.ready).
- Every order the strategy proposes is reviewed by the risk manager (risk.core) against an account.json: backtest.json's
  `account` (backtest/config/accounts/default.json), an overlay's, or --account FILE. Its SHA-256 is in the config hash and the
  manifest; its values paths are not read.
- The holdout (evaluation.holdoutFile, backtest/holdout.json) is the last evaluation.holdoutDays of data, its start pinned the
  first time a run needs it. Without --open-holdout a run ends the day before it, and the data the engine gets is cut there,
  so nothing on or after the holdout start can be read: its prices and dividends are adjusted with the actions known the day
  before (backtest.data), so a later split or dividend changes no fill or data hash. --open-holdout runs through the data's end,
  scores the holdout against the taxed Nifty 50 TRI and records the opening; a second opening of the same strategy needs
  --reopen-holdout "<reason>".
  With no TRI imported --open-holdout is refused (before anything is pinned or recorded): the opening is never spent against
  the price index.
- --compare runs one case per overlay (default: backtest/config/compare/pit_0, pit_50, pit_100 and today) in a process pool. A
  folder means its *.json files, sorted; a wildcard is refused (cmd does not expand it), and so is a path that does not exist.
- The write-off share of a held name whose series ended is ledger.writeOffShare (the compare overlays set 0, 0.5 and 1).
- A stored Nifty 50 TRI must cover the run's first and last session (up to bt_data.BENCHMARK_MAX_GAP sessions short at either end,
  and no more than that many missing in a row inside the span);
  otherwise the run is refused before anything is opened or recorded, and --check fails, so a stale TRI cannot skew a verdict.
- The prices, index, universe, dividends, TRI and trading calendar come from the market data store (backtest.data, read-only;
  MARKETDATA_HOME). No store is exit 3; nothing under app/ is read for data or written.
"""

import argparse
import importlib.metadata
import multiprocessing
import os
import platform
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from app import cli, fileio
from app.cli import Refused
from app.report import evaluator
from backtest import checks, config, diagnose, pit, surv_proxy, tax, workers, xcheck
from backtest import data as bt_data
from backtest.dividends import Dividends
from backtest.engine import analyzer, clock, evaluation, loop, report, risk_facts
from backtest.engine.broker import Broker
from backtest.engine.execution import CircuitLock, Models, SqrtSlippage, VolumeCap
from backtest.engine.feed import Feed
from backtest.engine.report import PRICE_BENCH_LABEL, TODAY_LABEL
from backtest.engine.sdk_strategy import PitMarket, SdkStrategy
from marketdata.core.calendar import Calendar
from portfolio.sim import SimLedger
from strategy_sdk import api as sdk
from strategy_sdk.core.errors import StrategyCheckFailed

ENGINE_VERSION = "1"
PACKAGES = ("numpy", "pandas", "pyarrow")
COMPAT_OVERLAY = "backtest/config/compat.json"
HOLDOUT_KEYS = ("holdoutFile", "holdoutDays")  # where the holdout is: backtest.json's alone, never an overlay's
DEFAULT_COMPARE = tuple(f"backtest/config/compare/{n}.json" for n in ("pit_0", "pit_50", "pit_100", "today"))


# --- config -------------------------------------------------------------------------------------------------------------
def load_config(overlays=(), sets=(), strategy: str | None = None, account: str | None = None, settings: str | None = None) -> dict:
    """backtest.json, then each overlay deep-merged in order (a later file wins), then each --set, then --account FILE (the path of
    the account.json the run is reviewed against, over backtest.json's and any overlay's `account`); not validated yet.

    `strategy` (--strategy NAME) sets strategy.name last. When it changes the strategy away from the config's strategy.name, the
    config's strategy.label (an overlay's, e.g. vol_adjusted_monthly_keep30.json's) is dropped, so the run's label, holdout key and
    file name become NAME.SETTINGS: a label names the strategy it was set with. To run a strategy under another label, put both
    strategy.name and strategy.label in an overlay (--set edits only params.* and costs.* keys). `settings` (--settings NAME|FILE) sets
    strategy.settings last: a settings file in the strategy's settings/ folder by name, or a path; another settings file than the config's
    drops its label the same way (the label becomes NAME.SETTINGS). An overlay that changes where the holdout is
    (evaluation.holdoutFile or evaluation.holdoutDays) is refused naming the file and the key: only backtest.json sets them."""
    shipped = config.load(sections=())
    cfg = shipped
    for ov in overlays:
        cfg = config.apply_overlay(cfg, ov)
        for key in HOLDOUT_KEYS:
            if cfg["evaluation"].get(key) != shipped["evaluation"].get(key):
                raise ValueError(f"{ov}: evaluation.{key}: an overlay can't move the holdout (backtest.json sets {shipped['evaluation'].get(key)!r})")
    cfg = config.apply_set(cfg, list(sets))
    if strategy:
        s = cfg.get("strategy", {})
        if s.get("name") != strategy:
            s = {k: v for k, v in s.items() if k != "label"}
        cfg["strategy"] = {**s, "name": strategy}
    if settings:
        s = cfg.get("strategy", {})
        if s.get("settings") != settings:  # an overlay's label names its own settings, so another settings file drops it
            s = {k: v for k, v in s.items() if k != "label"}
        cfg["strategy"] = {**s, "settings": settings}
    if account:
        cfg["account"] = account
    return cfg


def build_strategy(run: config.RunSetup) -> SdkStrategy:
    """The run's strategy in the engine: the SDK strategy run session after session (strategy_sdk.api.backtest_runner)."""
    return SdkStrategy(sdk.backtest_runner(run.strategy), run.costs)


def execution_models(cfg: dict, run: config.RunSetup) -> Models:
    """The realism models of cfg["execution"] for the cost model and the size groups (validated against those groups)."""
    config.validate(cfg, ("execution",), buckets=list(run.groups))
    ex = cfg["execution"]
    sl = ex["slippage"]
    slippage = SqrtSlippage(run.costs, sl["k"]) if sl["model"] == "sqrt" else None  # fixed: fill_action's own per-bucket bps
    cap = VolumeCap({b: p / 100 for b, p in ex["volumeCapPct"].items()}) if ex["volumeCapPct"] else None
    bands = ex.get("circuitBandPct")
    # Circuit locks (ADR 9): no per-name band history is stored, so every name uses its bucket's default band.
    circuit = CircuitLock(dict(bands), lambda ticker: None) if bands else None
    return Models(run.costs, slippage, cap, circuit)


def holdout_of(cfg: dict) -> evaluation.Holdout:
    """The holdout at evaluation.holdoutFile, a path inside the working directory (the repository); one outside it is refused."""
    ev = cfg["evaluation"]
    here = os.path.realpath(os.getcwd())
    full = os.path.realpath(os.path.join(here, ev["holdoutFile"]))
    if not full.startswith(here + os.sep):
        raise ValueError(f"evaluation.holdoutFile: {ev['holdoutFile']!r} is outside the repository")
    return evaluation.Holdout(Path(os.path.relpath(full, here)), ev["holdoutDays"])


def index_frame(md) -> pd.DataFrame:
    """The benchmark index (Date, OHLC, ...) read alone from the market data store, as backtest.data.load_pit reads it (ascending)."""
    return bt_data.index_frame(md)


def tri_dates(md) -> list[str] | None:
    """The stored TRI's dates (ascending), None when the store holds no Nifty 50 TRI."""
    tri = bt_data.load_tri(md, None)
    return None if tri is None else list(tri.Date)


def _first_hole(tri: list[str], span: list[str]) -> list[str] | None:
    """The first run of more than bt_data.BENCHMARK_MAX_GAP sessions of span in a row, between the TRI's first and last rows, that the
    TRI has no row for; None when there is none."""
    have, hole = set(tri), []
    for d in [*span, None]:  # None ends the last run
        if d is not None and tri[0] <= d <= tri[-1] and d not in have:
            hole.append(d)
            continue
        if len(hole) > bt_data.BENCHMARK_MAX_GAP:
            return hole
        hole = []
    return None


def tri_gap(tri: list[str], index: list[str], start: str, end: str) -> str | None:
    """Why the TRI does not cover the run's span, or None when it does. The span is the index's rows from start to end (the run's
    sessions); up to bt_data.BENCHMARK_MAX_GAP of them may fall before the TRI's first row or after its last, or be missing in a row
    inside it (no source checks the stored TRI for gaps: import-tri, the update and the backfill all write it). A TRI that stops
    short or has a long hole would give a benchmark over a different period than the strategy's."""
    span = [d for d in index if start <= d <= end]
    if not span:
        return None  # no sessions: the run itself refuses that range
    if not tri:
        return f"the stored Nifty 50 TRI is empty but the run spans {span[0]} to {span[-1]}"
    early, late = sum(d < tri[0] for d in span), sum(d > tri[-1] for d in span)
    hole = _first_hole(tri, span)
    if early <= bt_data.BENCHMARK_MAX_GAP and late <= bt_data.BENCHMARK_MAX_GAP and hole is None:
        return None
    short = [f"{n} session(s) {where}" for n, where in ((early, f"before its first row {tri[0]}"), (late, f"after its last row {tri[-1]}"))
             if n > bt_data.BENCHMARK_MAX_GAP]
    if hole is not None:
        short.append(f"{len(hole)} session(s) in a row missing from {hole[0]} to {hole[-1]}")
    return (f"the stored Nifty 50 TRI ({tri[0]} to {tri[-1]}) does not cover the run's span {span[0]} to {span[-1]}: "
            f"{' and '.join(short)} (at most {bt_data.BENCHMARK_MAX_GAP} allowed); import a TRI file that covers the data with "
            "python -m marketdata import-tri FILE, or choose --start/--end inside the TRI")


def run_start(cfg: dict, start: str | None, index: pd.DataFrame, strategy: SdkStrategy, cal: Calendar) -> str:
    """The run's first day: the explicit start, else window.start, else the strategy's first ready day on `index` (first_ready).
    Refuses a start before that day: the strategy would only sit in cash there, and the report would score days it can't trade."""
    ready = first_ready(index, strategy, cal, cfg["capital"]["inr"])
    first = start or cfg["window"]["start"] or ready
    if first < ready:
        raise Refused(f"the strategy is not ready until {ready} (its schedule's RunPlan.ready: not enough history before it); "
                      f"start on or after {ready}")
    return first


# --- one run ------------------------------------------------------------------------------------------------------------
@dataclass
class Plan:
    """What the parent decided before simulating: the config, the span and the holdout. Picklable, for the compare pool."""

    cfg: dict
    start: str | None  # explicit first day (None: window.start, else the strategy's first ready day)
    end: str | None  # last day to simulate (None: the data's end; only with the holdout open)
    holdout_start: str
    opened: bool = False
    opening: int | None = None  # the number this opening will be recorded as
    reason: str | None = None
    label: str = "run"
    prior_openings: int = 0  # holdout openings already recorded for the strategy (shown on a locked run's label)
    data_end: str | None = None  # the index's last date, which the holdout start is computed from until it is pinned


def validate(cfg: dict, start: str | None, end: str | None, open_holdout: bool = False, reopen_reason: str | None = None,
             label: str = "run", md=None) -> Plan:
    """Everything that can refuse the run, before anything is written: the run sections, the strategy and its settings, the execution
    models, the market data store and its index, the holdout lock (and an opening), the TRI covering the span, --start/--end, the
    sessions and a start before the strategy is ready. Raises Refused, HoldoutError, backtest.data.MissingInput or ValueError; writes nothing (pin()
    pins the holdout start). An opening needs a stored TRI: the pass rule is "beats the Nifty 50 TRI", so the one-time opening is
    never spent against the price index. md: the market data store (None: open it)."""
    config.validate(cfg, config.RUN_SECTIONS)
    run = config.setup(cfg)
    config.load_account(cfg)
    execution_models(cfg, run)
    strategy = build_strategy(run)
    md = md or bt_data.open_market()
    idx = index_frame(md)
    dates = list(idx.Date)
    if not dates:
        raise bt_data.MissingInput(f"no {bt_data.INDEX_NAME} index in the market data store; run python -m marketdata backfill first")
    holdout = holdout_of(cfg)
    hstart, _ = holdout.peek_start(dates[-1])
    end = end or cfg["window"]["end"]
    if open_holdout and end is not None and end < hstart:
        raise Refused(f"--open-holdout with the end {end} before the holdout start {hstart} opens nothing")
    if not open_holdout and reopen_reason:
        raise Refused("--reopen-holdout needs --open-holdout")
    if not open_holdout and end is not None and end >= hstart:
        raise Refused(f"the end {end} is on or after the holdout start {hstart}: the holdout is locked; add --open-holdout to open it "
                      f"(each opening is recorded in {holdout.path})")
    tri = tri_dates(md)
    if open_holdout and tri is None:
        raise Refused("--open-holdout needs the Nifty 50 TRI: none is stored, so the holdout would be scored against the price index "
                      "and the one-time opening spent on the weaker benchmark; import the TRI first with "
                      "`python -m marketdata import-tri FILE`")
    _check_tri(cfg, tri, idx, start, end or (dates[-1] if open_holdout else bt_data.day_before(hstart)), None if open_holdout else hstart,
               strategy, md.calendar())
    if open_holdout:
        opening = holdout.check_open(config.strategy_label(cfg), reopen_reason)  # HoldoutError
        plan = Plan(cfg, start, end, hstart, True, opening, reopen_reason, label, data_end=dates[-1])
    else:
        plan = Plan(cfg, start, end or bt_data.day_before(hstart), hstart, label=label, prior_openings=holdout.openings(config.strategy_label(cfg)),
                    data_end=dates[-1])
        idx = idx[idx.Date < hstart].reset_index(drop=True)  # the index the run gets
    _sessions(plan, Feed(pit.PitData({}, idx, {})), md.calendar(), strategy)
    return plan


def pin(plan: Plan) -> None:
    """Pin the plan's holdout start in its holdout file (a start already pinned is kept). Only the parent pins, once every plan has
    validated; a worker never does."""
    holdout_of(plan.cfg).start(plan.data_end)


def _check_tri(cfg: dict, tri: list[str] | None, index: pd.DataFrame, start: str | None, end: str, before: str | None,
               strategy: SdkStrategy, cal: Calendar) -> None:
    """Refuse (before any holdout check, opening or simulation) a run whose stored TRI (its dates) does not cover its span. The index
    is cut before `before` (the holdout start of a locked run), as the run's own data is. No TRI: nothing to check (price-index
    fallback)."""
    if tri is None:
        return
    if before is not None:
        index = index[index.Date < before].reset_index(drop=True)
    if index.empty:
        return  # simulate refuses an empty index
    first = run_start(cfg, start, index, strategy, cal)
    why = tri_gap(tri, list(index.Date), first, end)
    if why:
        raise Refused(why)


def cut_data(data: pit.PitData, before: str) -> pit.PitData:
    """The data with every row dated on or after `before` removed (series, index and point-in-time membership, backtest.data.cut);
    a series left empty is dropped. Its prices stay as loaded: load_pit(md, cfg, before) also adjusts them as of the day before."""
    return bt_data.cut(data, before)


def first_ready(index: pd.DataFrame, strategy: SdkStrategy, cal: Calendar, capital: float) -> str:
    """The first index day the strategy's schedule calls ready (RunPlan.ready: momentum_rotation once its market regime is known),
    asked with an empty book: the earliest day anything can be picked. Readiness is about history, so once ready a strategy stays
    ready: the day is found by bisection (about log2(rows) schedule calls, not one per row). Only the schedule runs; a day whose
    schedule fails a check is not ready."""
    days = [str(d) for d in index.Date]
    if not days:
        raise Refused("the strategy is never ready on the index (0 rows to none): nothing can be picked")
    feed = Feed(pit.PitData({}, index, {}))

    def ready(k: int) -> bool:
        view = feed.at(days[k])
        ctx = strategy.runner.context(days[k], cal, PitMarket(view, feed.data), [], capital, capital)
        try:
            return strategy.runner.plan(ctx).ready
        except StrategyCheckFailed:
            return False

    if not ready(len(days) - 1):
        raise Refused(f"the strategy is never ready on the index ({len(days)} rows to {days[-1]}): nothing can be picked")
    lo, hi = 0, len(days) - 1  # hi is ready; find the first ready row at or before it
    while lo < hi:
        mid = (lo + hi) // 2
        lo, hi = (lo, mid) if ready(mid) else (mid + 1, hi)
    return days[hi]


def _sessions(plan: Plan, feed: Feed, cal: Calendar, strategy: SdkStrategy) -> list[str]:
    """The run's sessions on the feed's (cut) index, from its first day to plan.end. Refuses an empty index and a span with no
    sessions. May carry index closes over short gaps into feed.data.index (clock.sessions)."""
    index = feed.data.index
    if index.empty:
        raise Refused(f"no index rows before the holdout start {plan.holdout_start}")
    start = run_start(plan.cfg, plan.start, index, strategy, cal)
    sessions = clock.sessions(cal, feed, start, plan.end, compat=plan.cfg["engine"]["compat"])
    if not sessions:
        raise Refused(f"no sessions between {start} and {plan.end or 'the end of the data'} (the index runs "
                      f"{index.Date.iloc[0]} to {index.Date.iloc[-1]})")
    return sessions


def _dividends(md, symbols, before: str | None) -> Dividends:
    """The store's cash dividends of the run's names cut before `before` (a locked run); found False (none stored) puts the "no
    dividends" label on the report."""
    return bt_data.load_dividends(md, symbols, before)


def benchmark(md, nav: pd.DataFrame, before: str | None) -> tuple[pd.Series, str]:
    """(benchmark closes indexed by ISO date, "tri" or "price"): the stored Nifty 50 TRI (cut before `before`), else the run's own
    price-index closes."""
    tri = bt_data.load_tri(md, before)
    if tri is not None:
        return pd.Series(tri.Close.to_numpy(float), index=tri.Date.to_numpy()), "tri"
    return pd.Series(nav.bench_close.to_numpy(float), index=nav.date.astype(str).to_numpy()), "price"


@dataclass
class Outcome:
    """Everything build_result reads: one finished simulation and its context."""

    plan: Plan
    run: config.RunSetup
    strategy_version: str
    result: loop.Result
    data_hash: str
    bench: pd.Series
    bench_kind: str
    calendar_closed: list[str]  # index rows in the range on days the NSE calendar calls closed
    has_dividends: bool
    bench_gaps: list[str] = field(default_factory=list)  # trading days the index had no row for (its previous close was carried)
    account_sha256: str = ""  # the SHA-256 of the account file the run was reviewed against


def simulate(plan: Plan, keep: list | None = None, data: pit.PitData | None = None, md=None) -> dict:
    """One case: build the engine on the (cut) data, run it and return the result dict (build_result). Runs in a worker for compare.

    keep: when a list, (loop.Result, data, run setup) is appended (for the loss report).
    data: backtest.data.load_pit of a cfg with the same universe settings, used instead of loading again; it goes through the same
    holdout cut. A locked run takes only data loaded with before = its holdout start (adjusted as of the day before it): an index row
    on or after the start is refused. Only the bucket names and the universe mode are checked besides. Its rows, index and buckets are
    not changed (a run with the holdout opened may fill its panel cache, which depends only on the series).
    md: the market data store (None: open it; a compare worker opens its own)."""
    t0 = time.perf_counter()
    cfg = plan.cfg
    run = config.setup(cfg)
    account, account_sha = config.load_account(cfg)
    models = execution_models(cfg, run)
    strategy = build_strategy(run)
    md = md or bt_data.open_market()
    before = None if plan.opened else plan.holdout_start
    full = bt_data.load_pit(md, cfg, before) if data is None else data
    if (full.membership is not None) != (cfg["universe"]["mode"] == "pit"):
        raise ValueError(f"the preloaded data's universe does not match universe.mode {cfg['universe']['mode']!r}")
    if before is not None and len(full.index) and full.index.Date.iloc[-1] >= before:
        raise ValueError(f"the preloaded data holds rows on or after the holdout start {before}: a locked run takes "
                         "backtest.data.load_pit(md, cfg, holdout start), adjusted as of the day before it")
    data = full if before is None else cut_data(full, before)  # nothing on or after the holdout start
    if list(run.groups) != list(data.buckets):
        raise ValueError(f"the size groups {run.groups} differ from the universe's {list(data.buckets)}")
    data_hash = data.data_hash()  # the stored data, before the clock carries index closes over its gaps
    feed, cal = Feed(data), md.calendar()
    sessions = _sessions(plan, feed, cal, strategy)  # may add carried rows to data.index
    closed = [d for d in checks.calendar_check(cal, list(data.index.Date))["notTrading"] if sessions[0] <= d <= sessions[-1]]
    divs = _dividends(md, sorted(full.series), before)
    print(f"[{plan.label}] {config.strategy_label(cfg)} {sessions[0]} .. {sessions[-1]}: {len(sessions)} sessions", flush=True)
    r = loop.run(feed, strategy, Broker(config.carry_over_days(cfg), models, account.liquidity_adv_days),
                 SimLedger(cfg["capital"]["inr"], paise=cfg["ledger"]["paise"]), sessions, divs, surv_proxy.surveillance_for(data, cfg), cal,
                 account=account, charges=risk_facts.Charges(run.costs), delist_grace=cfg["ledger"]["delistGraceSessions"],
                 haircut=cfg["ledger"]["writeOffShare"], restart_after=config.restart_after(cfg), progress=_progress(plan.label))
    if r.nav.empty or r.nav.nav.isna().any():
        raise ValueError(f"strategy {cfg['strategy']['name']} records no NAV (its decisions' nav_row has no 'nav' on "
                         f"{r.nav.date[r.nav.nav.isna()].iloc[0] if len(r.nav) else sessions[0]})")
    if keep is not None:
        keep.append((r, data, run))
    bench, kind = benchmark(md, r.nav, before)
    out = build_result(Outcome(plan, run, str(strategy.version), r, data_hash, bench, kind, closed, divs.found,
                               [d for d in sessions if d in feed.carried], account_sha))  # warm-up days are carried too, but are not sessions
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
              f"Risk manager: every order reviewed against {cfg['account']}",
              (f"Owner restarts a drawdown cap locked at 0%: {len(r.restarts)} restart(s), each after {ra}+ sessions "
               "(not the live rule: live waits for a manual restartFrom)") if ra
              else "Live drawdown rule: a cap locked at 0% is never restarted (no manual restartFrom in a backtest)",
              "Tax schedule confirmed" if cfg["tax"]["confirmed"] else "Tax schedule is a DRAFT until backtest.json tax.confirmed is true",
              "Surveillance: PROVISIONAL price-behaviour proxy" if cfg["surv"]["proxy"] else "Surveillance NOT modelled (entries allowed, nothing flagged)",
              f"Engine {ENGINE_VERSION}: " + ("compat sessions (the index's own dates)" if cfg["engine"]["compat"] else "NSE calendar sessions")
              + f"; cash rounded to paise {'per fill' if lg['paise'] else 'once a session (compat)'}; delisting grace "
              f"{lg['delistGraceSessions']} session(s); write-off of a name that stopped trading {lg['writeOffShare']:.0%}",
              f"Strategy {o.run.loaded.name} {o.strategy_version} with {Path(o.run.settings_file).name}"
              + (f" and {len(cfg['strategy'].get('params', {}))} changed setting(s)" if cfg["strategy"].get("params") else ""),
              f"Realism: slippage {sl['model']}" + (f" (k {sl['k']} bps)" if sl["model"] == "sqrt" else " (per-bucket bps)")
              + f"; volume cap {ex['volumeCapPct'] or 'off'}" + (" % of the session's volume" if ex["volumeCapPct"] else "")
              + (f"; circuit locks on (band {ex['circuitBandPct']} % per bucket)" if ex.get("circuitBandPct") else "; circuit locks off"),
              report.split_label(None if o.plan.opened else bt_data.day_before(o.plan.holdout_start)),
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
    live = config.live_settings()  # the evaluator's risk-free rate and days per year: live.json's
    rf, days, capital, schedule = live["evaluator"]["riskFreeRatePct"], evaluator.days_of(live), cfg["capital"]["inr"], cfg["tax"]["schedule"]
    taxes = tax.assess(tax.lots(fills), schedule)
    post = tax.post_tax_curve(nav, taxes)
    start, end = str(nav.date.iloc[0]), str(nav.date.iloc[-1])
    ev = cfg["evaluation"]
    win = evaluation.windows(post[post.index < plan.holdout_start], o.bench, schedule, ev["windowYears"], ev["stepYears"], days=days)
    hold = _holdout_block(o, post, schedule, days) if plan.opened else "not opened"
    excess = None if not plan.opened else (hold["excess"] if hold["excess"] is not None else 0.0)
    manifest = {"gitCommit": git_commit(), "configHash": config.config_hash(cfg, o.run, o.account_sha256),
                "dataHash": o.data_hash, "account": {"path": cfg["account"], "sha256": o.account_sha256},
                "strategy": config.strategy_label(cfg), "strategyClass": cfg["strategy"]["name"], "strategyVersion": o.strategy_version,
                "engineVersion": ENGINE_VERSION,
                "python": platform.python_version(), "packages": {p: _version(p) for p in PACKAGES}, "start": start, "end": end,
                "wallSeconds": None}
    strategy = {"settingsFile": o.run.settings_file, "fingerprint": o.run.loaded.fingerprint, "params": o.run.params}
    return report.build(r, config={"backtest": cfg, "strategy": strategy, "costs": o.run.costs}, manifest=manifest, labels=_labels(o),
                        taxes=taxes, post_tax=post, bench=o.bench, bench_kind=o.bench_kind, windows_df=win,
                        verdict=evaluation.verdict(win, excess, ev["windowPassShare"]), holdout=hold, holdout_start=plan.holdout_start,
                        rf=rf, days=days, capital=capital, extra_warnings={f"INDEX_ROW_ON_CLOSED_DAY:{d}": 1 for d in o.calendar_closed})


def write(cfg: dict, result: dict, suffix: str = "") -> Path:
    """The report as backtest/data/runs/run_<label>_<start>_<end>_<confighash><suffix>.json (label: strategy.label, else NAME.SETTINGS)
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
    md = bt_data.open_market()
    plan = validate(cfg, start, end, open_holdout, reopen_reason, md=md)
    pin(plan)
    kept: list = []
    result = simulate(plan, kept, md=md)
    if plan.opened:
        record_opening(plan, result)
    path = write(cfg, result, "_holdout" if plan.opened else "")
    print(summary(result))
    if losses:
        r, data, run = kept[0]
        df, text = diagnose.report(r, data, run.costs, cfg["capital"]["inr"])
        text = f"independent accounting check: {xcheck.account(r, data, run.costs, cfg['capital']['inr'])}\n{text}"
        stem = path.with_suffix("")
        fileio.write_text_atomic(Path(f"{stem}_trades.csv"), df.to_csv(index=False))
        fileio.write_text_atomic(Path(f"{stem}_losses.txt"), text)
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
        md = bt_data.open_market()
        return {p.label: simulate(p, md=md) for p in plans}
    workers.limit_threads()
    with ProcessPoolExecutor(n, mp_context=multiprocessing.get_context("spawn"), initializer=workers.init_worker) as pool:  # no fork of a threaded parent
        for fut in as_completed([pool.submit(_case, p) for p in plans]):
            label, res = fut.result()
            got[label] = res
    return got


def compare_cases(args: list[str]) -> list[str]:
    """--compare's arguments as overlay files, in order: a folder means its *.json files, sorted. A path that does not exist, a
    folder with no *.json file and an argument with a wildcard (cmd passes it on unexpanded) are refused, naming it."""
    cases = []
    for arg in args:
        if "*" in arg or "?" in arg:
            raise Refused(f"--compare {arg}: cmd does not expand wildcards; pass the folder or list the files")
        path = Path(arg)
        if path.is_dir():
            files = sorted(path.glob("*.json"))
            if not files:
                raise Refused(f"--compare {arg}: the folder has no .json file")
            cases += [str(f) for f in files]
        elif path.is_file():
            cases.append(arg)
        else:
            raise Refused(f"--compare {arg}: no such file or folder")
    return cases


def compare(overlays: list[str], sets: list[str], strategy: str | None, cases: list[str] | None, start: str | None, end: str | None,
            workers_n: int | None = None, account: str | None = None, settings: str | None = None) -> tuple[str, list[Path]]:
    """One case per overlay in `cases` (files or folders, compare_cases; default DEFAULT_COMPARE), each over backtest.json +
    `overlays` + the case + `sets`. The cases run in a process pool (one native thread each) when workers_n > 1; the parent
    writes every result and returns the table."""
    cases = compare_cases(cases) if cases else list(DEFAULT_COMPARE)
    labels = [Path(ov).stem for ov in cases]
    if len(set(labels)) != len(labels):
        raise Refused(f"--compare: two overlays share a file name ({labels}); the results would overwrite each other")
    md = bt_data.open_market()
    plans = [validate(load_config([*overlays, ov], sets, strategy, account, settings), start, end, label=label, md=md)
             for ov, label in zip(cases, labels, strict=True)]
    for p in plans:  # once every case has validated
        pin(p)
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
                     "capital the orders can fall under the account's minimum order size (account.json minOrder) once the "
                     "drawdown cap limits investment; see doc/backtest/guide.md section 10, the row on a run that sits in cash. To see "
                     "the run without that, run it with an account copy whose minOrder is lower: --account FILE")
    return "\n".join(lines), paths


def _fmt(x) -> str:
    return "-" if x is None else f"{x:.3f}"


# --- check and main -----------------------------------------------------------------------------------------------------
def check(overlays=(), sets=(), strategy: str | None = None, account: str | None = None, settings: str | None = None,
          start: str | None = None, end: str | None = None) -> int:
    """Validate everything a run and a compare would use (a run's validate() included); report where the holdout starts. No network,
    no writes. Exit 3 when an upstream input is missing (as the run would), else 1 on a failed check."""
    notes = []
    try:
        cfg = load_config(overlays, sets, strategy, account, settings)
        config.validate(cfg)
        for ov in (COMPAT_OVERLAY, *DEFAULT_COMPARE):
            try:
                config.validate(config.apply_overlay(cfg, ov))
            except ValueError as e:
                raise ValueError(f"{ov}: {e}") from e
        run_setup = config.setup(cfg)
        md = bt_data.open_market()
        plan = validate(cfg, start, end, md=md)  # --start and --end as the run would check them
        if not cfg["tax"]["confirmed"]:
            notes.append("tax schedule is a draft: set tax.confirmed once you have verified it")
        hs, pinned = holdout_of(cfg).peek_start(plan.data_end)
        notes.append(f"holdout from {hs} ({'pinned in' if pinned else 'not pinned yet; the first run pins it in'} "
                     f"{cfg['evaluation']['holdoutFile']}); runs without --open-holdout end on {bt_data.day_before(hs)}")
        tri = tri_dates(md)
        if tri is None:
            notes.append("no Nifty 50 TRI stored: runs compare with the price index and --open-holdout is refused "
                         "(python -m marketdata import-tri FILE)")
        else:  # the widest span a run uses: an opened run's, from the default start to the end of the data (or window.end)
            _check_tri(cfg, tri, index_frame(md), None, cfg["window"]["end"] or plan.data_end, None, build_strategy(run_setup),
                       md.calendar())
            notes.append(f"Nifty 50 TRI covers the runs' span (up to {bt_data.BENCHMARK_MAX_GAP} sessions short allowed at either end)")
    except bt_data.MissingInput as e:
        print(f"run: check: {e}", file=sys.stderr)
        return cli.GATE
    except Exception as e:
        print(f"run: check FAILED: {e!r}", file=sys.stderr)
        return cli.FAILED
    print("run: check ok" + "".join(f"\n  {n}" for n in notes))
    return cli.OK


def _workers(text: str) -> int:
    """--workers: a whole number from 1 to config.MAX_WORKERS, the bound of compute.workers."""
    if not (text.isdigit() and 1 <= int(text) <= config.MAX_WORKERS):
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number from 1 to {config.MAX_WORKERS}")
    return int(text)


def main(argv: list[str] | None = None) -> int:
    p = cli.parser("backtest.run", description="Backtest on the event-driven engine.")
    p.add_argument("--check", action="store_true", help="validate the config, overlays and the strategy only (no network, no writes)")
    p.add_argument("--overlay", action="append", default=[], metavar="FILE",
                   help="deep-merge a partial backtest.json over the config (repeatable, merged in order), e.g. backtest/config/compat.json")
    p.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                   help="in-memory edit after the overlays: a setting (params.risk_per_position=0.015) or the cost model (costs.<path>=v); repeatable")
    p.add_argument("--strategy", metavar="NAME", help="the strategy to run (default strategy.name in backtest.json); when it changes "
                   "the class, the run's label is NAME, not an overlay's strategy.label")
    p.add_argument("--settings", metavar="NAME|FILE", help="the strategy's settings file: a name in its settings/ folder, or a path "
                   "(default strategy.settings in backtest.json; a strategy without that file needs this)")
    p.add_argument("--account", metavar="FILE", help="the account.json every order is reviewed against (default: backtest.json's "
                   "account, backtest/config/accounts/default.json); its values paths are not read")
    p.add_argument("--start", help="first simulated day (default: window.start, else the strategy's first ready day)")
    p.add_argument("--end", help="last simulated day (default: the day before the holdout start; with --open-holdout the end of the data)")
    p.add_argument("--open-holdout", action="store_true", help="run through the end of the data and score the locked holdout (recorded)")
    p.add_argument("--reopen-holdout", metavar="REASON", help="with --open-holdout: the reason for opening it again for this strategy")
    p.add_argument("--losses", action="store_true", help="also write the trade-by-trade loss report next to the run file")
    p.add_argument("--compare", nargs="*", metavar="OVERLAY",
                   help="one case per overlay file in parallel processes; a folder means its *.json files, sorted "
                        "(default: backtest/config/compare/pit_0, pit_50, pit_100, today)")
    p.add_argument("--workers", type=_workers, help="--compare: parallel processes (default compute.workers; 1 = one after another)")
    try:
        args = p.parse_args(argv)
    except SystemExit as done:  # --help exits 0, a usage error 1 (app.cli.parser); main returns the code, as hpo.run's does
        return done.code if isinstance(done.code, int) else cli.FAILED
    if args.check:
        return check(args.overlay, args.set, args.strategy, args.account, args.settings, args.start, args.end)
    try:
        if args.compare is not None:
            if args.open_holdout or args.reopen_holdout:
                raise Refused("--compare with --open-holdout is refused: a holdout is opened by one run at a time "
                              "(run that case alone: --overlay <case> --open-holdout)")
            if args.losses:
                raise Refused("--losses is for a single run, not --compare")
            table, paths = compare(args.overlay, args.set, args.strategy, args.compare, args.start, args.end, args.workers, args.account,
                                   args.settings)
            print(table + "\n" + "\n".join(f"run: wrote {p}\nrun: wrote {p.with_suffix('.html')}" for p in paths))
            return cli.OK
        cfg = load_config(args.overlay, args.set, args.strategy, args.account, args.settings)
        run_one(cfg, args.start, args.end, args.open_holdout, args.reopen_holdout, args.losses)
        return cli.OK
    except bt_data.MissingInput as e:
        print(f"run: {e}", file=sys.stderr)
        return cli.GATE
    except (Refused, evaluation.HoldoutError) as e:
        print(f"run: {e}", file=sys.stderr)
        return cli.FAILED
    except Exception as e:
        print(f"run: FAILED: {e!r}", file=sys.stderr)
        return cli.FAILED


if __name__ == "__main__":
    sys.exit(main())
