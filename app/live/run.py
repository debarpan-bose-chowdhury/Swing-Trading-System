"""Run: the daily run under the risk manager, once a trading day (design 6.7). Every strategy is a Strategy SDK strategy in
STRATEGY_HOME; this stage gives it the day's world and writes what it decided after the risk manager's review.

1. The account: RISK_HOME's account.json and settings files must be the version last accepted with `python -m risk accept`
   (risk.api.accepted), checked before the done-day check; otherwise exit 1 and the mail line ACCOUNT_NOT_ACCEPTED, and nothing is
   written. The code lock comes first: each strategy the account runs is fingerprinted in STRATEGY_HOME without importing any of
   it and must be the code fingerprinted at accept (risk.api.code_check). Then each entry (live, then each paper entry) is
   loaded with its accepted settings document (strategy_sdk.api.load_document, refusing any code but the checked one), and its
   x.y.z version must match the entry's pin. The account or the code lock failing, or the live entry not loading: exit 1 and
   ACCOUNT_NOT_ACCEPTED naming the entry and why. A paper entry that does not load fails alone: the run goes on without it,
   partial, and names it (`--check` fails naming it).
2. The gate: the market data store complete for the day, the benchmark's row, the portfolio sync, and today's rows for enough of
   the live portfolio's holdings (gate.maxMissingShare). Not ready: exit 3 and a retry, until the final attempt, which fails the
   day with the reason. The strategy's own schedule decides whether the day runs and rebalances; nothing else does.
3. The live portfolio: its book from the record; its NAV row worked out here (portfolio.core.valuation.nav_row: positions at their
   last close; the strategy never computes NAV) and checked against the risk manager's facts (one figure); the risk manager's room
   (risk.api.limits, with yesterday's stops) in the strategy's context; one SDK session (live mode, its memory from
   STRATEGY_HOME/_state); the orders reviewed with the session's stops (risk.api.review); the signal file (schema 3: the review's
   orders as actions, risk sells with RISK_* reasons even where the strategy bought or held, verdicts, limits, the accepted
   account, and the session's plan, checks, trail, step durations and facts); the record's Intents and Valued row; the review in
   risk.sqlite; the go-live of the accepted entry (its label, strategy.settings, and version).
   A session whose check fails (strategy_sdk's StrategyCheckFailed) places no strategy orders; the risk manager's own sells still
   go out, the signal file (status check_failed) and the mail name the check, and the run is partial. Like an ok day, that day is
   done once the run finishes: a rerun needs --force (a check that failed on the data or the code fails again until either changes).
   The live record and signal file are written here: the live run is done.
4. The shadow portfolio: the live strategy and settings (its own instance) on its own simulated book (every earlier signal of its
   own filled at the open), its own memory, under the same review on its own facts. A shadow that fails, for any reason, marks
   the run partial and names the error type; the live signals stand.
5. Each paper entry on its own record portfolio paper-<label> (opened with its startCapitalInr on its first run; its earlier
   signals filled at the open as the shadow's; its own go-live dates), reviewed under the same account, its own signal file under
   risk/paper/<label>/. A paper entry that fails, for any reason, marks the run partial and names itself and the error type; the
   next one runs. Then housekeeping.

Order of writes for each portfolio: the record (Intents, Valued), the strategy's memory, then the signal file (its presence marks
that portfolio's day written), so a rerun of the day reverses the record's earlier entries and starts from the memory the first run
started from (strategy_sdk.store). The day is done when signals/finished_<asOf>.json names the live signal file (its SHA-256):
it is written last, after every portfolio, the digest and the HTML page. A run stopped before it (killed, or the machine off) leaves
the day unfinished, and the next run of the day keeps the portfolios already written and does the rest (shadow, paper entries,
housekeeping, the page); --force reruns all of it.

The command runs all this in a second process and waits for it (app.live.guard): a strategy's code that ends the process
(os._exit, a crash) is a failed run, exit 1 with a digest, never a silent exit 0.

Go-live (ADR portfolio-0013): when the accepted (label, version) differs from the record's current entry, it is recorded on its
`since` when that is later than the current entry's day (or there is none), else on the run day (with a line saying so); a `since`
after the run day stops the run before anything is written.
"""

import dataclasses
import hashlib
import logging
import pickle
import re
import shutil
import sys
import threading
import uuid
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from time import monotonic, perf_counter

from app import fileio
from app.cli import Gate
from app.live import guard, shadow, surveillance
from app.live import signal as live_signal
from app.live.common import RETRY_MINUTES, SESSION_FINAL, Report, risk_dir, run_stage
from app.live.market_port import INDEX_NAME, LiveMarket
from app.report import daily as daily_report
from app.shared import market, record
from app.shared.clock import IST, iso
from app.shared.files import read_json_or_none, write_json
from app.shared.market import Calendar, MarketData, trading_days_between
from portfolio.api import Book, Event, RunRecord, check_cash_flows
from portfolio.core.charges import Charges
from portfolio.core.valuation import flow_between, nav_row
from risk import api as risk_api
from risk.core.account import StrategyRef, pin_matches
from risk.core.checks import FALLBACK_BUCKET
from risk.errors import Refused
from strategy_sdk import api as sdk
from strategy_sdk.core.errors import SettingsInvalid, StateInvalid, StrategyCheckFailed, StrategyInvalid

DATE = re.compile(r"(\d{4}-\d{2}-\d{2})")
NOT_ACCEPTED = "ACCOUNT_NOT_ACCEPTED"
NAV_TOLERANCE_INR = 0.01  # the record's Valued NAV and the review's facts.nav: one figure, rounded to paise
PAPER = "paper"
CHECK_FAILED = "check_failed"  # a signal file whose session failed a check: written with the risk sells, the day done (DONE)
DONE = ("ok", CHECK_FAILED)  # a portfolio whose signal file has one of these is written for the day (a rerun keeps it unless --force)
RUN_BUDGET_S = 300  # design: the daily run gives its signals within 5 minutes; the digest says how long it took against this
SESSION_LIMIT_S = RUN_BUDGET_S  # one strategy session may take the whole budget; past it the strategy is stopped for the day
SCHEMA_VERSION = live_signal.SCHEMA_VERSION


# --- gate --------------------------------------------------------------------------------------------------------
def final_attempt(cfg: dict, now: datetime, asof: date) -> bool:
    """True for the last scheduled retry (Friday's run ends Monday 08:00, the others next morning 08:00)."""
    end = datetime.combine(asof + timedelta(days=3 if asof.weekday() == 4 else 1), time.fromisoformat(cfg["gate"]["retryUntil"]), IST)
    return now >= end - timedelta(minutes=RETRY_MINUTES)


def bucket_rules(cfg: dict) -> dict:
    """The live cap bucket rules: the metadata config's filter block."""
    return fileio.read_json(cfg["paths"]["metadataConfig"])["filter"]


def bucket_symbols(md: MarketData, cfg: dict, asof: str) -> dict[str, list[str]]:
    """bucket -> symbols of the live cap buckets on asof (the newest market-cap snapshot on or before it), highest bucket first."""
    found = market.bucket_symbols(md, bucket_rules(cfg), asof)
    return {b: sorted(found.get(b, ())) for b in cfg["buckets"]}


def index_close(md: MarketData, cfg: dict, asof: str) -> float | None:
    """Raw Close of the benchmark index on asof, None when the series has no row for it."""
    df = market.index_history(md, cfg["evaluator"]["benchmark"], asof, asof)
    return float(df.Close.iloc[-1]) if len(df) and df.Date.iloc[-1] == asof else None


def check_gate(cfg: dict, md: MarketData, cal: Calendar, asof: str, now: datetime, live) -> list[str]:  # noqa: ANN001 - the record
    """Raises Gate when the day's data or the portfolio sync is not ready (retry later); the warnings for the live signal."""
    if not any(h.startswith(f"{asof[:4]}-") for h in cal.holidays):
        raise ValueError(f"the market calendar has no holidays for {asof[:4]}; a holiday would look like a trading day")
    if problems := market.missing(md, asof, now):
        raise Gate("; ".join(problems))  # the freshness guard: never a silent run on a store that is behind
    if index_close(md, cfg, asof) is None:
        raise Gate(f"the {cfg['evaluator']['benchmark']} series has no row for {asof}")
    status, good = record.sync_status(live) if live is not None else (None, None)
    if status not in ("ok", "partial") or not good or trading_days_between(cal, good, asof) > cfg["gate"]["maxLedgerLagTradingDays"]:
        raise Gate(f"the portfolio sync has not succeeded for {asof} (last good sync {good})")
    return ["LEDGER_PARTIAL"] if status == "partial" else []


def check_rows(cfg: dict, md: MarketData, book: Book, asof: str) -> None:
    """Gate when more than gate.maxMissingShare of the live holdings have no row for asof (a store still filling in)."""
    held = sorted(book.positions("strategy"))
    if not held:
        return
    rows = md.as_of(asof).panel("close", held, asof, asof, adjust="raw")
    have = set(rows.columns[rows.notna().any()]) if len(rows) else set()
    missing = [t for t in held if t not in have]
    if len(missing) / len(held) > cfg["gate"]["maxMissingShare"]:
        raise Gate(f"{len(missing)} of {len(held)} held tickers have no row for {asof}")


# --- the account's strategies ------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Plan:
    """One portfolio the day runs: its record portfolio (live, shadow, paper-<label>), the account entry, the strategy loaded with
    the entry's accepted settings, the SDK mode, where the entry is in account.json (for messages) and its folder (signals/)."""

    portfolio: str
    ref: StrategyRef
    loaded: sdk.Loaded
    mode: str
    where: str
    folder: Path

    @property
    def name(self) -> str:
        """How the mail names it: the entry's label (strategy.settings) and version."""
        return f"{self.ref.label} {self.loaded.strategy.version}"


def paper_portfolio(ref: StrategyRef) -> str:
    return f"{PAPER}-{ref.label}"


def code_lock(accepted: risk_api.Accepted, home: Path) -> dict[str, str]:
    """Each strategy the account runs, fingerprinted in home without importing any of its code, checked against the fingerprints
    recorded at accept (risk.api.code_check: NotAccepted naming each that changed). The fingerprints, for plans() to load exactly
    that code."""
    try:
        prints = {name: sdk.fingerprint(name, home) for name in accepted.account.strategies}
    except StrategyInvalid as e:
        raise ValueError(f"account.json: {e}") from None
    risk_api.code_check(accepted, prints)
    return prints


def plans(cfg: dict, accepted: risk_api.Accepted, home: Path, prints: Mapping[str, str]) -> tuple[list[Plan], list[str]]:
    """(the live entry, then each paper entry that loads, as the accepted account names them, each loaded from home only when its
    code is the fingerprint the code lock checked (prints); a digest line for each paper entry that does not). An entry fails for a
    strategy that does not load, settings that do not fit it, or a pin its version does not match (both named): the live entry's
    failure is a ValueError that stops the run, a paper entry's only that entry (the run goes on, partial)."""
    out, refused = [], []
    refs = [("live", accepted.account.live, record.LIVE, "live", risk_dir(cfg))]
    refs += [(f"paper[{i}]", ref, paper_portfolio(ref), "paper", risk_dir(cfg) / PAPER / ref.label) for i, ref in enumerate(accepted.account.paper)]
    for where, ref, portfolio, mode, folder in refs:
        try:
            out.append(_plan(home, accepted, prints, where, ref, portfolio, mode, folder))
        except ValueError as e:
            if mode == "live":
                raise
            refused.append(f"Paper {ref.label}: FAILED ({e}); the live signals are written")
    return out, refused


def _plan(home: Path, accepted: risk_api.Accepted, prints: Mapping[str, str], where: str, ref, portfolio: str, mode: str,  # noqa: ANN001 - an account entry
          folder: Path) -> Plan:
    try:
        loaded = sdk.load_document(ref.strategy, home, accepted.values[ref.values], f"{ref.values} ({where})", prints[ref.strategy])
    except (StrategyInvalid, SettingsInvalid) as e:
        raise ValueError(f"account.json {where}: {e}") from None
    if not pin_matches(ref.pin, loaded.strategy.version):
        raise ValueError(f"account.json {where}.pin {ref.pin} does not match {ref.strategy} version {loaded.strategy.version}: the pin and "
                         "the strategy's version must agree (change one, then run python -m risk accept)")
    return Plan(portfolio, ref, loaded, mode, where, folder)


def shadow_plan(cfg: dict, lead: Plan, accepted: risk_api.Accepted) -> Plan:
    """The shadow follows the live entry: same strategy and settings, its own instance (nothing a strategy keeps on itself passes
    between the two), book and memory."""
    own = dataclasses.replace(lead.loaded, strategy=lead.loaded.cls(dict(accepted.values[lead.ref.values]["params"])))
    return Plan(record.SHADOW, lead.ref, own, "shadow", "live", shadow.root(cfg))


def check_since(strategies: list[Plan], asof: str) -> None:
    """A `since` after the run day is refused (ValueError naming both): since is the day the strategy starts, set by hand when it
    does, so a later one is a mistake to fix before anything is recorded."""
    for plan in strategies:
        if plan.ref.since is not None and plan.ref.since > asof:
            raise ValueError(f"account.json {plan.where}.since {plan.ref.since} is after the run day {asof}: set since to the day "
                             f"{plan.ref.strategy} starts (on or before the run day) and accept")


# --- one portfolio's day -----------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Held:
    """One holding of the strategy part as the SDK reads it (strategy_sdk.core.context.HoldingLike)."""

    ticker: str
    qty: int
    avg_cost: float
    opened: str
    close: float | None
    value: float


@dataclass
class DayEnv:
    """What every portfolio of the day shares: the store, the calendar, the one market port, the account, the memory store, the
    surveillance lists, the benchmark close and the run's id."""

    cfg: dict
    md: MarketData
    cal: Calendar
    market: LiveMarket
    asof: str
    now: datetime
    log: logging.Logger
    accepted: risk_api.Accepted
    store: sdk.StateStore
    surv: dict
    bench: float
    run_id: str
    charges: Callable[[str, float], float] = field(init=False)

    def __post_init__(self) -> None:
        self.charges = Charges(self.cfg["costs"]).total


@dataclass
class Day:
    """What one portfolio produced: its NAV row, the review, the schema-3 signal, whether the session rebalanced, and the memory and
    stops to save (the saved ones when its check failed)."""

    plan: Plan
    nav_row: dict
    review: risk_api.Review
    signal: dict
    rebalance: bool  # the session rebalanced: the record's routing reads it (portfolio.core.routing)
    saved: sdk.Saved
    state: dict
    stops: dict[str, float]


def charges_cfg(cfg: dict) -> dict:
    """The cost model the review prices orders with: NSE delivery from the costs block of app/config/costs.json (live.json paths.costs)."""
    return {"costsFile": cfg["paths"]["costs"], "segmentCosts": None}


def same_nav(portfolio: str, facts: risk_api.Facts, row: dict) -> None:
    """The record's Valued row (worked out here) and the review's facts.nav are one figure: ValueError naming both otherwise, so
    the drawdown cap never runs on another NAV than the one recorded."""
    if abs(facts.nav - row["nav"]) > NAV_TOLERANCE_INR or abs(facts.twr[-1][1] - row["twr_index"]) > 1e-9 * max(1.0, abs(row["twr_index"])):
        raise ValueError(f"{portfolio}: two NAV figures for {facts.asof}: the positions at their closes give {row['nav']} (index "
                         f"{row['twr_index']}) and the record {facts.nav} (index {facts.twr[-1][1]}); nothing recorded")


def holdings(env: DayEnv, book: Book) -> list[Held]:
    """The strategy part's holdings at their last close on or before the day (their cost when the store has none), as a backtest
    values them."""
    pos = book.positions("strategy")
    if not pos:
        return []
    closes = env.market.panel("close", sorted(pos), None, env.asof)
    out = []
    for t, p in sorted(pos.items()):
        col = closes[t].dropna()
        close = float(col.iloc[-1]) if len(col) else float(p.avg)
        out.append(Held(t, int(p.qty), float(p.avg), str(p.opened), close, int(p.qty) * close))
    return out


def run_day(env: DayEnv, plan: Plan, book: Book, warnings: list[str]) -> Day:
    """One portfolio's day: its NAV row, the room with yesterday's stops, the SDK session, the review with today's stops
    (under the account read afresh after the session: accepted_again) and the schema-3 signal. The NAV index leaves out the book's
    external flows (a simulated portfolio's are only what a demerger took out)."""
    asof, account, sha256 = env.asof, env.accepted.account, env.accepted.sha256
    saved = env.store.load(plan.portfolio, plan.loaded.name, plan.ref.label, plan.loaded.strategy.version, asof)
    held = holdings(env, book)
    names = {h.ticker for h in held}
    navs = record.nav_history(book)
    prior = navs[navs.date < asof]
    prev = prior.iloc[-1] if len(prior) else None
    flow = flow_between(record.flows(book), prev.date, asof) if prev is not None else 0.0
    row, jump = nav_row(asof, float(sum(h.value for h in held)), book.cash, flow, prev)
    rules = bucket_rules(env.cfg)
    before = {t: s for t, s in saved.stops.items() if t in names}
    facts = risk_api.facts_for(plan.portfolio, asof, before, account=account, bucket_rules=rules, charges_cfg=charges_cfg(env.cfg), md=env.md)
    same_nav(plan.portfolio, facts, row)
    caps = risk_api.caps(account, facts)
    runner = sdk.daily_runner(plan.loaded.strategy, plan.portfolio, plan.mode, saved)
    env.log.info("%s: session of %s starts", plan.portfolio, plan.name)  # the last line of a run a strategy's code ended
    kept = pickle.dumps((held, book, row))  # bytes: the strategy's code can't change them in place
    port = SessionPort(env.market)
    ctx = runner.context(asof, env.cal, port, held, book.cash, row["nav"], risk_api.limits(account, facts, caps), env.charges)
    for w in [*warnings, *(["NAV_JUMP"] if jump else []), *([saved.note] if saved.note else [])]:
        ctx.warn(w)
    try:
        decision, failed = timed_session(runner, ctx, port), None
    except StrategyCheckFailed as e:
        decision, failed = None, e
    env.accepted = accepted_again(plan.portfolio, sha256)  # the strategy's code ran in this process: nothing it could reach is trusted now
    held, book, row = pickle.loads(kept)  # for the signal file and the record's Valued row
    account, rules = env.accepted.account, bucket_rules(env.cfg)
    orders = decision.orders if decision is not None else ()
    stops = dict(decision.stops) if decision is not None else dict(saved.stops)
    proposal = [risk_api.ProposedOrder(o.ticker, o.side, int(o.qty), o.reason, o.priority, o.stop) for o in orders]
    facts = risk_api.facts_for(plan.portfolio, asof, {t: s for t, s in stops.items() if t in names}, account=account,
                               candidates=sorted({o.ticker for o in orders if o.side == "BUY"}), bucket_rules=rules,
                               charges_cfg=charges_cfg(env.cfg), md=env.md)
    same_nav(plan.portfolio, facts, row)
    review = risk_api.review(account, proposal, facts, risk_api.caps(account, facts))
    sig = strategy_signal(env, plan, held, book, row, facts, decision, failed, orders, stops)
    sig = live_signal.reviewed(sig, review, account, facts, {"version": env.accepted.version_no, "sha256": env.accepted.sha256})
    regime = (decision.facts if decision is not None else failed.facts).get("regime")
    row |= {"bench_close": env.bench, "active_regime": regime.get("active", "Unknown") if isinstance(regime, Mapping) else "Unknown",
            "rung": review.limits.drawdown.rung}
    state = dict(runner.state) if decision is not None else dict(saved.state)
    return Day(plan, row, review, sig, bool(decision is not None and decision.plan.rebalance), saved, state, stops)


def accepted_again(portfolio: str, sha256: str) -> risk_api.Accepted:
    """The accepted account parsed afresh from RISK_HOME's record, for the review after a session: a strategy can find the Account in
    memory and change its limits (gc.get_objects, object.__setattr__), and the review then approved buys far over the name cap.
    ValueError when it is no longer the version the run started with (sha256): accepted again meanwhile, so the next run uses it."""
    accepted = risk_api.accepted()
    if accepted.sha256 != sha256:
        raise ValueError(f"{portfolio}: the accepted account changed during the run (now version {accepted.version_no}); nothing written "
                         "for it, run again")
    return accepted


class SessionPort:
    """The market port one session reads (the day's LiveMarket): closed when its session is stopped, so a strategy left running
    in its thread reads nothing more, and never alongside the portfolios after it."""

    def __init__(self, market: LiveMarket) -> None:
        self._market, self.closed = market, False

    def __getattr__(self, name: str):  # noqa: ANN204 - the port's own methods
        if self.closed:
            raise RuntimeError("this session was stopped at its time limit")
        return getattr(self._market, name)


def timed_session(runner, ctx, port: SessionPort):  # noqa: ANN001, ANN201 - strategy_sdk's SessionRunner, its context and Decision
    """runner.session(ctx) in a daemon thread, stopped after SESSION_LIMIT_S: a strategy that hangs is that strategy's failed day
    (SESSION_ERROR) and the run goes on; a thread the strategy starts is a daemon too, so it never keeps the process alive. A
    KeyboardInterrupt the strategy raises is its failed day too: the operator's Ctrl-C reaches only this, the main thread, which
    waits in short joins so it sees one at once (Windows included)."""
    box: dict = {}

    def work() -> None:
        try:
            box["decision"] = runner.session(ctx)
        except BaseException as e:  # noqa: BLE001 - handed to the main thread below
            box["error"] = e

    worker = threading.Thread(target=work, name=f"session-{runner.portfolio}", daemon=True)
    worker.start()
    deadline = perf_counter() + SESSION_LIMIT_S  # its own clock: monotonic times the whole run
    while worker.is_alive() and perf_counter() < deadline:
        worker.join(0.25)
    if worker.is_alive():
        port.closed = True
        raise StrategyCheckFailed("SESSION_ERROR", f"the session ran past its {SESSION_LIMIT_S:g}-second limit and was stopped",
                                  warnings=tuple(ctx.warnings))
    error = box.get("error")
    if isinstance(error, KeyboardInterrupt):
        raise StrategyCheckFailed("SESSION_ERROR", "KeyboardInterrupt raised by the strategy", warnings=tuple(ctx.warnings)) from None
    if error is not None:
        raise error
    return box["decision"]


def strategy_signal(env: DayEnv, plan: Plan, held: list[Held], book: Book, row: dict, facts: risk_api.Facts, decision,  # noqa: ANN001 - an SDK Decision or None
                    failed: StrategyCheckFailed | None, orders, stops: Mapping[str, float]) -> dict:  # noqa: ANN001 - SDK Orders
    """The strategy's part of the signal file (schema 3, before the review): what the session decided and why, its orders priced at
    the day's close, the holdings and the NAV. decision is the SDK Decision, None when a check failed (failed: the error)."""
    asof, src = env.asof, decision if decision is not None else failed
    by = {h.ticker: h for h in held}
    plan_ = decision.plan if decision is not None else None
    actions = []
    for o in orders:
        h = by.get(o.ticker)
        ref = facts.closes.get(o.ticker) or (h.close if h is not None else None)
        n = o.qty * ref if ref else 0.0
        kind = ("ADD" if h else "ENTRY") if o.side == "BUY" else ("EXIT" if h is None or o.qty >= h.qty else "TRIM")
        actions.append({"ticker": o.ticker, "bucket": o.group, "side": o.side, "kind": kind, "qty": int(o.qty),
                        "refPriceInr": round(ref, 2) if ref else None, "notionalInr": round(n, 2), "reason": o.reason,
                        "estChargesInr": round(env.charges(o.side, n), 2), "priority": o.priority, "stop": o.stop, "detail": {}})
    value = row["positions_value"]
    return {
        "schemaVersion": SCHEMA_VERSION, "runId": env.run_id, "generatedAt": datetime.now(IST).isoformat(timespec="seconds"),
        "status": "ok" if failed is None else CHECK_FAILED,
        "asOf": asof, "portfolio": plan.portfolio, "mode": plan.mode,
        "strategy": {"name": plan.loaded.name, "version": plan.loaded.strategy.version, "label": plan.ref.label, "settingsFile": plan.ref.values,
                     "fingerprint": plan.loaded.fingerprint},
        "executionDate": plan_.execute_on if plan_ is not None and plan_.execute_on else iso(env.cal.execution_date(date.fromisoformat(asof))),
        "executionAt": "open",
        "plan": None if plan_ is None else {"runs": plan_.runs, "rebalance": plan_.rebalance, "ready": plan_.ready, "reason": plan_.reason},
        "strategyCheck": None if failed is None else {"check": failed.check, "detail": failed.detail},
        "checks": [{"code": c.code, "passed": c.passed, "detail": c.detail} for c in src.checks],
        "trail": [dict(r) for r in src.trail], "durations": dict(src.durations), "facts": dict(src.facts),
        "cashReason": decision.cash_reason if decision is not None else "",
        "nav": {"navInr": row["nav"], "cashInr": row["cash"], "positionsValueInr": value,
                "investedPct": round(value / row["nav"], 4) if row["nav"] else 0.0, "twrIndex": row["twr_index"], "peakIndex": None,
                "drawdownPct": None},
        "ladder": None,
        "exposure": {},
        "surveillance": {"status": env.surv["status"], "asOf": env.surv["asOf"]},
        "actions": actions,
        "positions": [{"ticker": h.ticker, "bucket": facts.bucket.get(h.ticker, FALLBACK_BUCKET), "qty": h.qty, "avgCostInr": round(h.avg_cost, 2),
                       "closeInr": round(h.close, 2) if h.close is not None else None,
                       "stopPrice": round(stops[h.ticker], 2) if h.ticker in stops else None, "trackStart": h.opened} for h in held],
        "untracked": record.own_tickers(book),
        "warnings": list(dict.fromkeys(src.warnings)) + ([f"CHECK_FAILED:{failed.check}"] if failed is not None else []),  # each once
    }


def commit(env: DayEnv, day: Day, rec_id: str) -> Path:
    """The day's record entries, then the strategy's memory, then the signal file last (its presence marks the day done)."""
    record_day(env.cfg, day, rec_id, env.now)
    env.store.save(day.plan.portfolio, day.plan.loaded.name, day.plan.ref.label, day.plan.loaded.strategy.version, env.asof, day.saved.state,
                   day.state, day.saved.stops, day.stops)
    sig = day.signal
    path = day.plan.folder / "signals" / f"signals_{sig['asOf']}.json"
    if path.exists():
        path.replace(path.with_name(f"{path.stem}.superseded_{env.now.strftime('%H%M%S')}.json"))
    write_json(path, sig)
    return path


def record_day(cfg: dict, day: Day, rec_id: str, now: datetime) -> None:
    """The day's Intents and Valued row in the portfolio's record, then the review in risk.sqlite (both under rec_id, unique to
    this run, so a forced rerun is a run of its own)."""
    sig = day.signal
    closes = {p["ticker"]: p["closeInr"] for p in sig["positions"] if p["closeInr"] is not None}
    with record.open_record(day.plan.portfolio, readonly=False) as writer:
        record.record_signal(writer, sig["asOf"], sig, day.nav_row, closes, rec_id, shadow.carry_over_days(cfg),
                             now.isoformat(timespec="seconds"), datetime.now(IST).isoformat(timespec="seconds"), rebalance=day.rebalance)
    risk_api.record_review(day.plan.portfolio, sig["asOf"], rec_id, day.review)


def go_live_day(current: dict | None, strategy: str, version: str, since: str | None, asof: str) -> tuple[str | None, str | None]:
    """(the day to record the go-live of strategy at version on, or None when the record's current entry is that strategy and
    version already; a note when since was too old). since is used when it is later than the record's current go-live day (or
    there is none); otherwise the run day, as a since that old would put the change before the strategy it replaces."""
    if current is not None and (current["strategy"], current["version"]) == (strategy, version):
        return None, None
    if since is None or (current is None or since > current["since"]):
        return since or asof, None
    return asof, (f"since {since} is not after the recorded go-live of {current['strategy']} {current['version']} on "
                  f"{current['since']}, so the run day {asof} was used")


def go_live(plan: Plan, asof: str, rec_id: str, now: datetime, log: logging.Logger) -> list[str]:
    """Record the accepted entry (its label, strategy.settings, and version) of plan's portfolio when the record's current go-live
    entry is another one (Portfolio.go_live; ADR portfolio-0013), on the day go_live_day picks: a new settings file is a new
    go-live, so every result can be told apart by what made it. The digest lines it adds (none when nothing changed)."""
    label, version = plan.ref.label, plan.loaded.strategy.version
    with record.open_record(plan.portfolio, readonly=False) as writer:
        day, note = go_live_day(writer.live_strategy(), label, version, plan.ref.since, asof)
        if day is None:
            return []
        stamp = now.isoformat(timespec="seconds")
        run = RunRecord(f"{rec_id}-golive-{plan.portfolio}", "golive", stamp, stamp, "ok", {"strategy": label, "version": version, "since": day})
        done = writer.go_live(label, version, day, run)
    name = "Go-live" if plan.portfolio == record.LIVE else f"Paper {label} go-live"
    if not done:  # the same entry, version and day is in the record already (it went live and was replaced on this day)
        log.warning("%s of %s %s on %s not recorded: that entry is in the record already", name, label, version, day)
        return [f"{name} NOT recorded: {label} {version} from {day} is in the record already; the next run day records it"]
    lines = [f"{name} recorded: {label} {version} from {day}"]
    if note:
        log.warning("%s: %s", name, note)
        lines.append(f"{name}: {note}")
    return lines


# --- paper entries -----------------------------------------------------------------------------------------------
def open_paper(plan: Plan, asof: str) -> float | None:
    """Open the paper portfolio with its startCapitalInr (an OPEN cash flow) when the record holds none yet: None when it did, else
    the amount it was opened with (the portfolio keeps it, whatever startCapitalInr says now)."""
    with record.open_record(plan.portfolio, readonly=False) as rec:
        if shadow.start_day_of(rec) is not None:
            return next((float(e.payload["amount"]) for e in rec.events() if e.key == "OPEN"), float(plan.ref.start_capital_inr))
        events = [Event(plan.portfolio, "strategy", asof, "CashFlow", "OPEN",
                        {"type": "OPENING", "amount": round(float(plan.ref.start_capital_inr), 2)}, "MANUAL")]
        rec.record(events, RunRecord(f"{plan.portfolio}-start-{asof}-{uuid.uuid4().hex[:6]}", plan.portfolio, asof, asof, "ok",
                                     {"day": asof, "start": True}))
    return None


def run_paper(env: DayEnv, plan: Plan, rec_id: str) -> tuple[Day, list[str]]:
    """A paper entry's day on its own record portfolio, and its go-live lines (its own go-live dates, as the live portfolio's)."""
    opened, want = open_paper(plan, env.asof), round(float(plan.ref.start_capital_inr), 2)
    lines = go_live(plan, env.asof, rec_id, env.now, env.log)
    warnings: list[str] = []
    if opened is not None and round(opened, 2) != want:  # read on the first run only (documented): a change is named, never applied
        warnings.append(f"PAPER_START_CAPITAL_CHANGED:{want:.0f}")
        lines.append(f"Paper {plan.ref.label}: startCapitalInr is {want:,.0f} in account.json, but the portfolio was opened with "
                     f"{opened:,.0f} and keeps it (a new start capital needs a new paper entry)")
    book = shadow.apply(env.cfg, env.md, env.asof, rec_id, warnings.append, name=plan.portfolio, folder=plan.folder)
    if opened is None:
        warnings.append(f"PAPER_STARTED:{plan.ref.start_capital_inr:.0f}")
    return run_day(env, plan, book, warnings), lines


# --- the shadow --------------------------------------------------------------------------------------------------
def run_shadow(env: DayEnv, lead: Plan, live_book: Book, rec_id: str, start: bool) -> list[str]:
    """The shadow's day (started from the live book when start), committed; its digest lines."""
    if start:
        shadow.seed(live_book, env.asof)
    warnings: list[str] = []
    book = shadow.apply(env.cfg, env.md, env.asof, rec_id, warnings.append)
    day = run_day(env, shadow_plan(env.cfg, lead, env.accepted), book, warnings)
    commit(env, day, f"{rec_id}-signal")
    lines = [f"Shadow warning: {w}" for w in day.signal["warnings"]] + [f"Shadow: {len(day.signal['actions'])} signals"]
    if day.signal["strategyCheck"] is not None:
        lines += strategy_lines("shadow", day.signal)
    return lines


# --- housekeeping ------------------------------------------------------------------------------------------------
def housekeeping(cfg: dict, asof: str, today: date, home: Path) -> None:
    """Backup nav/, shadow/, paper/ and the strategies' memory (STRATEGY_HOME/_state); purge old backups, signal files and reports."""
    risk = risk_dir(cfg)
    for name in ("nav", "shadow", PAPER):
        if (risk / name).exists():
            shutil.copytree(risk / name, risk / "backup" / iso(today) / name, dirs_exist_ok=True)
    state = sdk.StateStore(home).folder
    if state.exists():
        shutil.copytree(state, risk / "backup" / iso(today) / "strategy_state", dirs_exist_ok=True)

    def purge(files, cutoff: str) -> None:  # noqa: ANN001 - paths
        for f in files:
            m = DATE.search(f.name)
            if m and m.group(1) < cutoff:
                shutil.rmtree(f, ignore_errors=True) if f.is_dir() else f.unlink(missing_ok=True)

    purge((risk / "backup").glob("*"), iso(today - timedelta(days=30)))
    cutoff = iso(date.fromisoformat(asof) - timedelta(weeks=cfg["signals"]["retentionWeeks"]))
    for folder in (risk / "signals", shadow.root(cfg) / "signals", *(risk / PAPER).glob("*/signals")):
        purge([*folder.glob("signals_*.json"), *folder.glob("finished_*.json")], cutoff)
    purge((risk / "reports").glob("report_*.html"), cutoff)  # the HTML reports are kept as long as the signal files they show


# --- stage -------------------------------------------------------------------------------------------------------
def stale_state(cfg: dict, live) -> list[Path]:  # noqa: ANN001 - the live record
    """The risk history left from before the portfolio record (design §10: the record starts fresh): while the record holds no
    NAV row, an old ladder state would continue on a NAV index that restarts at 1.0; while it holds no shadow, so would an old
    shadow ladder state. The run refuses and names them."""
    states = [risk_dir(cfg) / "state" / "ladder_state.json"] if not live.book().valuations else []
    if cfg["shadow"]["enabled"] and shadow.start_day() is None:
        states.append(shadow.root(cfg) / "state" / "ladder_state.json")
    return [p for p in states if p.exists()]


def check_config(cfg: dict, now: datetime) -> None:
    """`--check`: the accepted account (each entry loaded, its pin and code lock, as the run checks them) and the portfolio's
    cash-flow file read as its sync reads it."""
    accepted = risk_api.accepted()
    home = sdk.home()
    _, refused = plans(cfg, accepted, home, code_lock(accepted, home))
    if refused:  # the run would go on without them; the check names them all the same
        raise ValueError("; ".join(refused))
    check_cash_flows(iso(now.date()))


def run(cfg: dict, now: datetime, log: logging.Logger, report: Report, args, md: MarketData | None = None) -> None:  # noqa: ANN001 - argparse.Namespace
    began = monotonic()
    md = md or market.open_market()
    with market.busy_as(Gate):  # before the calendar the day isn't known: a store the update holds is a plain retry
        cal = market.calendar(md)
    asof_d = cal.last_final_session(now, SESSION_FINAL)
    asof = iso(asof_d)
    report.keep = ("lastGoodAsOf",)
    report.block["asOf"] = asof
    log.info("loading the account's strategies")
    try:  # before the done-day check below: an account, its settings or code changed or broken always stops with the mail line
        accepted = risk_api.accepted()
        home = sdk.home()
        strategies, refused = plans(cfg, accepted, home, code_lock(accepted, home))  # the code lock first: no unchecked code is imported
        check_since(strategies, asof)
    except (Refused, sdk.HomeRefused, ValueError) as e:  # NotAccepted is a Refused; ValueError: an entry that does not load or fit
        report.lines.append(f"{NOT_ACCEPTED}: {e}")
        report.error = f"{NOT_ACCEPTED}: no signals for {asof}"
        return
    signals = risk_dir(cfg) / "signals"
    live_file = signals / f"signals_{asof}.json"
    old = None if args.force else written(live_file)
    if old is not None and (read_json_or_none(signals / f"finished_{asof}.json") or {}).get("liveSha256") == sha256_of(live_file):
        log.info("the run of %s finished; no new bar", asof)
        report.quiet = True
        return
    report.block["account"] = {"version": accepted.version_no, "sha256": accepted.sha256}
    try:
        with market.busy_as(Gate), md.reading():  # one connection and one snapshot for the whole run; the update waits the seconds it takes
            run_on(cfg, md, cal, asof_d, now, log, report, accepted, strategies, home, old, refused)
        if "signalsFile" in report.block:
            report.lines.append(run_time_line(report, monotonic() - began))
            report.lines.append(report_line(cfg, asof, report, log))
            write_json(signals / f"finished_{asof}.json", {"asOf": asof, "runId": report.block["runId"], "liveSha256": sha256_of(live_file),
                                                           "finishedAt": datetime.now(IST).isoformat(timespec="seconds")})
    except Gate as g:  # the store held at the snapshot's start (run_on settles its own gates): the final attempt's rule all the same
        if not final_attempt(cfg, now, asof_d):
            raise
        report.error = f"no signals for {asof}: {g}"


def sha256_of(path: Path) -> str:
    """The file's SHA-256: the finished file names the live signal file it finished by its bytes (a --force rerun writes another)."""
    return hashlib.sha256(path.read_bytes()).hexdigest()


def written(path: Path) -> dict | None:
    """A portfolio's signal file for the day when it is written (status ok or check_failed), else None."""
    sig = read_json_or_none(path)
    return sig if sig and sig.get("status") in DONE else None


def run_on(cfg: dict, md: MarketData, cal: Calendar, asof_d: date, now: datetime, log: logging.Logger, report: Report,
           accepted: risk_api.Accepted, strategies: list[Plan], home: Path, done: dict | None = None, refused: Sequence[str] = ()) -> None:
    """The run for asof_d inside one snapshot of the store. done: the live signal file an unfinished earlier run of the day wrote
    (that run's live portfolio, shadow and paper entries already written are kept; the rest is done). refused: a digest line for
    each paper entry that did not load (plans)."""
    live = record.open_record(record.LIVE) if record.has_record() else None
    try:
        _run_with(cfg, md, cal, asof_d, now, log, report, live, accepted, strategies, home, done, refused)
    finally:
        if live is not None:
            live.close()


def _run_with(cfg: dict, md: MarketData, cal: Calendar, asof_d: date, now: datetime, log: logging.Logger, report: Report, live,  # noqa: ANN001 - the live record (portfolio.api.Portfolio)
              accepted: risk_api.Accepted, strategies: list[Plan], home: Path, done: dict | None, refused: Sequence[str]) -> None:
    asof, risk = iso(asof_d), risk_dir(cfg)
    lead, papers = strategies[0], strategies[1:]
    try:
        warnings = check_gate(cfg, md, cal, asof, now, live)
        if stale := stale_state(cfg, live):
            raise ValueError("the risk history from before the portfolio record must go before the first run on it (the record starts "
                             "fresh): " + ", ".join(str(p) for p in stale) + f"; move them and the state folders {risk / 'state'} and "
                             f"{shadow.root(cfg) / 'state'} out of the risk folder")
        live_book = live.book(upto=asof)  # a rerun of an earlier day sees nothing the sync recorded for later days
        check_rows(cfg, md, live_book, asof)
        surv = surveillance.load(md, cfg, cal, asof)
    except Gate as g:
        if not final_attempt(cfg, now, asof_d):
            raise
        report.error = f"no signals for {asof}: {g}"
        return
    run_id = f"risk-{now.isoformat(timespec='seconds')}"
    env = DayEnv(cfg, md, cal, LiveMarket(md, asof, bucket_symbols(md, cfg, asof), cal), asof, now, log, accepted, sdk.StateStore(home),
                 surv, index_close(md, cfg, asof), run_id)
    rec_id = f"{run_id}-{uuid.uuid4().hex[:6]}"  # the record's run: a forced rerun in the same second is its own

    shadow_start = cfg["shadow"]["enabled"] and shadow.start_day() is None  # the shadow starts from the live book before today's run
    book_kept = pickle.dumps(live_book)  # for the shadow's start: the live strategy's code runs before it and can reach live_book
    lines = []
    if surv["status"] != "ok" and surv["gaps"]:
        lines.append(f"Surveillance gaps: NSE no longer serves the lists of {', '.join(surv['gaps'])}; the last known lists stay in use")
    if env.market.carried:
        lines.append(f"Index gaps: {INDEX_NAME} had no close on {', '.join(env.market.carried)}; the previous close was used, as a backtest does")
    if done is None:
        day = run_day(env, lead, live_book, warnings)
        lines += go_live(lead, asof, rec_id, now, log)
        path, sig, rebalance = commit(env, day, rec_id), day.signal, day.rebalance  # the live run is done here: the shadow and paper never stop it
    else:  # an earlier run of the day wrote the live portfolio and stopped before it finished: keep it, do the rest
        path, sig = risk / "signals" / f"signals_{asof}.json", done
        rebalance = bool((sig["plan"] or {}).get("rebalance"))
        lines.append(f"Resumed: run {sig['runId']} wrote the live signals and stopped before it finished; the parts it left are done now")
    if sig["strategyCheck"] is not None:
        report.partial = True
    report.block.update(lastGoodAsOf=asof, signals=len(sig["actions"]), rebalance=rebalance, signalsFile=f"signals/{path.name}",
                        riskSells=len(sig["riskSells"]), strategy=lead.name, runId=sig["runId"])
    if cfg["shadow"]["enabled"] and done is not None and written(shadow.root(cfg) / "signals" / f"signals_{asof}.json"):
        lines.append("Shadow: written by the earlier run")
    elif cfg["shadow"]["enabled"]:  # the shadow follows the live entry on its own simulated book, under the same review
        try:
            lines += run_shadow(env, lead, pickle.loads(book_kept), rec_id, shadow_start)
        except Exception as e:  # noqa: BLE001 - any failure of the shadow: reported, the live signals are written
            log.warning("shadow failed (%s)", type(e).__name__, exc_info=True)
            report.partial = True
            lines.append(f"Shadow: FAILED ({paper_error(e)}); the live signals are written")
    if refused:
        report.partial = True
        lines += refused
    for plan in papers:
        if done is not None and written(plan.folder / "signals" / f"signals_{asof}.json"):
            lines.append(f"Paper {plan.ref.label}: written by the earlier run")
            continue
        try:
            pday, glines = run_paper(env, plan, rec_id)
            commit(env, pday, f"{rec_id}-signal")  # its fills' run row is rec_id's (shadow.apply)
            lines += glines + paper_lines(plan, pday.signal)
            if pday.signal["strategyCheck"] is not None:
                report.partial = True
        except Exception as e:  # noqa: BLE001 - any failure of one paper entry: reported, and the next one runs
            log.warning("paper %s failed (%s)", plan.ref.label, type(e).__name__, exc_info=True)
            report.partial = True
            lines.append(f"Paper {plan.ref.label}: FAILED ({paper_error(e)}); the live signals are written")
    try:
        housekeeping(cfg, asof, now.date(), home)
    except OSError as e:
        log.warning("housekeeping failed: %r", e)
        lines.append("Backup/purge failed; see the log")
    report.lines += digest(lead, sig, lines)


def report_line(cfg: dict, asof: str, report: Report, log: logging.Logger) -> str:
    """Write the day's HTML report (app.report.daily) from the signal files the run wrote: live, the shadow, then each paper entry;
    kept in the run's block as reportFile. A report that cannot be written never stops the run: the signals are written."""
    risk = risk_dir(cfg)
    files = [risk / "signals" / f"signals_{asof}.json", shadow.root(cfg) / "signals" / f"signals_{asof}.json",
             *sorted((risk / PAPER).glob(f"*/signals/signals_{asof}.json"))]
    try:
        path = daily_report.write(risk / "reports", asof, files, report.block.get("runSeconds"), RUN_BUDGET_S)
    except Exception as e:  # noqa: BLE001 - the page only shows what the signal files hold; it must never stop the run
        log.warning("the HTML report was not written: %r", e)
        return f"Report: NOT written ({type(e).__name__}); the signal files hold the same trail"
    report.block["reportFile"] = f"reports/{path.name}"
    return f"Report: reports/{path.name}"


def run_time_line(report: Report, seconds: float) -> str:
    """The run's time against the budget, from the start of run() (after the process started and read its config) to its last
    file, kept in the run's block as runSeconds (one figure, to a tenth of a second, in both)."""
    seconds = round(seconds, 1)
    report.block["runSeconds"] = seconds
    if seconds <= RUN_BUDGET_S:
        return f"Run time: {seconds:.1f}s, within the {RUN_BUDGET_S // 60}-minute budget"
    return f"Run time: {seconds:.1f}s, over the {RUN_BUDGET_S // 60}-minute budget (the signals are written)"


def paper_error(e: Exception) -> str:
    """The error type, with the message of the app's and the SDK's own errors (a gate, a refusal, a bad value, file or memory);
    any other error by its type alone (its text may hold anything), the log has the traceback."""
    if isinstance(e, Gate | ValueError | OSError | Refused | StateInvalid):
        return f"{type(e).__name__}: {e}"
    return f"{type(e).__name__}; see the log"


def review_lines(sig: dict) -> list[str]:
    """The review in a few lines: verdict counts, the risk sells and what was refused, trimmed or merged into a risk sell, the caps
    in force."""
    counts = Counter(v["status"] for v in sig["verdicts"])
    lim = sig["limits"]
    lines = [f"Risk review (account v{sig['account']['version']}, {lim['tradingState']}): "
             + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "no orders")
             + f"; invested cap {lim['investedCapPct']:.0%}, drawdown cap {sig['ladder']['maxInvestedPct']:.0%}, heat {sig['exposure']['heatPct']:.0%}"]
    if sig["riskSells"]:
        lines.append("Risk sells: " + ", ".join(f"{s['ticker']} {s['qty']} {s['reason']}" for s in sig["riskSells"]))
    cut = [v for v in sig["verdicts"] if v["status"] in ("REFUSED", "TRIMMED", "MERGED")]
    if cut:
        lines.append("Refused, trimmed or merged: " + ", ".join(f"{v['ticker']} {v['side']} {v['status']} {v['rule']} {v['qtyIn']}->{v['qtyOut']}"
                                                        for v in cut))
    return lines


def strategy_lines(name: str, sig: dict) -> list[str]:
    """What the session did: the plan (or the failed check), how long it took, a day that should have been ready, and a rebalance
    that ended in cash with its reason."""
    if (failed := sig["strategyCheck"]) is not None:
        return [f"Strategy {name}: CHECK FAILED {failed['check']}: {failed['detail']}; no strategy orders, the risk manager's sells went out"]
    plan = sig["plan"]
    what = "rebalanced" if plan["rebalance"] else "ran without a rebalance" if plan["runs"] else "did not run (its schedule)"
    lines = [f"Strategy {name}: {what}" + (f" ({plan['reason']})" if plan["reason"] else "")
             + f"; session {sig['durations'].get('total', 0.0):.1f}s"]
    if not plan["ready"]:
        lines.append(f"Strategy {name}: NOT READY (its warm-up is not over)")
    if sig["cashReason"]:
        lines.append(f"Strategy {name}: holds cash by its own choice: {sig['cashReason']}")
    return lines


def paper_lines(plan: Plan, sig: dict) -> list[str]:
    counts = Counter(v["status"] for v in sig["verdicts"])
    head = (f"Paper {plan.name}: NAV Rs {sig['nav']['navInr']:,.0f}, {len(sig['actions'])} signals"
            + (" (" + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) + ")" if counts else ""))
    return [head] + (strategy_lines(f"paper {plan.ref.label}", sig) if sig["strategyCheck"] is not None else [])


def digest(lead: Plan, sig: dict, notes: list[str]) -> list[str]:
    n, ex = sig["nav"], sig["exposure"]
    reasons = Counter(a["reason"] for a in sig["actions"])
    lines = [
        f"Gate: passed. asOf {sig['asOf']}, execution {sig['executionDate']} at the open",
        f"NAV Rs {n['navInr']:,.0f} (cash {n['cashInr']:,.0f}); drawdown {n['drawdownPct']:.1%} from the peak index {n['peakIndex']:.4f}",
        f"Exposure cap: {ex['finalCap']:.0%} (the risk manager's)",
        *strategy_lines(lead.name, sig),
        *review_lines(sig),
        "Signals: " + (", ".join(f"{k} {v}" for k, v in sorted(reasons.items())) or "none"),
    ]
    if sig["surveillance"]["status"] != "ok":
        lines.append(f"Surveillance list {sig['surveillance']['status']}: new buys blocked (NO_SURVEILLANCE_DATA)")
    if sig["warnings"]:
        lines.append("Warnings: " + ", ".join(sig["warnings"]))
    return lines + notes


def work() -> None:
    """The run itself, in the process app.live.guard starts for it."""
    guard.finish(lambda: run_stage("run", run, check_config=check_config))


if __name__ == "__main__":
    sys.exit(guard.supervise())
