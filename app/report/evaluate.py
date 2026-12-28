"""Evaluate: verify the NAV rows Run wrote, append per-position rows, and on the stats day write statistics and the tax estimate.
Reporting only: it never changes signals or the state Run reads."""

import logging
from datetime import datetime

import pandas as pd

from app.adapters import market, record
from app.adapters.market import Calendar, MarketData
from app.cli import Gate
from app.core.clock import iso
from app.files import read_json_or_none, write_csv, write_json
from app.report import evaluator, tax
from app.services.common import SESSION_FINAL, WEEKDAYS, Report, risk_dir
from app.services.common import report_stage as run_stage
from app.services.run import DONE, final_attempt


def run(cfg: dict, now: datetime, log: logging.Logger, report: Report, args, md: MarketData | None = None) -> None:
    md = md or market.open_market()
    with market.busy_as(Gate):  # before the calendar the day isn't known: a store the update holds is a plain retry
        cal = market.calendar(md)
    asof_d = cal.last_final_session(now, SESSION_FINAL)
    asof, risk = iso(asof_d), risk_dir(cfg)
    status = read_json_or_none(risk / "risk_status.json") or {}
    done = status.get("evaluate") or {}
    if done.get("status") == "ok" and done.get("asOf") == asof and not args.force:
        log.info("evaluation for %s already done", asof)
        report.quiet = True
        return
    report.block["asOf"] = asof
    sig = read_json_or_none(risk / "signals" / f"signals_{asof}.json")
    try:
        if not sig or sig.get("status") not in DONE:  # a day whose strategy check failed is written too: its positions are valued
            raise Gate(f"Run has not written signals for {asof}")
    except Gate as g:
        if not final_attempt(cfg, now, asof_d):
            raise
        report.error = f"no NAV rows for {asof}: {g}"
        return
    rows = dict(zip(("actual", "shadow"), evaluator.nav_histories(), strict=True))
    missing = [n for n, df in rows.items() if (n == "actual" or cfg["shadow"]["enabled"]) and asof not in set(df.date)]
    if missing:
        report.error = f"NAV row for {asof} missing in: {', '.join(missing)}"
        return
    pos_file = risk / "nav" / "positions_daily.csv"
    old = evaluator.read_positions(pos_file)
    try:
        with market.busy_as(Gate), md.reading():  # the running check in the snapshot of the reads it guards
            if problems := market.running(md, now):  # the position rows read the store's prices: never mid-update
                raise Gate("; ".join(problems))
            new = evaluator.positions_rows(asof, sig["positions"], md, market.history)
    except Gate as g:
        if not final_attempt(cfg, now, asof_d):
            raise
        report.error = f"no position rows for {asof}: {g}"
        return
    positions = pd.concat([old[old.date != asof], pd.DataFrame(new, columns=evaluator.POSITION_COLS).astype(str)], ignore_index=True)
    write_csv(positions, pos_file)
    report.block.update(navRows=len(rows["actual"]))
    if failed := sig.get("strategyCheck"):
        report.lines.append(f"The live strategy's check failed on {asof} ({failed['check']}): no strategy orders that day")
    report.lines.append(f"NAV rows for {asof} present (actual {len(rows['actual'])}, shadow {len(rows['shadow'])}); {len(new)} position rows written")
    if WEEKDAYS[asof_d.weekday()] == cfg["evaluator"]["statsDay"]:
        weekly(cfg, cal, asof, sig, rows["actual"], positions, report)


def weekly(cfg: dict, cal: Calendar, asof: str, sig: dict, navs: pd.DataFrame, positions: pd.DataFrame, report: Report) -> None:
    risk = risk_dir(cfg)
    with record.open_record(record.LIVE) as live:  # the realised lot pieces and fills of the strategy part
        book = live.book(upto=asof)
        journal, fills, held = record.journal_frame(live, book), record.fills_frame(live, book, upto=asof), record.book_frame(book)
    stats = evaluator.build(cfg, cal, asof, journal, fills, positions)
    write_json(risk / "reports" / f"stats_{asof}.json", stats)
    report.block["statsFile"] = f"reports/stats_{asof}.json"
    inception = stats["windows"].get("inception", {})
    a = inception.get("actual", {})
    report.lines.append(f"Statistics: return {a.get('totalReturn')}, max drawdown {a.get('maxDrawdown')}, Sharpe {a.get('sharpe')}, "
                        f"alpha {a.get('alphaAnnual')}, tracking gap {inception.get('trackingGap')}")
    opened = dict(zip(held.ticker, held.entry_date, strict=True))
    book = [{"ticker": p["ticker"], "entry_date": opened.get(p["ticker"], "UNKNOWN"), "avg": p["avgCostInr"], "close": p["closeInr"]}
            for p in sig["positions"]]
    reports = tax.estimate(journal, cfg["tax"]["rates"], navs, book, asof, stt_pct=cfg["costs"]["sttPct"])
    for year, rep in reports.items():
        write_json(risk / "reports" / f"tax_{year}.json", rep)
    cur = reports[tax.fy(asof)]
    report.lines.append(f"Tax estimate {cur['fy']}: Rs {cur['estimatedTaxInr']:,.0f}; post-tax P/L Rs {cur['postTaxPlInr']:,.0f}")
    if cur["nearTwelveMonth"]:
        report.lines.append(
            "Near 12 months: " + ", ".join(f"{n['ticker']} ({n['daysToTwelveMonths']} days, {n['unrealisedGainPct']:.0%})" for n in cur["nearTwelveMonth"])
        )



if __name__ == "__main__":
    run_stage("evaluate", run)
