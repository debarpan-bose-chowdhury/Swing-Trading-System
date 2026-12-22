"""Signals: Friday run that turns the index regime and per-bucket momentum into targets_{rebalance_date}.json."""

import json
import logging
import re
import shutil
from contextlib import nullcontext
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pandas as pd

from app import fileio
from app.analyst import costs, regime, selector
from app.analyst.common import Report, run_stage
from app.cli import Gate
from app.shared import market, record
from app.shared.clock import iso
from app.shared.files import write_csv
from app.shared.market import Calendar, MarketData
from portfolio.adapters.marketdata import StoreActions

SCHEMA_VERSION = 1
EXCLUDED = ("inactive", "noRowOnRebalanceDate", "insufficientHistory", "noPriceData", "illiquid")
TARGETS = re.compile(r"targets_(\d{4}-\d{2}-\d{2})\b")


def is_last_attempt(now: datetime, cfg: dict) -> bool:
    """True for the final scheduled retry of the week (the one before `retryUntil`, e.g. Sun 22:00)."""
    until = time.fromisoformat(cfg["signals"]["retryUntil"].split()[-1])
    last = (datetime.combine(now.date(), until) - timedelta(minutes=cfg["signals"]["retryEveryMinutes"])).time()
    return now.weekday() == 6 and now.time() >= last


def check_config(cfg: dict, now: datetime | None = None) -> None:
    """Refuses the example values (ValueError); `--check` and every run that reaches the gate call it."""
    if cfg["placeholders"]:
        raise ValueError("analyst.json still has placeholders: true; replace the example values and set it to false")


def check_gate(cfg: dict, md: MarketData, cal: Calendar, rebalance: str, now: datetime) -> None:
    """Config problems raise ValueError (a failed run); data that is not ready yet raises Gate (retry later)."""
    check_config(cfg)
    year = f"{rebalance[:4]}-"
    if not any(h.startswith(year) for h in cal.holidays):
        raise ValueError(f"the market calendar has no holidays for {rebalance[:4]}; a holiday would look like a trading day")
    if problems := market.missing(md, rebalance, now):
        raise Gate("; ".join(problems))


def load_holdings(cfg: dict, now: datetime, md: MarketData) -> dict:
    """The strategy part's open positions in the portfolio record and their last raw close in the market data store; {} parts and
    available false while the record has no good sync, or its newest is older than maxHoldingsSnapshotAgeDays."""
    empty = pd.DataFrame(columns=["ticker", "qty", "avg_price"])
    if not record.has_record():
        return {"book": empty, "ltp": {}, "asOf": None, "available": False, "untracked": [], "cash": None}
    with record.open_record(record.LIVE) as live:
        book = live.book()
        good = record.sync_status(live)[1]
    frame = record.book_frame(book)
    market_view = StoreActions(md)
    today = iso(now.date())
    ltp = {t: c for t in frame.ticker if (c := market_view.close_on(t, today))}
    limit = cfg["signals"]["maxHoldingsSnapshotAgeDays"]
    fresh = good is not None and (now.date() - date.fromisoformat(good)).days <= limit
    return {"book": frame, "ltp": ltp, "asOf": good, "available": fresh, "untracked": record.own_tickers(book), "cash": round(book.cash, 2)}


def stored_universes(cfg: dict, rebalance: str) -> dict[str, tuple[str | None, list[str]]]:
    """bucket -> (market caps date, symbols) as targets_<rebalance>.json recorded them, for a replay of a day whose market caps the
    store no longer holds. {} without that file; a file written before the universe was recorded gives no entries."""
    path = Path(cfg["paths"]["analyst"]) / "targets" / f"targets_{rebalance}.json"
    if not path.exists():
        return {}
    buckets = fileio.read_json(path).get("buckets", {})
    return {b: (e.get("universeFile"), e["universeSymbols"]) for b, e in buckets.items() if e.get("universeSymbols")}


def build_targets(cfg, md: MarketData, cal, log, report, rebalance: str, history_row: pd.Series, now: datetime, holdings: dict | None,
                  stored: dict | None = None) -> dict:
    """The targets dict for the rebalance date. stored (a replay's stored_universes) stands in for market caps the store no longer holds."""
    active = history_row.active_regime
    meta = fileio.read_json(cfg["paths"]["metadataConfig"])
    rows = selector.rows_needed(cfg)
    stocks = md.as_of(rebalance).instruments().set_index("symbol")
    c = cfg["costs"]

    buckets, bucket_of = {}, {}
    for b in (x["name"] for x in meta["filter"]["capBuckets"]):
        strategy = cfg["strategies"].get(active, {}).get(b)
        selecting = bool(strategy and strategy["top_n"] > 0 and cfg["composition"].get(b, 0) > 0)
        try:
            day, symbols = selector.bucket_universe(md, cfg, meta["filter"], b, rebalance)
        except ValueError as e:
            if stored is not None and b in stored:
                day, symbols = stored[b]
                log.info("%s: %s; using the %d symbols targets_%s.json recorded (market caps of %s)", b, e, len(symbols), rebalance, day)
            elif selecting and stored is not None:
                raise ValueError(f"{e}, and no stored targets_{rebalance}.json records the {b} universe") from None
            elif selecting:
                raise  # a bucket we select from must have a fresh universe
            else:
                log.warning("A bucket that is not selected from has no usable universe file; its held tickers will show bucket null")
                report.lines.append(f"WARNING {b}: {e}; held tickers in it show bucket null")
                day, symbols = None, []
        bucket_of.update(dict.fromkeys(symbols, b))
        excluded = dict.fromkeys(EXCLUDED, 0)
        picks, reserve = [], []
        if selecting:
            if not symbols:
                raise Gate(f"{b}: the live cap bucket holds no symbols on {rebalance}")
            known = [s for s in symbols if s in stocks.index]
            live = [s for s in known if stocks.at[s, "active"]]
            adj, value, no_data = selector.load_panel(md, live, rebalance, rows)
            picks, reserve, counts = selector.pick(adj, value, rebalance, strategy, active, cfg["selector"])
            excluded.update(counts, inactive=len(known) - len(live), noPriceData=len(symbols) - len(known) + no_data)
            if counts["noRowOnRebalanceDate"] / len(symbols) > cfg["selector"]["maxMissingShare"]:
                raise Gate(f"{b}: {counts['noRowOnRebalanceDate']}/{len(symbols)} tickers have no row on {rebalance}")
        buckets[b] = {"strategy": strategy, "universe": len(symbols), "universeFile": day, "excluded": excluded, "selected": picks,
                      **({"reserve": reserve} if reserve else {}), "universeSymbols": symbols}

    book = holdings["book"] if holdings else pd.DataFrame(columns=["ticker", "qty", "avg_price"])
    held = {r.ticker: r for r in book.itertuples()}
    ltp = lambda t: (holdings["ltp"].get(t) or held[t].avg_price) if holdings else None
    available = bool(holdings and holdings["available"])
    selected = set()
    for b, entry in buckets.items():
        for p in entry["selected"]:
            selected.add(p["ticker"])
            notional = held[p["ticker"]].qty * ltp(p["ticker"]) if available and p["ticker"] in held else c["minTradeNotionalInr"]
            p["status"] = None if not available else "KEEP" if p["ticker"] in held else "ADD"
            p["estRoundTripCostInr"] = round(costs.round_trip(c, b, notional), 2)
            p["refNotionalInr"] = round(notional, 2)

    drops = []
    if available:
        for t, r in held.items():
            if t in selected:
                continue
            b = bucket_of.get(t)
            strategy = buckets.get(b, {}).get("strategy")
            no_allocation = b is not None and (not strategy or strategy["top_n"] == 0 or cfg["composition"].get(b, 0) == 0)
            reason = "UNKNOWN_REGIME" if active == "Unknown" else "NO_ALLOCATION" if no_allocation else "NOT_SELECTED"
            drops.append({"ticker": t, "bucket": b, "qty": int(r.qty), "avgCost": float(r.avg_price), "ltp": round(ltp(t), 2),
                          "reason": reason, "estExitCostInr": round(costs.exit_cost(c, b, r.qty, ltp(t)), 2)})

    invested = float((book.qty * book.avg_price).sum()) if holdings else 0.0
    market_value = float(sum(r.qty * ltp(t) for t, r in held.items())) if holdings else 0.0
    cash = holdings.get("cash") if holdings else None  # the strategy part's cash in the portfolio record
    targets = {
        "schemaVersion": SCHEMA_VERSION,
        "runId": f"signals-{now.isoformat(timespec='seconds')}",
        "generatedAt": datetime.now(now.tzinfo).isoformat(timespec="seconds"),
        "status": "ok",
        "rebalanceDate": rebalance,
        "executionDate": iso(cal.execution_date(date.fromisoformat(rebalance))),
        "executionAt": "open",
        "regime": {"index": cfg["regime"]["index"], "raw": history_row.raw_regime, "active": active,
                   "pending": history_row.pending_regime, "pendingRemainingDays": int(history_row.pending_remaining_days),
                   "persistenceWeeks": cfg["regime"]["persistenceWeeks"]},
        "capital": {"cashInr": cash, "investedCostInr": round(invested, 2), "investedMarketValueInr": round(market_value, 2),
                    "navInr": round(cash + market_value, 2) if cash is not None else None, "holdingsAsOf": holdings["asOf"] if holdings else None},
        "composition": cfg["composition"],
        "limits": cfg["limits"],
        "buckets": buckets,
        "delta": {"available": available, "drop": drops},
        "untracked": holdings["untracked"] if holdings else [],
        "costModel": {"asOf": c["asOf"], "minTradeNotionalInr": c["minTradeNotionalInr"]},
    }
    report.block.update(rebalanceDate=rebalance, activeRegime=active, selectedCount=len(selected))
    report.lines += digest_lines(targets, cfg)
    return targets


def digest_lines(t: dict, cfg: dict) -> list[str]:
    r = t["regime"]
    lines = [f"Gate: passed. Rebalance date {t['rebalanceDate']}, execution {t['executionDate']} at the open",
             f"Regime: raw {r['raw']}, active {r['active']}, pending {r['pending']} ({r['pendingRemainingDays']} days left)"]
    for b, e in t["buckets"].items():
        ex = ", ".join(f"{k} {v}" for k, v in e["excluded"].items() if v) or "none"
        lines.append(f"{b}: {len(e['selected'])} selected of {e['universe']}; excluded: {ex}")
    sel = [p["status"] for e in t["buckets"].values() for p in e["selected"]]
    if t["delta"]["available"]:
        lines.append(f"Delta: KEEP {sel.count('KEEP')}, ADD {sel.count('ADD')}, DROP {len(t['delta']['drop'])}")
    else:
        lines.append(f"WARNING: holdings unavailable or older than {cfg['signals']['maxHoldingsSnapshotAgeDays']} days; KEEP/DROP omitted")
    if t["untracked"]:
        lines.append("Untracked holdings: " + ", ".join(t["untracked"]))
    return lines


def write_targets(cfg: dict, targets: dict, now: datetime, force: bool) -> Path:
    folder = Path(cfg["paths"]["analyst"]) / "targets"
    path = folder / f"targets_{targets['rebalanceDate']}.json"
    if path.exists():
        if not force:
            raise FileExistsError(f"{path.name} already exists; use --force to supersede it")
        old, n = path.with_name(f"{path.stem}.superseded_{now.strftime('%H%M%S')}.json"), 1
        while old.exists():
            old, n = path.with_name(f"{path.stem}.superseded_{now.strftime('%H%M%S')}_{n}.json"), n + 1
        shutil.copy2(path, old)  # keep the original in place until the new file has replaced it
    fileio.write_text_atomic(path, json.dumps(targets, indent=2))
    cutoff = iso(date.fromisoformat(targets["rebalanceDate"]) - timedelta(weeks=cfg["signals"]["targetsRetentionWeeks"]))
    for old in folder.glob("targets_*.json"):
        m = TARGETS.match(old.name)
        if m and m.group(1) < cutoff:
            old.unlink()
    return path


def run(cfg: dict, now: datetime, log: logging.Logger, report: Report, args, md: MarketData | None = None) -> None:
    md = md or market.open_market()
    replay = args.as_of is not None
    if replay:
        try:
            date.fromisoformat(args.as_of)  # a malformed value fails here, not as a silent string comparison
        except ValueError as e:
            raise ValueError(f"--as-of {args.as_of}: {e}") from None
    rebalance = None
    try:
        with market.busy_as(Gate):  # a store the market data update holds is a gate on every read, the last attempt's rule included
            cal = market.calendar(md)
            rebalance = None if replay else cal.live_rebalance_date(now.date())
            if not replay and rebalance is None:
                log.info("No trading day this week; nothing to do")
                report.quiet = True
                return
            if not replay:
                rebalance = iso(rebalance)
                if (Path(cfg["paths"]["analyst"]) / "targets" / f"targets_{rebalance}.json").exists() and not args.force:
                    log.info("targets_%s.json already exists; nothing to do", rebalance)
                    report.quiet = True
                    return
            # A live run checks "no update running" in the snapshot of the reads it guards: one session, so an update that starts
            # after the check is not read part way (a replay keeps one session per read).
            with nullcontext() if replay else md.reading():
                if not replay:
                    check_gate(cfg, md, cal, rebalance, now)
                close = regime.index_close(md, cfg)
                history = regime.regime_history(close, cfg["regime"]["persistenceWeeks"], regime.windows_of(cfg), **regime.shape_of(cfg))
                if replay:
                    before = history.date[history.date <= args.as_of]
                    if before.empty:
                        raise ValueError(f"--as-of {args.as_of} is before the first rebalance date {history.date.iloc[0]}")
                    rebalance = before.max()
                elif rebalance not in set(history.date):
                    raise Gate(f"the {cfg['regime']['index']} series has no row for {rebalance}")
                row = history[history.date == rebalance].iloc[0]
                targets = None
                if replay or cal.scheduled(rebalance, cfg["rebalance"]["schedule"]):
                    holdings = None if replay else load_holdings(cfg, now, md)
                    stored = stored_universes(cfg, rebalance) if replay else None
                    targets = build_targets(cfg, md, cal, log, report, rebalance, row, now, holdings, stored)
    except Gate as g:
        if replay or not is_last_attempt(now, cfg):
            raise
        report.error = f"no targets for week of {rebalance or iso(now.date())}: {g}"
        return
    if replay:
        report.quiet = True
        print(json.dumps(targets, indent=2))
        return
    regime_file = Path(cfg["paths"]["analyst"]) / "regime" / "regime_history.csv"
    write_csv(history, regime_file)
    if targets is None:
        log.info("%s is not a %s rebalance date; regime history updated, no targets", rebalance, cfg["rebalance"]["schedule"])
        report.quiet = True
        return
    targets["account"] = cfg.get("account")  # the accepted account version it was built from (None outside the stage)
    path = write_targets(cfg, targets, now, args.force)
    report.block["targetsFile"] = f"targets/{path.name}"
    log.info("wrote %s", path)


def add_args(parser) -> None:
    parser.add_argument("--as-of", help="read-only replay of the rebalance date on or before YYYY-MM-DD: no lock, log file, status or mail")


if __name__ == "__main__":
    run_stage("signals", run, extra_args=add_args, check_config=check_config, read_only=lambda args: args.as_of is not None)
