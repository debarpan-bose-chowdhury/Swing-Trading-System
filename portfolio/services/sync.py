"""The daily sync of the live portfolio with Angel One (design §6.5, steps 1-8). It never places an order: the broker client
is read-only. One run writes all its events, its run row and the book's snapshot in one transaction, so a crash adds nothing.

1. Under the writer lock, on now's IST day; a weekend, a holiday or a day already synced is skipped (unless --force), but an
   NSE holiday on a weekday is synced when Angel One's tradebook has trades (MCX and NCO trade some holiday evenings). From
   here any error leaves a failed run row for the risk gate; a run before the 15:30 close is partial (the evening's sync still
   runs), and so is one on a special-session day (Muhurat can be in the evening) until the last trigger. From LAST_TRIGGER a
   day already synced ok is synced again only if the tradebook has a fill the record does not hold (an MCX trade after 23:30).
2. Log in; fetch tradebook, positions and holdings (a failed fetch does not stop the others); each raw reply is kept in
   <home>/snapshots/<kind>_<day>.json. Then the funds, for step 7's cash line only.
3. First sync only: SEED buys from the seed file; a row that can't be right (inputs.read_seed) fails the sync with nothing booked.
4. Cash flows from cash_flows.csv; corporate actions from the market data store for the held tickers over a window that
   reaches back the grace, or to what the store had at the last sync (ADR 0009); on the first sync, the seeded tickers' actions
   with that day as their ex-date (the seed cannot show them yet). A split or bonus with no lot bought before its ex-date is
   skipped: it would scale nothing.
5. Today's fills of every instrument (ADR 0012), oldest fill first: delivery shares on NSE or BSE routed to a part, buys and
   sales alike split fill by fill (core.routing); intraday trades and contracts to the own part; charges per (ticker, side,
   exchange) group at the segment's rates, split by value (on a rerun the same day a booked fill keeps its charges and the new ones
   share the rest). An intraday buy still open at
   the day's end was converted to delivery and joins the own part's shares.
6. Moves and corrections from <home>/inputs.
7. Contracts that have expired are closed at Angel One's last price (ESTIMATED, for a correction). Reconcile, only when the
   tradebook came too (else today's fills would look missed and a retry would book them twice): the open contracts with the
   net positions, then the delivery shares with the holdings (both parts together); gaps that look like corporate actions wait
   or are held back. The record's cash is compared with Angel One's: a gap is a CASH_GAP line, never booked, and neither it
   nor a funds reply that fails changes the run's status.
8. Append; then the exports, a backup of the record and housekeeping (raw replies kept snapshotRetentionDays, the newest of
   each kind always; backups backupRetentionDays). The run row's status (ok, partial, failed) is the risk gate's input.

`report` is any object with `lines` (list), `block` (dict) and `partial`, `error`, `quiet` attributes: SyncReport here, or the
app's stage Report when the app's scheduled stage runs the sync and sends the digest.
"""

import json
import logging
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from portfolio.adapters.angelone import (
    BrokerError,
    LoginFailed,
    available_cash,
    last_prices,
    nse_symbol,
    observed_contracts,
    observed_positions,
    tradebook_rows,
    unknown_exchanges,
)
from portfolio.core import instruments
from portfolio.core.events import Event
from portfolio.core.ports import EventStore, RunRecord
from portfolio.core.reconcile import close_expired, counted_twice, credited_as_buy, reconcile, reconcile_contracts
from portfolio.core.routing import split_buy, split_sell
from portfolio.files import write_text_atomic
from portfolio.services import exports, inputs
from portfolio.store import replay
from portfolio.store.sqlite import writer_lock

PORTFOLIO = inputs.PORTFOLIO
FETCH_ORDER = ("tradebook", "positions", "holdings")
COMMAND = "sync"
IST = timezone(timedelta(hours=5, minutes=30))  # the record's days are IST days
EQUITY_CLOSE = "15:30"  # NSE and BSE equity: a sync before it sees a tradebook that is not final yet
CASH_TOLERANCE = 1.0  # rupees: Angel One rounds each contract note's charges its own way
LAST_TRIGGER = "23:58"  # the scheduled task's last run of the day (services.schedule), after the latest SESSION_CLOSE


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


def _part_keys(key: str) -> tuple[str, ...]:
    """The keys a fill's events can carry: the fill's own (its first part, the strategy's when split) and the own part's."""
    return key, f"{key}-OWN"


def last_synced(store: EventStore, before: str | None = None) -> str | None:
    """The day of the newest sync run that recorded something (ok or partial), before the day `before` when given."""
    days = [d for r in store.runs(COMMAND) if r.status in ("ok", "partial") and (d := r.summary.get("day")) and (before is None or d < before)]
    return max(days) if days else None


def cash_check(book_cash: float, funds: object, store: EventStore, today: str) -> tuple[dict, list[str]]:
    """({cashGap: Angel One's cash less the record's}, digest lines) of a funds reply; nothing is booked. The line gives the
    change since the last earlier day that checked, because a known gap stays (the record's cash is the strategy part's, Angel
    One's the whole account's) and a new one is what needs a look. ({}, one line) when the reply is missing or does not read."""
    try:
        cash = available_cash(funds)
    except ValueError as e:
        return {}, [f"CASH NOT CHECKED ({e}): the record's cash was not compared with Angel One's; the next sync tries again"]
    gap = round(cash - book_cash, 2)
    if abs(gap) <= CASH_TOLERANCE:
        return {"cashGap": gap}, []
    before = [r.summary for r in store.runs(COMMAND) if "cashGap" in r.summary and r.summary["day"] < today]
    change = f" ({gap - before[-1]['cashGap']:+.2f} since {before[-1]['day']})" if before else ""
    return {"cashGap": gap}, [f"CASH_GAP {gap:+.2f}: Angel One {cash:.2f}, record {book_cash:.2f}{change}; nothing booked"]


def first_reconciled_day(store: EventStore) -> str | None:
    """The day of the first sync that reconciled with the broker: its holdings already showed every corporate action with an earlier ex-date."""
    days = [r.summary.get("day") for r in store.runs(COMMAND) if r.status in ("ok", "partial") and r.summary.get("reconciled")]
    return min(days) if days else None


def awaiting_since(store: EventStore, before: str) -> dict[str, str]:
    """The newest earlier sync's awaiting map (ticker -> the day its split or bonus wait started; a credit's, the ex-date)."""
    runs = [r for r in store.runs(COMMAND) if r.status in ("ok", "partial") and (r.summary.get("day") or "") < before]
    return dict(runs[-1].summary.get("awaiting", {})) if runs else {}


def _actions_after(store: EventStore, today: str, grace: int) -> str:
    """The day after which the store may hold actions no sync has seen: the grace before today, or further back the newest session the
    store had at the last sync (the first sync after an absence can run before the market data has caught up)."""
    runs = [r.summary for r in store.runs(COMMAND) if r.status in ("ok", "partial")]
    seen = runs[-1].get("storedThrough") if runs else None
    return min(filter(None, (seen, (date.fromisoformat(today) - timedelta(days=grace)).isoformat())))


def _store_actions(market, book, stored: Mapping[str, Event], held: set[str], since: str, today: str) -> list[Event]:
    """The store's splits, bonus issues, demergers and dividends of the tickers held, or sold since, with ex-dates in (since, today], a key once (an
    action the store learned late arrives on a later sync). A new split or bonus of a ticker whose split the record inferred
    from the broker (reconcile's INFERRED_SPLIT) on or after its ex-date comes with a Reverse of that inferred one; so does one whose
    new shares the record took for a missed buy, while those shares are all still held. The Reverse comes after a bonus, which gives a sale
    made since its shares. A split cannot (ADR 0009), so after a sale the inferred one stays in place of the store's: the same shares and cost."""
    out = []
    sold = {pc.ticker for pc in book.pieces if pc.sell_day > since and instruments.is_delivery(pc.ticker)}  # a dividend is theirs too
    for e in market.actions(held | sold, since, today):
        if e.key in stored or (e.kind in ("Split", "Bonus", "Demerger") and not _held_before(book, e)):
            continue
        if e.kind == "Dividend" and not any(book.earning(e.get("ticker"), part, e.day) for part in ("strategy", "own")):
            continue
        if e.kind in ("Split", "Bonus"):
            guessed = [k for k, x in stored.items() if x.kind == "Split" and x.source == "BROKER_AVG" and x.get("ticker") == e.get("ticker")
                       and x.day >= e.day and k not in book.voided]
            if not guessed:
                lots = {lot.lot_id: lot.qty for part in book.parts if (p := book.position(e.get("ticker"), part)) for lot in p.lots}
                bought = credited_as_buy(book, e.get("ticker"), float(e.get("ratio")), e.day)
                guessed = bought if all(lots.get(k) == int(stored[k].get("qty")) for k in bought) else []
            elif e.kind == "Split" and any(pc.ticker == e.get("ticker") and pc.sell_day >= min(stored[k].day for k in guessed) for pc in book.pieces):
                continue
            if guessed:
                back = Event(PORTFOLIO, "strategy", today, "Reverse", f"REV-{e.key}", {"keys": guessed, "reason": "the store's action"}, "STORE_ACTION")
                out += [e, back] if e.kind == "Bonus" else [back, e]
                continue
        out.append(e)
    return out


def _counted_twice(book, stored: Mapping[str, Event], waiting: Mapping[str, str], observed, today: str, grace: int) -> list[Event]:
    """A Reverse of each missed trade guessed from holdings that showed a split's or bonus's new shares too (reconcile.counted_twice), once their credit is
    overdue: until then Angel One may only be late. The day's holdings check then books what was really bought."""
    out = []
    for t, ex in sorted(waiting.items()):
        if t not in (observed or {}) or (date.fromisoformat(today) - date.fromisoformat(ex)).days <= grace:
            continue
        ratio = next((float(e.get("ratio")) for e in stored.values() if e.kind in ("Split", "Bonus") and e.source == "STORE_ACTION"
                      and e.get("ticker") == t and e.day == ex and e.key not in book.voided), None)
        if keys := counted_twice(book, t, ratio, ex, *observed[t]):
            out.append(Event(PORTFOLIO, "strategy", today, "Reverse", f"REV-TWICE-{t}-{today}", {"keys": keys, "reason": "counted twice"}, "BROKER_AVG"))
    return out


def _action_waits(market, store: EventStore, today: str, grace: int) -> bool:
    """Whether the store now has a split, bonus or demerger of a held share that the record lacks. The day's sync runs before the evening
    market data update that brings the ex-date's action, and the live run after it would read the lower price as a loss: the next
    scheduled try then syncs again."""
    if not reconciled_before(store):
        return False
    book, stored = replay.load(store, PORTFOLIO), {e.key: e for _, e in store.events(PORTFOLIO)}
    held = {t for part in ("strategy", "own") for t in book.positions(part) if instruments.is_delivery(t)}
    since = max(first_reconciled_day(store), _actions_after(store, today, grace))
    return any(e.kind != "Dividend" and e.kind != "Reverse" for e in _store_actions(market, book, stored, held, since, today))


def _held_before(book, e: Event) -> bool:
    """Whether either part holds a lot of the action's ticker bought before its ex-date: a split scales only those, so without one it
    changes nothing, and reconcile must not wait for its credit (an unseeded holding first seen on the ex-date goes the
    AWAITING_STORE way instead). A bonus or demerger also belongs to shares sold since."""
    if e.kind != "Split":
        return any(book.earning(e.get("ticker"), part, e.day) for part in ("strategy", "own"))
    return any(lot.acquired < e.day for part in ("strategy", "own") if (p := book.positions(part).get(e.get("ticker"))) for lot in p.lots)


def reconciled_before(store: EventStore) -> bool:
    """Whether a sync has reconciled with the broker's holdings: until one has, the next sync is the first (it seeds, and a
    holding never seen is UNKNOWN in the own part, not a missed buy at today's price)."""
    return any(r.summary.get("reconciled") for r in store.runs(COMMAND) if r.status in ("ok", "partial"))


def _days_between(after: str, before: str) -> list[str]:
    start, end = date.fromisoformat(after), date.fromisoformat(before)
    return [(start + timedelta(days=i)).isoformat() for i in range(1, (end - start).days)]


def _no_engine_run(book, market, today: str) -> str | None:
    """The last trading day before today when the record holds earlier days' values of the Engine's runs but not that day's, else None."""
    last = next((d for d in reversed(_days_between((date.fromisoformat(today) - timedelta(days=15)).isoformat(), today)) if market.is_trading_day(d)), None)
    return last if last and book.valuations and min(book.valuations) < last and last not in book.valuations else None


def synced_ok(store: EventStore, day: str) -> bool:
    return any(r.summary.get("day") == day and r.status == "ok" for r in store.runs(COMMAND))


def last_known_prices(snapshots: Path, known) -> dict[str, float]:
    """ticker -> Angel One's last price from the kept holdings and positions replies, the newest day first (today's first: a
    partly sold holding, or a contract squared off today, is still in it): shares by NSE symbol, contracts by
    <exchange>:<tradingsymbol>."""
    days = sorted({f.stem.split("_", 1)[1] for kind in ("holdings", "positions") for f in snapshots.glob(f"{kind}_*.json")}, reverse=True)
    replies = []
    for day in days:
        for kind in ("positions", "holdings"):
            try:
                replies.append(json.loads((snapshots / f"{kind}_{day}.json").read_text(encoding="utf-8")).get("rows", []))
            except (OSError, ValueError):
                continue
    return last_prices(replies, known)


def converted(book, day: str, run_id: str) -> list[Event]:
    """An intraday buy still held at the day's end was converted to delivery at Angel One (the position's product changed): its
    shares leave INTRADAY:<symbol> and join the own part's delivery shares, at the same cost (the sale is priced at the cost
    plus its charges a share, so it realises nothing, and the delivery buy carries those charges)."""
    out = []
    for t, p in sorted(book.positions("own").items()):
        if not instruments.is_intraday(t) or p.qty <= 0:
            continue
        charges = sum(lot.cps * lot.qty for lot in p.lots)
        value = sum(lot.price * lot.qty for lot in p.lots)  # the lots still open (a partial sale took the oldest), not the day's average
        cost, share = value / p.qty, instruments.underlying(t)
        out.append(Event(PORTFOLIO, "own", day, "Sell", f"CONV-{day}-{t}", {"ticker": t, "qty": p.qty, "price": (value + charges) / p.qty,
                         "charges": 0.0, "cashDelta": value + charges}, "CONVERTED", run_id))
        out.append(Event(PORTFOLIO, "own", day, "Buy", f"CONV-{day}-{share}", {"ticker": share, "qty": p.qty, "price": cost,
                         "charges": charges, "cashDelta": -(value + charges)}, "CONVERTED", run_id))
    return out


def evening_open(book, fills: list[dict], hhmm: str) -> list[str]:
    """The exchanges that still trade at hhmm (IST) on which the record holds a contract or today has a fill."""
    names = {instruments.exchange_of(t) for t in book.positions("own")} | {instruments.exchange_of(f["ticker"]) for f in fills}
    return sorted(x for x in names if x in instruments.SESSION_CLOSE and hhmm < instruments.SESSION_CLOSE[x])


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
    charges: core.charges.Charges. The caller opens and closes the store."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("sync: now must carry its time zone (the record's day is the IST day)")
    now = now.astimezone(IST)
    home, today = Path(cfg["home"]), now.date().isoformat()
    with writer_lock(home):
        _sync(cfg, now, today, home, log, report, args, broker, market, store, charges)


def _sync(cfg, now, today, home, log, report, args, broker, market, store, charges) -> None:
    started = now.isoformat(timespec="seconds")
    run_id = f"{COMMAND}-{started}-{uuid.uuid4().hex[:6]}"  # a forced rerun in the same second is its own run
    lines = report.lines

    def record(events, status: str, summary: dict, snapshot=None) -> list[Event]:
        finished = datetime.now(now.tzinfo).isoformat(timespec="seconds")
        return store.append(events, RunRecord(run_id, COMMAND, started, finished, status, {"day": today, **summary}), snapshot)

    try:  # any error from here on (the store, the broker, a reply, the record) leaves a failed run row for the risk gate
        force = getattr(args, "force", False)
        trading = market.is_trading_day(today)
        holiday = not trading and now.weekday() < 5  # an NSE holiday on a weekday: MCX and NCO can still trade that evening
        done = synced_ok(store, today)
        late = trading and now.strftime("%H:%M") >= LAST_TRIGGER  # after the last close: a trade since the ok run is read now
        waits = done and _action_waits(market, store, today, cfg["actionGraceDays"])
        if not force and ((not trading and not holiday) or (done and not late and not waits)):
            log.info("%s: not a trading day or already synced; nothing to do", today)
            report.quiet = True
            return
        known = market.symbols()
        check = not force and (holiday or done)  # sync only if the tradebook has a fill to record (a holiday's, or one since the ok run)
        if check:  # a broker that can't be reached or built writes no failed row here: the day is a holiday or already synced
            try:
                fetched = _fetch(home, today, started, log, report, broker, record,
                                 want=(lambda rows: waits or _new_fills(rows, today, known, store, log)) if done else bool)
            except Exception as e:  # noqa: BLE001 - a holiday's next trigger looks again; an ok day stays ok (at 23:58, the last
                # trigger, a trade since then reaches the record the next day as a gap, as before)
                log.warning("%s: tradebook check failed: %s", today, type(e).__name__)
                fetched = {}
        else:
            fetched = _fetch(home, today, started, log, report, broker, record)
        if fetched is None:
            return
        if check and not fetched:  # _fetch stopped after the tradebook: nothing to record
            log.info("%s: nothing new in Angel One's tradebook; nothing to do", today)
            report.lines.clear()
            report.partial, report.quiet = False, True
            return
        kind = ("special" if market.is_special_day(today) else "trading") if trading else "holiday" if holiday else "closed"
        try:
            fills = tradebook_rows(fetched["tradebook"], today, known) if "tradebook" in fetched else []
        except ValueError as e:  # the raw reply is kept for the probe and the parser fix
            report.error = str(e)
            record([], "failed", {"error": str(e)})
            return
        if skipped := unknown_exchanges(fetched.get("tradebook", [])):
            lines.append(f"TRADES NOT RECORDED on {', '.join(skipped)}: an exchange this sync does not know; book them by hand")
            report.partial = True
        # without the day's fills, holdings would turn today's trades into missed ones, and a retry would then book them twice
        observed = contracts = None
        try:
            if "holdings" in fetched and "tradebook" in fetched:
                observed = observed_positions(fetched["holdings"], fetched.get("positions", []), cfg["observedQtyFields"], known)
            if "positions" in fetched and "tradebook" in fetched:
                contracts = observed_contracts(fetched["positions"])
        except ValueError as e:  # a holdings or positions reply that doesn't read only skips reconciling: the fills still count
            observed = contracts = None
            lines.append(f"HOLDINGS NOT READ ({e}): the day's fills are recorded; reconciliation waits for a reply that reads")
            report.partial = True
        _record(cfg, today, now.strftime("%H:%M"), kind, home, log, report, market, store, charges, fills, observed, contracts,
                fetched.get("funds"), known, run_id, record)
    except Exception as e:
        report.error = report.error or f"{e}" or repr(e)
        try:  # the risk gate reads this row (unless the run was recorded before the error, in its exports or backup)
            if not any(r.id == run_id for r in store.runs(COMMAND)):
                record([], "failed", {"error": report.error})
        except Exception as again:  # the first error is the one to report
            log.warning("the failed run row was not written: %r", again)
        raise


def _new_fills(rows: list[dict], today: str, known, store: EventStore, log) -> bool:
    """Whether the tradebook has a fill the record does not hold yet (after the day's ok run). A reply that does not
    read is no new fill here: a full sync would fail on it, and this check must not turn an ok day into a failed one."""
    try:
        keys = {f["key"] for f in tradebook_rows(rows, today, known)}
    except ValueError as e:
        log.warning("%s: tradebook check: %s", today, e)
        return False
    return bool(keys - {e.key for _, e in store.events(PORTFOLIO)}) or bool(unknown_exchanges(rows))  # the full sync names those


def _fetch(home: Path, today: str, started: str, log, report, broker, record, want: Callable[[list], bool] | None = None) -> dict | None:
    """endpoint -> rows of each endpoint that answered (each raw reply kept in snapshots/); None when the login failed (its
    failed run row written). One endpoint's failure, of any kind, leaves it out and the others are still fetched.
    want: when given, stop after the tradebook (return {}) unless want(its rows) is true, or when it or the login fails: a
    holiday syncs only if something traded, an ok day only if a fill came in since (no failed row on either)."""
    fetched, failed = {}, []
    try:
        broker.login()
        for name in FETCH_ORDER:
            try:
                fetched[name] = getattr(broker, name)()
            except BrokerError as e:
                failed.append(f"{name} ({e.code})")
                log.warning("%s fetch failed: %r", name, e.code)
                if want and name == "tradebook":  # can't tell whether anything traded: the next trigger looks again
                    return {}
                continue
            except LoginFailed:  # a failed re-login mid-fetch fails the run, as the first login does
                raise
            except Exception as e:  # noqa: BLE001 - an unexpected reply is that endpoint failing; the others still count
                failed.append(f"{name} ({type(e).__name__})")
                log.warning("%s fetch failed: %s", name, type(e).__name__)
                if want and name == "tradebook":
                    return {}
                continue
            if want and name == "tradebook" and not want(fetched[name]):
                return {}
            snap = {"fetchedAt": started, "endpoint": name, "rows": fetched[name]}
            write_text_atomic(home / "snapshots" / f"{name}_{today}.json", json.dumps(snap))
        try:
            if "tradebook" in fetched:  # without the day's fills the record's cash is behind, and every trade would look like a gap
                fetched["funds"] = broker.funds()
        except Exception as e:  # noqa: BLE001 - the cash line only informs: a failure here, a login's too, never touches the sync
            log.warning("funds fetch failed: %s", type(e).__name__)
    except LoginFailed as e:
        if want:  # a holiday or an ok day: no failed row (the risk gate reads the newest); the next trigger tries again
            log.warning("tradebook check: %s", e)
            return {}
        report.error = str(e)
        record([], "failed", {"error": str(e)})
        return None
    finally:
        broker.logout()
    report.lines.append("Fetched: " + ", ".join(n for n in FETCH_ORDER if n in fetched) + (f"; FAILED: {', '.join(failed)}" if failed else ""))
    report.partial = bool(failed)
    return fetched


def _record(cfg, today, now_hhmm, kind, home, log, report, market, store, charges, fills, observed, contracts, funds, known, run_id, record) -> None:
    lines = report.lines
    stored = {e.key: e for _, e in store.events(PORTFOLIO)}
    first = not reconciled_before(store)
    prev = last_synced(store, before=today)
    grace = cfg["actionGraceDays"]
    actions: list[Event] = []
    back = lambda d, n=grace: (date.fromisoformat(d) - timedelta(days=n)).isoformat()  # noqa: E731 - a short local date step
    if not first:  # the first sync's seed shows every action before its day; that day's own come with the seed (below)
        book = replay.load(store, PORTFOLIO)
        held = {t for part in ("strategy", "own") for t in book.positions(part) if instruments.is_delivery(t)}  # the store's shares only
        inferred = [x.day for x in stored.values() if x.kind == "Split" and x.source == "BROKER_AVG" and x.key not in book.voided]
        # an inferred split waits for the store's own
        window = max(back(first_reconciled_day(store), 1), min(prev or today, _actions_after(store, today, grace), *map(back, inferred)))
        actions = _store_actions(market, book, stored, held, window, today)
        # with the new actions: the shares of one learned past its grace may have been guessed to be a missed buy already
        trial = _Run(replay.load(store, PORTFOLIO, then=actions), dict(stored), run_id)
        for e in actions:
            trial.add(e)
        trial.settle()
        waiting = {e.get("ticker"): e.day for e in actions if e.kind in ("Split", "Bonus")} | awaiting_since(store, today)
        actions += _counted_twice(trial.book, trial.stored, waiting, observed, today, grace)
    book = replay.load(store, PORTFOLIO, then=actions)  # a Reverse of an earlier inferred split replays the whole log
    run = _Run(book, stored, run_id)
    inputs_dir = home / "inputs"

    def soft(name: str, read: Callable[[], list[Event]]) -> list[Event]:
        """An input file that does not read is a digest line and a partial run: the day's fills are still recorded."""
        try:
            return read()
        except ValueError as e:
            lines.append(f"INPUT NOT READ ({name}): {e}")
            report.partial = True
            return []

    if first:
        seeds = inputs.read_seed(Path(cfg["seedFile"]), lambda t: nse_symbol(t, known), today, known, market, lines)
        for e in seeds:
            run.add(e)
        run.settle()
        # an action with the go-live day as its ex-date is not in the seeded holdings yet (the depository credits it days later)
        actions = [e for e in market.actions({e.get("ticker") for e in seeds}, back(today, 1), today)
                   if e.key not in stored and (e.kind not in ("Split", "Bonus", "Demerger") or _held_before(run.book, e))]
    path = Path(cfg["cashFlowsFile"])
    imported = {k: e for k, e in stored.items() if e.kind == "CashFlow"}

    def read_flows() -> list[Event]:
        return inputs.read_cash_flows(path, imported, today)

    new_flows = read_flows() if first else soft(path.name, read_flows)  # the first sync needs its opening cash: an error fails it
    if first and not any(e.get("type") == "OPENING" for e in [*imported.values(), *new_flows]):
        raise ValueError(f"{path}: the OPENING row (the cash at the start of the record) is needed before the first sync")
    withdrawals = [e for e in new_flows if e.get("type") == "WITHDRAWAL"]  # after the day's trades: a sale may pay for one
    for e in new_flows:
        if e not in withdrawals:
            run.add(e)
    for e in actions:
        run.add(e)
    lines += [f"DEMERGER {e.get('ticker')} {e.day}: its cost is now 1/{float(e.get('ratio')):.3g} of before (from prices; the company's letter gives the"
              " exact split); the new company's shares join your own holdings when Angel One credits them" for e in actions if e.kind == "Demerger"]
    lines += [f"COUNTED_TWICE {e.key.removeprefix('REV-TWICE-')[:-11]}: a missed trade was guessed from holdings that showed a split or bonus too; it is taken "
              "back, and what was really traded is booked from Angel One's quantity" for e in actions if e.key.startswith("REV-TWICE-")]
    if any(e.kind == "Reverse" and not e.key.startswith("REV-TWICE-") for e in actions):
        lines.append("STORE_ACTION " + ", ".join(e.get("ticker") for e in actions if e.kind in ("Split", "Bonus") and
                                                  any(r.key == f"REV-{e.key}" for r in actions))
                     + ": the store's split or bonus replaced the one guessed from Angel One's quantity")
    ratios = {e.get("ticker"): (float(e.get("ratio")), e.day) for e in sorted([*stored.values(), *actions], key=lambda x: x.day)
              if e.kind in ("Split", "Bonus") and e.source == "STORE_ACTION" and e.day <= today and e.key not in run.book.voided}  # newest per ticker

    ignore = frozenset(cfg["ignoreSymbols"])
    groups: dict[tuple[str, str, str], list[dict]] = {}
    for f in sorted(fills, key=lambda f: (f["fill_time"] == "", f["fill_time"], f["key"])):  # oldest first (untimed last): they meet the signal first
        groups.setdefault((f["ticker"], f["side"], f.get("exchange", "NSE")), []).append(f)  # charges per exchange: an order goes to one
    without_signal, own_fills = set(), set()  # own_fills: the shares traded today and booked, all or some, to the own part
    next_day = market.next_trading_day
    for (ticker, side, _), rows in sorted(groups.items(), key=lambda kv: (kv[0][1] != "BUY", kv[0])):  # buys first, as a session settles
        delivery = instruments.is_delivery(ticker)  # an intraday trade or a contract is always the own part's
        # a fill an earlier run today booked keeps its parts and charges (its facts are still compared); new fills share the rest
        booked = [sum(float(run.stored[k].get("charges")) for k in _part_keys(f["key"]) if k in run.stored) if f["key"] in run.stored else None
                  for f in rows]
        for f, cost in zip(rows, charges.group(side, rows, booked), strict=True):
            if f["key"] in run.stored:  # rebuilt as booked then, so a changed fact (quantity, price, time, order) is refused
                parts = [(run.stored[k].part, int(run.stored[k].get("qty")), float(run.stored[k].get("charges")))
                         for k in _part_keys(f["key"]) if k in run.stored]
                if sum(n for _, n, _ in parts) != f["qty"]:
                    raise ValueError(f"event {f['key']!r} of {PORTFOLIO!r} is already recorded with other values: nothing written "
                                     f"(the record has {sum(n for _, n, _ in parts)} shares, Angel One now reports {f['qty']})")
            else:
                if not delivery:
                    split = [("own", f["qty"])]
                elif side == "BUY":  # above the signal's quantity: the strategy part keeps the fill's key, the rest is "<key>-OWN"
                    split = split_buy(book, ticker, today, f["qty"], next_day, ignore)
                else:
                    split, flags = split_sell(book, ticker, today, f["qty"], ignore)
                    without_signal.update(flags)
                lead = cost if len(split) == 1 else round(cost * split[0][1] / f["qty"], 2)
                parts = [(p, n, lead if i == 0 else cost - lead) for i, (p, n) in enumerate(split)]
            # NSE delivery fills keep their payload as before (a same-day rerun across this change compares equal)
            extra = {} if (f.get("segment"), f.get("exchange")) in (("DELIVERY", "NSE"), (None, None)) else \
                {k: f[k] for k in ("exchange", "segment", "expiry") if f.get(k)}
            if delivery and ticker not in ignore and any(p == "own" for p, _, _ in parts):
                own_fills.add(ticker)
            for i, (p, n, share) in enumerate(parts):
                value = n * f["price"]
                run.add(Event(PORTFOLIO, p, today, "Buy" if side == "BUY" else "Sell", f["key"] if i == 0 else f"{f['key']}-{p.upper()}",
                              {"ticker": ticker, "qty": n, "price": f["price"], "charges": share,
                               "cashDelta": -(value + share) if side == "BUY" else value - share, "fillTime": f["fill_time"],
                               "orderId": f["order_id"], "brokerSymbol": f["broker_symbol"], **extra}, "FILL"))
    run.settle()
    for e in converted(run.book, today, run_id):  # an intraday buy still open at the day's end was converted to delivery
        run.add(e)
    run.settle()
    lines += [f"INTRADAY_SHORT_OPEN {t}: {-p.qty} share(s) sold intraday and not bought back by the day's end; check with Angel One"
              for t, p in sorted(run.book.positions("own").items()) if instruments.is_intraday(t) and p.qty < 0]
    lines += [f"BSE_SYMBOL {t}: bought or sold on BSE under a symbol the store does not have, so it is recorded on its own and valued "
              "at Angel One's price; if it is an NSE stock under another name, tell Claude"
              for t in sorted({f["ticker"] for f in fills if f.get("exchange") == "BSE" and f.get("segment") == "DELIVERY"} - set(known))]
    lines += [f"CHECK_UNITS {t}: currency and commodity quantities are recorded as units; if the contract note counts lots, tell Claude"
              for t in sorted({f["ticker"] for f in fills if instruments.exchange_of(f["ticker"]) in (*instruments.CURRENCY, *instruments.COMMODITY)})]
    for e in withdrawals:
        problem = inputs.withdrawal_problem(e, run.book.cash)
        if problem is None:
            run.add(e)
        elif first:
            raise ValueError(f"{path}: {problem}")
        else:
            lines.append(f"INPUT NOT READ ({path.name}): {problem}")
            report.partial = True
    moves = {k: e for k, e in stored.items() if e.kind == "Move"}
    for e in soft("moves.csv", lambda: inputs.read_moves(inputs_dir / "moves.csv", book, market.close_on, moves, today)):
        run.add(e)
    fixes = {k: e for k, e in stored.items() if e.kind == "Correct"}
    for e in soft("corrections.csv", lambda: inputs.read_corrections(inputs_dir / "corrections.csv", book, fixes, today)):
        run.add(e)
    run.settle()

    prices = last_known_prices(home / "snapshots", known)
    expiry_of = {e.get("ticker"): e.get("expiry") for e in sorted(run.stored.values(), key=lambda x: x.day) if e.get("expiry")}
    exp, exp_lines = close_expired(run.book, expiry_of, today, run_id, prices.get)
    for e in exp:
        run.add(e)
    run.settle()
    lines += exp_lines
    held_back: set[str] = set()
    awaiting: dict[str, str] = {}
    if contracts is not None:
        adj, adj_lines = reconcile_contracts(run.book, contracts, expiry_of, today, run_id, prices.get)
        for e in adj:
            run.add(e)
        run.settle()
        lines += adj_lines
    if observed is not None:
        adj, adj_lines, held_back, awaiting = reconcile(run.book, observed, today, run_id, prices.get,
                                                        lambda t: market.day_bar(t, today), ratios, first, ignore, grace_days=grace,
                                                        waiting_since=awaiting_since(store, today), next_day=next_day, synced=prev)
        for e in adj:
            run.add(e)
        run.settle()
        lines += adj_lines
    else:
        lines.append("Holdings or tradebook not fetched: reconciliation skipped; a retry today, or the next sync, reconciles")
    late = evening_open(run.book, fills, now_hhmm)
    if late:  # their tradebook is final only after their own close: the scheduled sync runs again until LAST_TRIGGER
        lines.append(f"EVENING SESSION open on {', '.join(late)}: trades after this sync are read by the next one today (until "
                     f"{LAST_TRIGGER}); any after that reach the record as a gap the next day")
    early = kind in ("trading", "special") and now_hhmm < EQUITY_CLOSE
    if early:  # a sync by hand in market hours: partial, so the evening's scheduled sync still runs and reads the rest of the day
        lines.append(f"TRADING SESSION open: synced at {now_hhmm} IST, before the {EQUITY_CLOSE} close; the evening's sync reads the "
                     "rest of the day's trades")
    special = kind in ("special", "holiday") and now_hhmm < LAST_TRIGGER  # sessions that can run into the evening: every trigger syncs again
    if kind == "special" and special:  # Muhurat is in the evening
        lines.append(f"SPECIAL SESSION today: its hours may run into the evening, so each scheduled run syncs again until {LAST_TRIGGER}")
    if kind == "holiday":
        lines.append("NSE HOLIDAY: synced for the day's trades on the exchanges still open (MCX, NCO and the like)"
                     + (f"; each scheduled run syncs again until {LAST_TRIGGER}" if special else ""))
    report.partial = report.partial or bool(held_back) or observed is None or bool(late) or early or special
    gaps = [d for d in _days_between(prev, today) if market.is_trading_day(d)] if prev else []
    if gaps:
        lines.append("Trading days with no sync (their fills were never fetched; reconcile books them): " + ", ".join(gaps))

    cash, cash_lines = cash_check(book.cash, funds, store, today)
    lines += cash_lines

    added = record(run.events, "partial" if report.partial else "ok",
                   {"reconciled": observed is not None, "events": len(run.events), "heldBack": sorted(held_back), "awaiting": awaiting,
                    "missedDays": gaps, "storedThrough": market.stored_through(), **cash},
                   {"day": today, "state": book.snapshot()})
    try:
        exports.refresh(home, book, market, today, frozenset(k for k, e in run.stored.items() if e.kind == "WriteOff"), prices)
    except (OSError, ValueError) as e:  # a copy open in Excel: the record is written; the copies catch up on the next run
        log.warning("exports not written: %r", e)
        report.partial = True
        lines.append(f"Exports not written ({e}); they catch up on the next run")
    try:
        store.backup(home / "backups" / f"portfolio_{today}.sqlite")
        housekeeping(home, date.fromisoformat(today), cfg)
    except OSError as e:
        log.warning("backup or housekeeping failed: %r", e)
        lines.append("Backup or purge failed; see the log")

    if own_fills and (day := _no_engine_run(run.book, market, today)):
        lines.append(f"NO_ENGINE_RUN {day}: the record holds no orders of that evening (the Engine did not run, or the record was put back from "
                     f"an earlier backup), so today's {', '.join(sorted(own_fills))} went to your own part; if it was the strategy's, move it with moves.csv")
    lines += [f"SELL_WITHOUT_SIGNAL {f.split(':', 1)[1]}: a sale with no open sell order, booked from the strategy part"
              for f in sorted(without_signal)]
    lines += [f"FLAG {f}" for f in sorted(set(run.flags))]
    estimated = sorted(k for k in book.estimated if k not in book.corrected)
    if estimated:
        lines.append("ESTIMATED sales awaiting your correction (inputs/corrections.csv): " + ", ".join(estimated))
    n_fills = sum(1 for e in added if e.kind in ("Buy", "Sell") and e.source == "FILL")
    lines.append(f"Events recorded {len(added)} (fills {n_fills}); "
                 f"holdings: strategy {len(book.positions('strategy'))}, own {len(book.positions('own'))}; cash {book.cash:.2f}")
    report.block.update(eventsRecorded=len(added), heldBack=sorted(held_back), estimatedSales=len(estimated), missedTradingDays=gaps,
                        strategyHoldings=len(book.positions("strategy")), ownHoldings=len(book.positions("own")), cash=book.cash, **cash)
