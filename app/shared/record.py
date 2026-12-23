"""The live app's read and write of the portfolio record (portfolio.api): the one place the Analyst and the Risk Manager meet it.

- Reading: the strategy part's open book as the old book.csv columns, its cash and external flows, Deba's own holdings, the
  realised journal and the fills as the frames the evaluator and the tax estimate read, and the sync status the gates read.
- Writing: the risk run's day as events: each signal action an Intent (the record's open orders, which route the next fills to
  the strategy part), and the NAV row a Valued event (nav_history reads them back: the strategy's one NAV history). A forced
  rerun first reverses that day's earlier Intents and Valued.

The record's home comes from the portfolio's config (PORTFOLIO_HOME, else portfolio/config.json).
"""

import hashlib
from collections.abc import Iterable, Mapping
from datetime import date, timedelta

import pandas as pd

from portfolio.api import Book, Event, RunRecord, exists, open_portfolio
from portfolio.api import Portfolio as Record

LIVE, SHADOW = "live", "shadow"
BOOK_COLS = ["ticker", "qty", "avg_price", "entry_date", "entry_source"]
FILL_COLS = ["fill_key", "trade_date", "ticker", "side", "qty", "price", "kind"]
JOURNAL_COLS = ["trade_id", "ticker", "qty", "entry_date", "entry_price", "exit_date", "exit_price", "pl", "pl_pct", "est_charges", "net_pl",
                "source", "term"]
JOURNAL_SOURCE = {"FILL": "FILLS", "CORRECTED": "MANUAL_VERIFIED", "ESTIMATED": "ESTIMATED", "WRITEOFF": "FILLS"}


def open_record(name: str = LIVE, readonly: bool = True) -> Record:
    """The portfolio name in the configured home. A read of a home with no record yet is a ValueError naming it."""
    return open_portfolio(name, readonly=readonly)


def has_record() -> bool:
    return exists()


def book_frame(book: Book, part: str = "strategy") -> pd.DataFrame:
    """The open positions of part in the old book.csv columns (avg_price rounded to 4 places, as the old ledger wrote it)."""
    rows = [{"ticker": t, "qty": int(p.qty), "avg_price": round(p.avg, 4), "entry_date": p.opened, "entry_source": p.entry_source}
            for t, p in sorted(book.positions(part).items())]
    return pd.DataFrame(rows, columns=BOOK_COLS).astype({"qty": "int64", "avg_price": "float64"})


def own_tickers(book: Book) -> list[str]:
    """Deba's own holdings: shown in the signal file (as `untracked`), never sized or sold by the strategy."""
    return sorted(book.positions("own"))


def flows(book: Book) -> list[tuple[str, float]]:
    """The strategy part's external flows (deposits, withdrawals, OTHER), (day, signed amount)."""
    return list(book.flows)


def sync_status(record: Record) -> tuple[str | None, str | None]:
    """(status of the newest sync run, day of the newest ok or partial one): what the risk gate checks."""
    last = record.last_sync()
    return (last.status if last else None), record.last_good_sync_day()


def journal_frame(record: Record, book: Book, part: str = "strategy") -> pd.DataFrame:
    """One row per realised lot piece of part, in the columns the evaluator and the tax estimate read (source FILLS or
    MANUAL_VERIFIED is trusted; ESTIMATED is not)."""
    rows = [r for r in record.journal_rows(book) if r["part"] == part]
    out = [{"trade_id": r["trade_id"], "ticker": r["ticker"], "qty": str(r["qty"]), "entry_date": r["entry_date"], "entry_price": r["entry_price"],
            "exit_date": r["exit_date"], "exit_price": r["exit_price"], "pl": r["pl"], "pl_pct": r["pl_pct"], "est_charges": r["charges"],
            "net_pl": r["net_pl"], "source": JOURNAL_SOURCE[r["source"]], "term": r["term"]} for r in rows]
    return pd.DataFrame(out, columns=JOURNAL_COLS)


def fills_frame(record: Record, book: Book, part: str = "strategy", upto: str | None = None) -> pd.DataFrame:
    """Every Buy and Sell of part not reversed in book, in the old fills.csv columns the evaluator reads (kind is the event's
    source, SIMULATED read as FILL); with upto, only those dated on or before it (pass the book as of the same day)."""
    rows = [{"fill_key": e.key, "trade_date": e.day, "ticker": e.get("ticker"), "side": e.kind.upper(), "qty": int(e.get("qty")),
             "price": float(e.get("price")), "kind": "FILL" if e.source == "SIMULATED" else e.source}
            for e in record.events() if e.kind in ("Buy", "Sell") and e.part == part and e.key not in book.voided
            and (upto is None or e.day <= upto)]
    return pd.DataFrame(rows, columns=FILL_COLS).astype({"qty": "int64", "price": "float64"})


NAV_COLS = ["date", "positions_value", "cash", "nav", "flow", "twr_index", "bench_close", "active_regime", "rung"]


def nav_history(book: Book) -> pd.DataFrame:
    """The strategy's NAV rows, one per day the risk run valued it (its Valued events, not reversed), oldest first: the one NAV
    history (it replaced nav_actual.csv and nav_shadow.csv)."""
    rows = [{"date": d, "positions_value": v.get("positionsValue"), "cash": v.get("cash", round(float(v.get("nav")) - float(v.get("positionsValue")), 2)),
             "nav": v.get("nav"), "flow": v.get("flow"), "twr_index": v.get("twrIndex"), "bench_close": v.get("benchClose"),
             "active_regime": v.get("activeRegime"), "rung": v.get("rung")} for d, v in sorted(book.valuations.items())]
    df = pd.DataFrame(rows, columns=NAV_COLS)
    return df.astype(dict.fromkeys(NAV_COLS[1:7], "float64")).astype({"rung": "Int64"})


def _tag(run_id: str) -> str:
    return hashlib.sha256(run_id.encode("utf-8")).hexdigest()[:8]


def day_events(record: Record, book: Book, asof: str, prefixes: Iterable[str]) -> list[str]:
    """The keys of the events of asof this app wrote (by key prefix) that are still in force (not reversed)."""
    starts = tuple(f"{p}-{asof}-" for p in prefixes)
    return [e.key for e in record.events() if e.key.startswith(starts) and e.key not in book.voided]


def record_signal(record: Record, asof: str, signal: Mapping, nav_row: Mapping, closes: Mapping[str, float], run_id: str,
                  carry_days: int, started: str, finished: str, rebalance: bool = False) -> list[Event]:
    """The day's Intents (one per signal action: it expires carry_days after its execution date) and its Valued event, in one
    append. rebalance: the day published a buy list (its Valued event says so, and a stock that list leaves out stops taking the
    strategy part's buys a trading day later: portfolio.core.routing). An earlier run of the same day is reversed first (a forced
    rerun), so only the newest day's orders stay open. The earlier run is read under the writer lock, so a sync cannot write in between."""
    pairs = [(a["ticker"], a["side"]) for a in signal["actions"]]
    if len(set(pairs)) != len(pairs):
        raise ValueError(f"the signal for {asof} names a ticker and side twice: {sorted(p for p in set(pairs) if pairs.count(p) > 1)}")
    tag = _tag(run_id)
    execution = signal["executionDate"]
    expires = (date.fromisoformat(execution) + timedelta(days=carry_days)).isoformat()
    intent_source = "MANUAL" if record.name == LIVE else "SIMULATED"  # the shadow and the paper portfolios are simulated
    run_id = f"{run_id}-{record.name}"  # the events carry their run row's id

    def build(rec: Record) -> list[Event]:
        events = []
        if old := day_events(rec, rec.book(), asof, ("INT", "VAL")):
            events.append(Event(rec.name, "strategy", asof, "Reverse", f"REV-{asof}-{tag}", {"keys": old}, "MANUAL", run_id))
        for a in signal["actions"]:
            events.append(Event(rec.name, "strategy", asof, "Intent", f"INT-{asof}-{a['ticker']}-{a['side']}-{tag}",
                                {"ticker": a["ticker"], "side": a["side"], "qty": int(a["qty"]), "executionDate": execution, "expires": expires,
                                 "reason": str(a.get("reason", ""))}, intent_source, run_id))
        priced = {t: float(c) for t, c in closes.items() if c and c > 0}
        events.append(Event(rec.name, "strategy", asof, "Valued", f"VAL-{asof}-{tag}",
                            {"closes": priced, "positionsValue": float(nav_row["positions_value"]), "nav": float(nav_row["nav"]),
                             "flow": float(nav_row["flow"]), "twrIndex": float(nav_row["twr_index"]), "cash": float(nav_row["cash"]),
                             "benchClose": float(nav_row["bench_close"]), "activeRegime": str(nav_row["active_regime"]),
                             "rung": None if nav_row.get("rung") is None else int(nav_row["rung"]), "rebalance": bool(rebalance)},
                            "MANUAL", run_id))
        return events

    return record.record_with(build, RunRecord(run_id, "risk", started, finished, "ok", {"day": asof, "actions": len(pairs)}))
