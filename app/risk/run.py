"""Run: gate, NAV, Risk Monitor, Sizer (rebalance days), signal file, shadow portfolio update, housekeeping."""

import json
import logging
import re
import shutil
import uuid
from collections import Counter
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pandas as pd

from app.analyst import costs
from app.cli import Gate
from app.risk import ladder, monitor, nav, shadow, sizer, surveillance
from app.risk.common import (
    RETRY_MINUTES,
    SESSION_FINAL,
    WEEKDAYS,
    Account,
    Context,
    Report,
    add_trading_days,
    load_state,
    read_json_or_none,
    risk_dir,
    run_stage,
    save_state,
    trading_days_between,
    write_json,
)
from app.shared import market, record
from app.shared.clock import IST, iso
from app.shared.market import Calendar, MarketData
from portfolio.api import check_cash_flows
from portfolio.core.valuation import flow_between

SCHEMA_VERSION = 1
DATE = re.compile(r"(\d{4}-\d{2}-\d{2})")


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


def bucket_symbols(md: MarketData, cfg: dict, asof: str) -> dict:
    """bucket -> symbols of the live cap buckets on asof (the newest market-cap snapshot on or before it; the rules are the metadata
    config's filter block, read here rather than kept in cfg, so the config the backtest and HPO key their tries on stays as it was)."""
    rules = json.loads(Path(cfg["paths"]["metadataConfig"]).read_text(encoding="utf-8"))["filter"]
    found = market.bucket_symbols(md, rules, asof)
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


# --- one portfolio -----------------------------------------------------------------------------------------------
def regime_now(cfg: dict, asof: str, T: dict | None) -> tuple[dict, list[str]]:
    """({raw, active}, last Analyst active regimes oldest first) from regime_history.csv; the target file wins for its day."""
    path = Path(cfg["paths"]["analyst"]) / "regime" / "regime_history.csv"
    h = pd.read_csv(path, dtype=str) if path.exists() else pd.DataFrame(columns=["date", "raw_regime", "active_regime"])
    h = h[h.date <= asof]
    cur = {"raw": h.raw_regime.iloc[-1], "active": h.active_regime.iloc[-1]} if len(h) else {"raw": "Unknown", "active": "Unknown"}
    if T:
        cur = {"raw": T["regime"]["raw"], "active": T["regime"]["active"]}
    return cur, list(h.active_regime)


def adv_cap_qty(ctx: Context, p: dict) -> float:
    df = ctx.hist(p["ticker"])
    adv = float((df.Close * df.Volume).tail(ctx.cfg["liquidity"]["advDays"]).median())
    return ctx.cfg["liquidity"]["maxParticipationPct"][p["bucket"]] * adv


def decide(ctx: Context, pf: Account, st: dict, navs: pd.DataFrame, flows: list[tuple[str, float]] | None, bench: float, regimes: tuple,
           run_id: str, untracked: list[str]) -> dict:
    """Everything one portfolio produces for asOf, without reading or writing its files: {signal, nav_row, state, stops}; stops is
    each held ticker's stop in raw price (close x AdjClose stop / AdjClose), for those that have one.

    st is the portfolio's state (load_state), navs its NAV history (the record's, pf.navs), flows its external cash flows (day, signed
    amount), untracked Deba's own holdings (the record's own part: shown, never sized or sold).
    """
    cfg, asof, T = ctx.cfg, ctx.asof, ctx.targets
    prior = navs[navs.date < asof]
    prev = prior.iloc[-1] if len(prior) else None
    held, positions = monitor.holdings(ctx, pf, st)
    by = {p["ticker"]: p for p in held}
    flow = flow_between(flows, prev.date, asof) if flows is not None and prev is not None else 0.0
    row, jump = nav.nav_row(asof, float(sum(p["value"] for p in held)), pf.cash, flow, prev)
    if jump:
        ctx.warn("NAV_JUMP")
    value, twr = row["nav"], row["twr_index"]
    cur, history_regimes = regimes
    ls = st["ladder"] or ladder.new_state(asof, twr)
    ls, lad = ladder.step(ls, twr, asof, cfg, ctx.rebalance, history_regimes[-cfg["ladder"]["reRisk"]["consecutiveWeeks"]:], list(prior.twr_index))
    caps = ladder.caps(cfg, cur["active"], lad["rung"])
    detail = ({"drawdownPct": lad["drawdownPct"], "rung": lad["rung"], "finalCap": caps["finalCap"]} if caps["reason"] == "LADDER"
              else {"regime": cur["active"], "finalCap": caps["finalCap"]})

    cands = monitor.new_cands()
    monitor.exits(ctx, held, caps, value, cands, detail)
    tgts, topups, holds = [], {}, []
    if T:
        ctx.targets = T = sizer.keep_held(T, {p["ticker"] for p in held})
        tgts = sizer.targets(ctx, value, caps)
        holds, deferred, topups = sizer.plan_sells(ctx, held, st, cands, tgts, value)
    else:
        holds, deferred = monitor.deferrals(ctx, held, st, cands, None)
    sells = monitor.resolve(cands, by)
    buys, blocked, fin = sizer.buys(ctx, held, sells, st["cooldown"], tgts, topups, value, pf.cash, caps)

    c, actions = cfg["costs"], []
    for t, s in sells.items():
        p = by[t]
        n = s["qty"] * p["close"]
        if n > adv_cap_qty(ctx, p) > 0:
            ctx.warn(f"LIQUIDITY:{t}")
        actions.append({"ticker": t, "bucket": p["bucket"], "side": "SELL", "kind": s["kind"], "qty": s["qty"], "refPriceInr": round(p["close"], 2),
                        "notionalInr": round(n, 2), "reason": s["reason"], "estChargesInr": round(costs.sell_charges(c, n), 2),
                        "priority": s["priority"], "detail": s["detail"]})
    actions = sorted(actions, key=lambda a: (a["priority"], a["ticker"])) + buys

    cool = st["cooldown"][~st["cooldown"].ticker.isin([a["ticker"] for a in buys if a["kind"] == "ENTRY"])]
    cool = cool[cool.trigger_date >= iso(date.fromisoformat(asof) - timedelta(weeks=52))]
    new = [{"ticker": a["ticker"], "trigger_date": asof,
            "release_after": iso(add_trading_days(ctx.cal, date.fromisoformat(asof), cfg["cooldown"]["stopTradingDays"]))}
           for a in actions if a["reason"] == "STOP" and a["ticker"] not in set(cool.ticker)]
    cool = pd.concat([cool, pd.DataFrame(new, columns=cool.columns).astype(str)], ignore_index=True) if new else cool

    row |= {"bench_close": bench, "active_regime": cur["active"], "rung": lad["rung"]}
    surv = ctx.surv
    signal = {
        "schemaVersion": SCHEMA_VERSION, "runId": run_id, "generatedAt": datetime.now(IST).isoformat(timespec="seconds"), "status": "ok",
        "asOf": asof, "executionDate": iso(ctx.cal.execution_date(date.fromisoformat(asof))), "executionAt": "open",
        "weekly": {"included": bool(T), "targetsFile": f"targets_{asof}.json" if T else None, **({"rebalanceDate": asof} if T else {})},
        "regime": cur,
        "nav": {"navInr": value, "cashInr": row["cash"], "positionsValueInr": row["positions_value"],
                "investedPct": round(row["positions_value"] / value, 4) if value else 0.0, "twrIndex": twr,
                "peakIndex": ls["peakIndex"], "drawdownPct": lad["drawdownPct"]},
        "ladder": {k: lad[k] for k in ("rung", "maxInvestedPct", "reRiskEligible", "flatLocked")},
        "exposure": {"regimeCap": caps["regimeCap"], "ladderCap": caps["ladderCap"], "finalCap": caps["finalCap"],
                     "heatPct": round(fin["heatPct"], 4), "heatCapPct": cfg["heat"]["capPct"]},
        "surveillance": {"status": surv["status"], "asOf": surv["asOf"]},
        "actions": actions, "holds": holds, "blocked": blocked,
        "positions": [{"ticker": p["ticker"], "bucket": p["bucket"], "qty": p["qty"], "avgCostInr": round(p["avg"], 2), "closeInr": round(p["close"], 2),
                       "stopPrice": round(p["stop"], 2) if p["stop"] is not None else None,
                       "stopDistancePct": round((p["adj"] - p["stop"]) / p["adj"], 4) if p["stop"] is not None else None,
                       "highWaterMark": round(p["hwm"], 2) if p["hwm"] is not None else None, "trackStart": p["track_start"]} for p in held],
        "untracked": untracked,
        "warnings": list(ctx.warnings),
    }
    stops = {p["ticker"]: p["close"] * p["stop"] / p["adj"] for p in held if p["stop"] is not None and p["adj"] > 0}  # raw price
    return {"signal": signal, "nav_row": row, "state": {"positions": positions, "cooldown": cool, "deferred": deferred, "ladder": ls},
            "stops": stops}


def commit(pf: Account, out: dict, now: datetime) -> Path:
    """State, then the signal file last (its presence marks the run as done); the NAV row is the record's Valued event."""
    save_state(pf.state, out["state"])
    path = pf.signals / f"signals_{out['signal']['asOf']}.json"
    if path.exists():
        path.replace(path.with_name(f"{path.stem}.superseded_{now.strftime('%H%M%S')}.json"))
    write_json(path, out["signal"])
    return path


def housekeeping(cfg: dict, asof: str, today: date) -> None:
    """Backup state/, nav/, shadow/; purge old backups and signal files."""
    risk = risk_dir(cfg)
    for name in ("state", "nav", "shadow"):
        if (risk / name).exists():
            shutil.copytree(risk / name, risk / "backup" / iso(today) / name, dirs_exist_ok=True)

    def purge(files, cutoff: str) -> None:
        for f in files:
            m = DATE.search(f.name)
            if m and m.group(1) < cutoff:
                shutil.rmtree(f, ignore_errors=True) if f.is_dir() else f.unlink(missing_ok=True)

    purge((risk / "backup").glob("*"), iso(today - timedelta(days=30)))
    cutoff = iso(date.fromisoformat(asof) - timedelta(weeks=cfg["signals"]["retentionWeeks"]))
    for folder in (risk / "signals", shadow.root(cfg) / "signals"):
        purge(folder.glob("signals_*.json"), cutoff)


# --- stage -------------------------------------------------------------------------------------------------------
def stale_state(cfg: dict, live) -> list[Path]:
    """The risk history left from before the portfolio record (design §10: the record starts fresh): while the record holds no
    NAV row, an old ladder state (its peak, rung or flat lock) would continue on a NAV index that restarts at 1.0; while it holds
    no shadow, an old shadow ladder state would continue on an empty shadow. The run refuses and names them. (The NAV history
    is the record's own, so an old nav_actual.csv or nav_shadow.csv is no longer read.)"""
    states = [risk_dir(cfg) / "state" / "ladder_state.json"] if not live.book().valuations else []
    if cfg["shadow"]["enabled"] and shadow.start_day() is None:
        states.append(shadow.root(cfg) / "state" / "ladder_state.json")
    return [p for p in states if p.exists()]


def check_config(cfg: dict, now: datetime) -> None:
    """`--check`: the portfolio's cash-flow file read as its sync reads it."""
    check_cash_flows(iso(now.date()))


def run(cfg: dict, now: datetime, log: logging.Logger, report: Report, args, md: MarketData | None = None) -> None:
    md = md or market.open_market()
    with market.busy_as(Gate):  # before the calendar the day isn't known: a store the update holds is a plain retry
        cal = market.calendar(md)
    asof_d = cal.last_final_session(now, SESSION_FINAL)
    asof = iso(asof_d)
    old = read_json_or_none(risk_dir(cfg) / "signals" / f"signals_{asof}.json")
    if old and old.get("status") == "ok" and not args.force:
        log.info("signals_%s.json already exists; no new bar", asof)
        report.quiet = True
        return
    report.keep = ("lastGoodAsOf",)
    report.block["asOf"] = asof
    try:
        with market.busy_as(Gate), md.reading():  # one connection and one snapshot for the whole run; the update waits the seconds it takes
            run_on(cfg, md, cal, asof_d, now, log, report)
    except Gate as g:  # the store held at the snapshot's start (run_on settles its own gates): the final attempt's rule all the same
        if not final_attempt(cfg, now, asof_d):
            raise
        report.error = f"no signals for {asof}: {g}"


def run_on(cfg: dict, md: MarketData, cal: Calendar, asof_d: date, now: datetime, log: logging.Logger, report: Report) -> None:
    """The run for asof_d inside one snapshot of the store: the gate (on the final attempt an unmet one fails the run), NAV, the
    Risk Monitor, the Sizer, the signal file, the shadow portfolio and housekeeping."""
    asof, risk = iso(asof_d), risk_dir(cfg)
    status = read_json_or_none(risk / "risk_status.json") or {}
    ctx = Context(cfg, asof, cal, md, log, {}, last_good=(status.get("run") or {}).get("lastGoodAsOf"),
                  rebalance=cal.live_rebalance_date(asof_d) == asof_d and cal.scheduled(asof_d, cfg["rebalanceSchedule"]), reader=market.history)
    live = record.open_record(record.LIVE) if record.has_record() else None
    ctx.record = live
    try:
        _run_with(cfg, md, cal, asof_d, now, log, report, ctx, live)
    finally:
        if live is not None:
            live.close()


def _run_with(cfg: dict, md: MarketData, cal: Calendar, asof_d: date, now: datetime, log: logging.Logger, report: Report, ctx: Context,
              live) -> None:
    asof, risk = iso(asof_d), risk_dir(cfg)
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
    flows = record.flows(live_book)
    actual = Account("actual", risk / "state", nav.nav_history(live_book), risk / "signals", book, live_book.cash)
    cur, regimes = regime_now(cfg, asof, T)
    bench = index_close(md, cfg, asof)
    run_id = f"risk-{now.isoformat(timespec='seconds')}"
    rec_id = f"{run_id}-{uuid.uuid4().hex[:6]}"  # the record's run: a forced rerun in the same second is its own

    outside = record.own_tickers(live_book)
    out = decide(ctx, actual, load_state(actual.state), actual.navs, flows, bench, (cur, regimes), run_id, outside)
    lines = list(notes)
    if ctx.surv["status"] != "ok" and ctx.surv["gaps"]:
        lines.append(f"Surveillance gaps: NSE no longer serves the lists of {', '.join(ctx.surv['gaps'])}; the last known lists stay in use")
    shadow_out = None
    if cfg["shadow"]["enabled"]:
        shadow_warn, ctx.warnings = ctx.warnings, []
        started, ladder = shadow.start_day(), out["state"]["ladder"]
        if started is None:
            if ladder["shadowStartDate"] is not None:
                raise ValueError(f"the risk state says the shadow started on {ladder['shadowStartDate']} but the portfolio record holds no "
                                 f"shadow (the record starts fresh): move the state folders {actual.state} and {shadow.root(cfg) / 'state'} "
                                 "out of the risk folder")
            shadow.seed(cfg, actual, asof)
            started = asof
        if ladder["shadowStartDate"] is None:  # a start whose run then failed keeps the record's day
            ladder["shadowStartDate"] = started
        spf = shadow.apply(ctx, rec_id)
        shadow_out = decide(ctx, spf, load_state(spf.state), spf.navs, None, bench, (cur, regimes), run_id, outside)
        lines += [f"Shadow warning: {w}" for w in ctx.warnings] + [
            f"Shadow: {len(shadow_out['signal']['actions'])} signals, rung {shadow_out['signal']['ladder']['rung']}"
        ]
        ctx.warnings = shadow_warn
    sig = out["signal"]
    closes = {p["ticker"]: p["closeInr"] for p in sig["positions"]}
    with record.open_record(record.LIVE, readonly=False) as writer:  # the day's orders and NAV row, before the files that mark the run done
        record.record_signal(writer, asof, sig, out["nav_row"], closes, rec_id, shadow.carry_over_days(cfg), now.isoformat(timespec="seconds"),
                             datetime.now(IST).isoformat(timespec="seconds"))
    if shadow_out:
        with record.open_record(record.SHADOW, readonly=False) as writer:
            record.record_signal(writer, asof, shadow_out["signal"], shadow_out["nav_row"],
                                 {p["ticker"]: p["closeInr"] for p in shadow_out["signal"]["positions"]}, f"{rec_id}-signal", shadow.carry_over_days(cfg),
                                 now.isoformat(timespec="seconds"), datetime.now(IST).isoformat(timespec="seconds"))
        commit(spf, shadow_out, now)
    path = commit(actual, out, now)
    report.block.update(lastGoodAsOf=asof, signals=len(sig["actions"]), weekly=bool(T), rung=sig["ladder"]["rung"], signalsFile=f"signals/{path.name}")
    try:
        housekeeping(cfg, asof, now.date())
    except OSError as e:
        log.warning("housekeeping failed: %r", e)
        lines.append("Backup/purge failed; see the log")
    report.lines += digest(sig, lines)


def digest(sig: dict, notes: list[str]) -> list[str]:
    n, lad, ex = sig["nav"], sig["ladder"], sig["exposure"]
    reasons = Counter(a["reason"] for a in sig["actions"])
    lines = [
        f"Gate: passed. asOf {sig['asOf']}, execution {sig['executionDate']} at the open",
        f"NAV Rs {n['navInr']:,.0f} (cash {n['cashInr']:,.0f}), drawdown {n['drawdownPct']:.1%}, ladder rung "
        f"{lad['rung']}{' FLAT-LOCKED' if lad['flatLocked'] else ''}",
        f"Exposure caps: regime {ex['regimeCap']:.0%}, ladder {ex['ladderCap']:.0%}, final {ex['finalCap']:.0%}; heat {ex['heatPct']:.1%} of "
        f"{ex['heatCapPct']:.0%}",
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
