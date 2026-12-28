"""Evaluate: verify the NAV rows Run wrote, append per-position rows, and on the week's last session ask the Evaluator for the
statistics and the tax estimate and write them. Reporting only: it never changes signals or the state Run reads.

The Engine reads its own record, signal files and positions and the market data store's benchmark total return index, and hands
them to the Evaluator (evaluator.api), which works the figures out and writes nothing; the Engine writes stats_<asOf>.json and
tax_<fy>.json in ENGINE_HOME/reports. The weekly run is on the week's last trading session, by the market calendar (Deba, 28 Dec 2026:
a holiday on the Friday moves it to the Thursday)."""

import logging
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from app.adapters import market, record
from app.adapters.market import Calendar, MarketData
from app.cli import Gate
from app.core.clock import iso
from app.files import read_json_or_none, read_table, write_csv, write_json
from app.services.common import SESSION_FINAL, Report, risk_dir
from app.services.common import report_stage as run_stage
from app.services.run import DONE, final_attempt
from evaluator import api as evaluator

POSITION_COLS = ["date", "ticker", "qty", "close", "value", "day_pl", "day_return", "drawdown"]


def nav_histories() -> tuple[pd.DataFrame, pd.DataFrame]:
    """(actual, shadow) NAV histories from the portfolio record (the shadow's is empty while the record holds none)."""
    with record.open_record(record.LIVE) as live, record.open_record(record.SHADOW) as sh:
        return record.nav_history(live.book()), record.nav_history(sh.book())


def positions_rows(asof: str, held: list[dict], store, history) -> list[dict]:
    """positions_daily rows for the signal file's positions: value, day P/L, day return, drawdown from the high-water mark of raw closes."""
    rows = []
    for p in held:
        df = history(store, p["ticker"], p["trackStart"], asof)
        df = df[df.Date >= p["trackStart"]]
        if df.empty or df.Date.iloc[-1] != asof:
            continue
        close, prev = float(df.Close.iloc[-1]), float(df.Close.iloc[-2]) if len(df) > 1 else float(p["avgCostInr"])
        rows.append({"date": asof, "ticker": p["ticker"], "qty": p["qty"], "close": round(close, 2), "value": round(p["qty"] * close, 2),
                     "day_pl": round(p["qty"] * (close - prev), 2), "day_return": round(close / prev - 1, 6),
                     "drawdown": round(close / float(df.Close.max()) - 1, 6)})
    return rows


def read_positions(path: Path) -> pd.DataFrame:
    return read_table(path, POSITION_COLS)


def week_ends(cal: Calendar, day: date) -> bool:
    """Whether day is its week's last trading session: the next session falls in a later ISO week."""
    return cal.add_sessions(day, 1).isocalendar()[:2] != day.isocalendar()[:2]


def signal_files(folder: Path) -> list[tuple[str, dict]]:
    """The signal files in folder, oldest first: (day, its content)."""
    return [(f.stem[8:], read_json_or_none(f) or {}) for f in sorted(folder.glob("signals_????-??-??.json"))]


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
    rows = dict(zip(("actual", "shadow"), nav_histories(), strict=True))
    missing = [n for n, df in rows.items() if (n == "actual" or cfg["shadow"]["enabled"]) and asof not in set(df.date)]
    if missing:
        report.error = f"NAV row for {asof} missing in: {', '.join(missing)}"
        return
    pos_file = risk / "nav" / "positions_daily.csv"
    old = read_positions(pos_file)
    try:
        with market.busy_as(Gate), md.reading():  # the running check in the snapshot of the reads it guards
            if problems := market.running(md, now):  # the position rows read the store's prices: never mid-update
                raise Gate("; ".join(problems))
            new = positions_rows(asof, sig["positions"], md, market.history)
            ecfg = evaluator.settings()
            bench = market.tri(md, ecfg["evaluator"]["benchmark"], asof) if week_ends(cal, asof_d) else None
    except Gate as g:
        if not final_attempt(cfg, now, asof_d):
            raise
        report.error = f"no position rows for {asof}: {g}"
        return
    positions = pd.concat([old[old.date != asof], pd.DataFrame(new, columns=POSITION_COLS).astype(str)], ignore_index=True)
    write_csv(positions, pos_file)
    report.block.update(navRows=len(rows["actual"]))
    if failed := sig.get("strategyCheck"):
        report.lines.append(f"The live strategy's check failed on {asof} ({failed['check']}): no strategy orders that day")
    report.lines.append(f"NAV rows for {asof} present (actual {len(rows['actual'])}, shadow {len(rows['shadow'])}); {len(new)} position rows written")
    if bench is not None:
        weekly(cfg, ecfg, cal, asof, sig, rows, positions, bench, report)


def weekly(cfg: dict, ecfg: dict, cal: Calendar, asof: str, sig: dict, rows: dict, positions: pd.DataFrame, bench: pd.Series,
           report: Report) -> None:
    risk = risk_dir(cfg)
    with record.open_record(record.LIVE) as live:  # the realised lot pieces and fills of the strategy part
        book = live.book(upto=asof)
        journal, fills, held = record.journal_frame(live, book), record.fills_frame(live, book, upto=asof), record.book_frame(book)
    if bench.empty:
        report.lines.append(f"No {ecfg['evaluator']['benchmark']} total return index in the store: the benchmark figures are empty "
                            "(python -m marketdata import-tri FILE)")
    stats = evaluator.weekly_stats(asof, rows["actual"], rows["shadow"], journal, fills, positions, signal_files(risk / "signals"),
                                   [c for _, c in signal_files(risk / "shadow" / "signals")], cal.add_sessions, bench, ecfg)
    write_json(risk / "reports" / f"stats_{asof}.json", stats)
    report.block["statsFile"] = f"reports/stats_{asof}.json"
    inception = stats["windows"].get("inception", {})
    a = inception.get("actual", {})
    report.lines.append(f"Statistics: return {a.get('totalReturn')}, max drawdown {a.get('maxDrawdown')}, Sharpe {a.get('sharpe')}, "
                        f"alpha {a.get('alphaAnnual')}, tracking gap {inception.get('trackingGap')}")
    opened = dict(zip(held.ticker, held.entry_date, strict=True))
    book = [{"ticker": p["ticker"], "entry_date": opened.get(p["ticker"], "UNKNOWN"), "avg": p["avgCostInr"], "close": p["closeInr"]}
            for p in sig["positions"]]
    reports = evaluator.tax_estimate(journal, rows["actual"], book, asof, stt_pct=cfg["costs"]["sttPct"], cfg=ecfg)
    for year, rep in reports.items():
        write_json(risk / "reports" / f"tax_{year}.json", rep)
    cur = reports[evaluator.fy(asof)]
    report.lines.append(f"Tax estimate {cur['fy']}: Rs {cur['estimatedTaxInr']:,.0f}; post-tax P/L Rs {cur['postTaxPlInr']:,.0f}")
    if cur["nearTwelveMonth"]:
        report.lines.append(
            "Near 12 months: " + ", ".join(f"{n['ticker']} ({n['daysToTwelveMonths']} days, {n['unrealisedGainPct']:.0%})" for n in cur["nearTwelveMonth"])
        )


if __name__ == "__main__":
    run_stage("evaluate", run)
