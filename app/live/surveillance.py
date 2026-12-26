"""Surveillance: the NSE ASM / GSM / trade-for-trade / price-band lists as the market data store holds them (marketdata's daily update
fetches them; this stage no longer downloads). load() is what the Run reads; the stage reports the day's counts once the store has
the day's lists and no update is writing it, and is a gate (exit 3, retried) until then; so is a store the update holds (run_stage)."""

import logging
from datetime import datetime

import pandas as pd

from app.cli import Gate
from app.live.common import Report, risk_dir, run_stage
from app.shared import market
from app.shared.clock import iso
from app.shared.files import read_json_or_none
from app.shared.market import Calendar, MarketData


def counts(s: dict) -> dict:
    """How many names each list holds, for the stage's report."""
    return {"asm": len(s["asm"]["LT"]) + len(s["asm"]["ST"]), "gsm": len(s["gsm"]), "t2t": len(s["t2t"]), "bands": len(s["bandPct"])}

def lists(rows: pd.DataFrame, day: str) -> dict:
    """One day's stored rows (list, symbol, stage) as the rules read them: asm {LT: symbol -> stage, ST: {}} (the store keeps no ASM
    term, so every ASM name sits under LT), gsm symbol -> stage, t2t symbols, bandPct symbol -> band %."""
    on = {name: rows[rows.list == name] for name in ("ASM", "GSM", "T2T", "BAND")}
    return {"asOf": day, "asm": {"LT": dict(zip(on["ASM"].symbol, on["ASM"].stage.astype(int), strict=True)), "ST": {}},
            "gsm": dict(zip(on["GSM"].symbol, on["GSM"].stage.astype(int), strict=True)), "t2t": sorted(on["T2T"].symbol),
            "bandPct": dict(zip(on["BAND"].symbol, on["BAND"].stage.astype(float), strict=True))}  # fmt: skip


def load(md: MarketData, cfg: dict, cal: Calendar, asof: str) -> dict:
    """The newest stored lists on or before asof. entries: dated asof; exits: the lists when dated asof, else None (a strategy
    may read them for its own warnings: entry blocks and exits are the risk manager's, which judges the lists' age by account.json
    surveillance.maxListAgeDays); gaps: days on or before asof whose lists NSE no longer serves (the store keeps the last known lists,
    so those days count as stale)."""
    view = md.as_of(asof)
    gaps = sorted(g.split(" ", 1)[1] for g in view.status().gaps if g.startswith("surveillance ") and g.split(" ", 1)[1] <= asof)
    rows = view.surveillance()
    if rows.empty:
        return {"data": None, "status": "missing", "asOf": None, "entries": False, "exits": None, "gaps": gaps}
    day = rows.date.max()  # a stored day holds all four lists, so a list with older rows was empty that day
    data = lists(rows[rows.date == day], day)
    entries = day == asof
    return {"data": data, "status": "ok" if entries else "stale", "asOf": day, "entries": entries, "exits": data if entries else None,
            "gaps": gaps}


def run(cfg: dict, now: datetime, log: logging.Logger, report: Report, args, md: MarketData | None = None) -> None:
    asof = iso(now.date())
    md = md or market.open_market()
    if not market.calendar(md).is_trading_day(asof):
        log.info("%s is not a trading day; nothing to do", asof)
        report.quiet = True
        return
    done = (read_json_or_none(risk_dir(cfg) / "risk_status.json") or {}).get("surveillance") or {}
    if done.get("asOf") == asof and done.get("status") == "ok" and not args.force:
        log.info("the %s lists are already reported; nothing to do", asof)
        report.quiet = True
        return
    with market.busy_as(Gate), md.reading():  # the running check in the snapshot of the lists it guards
        if problems := market.running(md, now):
            raise Gate("; ".join(problems))
        s = load(md, cfg, market.calendar(md), asof)
    if not s["entries"]:
        gap = f"; NSE no longer serves {', '.join(s['gaps'])}" if s["gaps"] else ""
        raise Gate(f"the market data store has no surveillance lists for {asof} yet (newest {s['asOf']}){gap}")
    report.lines.append("Counts: " + ", ".join(f"{k} {v}" for k, v in counts(s["data"]).items()))
    report.block.update(asOf=asof)


if __name__ == "__main__":
    run_stage("surveillance", run)
