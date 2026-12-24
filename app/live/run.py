"""Run: the live stage under the risk manager, once a trading day.

1. The account: RISK_HOME's account.json and values files must be the version last accepted with `python -m risk accept`
   (risk.api.accepted), checked before the done-day check; otherwise exit 1 and the mail line ACCOUNT_NOT_ACCEPTED, and nothing
   is written. Every strategy it runs (live, then each paper entry) is built from the registry by name and must be a LiveRules
   subclass; its x.y.z version must match the entry's pin (exit 1 naming both) and its settings are the accepted values file
   merged into the base configs (app.strategy.values).
2. The gate (data ready, the portfolio sync, the week's targets), as before. Targets built under another accepted account version
   than the run's (an accept between the Analyst's run and this one; their `account` {version, sha256}, none in a file from before
   it was recorded) do not stop the run, whose risk sells must still go out: the signal warns TARGETS_FROM_OLDER_ACCOUNT and the
   mail names both versions and the commands that rebuild the targets and rerun the day.
3. The live portfolio: live_rules' decide (NAV, exits, sizing on rebalance days) with View.limits() the risk manager's room on the
   day's facts (risk.api.facts_for, holdings with the day's stops); its orders reviewed on the same facts (risk.api.review); the
   signal file (schema 2: the review's orders as actions, risk sells with RISK_* reasons even where the strategy bought or held,
   verdicts, limits, the accepted account version); the record's Intents (one per approved or trimmed order and per risk sell) and
   Valued row (whose NAV must equal the facts' NAV), the review stored in risk.sqlite (risk.api.record_review), and the go-live of
   the accepted live strategy (Portfolio.go_live, idempotent).
4. The shadow portfolio: the live strategy on its own simulated book (every earlier signal of its own filled at the open), under
   the same review on its own facts, as it ran under the same limits before the risk manager. The live and shadow records and
   signal files are written here: the live run is done.
5. Each paper strategy on its own record portfolio `paper-<strategy>` (opened with its startCapitalInr on its first run; its
   earlier signals filled at the open as the shadow's; its own go-live dates), its own targets built from its own values,
   reviewed under the same account, its own signal file under risk/paper/<strategy>/. A paper strategy that fails, for any
   reason, marks the run partial and names itself and the error type; the next one runs. Then housekeeping.

Go-live (ADR portfolio-0013): when the accepted (strategy, version) differs from the record's current entry, it is recorded on
its `since` when that is later than the current entry's day (or there is none), else on the run day (with a line saying so); a
`since` after the run day stops the run before anything is written.
"""

import copy
import functools
import logging
import math
import re
import shutil
import uuid
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pandas as pd

from app import fileio
from app.analyst import common as analyst_common
from app.analyst import regime as analyst_regime
from app.analyst import signals as analyst_signals
from app.cli import Gate
from app.live import shadow, surveillance
from app.live import signal as live_signal
from app.live.common import RETRY_MINUTES, SESSION_FINAL, WEEKDAYS, Report, risk_dir, run_stage
from app.shared import market, record
from app.shared.clock import IST, iso
from app.shared.files import read_json_or_none, write_json
from app.shared.market import Calendar, MarketData, trading_days_between
from app.strategy import configs
from app.strategy.context import Account, Context, load_state, save_state
from app.strategy.live_rules import exits
from app.strategy.live_rules.rules import decide, raw_stops
from app.strategy.live_rules.strategy import LiveRules, buy_stop
from portfolio.api import Event, RunRecord, check_cash_flows
from risk import api as risk_api
from risk.core.account import StrategyRef
from risk.errors import Refused

DATE = re.compile(r"(\d{4}-\d{2}-\d{2})")
NOT_ACCEPTED = "ACCOUNT_NOT_ACCEPTED"
OLDER_TARGETS = "TARGETS_FROM_OLDER_ACCOUNT"
NAV_TOLERANCE_INR = 0.01  # the record's Valued NAV and the review's facts.nav: one figure, rounded to paise
PAPER = "paper"


# --- gate --------------------------------------------------------------------------------------------------------
def final_attempt(cfg: dict, now: datetime, asof: date) -> bool:
    """True for the last scheduled retry (Friday's run ends Monday 08:00, the others next morning 08:00)."""
    end = datetime.combine(asof + timedelta(days=3 if asof.weekday() == 4 else 1), time.fromisoformat(cfg["gate"]["retryUntil"]), IST)
    return now >= end - timedelta(minutes=RETRY_MINUTES)


def targets_deadline(cfg: dict, asof: date) -> datetime:
    day, hhmm = cfg["gate"]["targetsWaitUntil"].split()
    return datetime.combine(asof - timedelta(days=asof.weekday()) + timedelta(days=WEEKDAYS.index(day)), time.fromisoformat(hhmm), IST)


def read_targets(cfg: dict, name: str) -> dict | None:
    t = read_json_or_none(Path(cfg["paths"]["analyst"]) / "targets" / name)
    return t if t and t.get("status") == "ok" and t.get("schemaVersion") == 1 else None


def bucket_rules(cfg: dict) -> dict:
    """The live cap bucket rules: the metadata config's filter block (read here rather than kept in a config, so the config the
    backtest and HPO key their tries on stays as it was)."""
    return fileio.read_json(cfg["paths"]["metadataConfig"])["filter"]


def bucket_symbols(md: MarketData, cfg: dict, asof: str) -> dict:
    """bucket -> symbols of the live cap buckets on asof (the newest market-cap snapshot on or before it)."""
    found = market.bucket_symbols(md, bucket_rules(cfg), asof)
    return {b: set(found.get(b, ())) for b in cfg["buckets"]}


def index_close(md: MarketData, cfg: dict, asof: str) -> float | None:
    """Raw Close of the benchmark index on asof, None when the series has no row for it."""
    df = market.index_history(md, cfg["evaluator"]["benchmark"], asof, asof)
    return float(df.Close.iloc[-1]) if len(df) and df.Date.iloc[-1] == asof else None


def check_gate(cfg: dict, md: MarketData, cal: Calendar, asof: str, now: datetime, ctx: Context) -> tuple[dict | None, list[str]]:
    """Raises Gate when data is not ready (retry later). Returns (targets for this rebalance day or None, digest notes)."""
    if not any(h.startswith(f"{asof[:4]}-") for h in cal.holidays):
        raise ValueError(f"the market calendar has no holidays for {asof[:4]}; a holiday would look like a trading day")
    notes = []
    if problems := market.missing(md, asof, now):
        raise Gate("; ".join(problems))  # the freshness guard: never a silent run on a store that is behind
    if index_close(md, cfg, asof) is None:
        raise Gate(f"the {cfg['evaluator']['benchmark']} series has no row for {asof}")
    status, good = record.sync_status(ctx.record) if ctx.record is not None else (None, None)
    if status not in ("ok", "partial") or not good or trading_days_between(cal, good, asof) > cfg["gate"]["maxLedgerLagTradingDays"]:
        raise Gate(f"the portfolio sync has not succeeded for {asof} (last good sync {good})")
    if status == "partial":
        ctx.warn("LEDGER_PARTIAL")
    if not ctx.rebalance:
        return None, notes
    T = read_targets(cfg, f"targets_{asof}.json")
    if T is None:
        if now < targets_deadline(cfg, date.fromisoformat(asof)):
            raise Gate(f"targets_{asof}.json is not ready")
        notes.append(f"no targets for week of {asof}; exits only")
    return T, notes


def targets_account_line(targets: dict, accepted: risk_api.Accepted, asof: str) -> str | None:
    """The mail line when the targets file was built under another accepted account version than the run's (its `account`
    {version, sha256}; a file without one counts as another), else None. The run goes on: the review is the accepted version's."""
    now, built = analyst_common.account_of(accepted), targets.get("account")
    if built == now:
        return None
    then = (f"account version {built.get('version')} ({str(built.get('sha256'))[:12]})" if isinstance(built, dict)
            else "an account version it does not record")
    return (f"{OLDER_TARGETS}: targets_{asof}.json was built under {then}, but version {now['version']} ({now['sha256'][:12]}) is "
            "accepted now; the run went on with those targets under the accepted limits. To trade on targets from the accepted "
            "values, rebuild them with `python -m app.analyst.signals --force` and rerun the day with `python -m app.live.run --force`")


# --- the account's strategies ------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Plan:
    """One strategy the accepted account runs: its record portfolio (live, or paper-<strategy>), its entry, its class and its
    settings (the accepted values merged into the base configs, checked by the strategy's validators)."""

    portfolio: str
    ref: StrategyRef
    cls: type
    risk: dict
    analyst: dict
    where: str = "live"  # the entry in account.json (live, paper[i]), for messages


def strategy_configs(cfg: dict, cls: type, values: dict, where: str) -> tuple[dict, dict]:
    """(risk, analyst): the strategy's configs built from the accepted values file (app.strategy.configs: analyst.json's own
    settings with the values' analyst part, the values' risk part with the buckets and costs), checked by the app's validators
    and the strategy's build-time checks. ValueError naming where when the values file lacks a setting cls owns, holds one it
    does not own (configs.check_shape), or sets one analyst.json sets too."""
    try:
        configs.check_shape(values, cls, where)
        r, a = configs.build(values, base=analyst_common.load_base(cfg["paths"]["analystConfig"]))
    except ValueError as e:
        raise ValueError(str(e) if str(e).startswith(where) else f"{where}: {e}") from None
    cls(r, a)  # the strategy's own build-time checks (simple: the design's fixed settings)
    return r, a


def plans(cfg: dict, accepted: risk_api.Accepted) -> list[Plan]:
    """The live strategy, then each paper strategy, as the accepted account names them. ValueError naming the entry for an unknown
    strategy, a pin its version does not match (both named), or a values file that does not fit (strategy_configs)."""
    out = []
    refs = [("live", accepted.account.live, record.LIVE)]
    refs += [(f"paper[{i}]", ref, f"{PAPER}-{ref.strategy}") for i, ref in enumerate(accepted.account.paper)]
    for where, ref, portfolio in refs:
        cls = analyst_common.pinned_class(ref, where)
        if not (isinstance(cls, type) and issubclass(cls, LiveRules)):
            raise ValueError(f"account.json {where}.strategy: {ref.strategy} is not a live_rules strategy (a LiveRules subclass); the "
                             "live stage runs live_rules' decide, so only such a strategy can run live or on paper")
        r, a = strategy_configs(cfg, cls, copy.deepcopy(dict(accepted.values[ref.values])), f"{ref.values} ({where})")
        out.append(Plan(portfolio, ref, cls, r, a, where))
    return out


def check_since(strategies: list[Plan], asof: str) -> None:
    """A `since` after the run day is refused (ValueError naming both): since is the day the strategy starts, set by hand when it
    does, so a later one is a mistake to fix before anything is recorded."""
    for plan in strategies:
        if plan.ref.since is not None and plan.ref.since > asof:
            raise ValueError(f"account.json {plan.where}.since {plan.ref.since} is after the run day {asof}: set since to the day "
                             f"{plan.ref.strategy} starts (on or before the run day) and accept")


# --- one portfolio's day -----------------------------------------------------------------------------------------
@dataclass
class Day:
    """What one portfolio produced: decide's output, the review, the schema-2 signal and the account it ran on."""

    plan: Plan
    pf: Account
    out: dict
    review: risk_api.Review
    signal: dict
    rebalance: bool  # the day published a buy list (it had targets): the record's routing reads it (portfolio.core.routing)


def charges_cfg(cfg: dict) -> dict:
    """The cost model the review prices orders with: NSE delivery from analyst.json's costs block (the strategy's own model)."""
    return {"costsFile": cfg["paths"]["analystConfig"], "segmentCosts": None}


def same_nav(portfolio: str, facts: risk_api.Facts, row: dict) -> None:
    """The record's Valued row (decide's NAV row) and the review's facts.nav are one figure: ValueError naming both otherwise, so
    the drawdown cap never runs on another NAV than the one recorded."""
    if abs(facts.nav - row["nav"]) > NAV_TOLERANCE_INR or abs(facts.twr[-1][1] - row["twr_index"]) > 1e-9 * max(1.0, abs(row["twr_index"])):
        raise ValueError(f"{portfolio}: two NAV figures for {facts.asof}: the strategy's {row['nav']} (index {row['twr_index']}) and the "
                         f"record's {facts.nav} (index {facts.twr[-1][1]}); nothing recorded")


def run_day(cfg: dict, md: MarketData, plan: Plan, ctx: Context, pf: Account, flows, bench: float, regimes: tuple, run_id: str,
            untracked: list[str], accepted: risk_api.Accepted) -> Day:
    """One portfolio's session: facts with the day's stops, decide with View.limits() on them, the review on the same facts and
    the schema-2 signal."""
    st = load_state(pf.state)
    held, _ = exits.holdings(ctx, pf, st)
    selected = {x["ticker"] for b in (ctx.targets or {"buckets": {}})["buckets"].values() for x in b["selected"] + b.get("reserve", [])}
    account = accepted.account
    stops = raw_stops(held)
    facts = risk_api.facts_for(plan.portfolio, ctx.asof, stops, account=account, candidates=sorted(selected),
                               bucket_rules=bucket_rules(cfg), charges_cfg=charges_cfg(cfg), md=md)
    session_caps = risk_api.caps(account, facts)  # the drawdown replay once, for both limits and the review
    ctx.limits = functools.cache(lambda: risk_api.limits(account, facts, session_caps))  # View.limits(): the room on the review's facts
    out = decide(ctx, pf, st, pf.navs, flows, bench, regimes, run_id, untracked)
    same_nav(plan.portfolio, facts, out["nav_row"])
    proposal = [risk_api.ProposedOrder(a["ticker"], a["side"], int(a["qty"]), a["reason"], a["priority"], buy_stop(a, out["stops"]))
                for a in out["signal"]["actions"]]
    review = risk_api.review(account, proposal, facts, session_caps)
    sig = live_signal.reviewed(out["signal"], review, account, facts, analyst_common.account_of(accepted))
    if differ := stops_differ(stops, out["stops"]):
        ctx.log.warning("%s: decide's stops differ from the stops the review's facts used for %s", plan.portfolio, ", ".join(differ))
        sig["warnings"].append("STOPS_DIFFER:" + ",".join(differ))
    out["nav_row"] |= {"rung": review.limits.drawdown.rung}
    return Day(plan, pf, out, review, sig, ctx.targets is not None)


def stops_differ(used: dict[str, float], decided: dict[str, float]) -> list[str]:
    """The tickers whose stop decide reports differs from the one the review's facts (heat) used: either has none, or the two
    are not the same price."""
    return sorted(t for t in set(used) | set(decided)
                  if t not in used or t not in decided or not math.isclose(used[t], decided[t], rel_tol=1e-9, abs_tol=1e-6))


def context(plan: Plan, md: MarketData, cal: Calendar, log: logging.Logger, asof: str, buckets_of: dict, surv: dict,
            rebalance: bool, targets: dict | None, last_good: str | None) -> Context:
    return Context(plan.risk, asof, cal, md, log, buckets_of, last_good=last_good, rebalance=rebalance, targets=targets, surv=surv,
                   reader=market.history, limits=_limits_unset)


def _limits_unset():  # noqa: ANN202 - never returns
    """The shared context's limits until run_day sets the portfolio's own (each portfolio has its own facts)."""
    raise RuntimeError("the risk manager's limits are set per portfolio by run_day")


def regime_now(cfg: dict, asof: str, T: dict | None) -> tuple[dict, list[str]]:
    """({raw, active}, last Analyst active regimes oldest first) from regime_history.csv; the target file wins for its day."""
    path = Path(cfg["paths"]["analyst"]) / "regime" / "regime_history.csv"
    h = pd.read_csv(path, dtype=str) if path.exists() else pd.DataFrame(columns=["date", "raw_regime", "active_regime"])
    return regime_of(h, asof, T)


def regime_of(h: pd.DataFrame, asof: str, T: dict | None) -> tuple[dict, list[str]]:
    h = h[h.date <= asof]
    cur = {"raw": h.raw_regime.iloc[-1], "active": h.active_regime.iloc[-1]} if len(h) else {"raw": "Unknown", "active": "Unknown"}
    if T:
        cur = {"raw": T["regime"]["raw"], "active": T["regime"]["active"]}
    return cur, list(h.active_regime)


def commit(pf: Account, out: dict, sig: dict, now: datetime) -> Path:
    """State, then the signal file last (its presence marks the run as done); the NAV row is the record's Valued event."""
    save_state(pf.state, out["state"])
    path = pf.signals / f"signals_{sig['asOf']}.json"
    if path.exists():
        path.replace(path.with_name(f"{path.stem}.superseded_{now.strftime('%H%M%S')}.json"))
    write_json(path, sig)
    return path


def record_day(cfg: dict, day: Day, rec_id: str, now: datetime) -> None:
    """The day's Intents and Valued row in the portfolio's record, then the review in risk.sqlite (both under rec_id, unique to
    this run, so a forced rerun is a run of its own)."""
    sig = day.signal
    closes = {p["ticker"]: p["closeInr"] for p in sig["positions"]}
    with record.open_record(day.plan.portfolio, readonly=False) as writer:
        record.record_signal(writer, sig["asOf"], sig, day.out["nav_row"], closes, rec_id, shadow.carry_over_days(cfg),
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
    """Record the accepted strategy (and its version) of plan's portfolio when the record's current go-live entry is another one
    (Portfolio.go_live; ADR portfolio-0013), on the day go_live_day picks. The digest lines it adds (none when nothing changed)."""
    with record.open_record(plan.portfolio, readonly=False) as writer:
        day, note = go_live_day(writer.live_strategy(), plan.ref.strategy, plan.cls.version, plan.ref.since, asof)
        if day is None:
            return []
        stamp = now.isoformat(timespec="seconds")
        run = RunRecord(f"{rec_id}-golive-{plan.portfolio}", "golive", stamp, stamp, "ok",
                        {"strategy": plan.ref.strategy, "version": plan.cls.version, "since": day})
        done = writer.go_live(plan.ref.strategy, plan.cls.version, day, run)
    name = "Go-live" if plan.portfolio == record.LIVE else f"Paper {plan.ref.strategy} go-live"
    if not done:  # the same strategy, version and day is in the record already (it went live and was replaced on this day)
        log.warning("%s of %s %s on %s not recorded: that entry is in the record already", name, plan.ref.strategy, plan.cls.version, day)
        return [f"{name} NOT recorded: {plan.ref.strategy} {plan.cls.version} from {day} is in the record already; the next run "
                "day records it"]
    lines = [f"{name} recorded: {plan.ref.strategy} {plan.cls.version} from {day}"]
    if note:
        log.warning("%s: %s", name, note)
        lines.append(f"{name}: {note}")
    return lines


# --- paper strategies --------------------------------------------------------------------------------------------
def paper_root(cfg: dict, plan: Plan) -> Path:
    return risk_dir(cfg) / PAPER / plan.ref.strategy


def open_paper(plan: Plan, asof: str) -> bool:
    """Open the paper portfolio with its startCapitalInr (an OPEN cash flow) when the record holds none yet; whether it did."""
    with record.open_record(plan.portfolio, readonly=False) as rec:
        if shadow.start_day_of(rec) is not None:
            return False
        events = [Event(plan.portfolio, "strategy", asof, "CashFlow", "OPEN",
                        {"type": "OPENING", "amount": round(float(plan.ref.start_capital_inr), 2)}, "MANUAL")]
        rec.record(events, RunRecord(f"{plan.portfolio}-start-{asof}-{uuid.uuid4().hex[:6]}", plan.portfolio, asof, asof, "ok",
                                     {"day": asof, "start": True}))
    return True


def paper_targets(cfg: dict, plan: Plan, md: MarketData, cal: Calendar, log: logging.Logger, asof_d: date, now: datetime
                  ) -> tuple[dict | None, tuple[dict, list[str]], bool]:
    """(targets or None, regimes, rebalance) of a paper strategy on asof, from its own settings: the regime history of its
    regime block and, on its rebalance days, the Analyst's build_targets with its selection (no holdings delta)."""
    a, asof = plan.analyst, iso(asof_d)
    close = analyst_regime.index_close(md, a)
    history = analyst_regime.regime_history(close, a["regime"]["persistenceWeeks"], analyst_regime.windows_of(a), **analyst_regime.shape_of(a))
    rebalance = cal.live_rebalance_date(asof_d) == asof_d and cal.scheduled(asof_d, a["rebalance"]["schedule"])
    T = None
    if rebalance and asof in set(history.date):
        row = history[history.date == asof].iloc[0]
        T = analyst_signals.build_targets(a, md, cal, log, Report(PAPER), asof, row, now, None)
    return T, regime_of(history, asof, T), rebalance


def run_paper(cfg: dict, plan: Plan, md: MarketData, cal: Calendar, asof_d: date, now: datetime, log: logging.Logger, live: Context,
              bench: float, rec_id: str, run_id: str, accepted: risk_api.Accepted) -> tuple[Day, list[str]]:
    """A paper strategy's day on its own record portfolio (live: the live run's Context, for the day's buckets, lists and last good
    run) and its go-live lines (its own go-live dates, as the live portfolio's)."""
    asof = iso(asof_d)
    started = open_paper(plan, asof)
    lines = go_live(plan, asof, rec_id, now, log)
    T, regimes, rebalance = paper_targets(cfg, plan, md, cal, log, asof_d, now)
    ctx = context(plan, md, cal, log, asof, live.buckets_of, live.surv, rebalance, T, live.last_good)
    folder = paper_root(cfg, plan)
    pf = shadow.apply(ctx, rec_id, name=plan.portfolio, folder=folder, carry=shadow.carry_over_days(cfg))
    with record.open_record(plan.portfolio) as rec:
        flows = record.flows(rec.book(upto=asof))
    day = run_day(cfg, md, plan, ctx, pf, flows, bench, regimes, run_id, [], accepted)
    if started:
        day.signal["warnings"].append(f"PAPER_STARTED:{plan.ref.start_capital_inr:.0f}")
    return day, lines


# --- housekeeping ------------------------------------------------------------------------------------------------
def housekeeping(cfg: dict, asof: str, today: date) -> None:
    """Backup state/, nav/, shadow/ and paper/; purge old backups and signal files."""
    risk = risk_dir(cfg)
    for name in ("state", "nav", "shadow", PAPER):
        if (risk / name).exists():
            shutil.copytree(risk / name, risk / "backup" / iso(today) / name, dirs_exist_ok=True)

    def purge(files, cutoff: str) -> None:
        for f in files:
            m = DATE.search(f.name)
            if m and m.group(1) < cutoff:
                shutil.rmtree(f, ignore_errors=True) if f.is_dir() else f.unlink(missing_ok=True)

    purge((risk / "backup").glob("*"), iso(today - timedelta(days=30)))
    cutoff = iso(date.fromisoformat(asof) - timedelta(weeks=cfg["signals"]["retentionWeeks"]))
    for folder in (risk / "signals", shadow.root(cfg) / "signals", *(risk / PAPER).glob("*/signals")):
        purge(folder.glob("signals_*.json"), cutoff)


# --- stage -------------------------------------------------------------------------------------------------------
def stale_state(cfg: dict, live) -> list[Path]:
    """The risk history left from before the portfolio record (design §10: the record starts fresh): while the record holds no
    NAV row, an old ladder state would continue on a NAV index that restarts at 1.0; while it holds no shadow, so would an old
    shadow ladder state. The run refuses and names them."""
    states = [risk_dir(cfg) / "state" / "ladder_state.json"] if not live.book().valuations else []
    if cfg["shadow"]["enabled"] and shadow.start_day() is None:
        states.append(shadow.root(cfg) / "state" / "ladder_state.json")
    return [p for p in states if p.exists()]


def check_config(cfg: dict, now: datetime) -> None:
    """`--check`: the accepted account (pin, sha and values, as the run checks them) and the portfolio's cash-flow file read as its
    sync reads it."""
    plans(cfg, risk_api.accepted())
    check_cash_flows(iso(now.date()))


def run(cfg: dict, now: datetime, log: logging.Logger, report: Report, args, md: MarketData | None = None) -> None:
    md = md or market.open_market()
    with market.busy_as(Gate):  # before the calendar the day isn't known: a store the update holds is a plain retry
        cal = market.calendar(md)
    asof_d = cal.last_final_session(now, SESSION_FINAL)
    asof = iso(asof_d)
    report.keep = ("lastGoodAsOf",)
    report.block["asOf"] = asof
    try:  # before the done-day check below: an account changed since it was accepted always stops with the mail line
        accepted = risk_api.accepted()
    except Refused as e:  # NotAccepted is one; so is a RISK_HOME that is unset or not allowed
        report.lines.append(f"{NOT_ACCEPTED}: {e}")
        report.error = f"{NOT_ACCEPTED}: no signals for {asof}"
        return
    strategies = plans(cfg, accepted)
    check_since(strategies, asof)
    old = read_json_or_none(risk_dir(cfg) / "signals" / f"signals_{asof}.json")
    if old and old.get("status") == "ok" and not args.force:
        log.info("signals_%s.json already exists; no new bar", asof)
        report.quiet = True
        return
    report.block["account"] = {"version": accepted.version_no, "sha256": accepted.sha256}
    try:
        with market.busy_as(Gate), md.reading():  # one connection and one snapshot for the whole run; the update waits the seconds it takes
            run_on(cfg, md, cal, asof_d, now, log, report, accepted, strategies)
    except Gate as g:  # the store held at the snapshot's start (run_on settles its own gates): the final attempt's rule all the same
        if not final_attempt(cfg, now, asof_d):
            raise
        report.error = f"no signals for {asof}: {g}"


def run_on(cfg: dict, md: MarketData, cal: Calendar, asof_d: date, now: datetime, log: logging.Logger, report: Report,
           accepted: risk_api.Accepted, strategies: list[Plan]) -> None:
    """The run for asof_d inside one snapshot of the store."""
    live = record.open_record(record.LIVE) if record.has_record() else None
    try:
        _run_with(cfg, md, cal, asof_d, now, log, report, live, accepted, strategies)
    finally:
        if live is not None:
            live.close()


def _run_with(cfg: dict, md: MarketData, cal: Calendar, asof_d: date, now: datetime, log: logging.Logger, report: Report, live,
              accepted: risk_api.Accepted, strategies: list[Plan]) -> None:
    asof, risk = iso(asof_d), risk_dir(cfg)
    lead, papers = strategies[0], strategies[1:]
    status = read_json_or_none(risk / "risk_status.json") or {}
    rebalance = cal.live_rebalance_date(asof_d) == asof_d and cal.scheduled(asof_d, lead.analyst["rebalance"]["schedule"])
    ctx = context(lead, md, cal, log, asof, {}, None, rebalance, None, (status.get("run") or {}).get("lastGoodAsOf"))
    ctx.record = live
    try:
        T, notes = check_gate(cfg, md, cal, asof, now, ctx)
        if stale := stale_state(cfg, live):
            raise ValueError("the risk history from before the portfolio record must go before the first run on it (the record starts "
                             "fresh): " + ", ".join(str(p) for p in stale) + f"; move them and the state folders {risk / 'state'} and "
                             f"{shadow.root(cfg) / 'state'} out of the risk folder")
        ctx.targets, ctx.buckets_of, ctx.surv = T, bucket_symbols(md, cfg, asof), surveillance.load(md, cfg, cal, asof)
        live_book = live.book(upto=asof)  # a rerun of an earlier day sees nothing the sync recorded for later days
        book = record.book_frame(live_book)
        needed = set(book.ticker) | {x["ticker"] for b in (T or {"buckets": {}})["buckets"].values() for x in b["selected"]}
        missing = [t for t in needed if ctx.hist(t).empty or ctx.hist(t).Date.iloc[-1] != asof]
        if needed and len(missing) / len(needed) > cfg["gate"]["maxMissingShare"]:
            raise Gate(f"{len(missing)} of {len(needed)} tickers have no row for {asof}")
    except Gate as g:
        if not final_attempt(cfg, now, asof_d):
            raise
        report.error = f"no signals for {asof}: {g}"
        return
    if T is not None and (line := targets_account_line(T, accepted, asof)):
        ctx.warn(OLDER_TARGETS)
        notes.append(line)
    flows = record.flows(live_book)
    actual = Account("actual", risk / "state", record.nav_history(live_book), risk / "signals", book, live_book.cash)
    regimes = regime_now(cfg, asof, T)
    bench = index_close(md, cfg, asof)
    run_id = f"risk-{now.isoformat(timespec='seconds')}"
    rec_id = f"{run_id}-{uuid.uuid4().hex[:6]}"  # the record's run: a forced rerun in the same second is its own
    outside = record.own_tickers(live_book)

    day = run_day(cfg, md, lead, ctx, actual, flows, bench, regimes, run_id, outside, accepted)
    lines = list(notes)
    if ctx.surv["status"] != "ok" and ctx.surv["gaps"]:
        lines.append(f"Surveillance gaps: NSE no longer serves the lists of {', '.join(ctx.surv['gaps'])}; the last known lists stay in use")
    shadow_day = None
    if cfg["shadow"]["enabled"]:  # the shadow follows the live strategy on its own simulated book, under the same review
        shadow_warn, ctx.warnings = ctx.warnings, []
        if shadow.start_day() is None:
            shadow.seed(cfg, actual, asof)
        spf = shadow.apply(ctx, rec_id, folder=shadow.root(cfg), carry=shadow.carry_over_days(cfg))
        shadow_day = run_day(cfg, md, Plan(record.SHADOW, lead.ref, lead.cls, lead.risk, lead.analyst), ctx, spf, None, bench, regimes,
                             run_id, outside, accepted)
        lines += [f"Shadow warning: {w}" for w in ctx.warnings] + [f"Shadow: {len(shadow_day.signal['actions'])} signals"]
        ctx.warnings = shadow_warn
    lines += go_live(lead, asof, rec_id, now, log)
    record_day(cfg, day, rec_id, now)
    if shadow_day:
        record_day(cfg, shadow_day, f"{rec_id}-signal", now)
        commit(shadow_day.pf, shadow_day.out, shadow_day.signal, now)
    sig = day.signal
    path = commit(actual, day.out, sig, now)  # the live run is done here: the paper strategies below never stop it
    report.block.update(lastGoodAsOf=asof, signals=len(sig["actions"]), weekly=bool(T), signalsFile=f"signals/{path.name}",
                        riskSells=len(sig["riskSells"]))
    for plan in papers:
        try:
            pday, glines = run_paper(cfg, plan, md, cal, asof_d, now, log, ctx, bench, rec_id, run_id, accepted)
            record_day(cfg, pday, f"{rec_id}-signal", now)  # its fills' run row is rec_id's (shadow.apply)
            commit(pday.pf, pday.out, pday.signal, now)
            lines += glines + paper_lines(plan, pday.signal)
        except Exception as e:  # any failure of one paper strategy: reported, and the next one runs
            log.warning("paper %s failed (%s)", plan.ref.strategy, type(e).__name__, exc_info=True)
            report.partial = True
            lines.append(f"Paper {plan.ref.strategy}: FAILED ({paper_error(e)}); the live signals are written")
    try:
        housekeeping(cfg, asof, now.date())
    except OSError as e:
        log.warning("housekeeping failed: %r", e)
        lines.append("Backup/purge failed; see the log")
    report.lines += digest(sig, lines)


def paper_error(e: Exception) -> str:
    """The error type, with the message of the app's own errors (a gate, a refusal, a bad value or file); any other error by its
    type alone (its text may hold anything), the log has the traceback."""
    if isinstance(e, Gate | ValueError | OSError | Refused):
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


def paper_lines(plan: Plan, sig: dict) -> list[str]:
    counts = Counter(v["status"] for v in sig["verdicts"])
    return [f"Paper {plan.ref.strategy} {plan.cls.version}: NAV Rs {sig['nav']['navInr']:,.0f}, {len(sig['actions'])} signals"
            + (" (" + ", ".join(f"{k} {v}" for k, v in sorted(counts.items())) + ")" if counts else "")]


def digest(sig: dict, notes: list[str]) -> list[str]:
    n, ex = sig["nav"], sig["exposure"]
    reasons = Counter(a["reason"] for a in sig["actions"])
    lines = [
        f"Gate: passed. asOf {sig['asOf']}, execution {sig['executionDate']} at the open",
        f"NAV Rs {n['navInr']:,.0f} (cash {n['cashInr']:,.0f}); drawdown {n['drawdownPct']:.1%} from the peak index {n['peakIndex']:.4f}",
        f"Exposure cap: regime {ex['regimeCap']:.0%}, final {ex['finalCap']:.0%}",
        *review_lines(sig),
        "Signals: " + (", ".join(f"{k} {v}" for k, v in sorted(reasons.items())) or "none"),
    ]
    if sig["blocked"]:
        lines.append("Blocked: " + ", ".join(f"{b['ticker']} {b['intent']} {b['reason']}" for b in sig["blocked"]))
    if sig["holds"]:
        lines.append("Deferred drops: " + ", ".join(f"{h['ticker']} until {h['release']}" for h in sig["holds"]))
    if sig["surveillance"]["status"] != "ok":
        lines.append(f"Surveillance list {sig['surveillance']['status']}: new buys blocked (NO_SURVEILLANCE_DATA)")
    if sig["warnings"]:
        lines.append("Warnings: " + ", ".join(sig["warnings"]))
    return lines + notes


if __name__ == "__main__":
    run_stage("run", run, check_config=check_config)
