"""The daily sync of the live portfolio with Angel One (design §6.5, steps 1-8). It never places an order: the broker client
is read-only. One run writes all its events, its run row and the book's snapshot in one transaction, so a crash adds nothing.

1. Under the writer lock; a non-trading day or a day already synced is skipped (unless --force).
2. Log in; fetch tradebook, positions, holdings and funds (a failed fetch does not stop the others); each raw reply is kept in
   <home>/snapshots/<kind>_<day>.json.
3. First sync only: SEED buys from the seed file.
4. Cash flows from cash_flows.csv; corporate actions from the market data store for the held tickers, ex-dates after the last
   sync (none on the first: the seed and the broker already show today's shares).
5. Today's NSE delivery fills, routed to a part; charges from the cost model per (ticker, side) group, split by value.
6. Moves and corrections from <home>/inputs.
7. Reconcile with the broker's holdings (both parts together); gaps that look like corporate actions are held back.
8. Append; then the exports, a backup of the record and housekeeping (raw replies kept snapshotRetentionDays, the newest of
   each kind always; backups backupRetentionDays). The run row's status (ok, partial, failed) is the risk gate's input.

`report` is any object with `lines` (list), `block` (dict) and `partial`, `error`, `quiet` attributes: SyncReport here, or the
app's stage Report when the app's scheduled stage runs the sync and sends the digest.
"""

import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from app.fileio import write_text_atomic
from portfolio.adapters.angelone import BrokerError, LoginFailed, nse_symbol, observed_positions, tradebook_rows
from portfolio.core.events import Event
from portfolio.core.ports import EventStore, RunRecord
from portfolio.core.reconcile import reconcile
from portfolio.core.routing import route
from portfolio.core.view import view_of
from portfolio.services import exports, inputs
from portfolio.store import replay
from portfolio.store.sqlite import writer_lock

PORTFOLIO = inputs.PORTFOLIO
FETCH_ORDER = ("tradebook", "positions", "holdings", "funds")
COMMAND = "sync"


@dataclass
class SyncReport:
    lines: list = field(default_factory=list)
    block: dict = field(default_factory=dict)
    partial: bool = False
    error: str | None = None
    quiet: bool = False

    def status(self) -> str:
        return "failed" if self.error else "partial" if self.partial else "ok"


class _Run:
    """The events of one run, applied to the book as they are made (as `fold` would replay them), each key once."""

    def __init__(self, book, stored: dict[str, Event], run_id: str):
        self.book, self.stored, self.run_id = book, stored, run_id
        self.events: list[Event] = []
        self.flags: list[str] = []
        self._day = None

    def add(self, e: Event) -> bool:
        e = e if e.run_id else Event(e.portfolio, e.part, e.day, e.kind, e.key, e.payload, e.source, self.run_id)
        known = self.stored.get(e.key)
        if known is not None:
            replay.same_or_refuse(known, e)
            return False
        if self._day is not None and e.day != self._day:
            self.settle()
        self._day = e.day
        self.flags += self.book.apply(e)
        self.stored[e.key] = e
        self.events.append(e)
        return True

    def settle(self) -> None:
        if self.book.pending:
            self.book.close_session()
            self.flags += self.book.flags


def last_synced(store: EventStore) -> str | None:
    """The day of the newest sync run that recorded something (ok or partial)."""
    days = [r.summary.get("day") for r in store.runs(COMMAND) if r.status in ("ok", "partial") and r.summary.get("day")]
    return max(days) if days else None


def synced_ok(store: EventStore, day: str) -> bool:
    return any(r.summary.get("day") == day and r.status == "ok" for r in store.runs(COMMAND))


def last_known_ltp(snapshots: Path, known) -> Callable[[str], float | None]:
    """ltp from the newest holdings reply that shows the ticker (today's first: a partly sold holding is still in it)."""
    files = sorted(snapshots.glob("holdings_*.json"), reverse=True)
    cache: dict[str, float] = {}
    for f in files:
        try:
            rows = json.loads(f.read_text(encoding="utf-8")).get("rows", [])
        except (OSError, ValueError):
            continue
        for row in rows:
            t = nse_symbol(str(row.get("tradingsymbol", "")), known)
            if t not in cache and row.get("ltp"):
                try:
                    cache[t] = float(row["ltp"])
                except (TypeError, ValueError):
                    continue
    return cache.get


def housekeeping(home: Path, today: date, cfg: dict) -> None:
    """Raw replies older than snapshotRetentionDays go (the newest of each kind stays); backups older than backupRetentionDays go."""
    snaps, cutoff = home / "snapshots", (today - timedelta(days=cfg["snapshotRetentionDays"])).isoformat()
    for kind in FETCH_ORDER:
        for f in sorted(snaps.glob(f"{kind}_*.json"))[:-1]:
            if f.stem.removeprefix(f"{kind}_") < cutoff:
                f.unlink()
    keep = (today - timedelta(days=cfg["backupRetentionDays"])).isoformat()
    for f in sorted((home / "backups").glob("portfolio_*.sqlite"))[:-1]:
        if f.stem.removeprefix("portfolio_") < keep:
            f.unlink()


def sync(cfg: dict, now: datetime, log: logging.Logger, report, args, broker, market, store: EventStore, charges) -> None:
    """One sync of the live portfolio on now's day. broker: AngelOne (or a fake); market: adapters.marketdata.StoreActions;
    charges: adapters.app_costs.AppCharges. The caller opens and closes the store."""
    home, today = Path(cfg["home"]), now.date().isoformat()
    with writer_lock(home):
        _sync(cfg, now, today, home, log, report, args, broker, market, store, charges)


def _sync(cfg, now, today, home, log, report, args, broker, market, store, charges) -> None:
    if not getattr(args, "force", False) and (not market.is_trading_day(today) or synced_ok(store, today)):
        log.info("%s: not a trading day or already synced; nothing to do", today)
        report.quiet = True
        return
    started = now.isoformat(timespec="seconds")
    run_id = f"{COMMAND}-{started}-{uuid.uuid4().hex[:6]}"  # a forced rerun in the same second is its own run
    known = market.symbols()
    lines = report.lines

    def record(events, status: str, summary: dict, snapshot=None) -> list[Event]:
        finished = datetime.now(now.tzinfo).isoformat(timespec="seconds")
        return store.append(events, RunRecord(run_id, COMMAND, started, finished, status, {"day": today, **summary}), snapshot)

    fetched, failed = {}, []
    try:
        broker.login()
        for name in FETCH_ORDER:
            try:
                fetched[name] = getattr(broker, name)()
            except BrokerError as e:
                failed.append(f"{name} ({e.code})")
                log.warning("%s fetch failed: %r", name, e.code)
                continue
            snap = {"fetchedAt": started, "endpoint": name, "rows": fetched[name]}
            write_text_atomic(home / "snapshots" / f"{name}_{today}.json", json.dumps(snap))
    except LoginFailed as e:
        report.error = str(e)
        record([], "failed", {"error": str(e)})
        return
    finally:
        broker.logout()
    lines.append("Fetched: " + ", ".join(n for n in FETCH_ORDER if n in fetched) + (f"; FAILED: {', '.join(failed)}" if failed else ""))
    report.partial = bool(failed)

    try:
        fills = tradebook_rows(fetched["tradebook"], today, known) if "tradebook" in fetched else []
        observed = observed_positions(fetched["holdings"], fetched.get("positions", []), cfg["observedQtyFields"], known) \
            if "holdings" in fetched else None
    except ValueError as e:  # the raw reply is kept for the probe and the parser fix
        report.error = str(e)
        record([], "failed", {"error": str(e)})
        return

    book = replay.load(store, PORTFOLIO)
    stored = {e.key: e for _, e in store.events(PORTFOLIO)}
    run = _Run(book, stored, run_id)
    first = last_synced(store) is None
    inputs_dir = home / "inputs"

    if first:
        for e in inputs.read_seed(Path(cfg["seedFile"])):
            run.add(e)
    for e in inputs.read_cash_flows(Path(cfg["cashFlowsFile"]), {k: e for k, e in stored.items() if e.kind == "CashFlow"}, today):
        run.add(e)
    ratios = {}
    if not first:
        held = {t for part in ("strategy", "own") for t in book.positions(part)}
        for e in market.actions(held, last_synced(store), today):
            if run.add(e) and e.kind in ("Split", "Bonus"):
                ratios[e.get("ticker")] = float(e.get("ratio"))

    ignore = frozenset(cfg["ignoreSymbols"])
    groups: dict[tuple[str, str], list[dict]] = {}
    for f in fills:
        groups.setdefault((f["ticker"], f["side"]), []).append(f)
    without_signal = set()
    for (ticker, side), rows in sorted(groups.items(), key=lambda kv: (kv[0][1] != "BUY", kv[0])):  # buys first, as a session settles
        part, flags = route(side, ticker, today, book, ignore)
        without_signal.update(flags)
        for f, cost in zip(rows, charges.group(side, rows), strict=True):
            value = f["qty"] * f["price"]
            delta = -(value + cost) if side == "BUY" else value - cost
            run.add(Event(PORTFOLIO, part, today, "Buy" if side == "BUY" else "Sell", f["key"], {"ticker": ticker, "qty": f["qty"],
                          "price": f["price"], "charges": cost, "cashDelta": delta, "fillTime": f["fill_time"], "orderId": f["order_id"],
                          "brokerSymbol": f["broker_symbol"]}, "FILL"))
    run.settle()
    for e in inputs.read_moves(inputs_dir / "moves.csv", book, market.close_on, {k: e for k, e in stored.items() if e.kind == "Move"}, today):
        run.add(e)
    for e in inputs.read_corrections(inputs_dir / "corrections.csv", book, {k: e for k, e in stored.items() if e.kind == "Correct"}):
        run.add(e)
    run.settle()

    held_back: set[str] = set()
    if observed is not None:
        adj, adj_lines, held_back = reconcile(book, observed, today, run_id, last_known_ltp(home / "snapshots", known),
                                              lambda t: market.day_bar(t, today), ratios, first, ignore)
        for e in adj:
            run.add(e)
        run.settle()
        lines += adj_lines
    else:
        lines.append("Holdings not fetched: reconciliation skipped; the next sync reconciles by difference")
    report.partial = report.partial or bool(held_back) or observed is None

    added = record(run.events, "partial" if report.partial else "ok",
                   {"reconciled": observed is not None, "events": len(run.events), "heldBack": sorted(held_back)},
                   {"day": today, "state": book.snapshot()})
    tickers = {t for part in ("strategy", "own") for t in book.positions(part)}
    closes = market.closes(tickers, today)
    last = {t: c for t in tickers - set(closes) if (c := market.close_on(t, today))}
    view = view_of(book, today, closes, [{"twr_index": float(e.get("twrIndex"))} for _, e in sorted(book.valuations.items())], last)
    try:
        exports.write_all(home, book, view, inputs.read_notes(inputs_dir / "notes.csv"))
    except (OSError, ValueError) as e:  # a copy open in Excel: the record is written; the copies catch up on the next run
        log.warning("exports not written: %r", e)
        report.partial = True
        lines.append(f"Exports not written ({e}); they catch up on the next run")
    try:
        store.backup(home / "backups" / f"portfolio_{today}.sqlite")
        housekeeping(home, now.date(), cfg)
    except OSError as e:
        log.warning("backup or housekeeping failed: %r", e)
        lines.append("Backup or purge failed; see the log")

    lines += [f"SELL_WITHOUT_SIGNAL {f.split(':', 1)[1]}: a sale with no open sell order, booked from the strategy part"
              for f in sorted(without_signal)]
    lines += [f"FLAG {f}" for f in sorted(set(run.flags))]
    estimated = sorted(k for k in book.estimated if k not in book.corrected)
    if estimated:
        lines.append("ESTIMATED sales awaiting your correction (inputs/corrections.csv): " + ", ".join(estimated))
    n_fills = sum(1 for e in added if e.kind in ("Buy", "Sell") and e.source == "FILL")
    lines.append(f"Events recorded {len(added)} (fills {n_fills}); "
                 f"holdings: strategy {len(book.positions('strategy'))}, own {len(book.positions('own'))}; cash {book.cash:.2f}")
    report.block.update(eventsRecorded=len(added), heldBack=sorted(held_back), estimatedSales=len(estimated),
                        strategyHoldings=len(book.positions("strategy")), ownHoldings=len(book.positions("own")), cash=book.cash)
