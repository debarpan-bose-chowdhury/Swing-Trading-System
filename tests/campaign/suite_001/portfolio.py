"""Suite 1, the portfolio record (portfolio/, doc/portfolio/): the real live record read through `python -m portfolio` and
portfolio.api (FIFO lots, NAV, cash, realised P&L, the go-live record, the own part), the charge model against the costs file and
India's statutory rates, the corporate-action rules on lots, and, on copies only, what a person or a crash can do to the record
(a broken seed, a hand-edited or cut-short file, locks left behind, writers at once, an input file without its OPENING row).

Read cases report pass or fail with symbols, days and keys only: never an amount, a quantity or a secret. Every case that writes,
breaks or races works on a copy of the sandbox's portfolio home in its own scratch folder, so the suite's shared sandbox stays
whole, with the packaged settings (no overlay, so no mail) and no SMTP login. The api code runs in the portfolio's own
environment (portfolio\\.venv), as the scheduled task does. tests/portfolio_e2e plays the person on a test record of its own; this
module reads the live record itself and breaks copies in ways that runner does not.
"""

from __future__ import annotations

import ast
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import textwrap
from datetime import date
from pathlib import Path

from tests.campaign import bench
from tests.campaign.bench import Context, Skip, case, check, now_ist

AREA = "portfolio"
PF = ("PORTFOLIO_HOME",)
PFMD = ("PORTFOLIO_HOME", "MARKETDATA_HOME")
BROKER_MD = ("MARKETDATA_HOME", "broker")
RECORD = "portfolio.sqlite"

# What every api call starts with (portfolio environment, repository on sys.path): one JSON line out, or {"skip": why}.
PRELUDE = '''
import json, math, sys
from datetime import date, datetime, timedelta, timezone
from portfolio.api import (Book, Event, RunRecord, anniversary, charges, cost_model, exists, flow_between, holding_is_long,
                           nav_row, open_portfolio, store_actions)
from portfolio.core import instruments
IST = timezone(timedelta(hours=5, minutes=30))
TODAY = datetime.now(IST).date().isoformat()

def out(**kw):
    print(json.dumps(kw, default=str))
    sys.exit(0)

def skip(why):
    out(skip=why)

def live():
    if not exists():
        skip("no portfolio record on this PC yet (python -m portfolio sync makes it)")
    return open_portfolio("live")

def market():
    from marketdata.api import MarketData
    try:
        return MarketData.open()
    except FileNotFoundError as e:
        skip(f"no market data store ({type(e).__name__})")

def near(a, b, tol=0.01):
    return abs(float(a) - float(b)) <= tol

def parts(book):
    return [(part, t, p) for part in ("strategy", "own") for t, p in sorted(book.positions(part).items())]

def play(book, events):
    """Apply events as a stored log is replayed (core.book.fold): the session closes when the day moves on and at the end."""
    day = None
    for e in events:
        if day is not None and e.day != day and book.pending:
            book.close_session()
        day = e.day
        book.apply(e)
    if book.pending:
        book.close_session()
    return book

def buy(t, qty, price, day, part="strategy", key=None):
    return Event("t", part, day, "Buy", key or f"B-{t}-{day}-{part}-{qty}",
                 {"ticker": t, "qty": qty, "price": price, "charges": 0.0, "cashDelta": -qty * price}, "FILL")

def sell(t, qty, price, day, part="strategy", key=None):
    return Event("t", part, day, "Sell", key or f"S-{t}-{day}-{part}-{qty}",
                 {"ticker": t, "qty": qty, "price": price, "charges": 0.0, "cashDelta": qty * price}, "FILL")

def good_day(p):
    day = p.last_good_sync_day()
    if day is None:
        skip("the record has no ok or partial sync yet")
    return day
'''


# --- helpers -----------------------------------------------------------------------------------------------------------
def ask(ctx: Context, code: str, env: dict | None = None, timeout: float = 900) -> dict:
    """Run code after PRELUDE in the portfolio environment; its JSON line, or Skip when it says skip."""
    res = ctx.api("portfolio", PRELUDE + textwrap.dedent(code), env=env, timeout=timeout)
    if isinstance(res, dict) and "skip" in res:
        raise Skip(res["skip"])
    if not isinstance(res, dict):
        raise RuntimeError(f"the api code printed {res!r}, not an object")
    return res


def with_args(code: str, **args: object) -> str:
    """code with ARGS (a dict of plain values) defined first."""
    return f"ARGS = json.loads({json.dumps(args)!r})\n" + textwrap.dedent(code)


def need_record(ctx: Context) -> Path:
    home = ctx.real("PORTFOLIO_HOME")
    if not (home / RECORD).is_file():
        raise Skip(f"no {RECORD} in PORTFOLIO_HOME yet (the first sync makes it)")
    return home


def home_copy(ctx: Context, name: str = "pf") -> Path:
    """A copy of the sandbox's portfolio home in this case's scratch folder (logs, backups, exports, raw replies and locks left out),
    so a case that breaks it leaves the suite's sandbox whole."""
    src = ctx.sandbox / "portfolio"
    if not (src / RECORD).is_file():
        raise Skip("the sandbox holds no portfolio record (PORTFOLIO_HOME has none on this PC)")
    dst = ctx.scratch / name
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("logs", "backups", "exports", "snapshots", "*.lock", "*.tmp", "*.takeover",
                                                            "last_mail.json"))
    return dst


def env_at(ctx: Context, home: Path, broker: bool = False, **extra: str | None) -> dict[str, str]:
    """The sandbox's environment with the portfolio home at home, the packaged settings (no overlay: no mail, input files in the
    home) and no SMTP login, so nothing a sandbox case runs can mail Deba. Without broker the Angel One secrets are out of reach too
    (none in the environment, MARKETDATA_CREDENTIALS naming no file), so a lock or a check that fails can't log in to the account."""
    hide = {} if broker else {**dict.fromkeys(bench.SECRET_VARS), "MARKETDATA_CREDENTIALS": str(ctx.scratch / "no-credentials.env")}
    return ctx.env(**{"PORTFOLIO_HOME": str(home), "PORTFOLIO_CONFIG": None, "SMTP_USER": None, "SMTP_PASSWORD": None, **hide, **extra})


def overlay(ctx: Context, settings: dict, name: str = "overlay.json") -> Path:
    path = ctx.scratch / "conf" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(settings), encoding="utf-8")
    return path


def tail(r: bench.Result, n: int = 400) -> str:
    return f"exit {r.code}: {(r.out + r.err).strip()[-n:]}"


def secrets_of(ctx: Context, leave_out: tuple[str, ...] = ()) -> list[str]:
    return [v for k in bench.SECRET_VARS if k not in leave_out and len(v := ctx.env_real.get(k, "")) >= 4]


def leaked(secrets: list[str], text: str) -> int:
    """How many of secrets text shows. A long secret counts anywhere; a short one (a 4-digit MPIN, a client code) only as a whole
    token, not inside a longer word, number, date or time, so an order id or a timestamp that happens to hold its digits is no leak."""
    def shown(s: str) -> bool:
        if len(s) >= 8:
            return s in text
        return re.search(rf"(?<![0-9A-Za-z.:/-]){re.escape(s)}(?![0-9A-Za-z.:/-])", text) is not None
    return sum(1 for s in secrets if shown(s))


def own_python(ctx: Context) -> list[str]:
    exe = ctx.python("portfolio")
    if len(exe) != 1:
        raise Skip("portfolio\\.venv is not built (uv sync --frozen --project portfolio): a process this case kills must be Python itself")
    return exe


def lock_with(home: Path, text: str) -> Path:
    lock = home / "writer.lock"
    lock.write_text(text, encoding="utf-8")
    return lock


def dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def sleeper() -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])


def tamper(home: Path, sql: str) -> None:
    """A hand edit in a SQLite tool: the triggers that refuse it dropped first."""
    con = sqlite3.connect(home / RECORD)
    try:
        con.execute("DROP TRIGGER IF EXISTS events_no_update")
        con.execute("DROP TRIGGER IF EXISTS events_no_delete")
        con.execute(sql)
        con.commit()
    finally:
        con.close()


def checkpointed(home: Path) -> None:
    """Fold the WAL into the main file of a copy, so a cut or an edit of portfolio.sqlite is all there is."""
    con = sqlite3.connect(home / RECORD)
    try:
        con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        con.close()
    for extra in ("-wal", "-shm"):
        (home / (RECORD + extra)).unlink(missing_ok=True)


def count(home: Path, sql: str) -> int:
    con = sqlite3.connect(home / RECORD)
    try:
        return con.execute(sql).fetchone()[0]
    finally:
        con.close()


def events_of(home: Path) -> int:
    return count(home, "SELECT COUNT(*) FROM events")


def today_ist() -> str:
    return now_ist().date().isoformat()


# =====================================================================================================================
# The real record (read only)
# =====================================================================================================================

# architecture.md §5, cli.py:272-278: verify walks the hash chain and replays every portfolio against its snapshots
@case("S1-PF-001", area=AREA, angle="data", severity="high", needs=PF, title="The live record verifies",
      expected="python -m portfolio verify exits 0 and prints 'verified: N events, M snapshots'")
def real_verifies(ctx: Context) -> None:
    need_record(ctx)
    r = ctx.run("portfolio", "verify")
    check(r.code == 0 and r.out.startswith("verified:"), tail(r), "verify names the first bad seq; restore from backups (guide §10)")


# cli.py:250-256 (status --json's object), guide §8
@case("S1-PF-002", area=AREA, angle="support", needs=PF, title="status --json has its documented shape and says the record verifies",
      expected="exit 0; keys home, verified, verify, lastSync, cash, strategy, own, estimatedSales, liveStrategy; verified true")
def status_shape(ctx: Context) -> None:
    need_record(ctx)
    r = ctx.run("portfolio", "status", "--json")
    doc = r.json()
    keys = {"home", "verified", "verify", "lastSync", "cash", "strategy", "own", "estimatedSales", "liveStrategy"}
    got = sorted(doc) if isinstance(doc, dict) else type(doc).__name__
    check(r.code == 0 and isinstance(doc, dict) and set(doc) == keys and doc.get("verified") is True,
          f"exit {r.code}; keys {got}; verified {doc.get('verified') if isinstance(doc, dict) else None}")


# store/replay.py:23-46: the book is the newest snapshot plus the events after it; book(upto) replays the whole log
@case("S1-PF-003", area=AREA, angle="data", severity="high", needs=PF, title="The book from the snapshot equals a full replay of the log",
      expected="Portfolio.book() and Portfolio.book(upto='9999-12-31') give the same snapshot, key by key")
def snapshot_is_replay(ctx: Context) -> None:
    res = ask(ctx, """
        with live() as p:
            a, b = p.book().snapshot(), p.book(upto="9999-12-31").snapshot()
        out(bad=sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k)))
    """)
    check(not res["bad"], f"state keys that differ: {res['bad']}", "a snapshot that disagrees with its log: run verify, restore if it fails")


# core/book.py:1-6 and architecture §4 ("the lot quantities add up to the position after every session")
@case("S1-PF-004", area=AREA, angle="data", severity="high", needs=PF, title="Every position's lots add up to its quantity, in both parts",
      expected="for every holding of the strategy and own parts, the lots' quantities sum to the position's (a short's to its size)")
def lots_add_up(ctx: Context) -> None:
    res = ask(ctx, """
        with live() as p:
            book = p.book()
        out(bad=[f"{part}:{t}" for part, t, pos in parts(book) if sum(l.qty for l in pos.lots) != abs(pos.qty)])
    """)
    check(not res["bad"], f"lots do not add up for {res['bad']}")


# ADR 0002 and core/lots.py:66-84 (reduce_fifo takes lots[0]: the deque must be oldest first)
@case("S1-PF-005", area=AREA, angle="market", severity="high", needs=PF, title="Lots are kept oldest first, so a sale takes the oldest (FIFO)",
      expected="in every position the lots' acquired dates never go down")
def lots_oldest_first(ctx: Context) -> None:
    res = ask(ctx, """
        with live() as p:
            book = p.book()
        out(bad=[f"{part}:{t}" for part, t, pos in parts(book) if [l.acquired for l in pos.lots] != sorted(l.acquired for l in pos.lots)])
    """)
    check(not res["bad"], f"lots out of date order in {res['bad']}", "a sale would take a newer lot first: wrong tax term and P&L")


# core/lots.py:13-20, core/events.py:22 (SOURCES), ADR 0002
@case("S1-PF-006", area=AREA, angle="data", needs=PF, title="Every open lot is sane: whole shares, a price, charges, a real day",
      expected="each lot: whole quantity above 0, finite price and charges of 0 or more, an ISO acquired day not after today, a known source")
def lot_sanity(ctx: Context) -> None:
    res = ask(ctx, """
        from portfolio.core.events import SOURCES
        with live() as p:
            book = p.book()
        bad = []
        for part, t, pos in parts(book):
            for l in pos.lots:
                ok = (isinstance(l.qty, int) and l.qty > 0 and math.isfinite(l.price) and l.price >= 0 and math.isfinite(l.cps)
                      and l.cps >= 0 and l.source in SOURCES)
                try:
                    ok = ok and date.fromisoformat(l.acquired).isoformat() == l.acquired and l.acquired <= TODAY
                except (TypeError, ValueError):
                    ok = False
                if not ok:
                    bad.append(f"{part}:{t}:{l.lot_id}")
        out(bad=bad[:20])
    """)
    check(not res["bad"], f"lots that are not sane: {res['bad']}")


# ADR 0012 Shorts: "A delivery share never goes short: an oversold delivery sale stays an OVERSELL flag"
@case("S1-PF-007", area=AREA, angle="market", severity="high", needs=PF, title="No delivery share is ever held short",
      expected="every delivery holding (not INTRADAY: and not a contract) in either part has a quantity above 0")
def no_delivery_short(ctx: Context) -> None:
    res = ask(ctx, """
        with live() as p:
            book = p.book()
        out(bad=[f"{part}:{t}" for part, t, pos in parts(book) if instruments.is_delivery(t) and pos.qty <= 0])
    """)
    check(not res["bad"], f"delivery shares short or at 0: {res['bad']}")


# ADR 0012 Parts: "Only delivery shares can be the strategy's. Intraday trades and contracts always go to the own part."
@case("S1-PF-008", area=AREA, angle="architect", severity="high", needs=PF, title="The strategy part holds delivery shares only",
      expected="no INTRADAY:<symbol> and no <exchange>:<contract> ticker in the strategy part")
def strategy_only_delivery(ctx: Context) -> None:
    res = ask(ctx, """
        with live() as p:
            book = p.book()
        out(bad=sorted(t for t in book.positions("strategy") if not instruments.is_delivery(t)))
    """)
    check(not res["bad"], f"in the strategy part: {res['bad']}")


# ADR 0012 Intraday left open; services/sync.py:218-233 (converted): an intraday buy still held at the day's end becomes delivery
@case("S1-PF-009", area=AREA, angle="market", needs=PF, title="No intraday long is left open after a sync",
      expected="no INTRADAY:<symbol> position above 0 (the sync converts it to the own part's delivery shares)")
def intraday_converted(ctx: Context) -> None:
    res = ask(ctx, """
        with live() as p:
            own = p.book().positions("own")
        out(bad=sorted(t for t, pos in own.items() if instruments.is_intraday(t) and pos.qty > 0))
    """)
    check(not res["bad"], f"intraday longs still open: {res['bad']}")


# ADR 0012 Expiry; core/instruments.py:92-100; core/reconcile.py:207-226 (close_expired)
@case("S1-PF-010", area=AREA, angle="market", needs=PF, title="No contract is held past its expiry",
      expected="no own-part contract whose expiry has passed by the newest good sync day (NFO/BFO: on the day; evening exchanges: the day after)")
def contracts_closed_at_expiry(ctx: Context) -> None:
    res = ask(ctx, """
        with live() as p:
            book, day, evs = p.book(), good_day(p), p.events()
        expiry = {e.get("ticker"): e.get("expiry") for e in sorted(evs, key=lambda x: x.day) if e.get("expiry")}
        held = [t for t, pos in book.positions("own").items() if instruments.is_derivative(t) and pos.qty != 0]
        if not held:
            skip("no contract is held")
        out(bad=sorted(t for t in held if instruments.expired(expiry.get(t, ""), day, t)))
    """)
    check(not res["bad"], f"contracts held past expiry: {res['bad']}", "close_expired should have closed them (EXPIRED line)")


# core/lots.py:48-50 (piece_pnl): (sell - buy) x qty less both sides' charges
@case("S1-PF-011", area=AREA, angle="economist", severity="high", needs=PF, title="Every realised piece's P&L is price gain less both sides' charges",
      expected="each piece: pnl = (sell_price - buy_price) x qty - (buy_cps + sell_cps) x qty, within a paisa")
def piece_pnl_formula(ctx: Context) -> None:
    res = ask(ctx, """
        with live() as p:
            pieces = p.book().pieces
        if not pieces:
            skip("nothing has been sold yet")
        bad = [f"{pc.ticker}:{pc.sell_key}" for pc in pieces
               if not near(pc.pnl, (pc.sell_price - pc.buy_price) * pc.qty - (pc.buy_cps + pc.sell_cps) * pc.qty)]
        out(bad=bad[:20])
    """)
    check(not res["bad"], f"pieces whose P&L is not the formula's: {res['bad']}")


# core/lots.py:61-63 (more than 12 months is long term), ADR 0002 (each lot's own date), core/lots.py:99-100 (a short is never long)
@case("S1-PF-012", area=AREA, angle="economist", severity="high", needs=PF, title="Each realised piece's tax term follows its own lot's date",
      expected="a long piece's flag equals holding_is_long(buy day, sell day) (more than 12 months); a short's is never long")
def piece_terms(ctx: Context) -> None:
    res = ask(ctx, """
        with live() as p:
            pieces = p.book().pieces
        if not pieces:
            skip("nothing has been sold yet")
        bad = [f"{pc.ticker}:{pc.sell_key}" for pc in pieces if (pc.long if pc.short else pc.long != holding_is_long(pc.buy_day, pc.sell_day))]
        out(bad=bad[:20])
    """)
    check(not res["bad"], f"pieces with the wrong tax term: {res['bad']}", "the 12-month test must use the lot's own buy day")


# services/exports.py:71-89 (journal_rows: one row per piece, trade_id <sell key>#n, net_pl the piece's P&L)
@case("S1-PF-013", area=AREA, angle="economist", needs=PF, title="The journal is the realised pieces: one row each, unique ids, the same P&L",
      expected="Portfolio.journal_rows(): as many rows as pieces, unique trade_ids, sum of net_pl equal to the pieces' P&L (paise rounding aside)")
def journal_is_pieces(ctx: Context) -> None:
    res = ask(ctx, """
        with live() as p:
            book = p.book()
            rows = p.journal_rows(book)
        if not book.pieces:
            skip("nothing has been sold yet")
        ids = [r["trade_id"] for r in rows]
        total = sum(float(r["net_pl"]) for r in rows)
        out(rows=len(rows), pieces=len(book.pieces), unique=len(set(ids)) == len(ids),
            same=near(total, sum(pc.pnl for pc in book.pieces), 0.005 * len(rows) + 0.01))
    """)
    check(res["rows"] == res["pieces"] and res["unique"] and res["same"],
          f"rows {res['rows']} for {res['pieces']} pieces; unique ids {res['unique']}; P&L sums agree {res['same']}")


# core/view.py:101-107 (nav = positions_value + cash; the own part never in NAV), ADR 0005, guide §11
@case("S1-PF-014", area=AREA, angle="economist", severity="high", needs=PFMD,
      title="NAV is cash plus the strategy holdings' value; the own part is not in it",
      expected="Portfolio.view at the newest good sync day's closes: nav = cash + sum of strategy holdings' values; holdings() is the strategy part "
               "and own_holdings() the own part, with the book's quantities")
def nav_relation(ctx: Context) -> None:
    res = ask(ctx, """
        md = market()
        with live() as p:
            day, book = good_day(p), p.book()
            held = {t for _, t, _ in parts(book) if instruments.is_delivery(t)}
            view = p.view(day, store_actions(md, "live").closes(held, day))
        hv, ov = view.holdings(), view.own_holdings()
        out(nav=near(view.nav, view.cash + sum(h.value for h in hv.values())),
            strategy=sorted(hv) == sorted(book.positions("strategy")), own=sorted(ov) == sorted(book.positions("own")),
            qty=[t for t, h in [*hv.items(), *ov.items()] if h.qty != book.positions(h.part)[t].qty])
    """)
    check(res["nav"] and res["strategy"] and res["own"] and not res["qty"],
          f"nav = cash + holdings {res['nav']}; strategy tickers match {res['strategy']}; own match {res['own']}; quantity differs {res['qty']}")


# core/view.py:70-80 (value = qty x the price used; unrealised = value - qty x avg; lots' long_from = anniversary + 1 day)
@case("S1-PF-015", area=AREA, angle="economist", needs=PFMD, title="Each holding's value, unrealised P&L and lots are consistent",
      expected="value = qty x close when priced at the close; unrealised = value - qty x avg_cost; lot quantities add to the holding; each lot's "
               "long_from is the day after its 12-month anniversary")
def holding_consistency(ctx: Context) -> None:
    res = ask(ctx, """
        md = market()
        with live() as p:
            day, book = good_day(p), p.book()
            view = p.view(day, store_actions(md, "live").closes({t for _, t, _ in parts(book) if instruments.is_delivery(t)}, day))
        bad = []
        for h in [*view.holdings().values(), *view.own_holdings().values()]:
            ok = near(h.unrealised, h.value - h.qty * h.avg_cost) and sum(l.qty for l in h.lots) == abs(h.qty)
            ok = ok and (h.priced != "close" or near(h.value, h.qty * h.close))
            ok = ok and all(l.long_from == (anniversary(date.fromisoformat(l.acquired)) + timedelta(days=1)).isoformat() for l in h.lots)
            if not ok:
                bad.append(f"{h.part}:{h.ticker}")
        out(bad=bad)
    """)
    check(not res["bad"], f"holdings that do not add up: {res['bad']}")


# app/adapters/record.py:128-132 (Valued carries positionsValue, nav, cash), core/valuation.py:13-20 (nav = positions value + cash)
@case("S1-PF-016", area=AREA, angle="economist", needs=PF, title="Each recorded NAV row is positions value plus cash",
      expected="every Valued event in force that carries cash: nav = positionsValue + cash (within 2 paise of rounding)")
def valued_rows_add_up(ctx: Context) -> None:
    res = ask(ctx, """
        with live() as p:
            vals = p.book().valuations
        rows = [(d, v) for d, v in sorted(vals.items()) if v.get("cash") is not None]
        if not rows:
            skip("the live run has recorded no NAV row yet")
        out(bad=[d for d, v in rows if not near(v.get("nav"), float(v.get("positionsValue")) + float(v.get("cash")), 0.02)])
    """)
    check(not res["bad"], f"NAV rows that do not add up on {res['bad']}")


# core/valuation.py:1-20: twr = previous twr x (nav - flow) / previous nav; the first row starts at 1
@case("S1-PF-017", area=AREA, angle="economist", severity="high", needs=PF, title="The time-weighted index chains from one NAV row to the next",
      expected="for consecutive Valued rows: twr = prev twr x (nav - flow) / prev nav (relative 1e-6); the first row's twr is 1")
def twr_chain(ctx: Context) -> None:
    res = ask(ctx, """
        with live() as p:
            rows = sorted(p.book().valuations.items())
        if len(rows) < 2:
            skip("fewer than two NAV rows")
        bad = [] if near(rows[0][1].get("twrIndex"), 1.0, 1e-9) else [rows[0][0]]
        for (_, a), (d, b) in zip(rows, rows[1:]):
            if float(a.get("nav")) <= 0:
                continue
            want = float(a.get("twrIndex")) * (float(b.get("nav")) - float(b.get("flow"))) / float(a.get("nav"))
            if abs(float(b.get("twrIndex")) - want) > 1e-6 * max(1.0, abs(want)):
                bad.append(d)
        out(bad=bad[:20])
    """)
    check(not res["bad"], f"the index breaks its chain on {res['bad']}")


# app/services/run.py:307 (flow = flow_between(book flows, previous NAV day, day)), core/valuation.py:23-25
@case("S1-PF-018", area=AREA, angle="economist", needs=PF, title="Each NAV row's flow is the record's external flows since the row before",
      expected="for consecutive Valued rows: flow = sum of the book's external flows dated in (previous day, day], within a paisa")
def valued_flows(ctx: Context) -> None:
    res = ask(ctx, """
        with live() as p:
            book = p.book()
        rows = sorted(book.valuations.items())
        if len(rows) < 2:
            skip("fewer than two NAV rows")
        out(bad=[d for (a, _), (d, v) in zip(rows, rows[1:]) if not near(v.get("flow"), flow_between(book.flows, a, d))][:20])
    """)
    check(not res["bad"], f"NAV rows whose flow is not the record's flows on {res['bad']}",
          "a flow booked after its day's NAV row (a late action or move) moves the index; say which")


# services/inputs.py:129-133 (exactly one OPENING; a row before it is refused), core/events.py:150-158
@case("S1-PF-019", area=AREA, angle="data", severity="high", needs=PF, title="The record has exactly one OPENING cash flow and nothing before it",
      expected="one CashFlow of type OPENING in live; no cash flow dated before it; every cash flow in the strategy part")
def one_opening(ctx: Context) -> None:
    res = ask(ctx, """
        with live() as p:
            voided = p.book().voided
            flows = [e for e in p.events() if e.kind == "CashFlow" and e.key not in voided]
        opening = [e for e in flows if e.get("type") == "OPENING"]
        first = opening[0].day if len(opening) == 1 else None
        out(openings=len(opening), early=sorted(e.day for e in flows if first and e.day < first), parts=sorted({e.part for e in flows}))
    """)
    check(res["openings"] == 1 and not res["early"] and res["parts"] == ["strategy"],
          f"OPENING rows {res['openings']}; flows dated before it on {res['early']}; parts {res['parts']}")


# services/simulate.py (SIMULATED fills are the shadow's and paper portfolios'), app/adapters/record.py:104-132 (Intents of the strategy part)
@case("S1-PF-020", area=AREA, angle="architect", needs=PF, title="The live record holds no simulated fill, and every order intent is the strategy's",
      expected="no SIMULATED event in the live portfolio; every Intent event of live is in the strategy part")
def live_is_not_simulated(ctx: Context) -> None:
    res = ask(ctx, """
        with live() as p:
            evs = p.events()
        out(sim=sorted({e.key for e in evs if e.source == "SIMULATED"})[:10],
            own_intents=sorted(e.key for e in evs if e.kind == "Intent" and e.part != "strategy")[:10])
    """)
    check(not res["sim"] and not res["own_intents"], f"simulated events {res['sim']}; own-part intents {res['own_intents']}")


# ADR 0005 Consequences and core/routing.py:11-15 and 64-74: a sale goes to the strategy part up to its open SELL intents first; the own part is
# never sold for a strategy's order
@case("S1-PF-021", area=AREA, angle="architect", severity="high", needs=PF, title="Deba's own part is never sold for a strategy's order",
      expected="on every day the own part sold a share, the strategy part sold at least min(its open SELL intents' room, what it held, the day's "
               "total sale) of that share first")
def own_never_sold_for_strategy(ctx: Context) -> None:
    res = ask(ctx, """
        from portfolio import config
        ignore = set(config.load_config()["ignoreSymbols"])
        with live() as p:
            evs = [e for e in p.events() if e.kind in ("Buy", "Sell") and e.source in ("FILL", "ESTIMATED") and instruments.is_delivery(e.get("ticker"))]
            days = sorted({(e.day, e.get("ticker")) for e in evs if e.kind == "Sell" and e.part == "own" and e.get("ticker") not in ignore})
            if not days:
                skip("the own part has never sold a share")
            bad = []
            for day, t in days:
                prev = p.book(upto=(date.fromisoformat(day) - timedelta(days=1)).isoformat())
                today = [e for e in evs if e.day == day and e.get("ticker") == t]
                room = sum(prev.intent_left.get(x.key, 0) for x in prev.open_intents(day) if x.part == "strategy" and x.get("side") == "SELL"
                           and x.get("ticker") == t and x.get("executionDate") <= day)
                held = prev.held(t, "strategy") + sum(int(e.get("qty")) for e in today if e.kind == "Buy" and e.part == "strategy")
                sold = sum(int(e.get("qty")) for e in today if e.kind == "Sell")
                mine = sum(int(e.get("qty")) for e in today if e.kind == "Sell" and e.part == "strategy")
                if mine < min(room, held, sold):
                    bad.append(f"{day}:{t}")
        out(bad=bad[:20])
    """)
    check(not res["bad"], f"own shares sold while the strategy's sell order had room: {res['bad']}", "moves.csv moves them back; fix the routing")


# services/sync.py:488-490: a fill split between parts keeps its key for the first part and adds -OWN for the own part's share
@case("S1-PF-022", area=AREA, angle="architect", severity="low", needs=PF, title="Every split fill's own share has its first part",
      expected="each Buy or Sell key ending in -OWN has an event under the key without it, of the same kind and ticker, in the strategy part")
def split_fill_keys(ctx: Context) -> None:
    res = ask(ctx, """
        with live() as p:
            evs = {e.key: e for e in p.events()}
        own = [e for k, e in evs.items() if k.endswith("-OWN") and e.kind in ("Buy", "Sell")]
        if not own:
            skip("no fill was split between the parts")
        bad = [e.key for e in own if (b := evs.get(e.key.removesuffix("-OWN"))) is None or b.part != "strategy" or b.kind != e.kind
               or b.get("ticker") != e.get("ticker")]
        out(bad=bad[:20])
    """)
    check(not res["bad"], f"split fills without their strategy part: {res['bad']}")


# api.py:103-119 and ADR 0013: a GoLive event only when the strategy or version changes; live_strategy() is the newest
@case("S1-PF-023", area=AREA, angle="data", needs=PF, title="The go-live record keeps changes only, and its newest is the live strategy",
      expected="no two GoLive events in a row with the same (strategy, version); live_strategy() is the last GoLive event's; its since is not after today")
def go_live_record(ctx: Context) -> None:
    res = ask(ctx, """
        with live() as p:
            voided = p.book().voided
            evs = [e for e in p.events() if e.kind == "GoLive" and e.key not in voided]
            now = p.live_strategy()
        if not evs:
            out(ok=now is None, repeats=[], last=True, future=False)
        pairs = [(e.get("strategy"), e.get("version")) for e in evs]
        out(ok=True, repeats=[evs[i].day for i in range(1, len(pairs)) if pairs[i] == pairs[i - 1]],
            last=now is not None and (now["strategy"], now["version"], now["since"]) == (*pairs[-1], evs[-1].day),
            future=now is not None and now["since"] > TODAY)
    """)
    check(res["ok"] and not res["repeats"] and res["last"] and not res["future"],
          f"repeated go-lives on {res['repeats']}; newest is live_strategy {res['last']}; since after today {res['future']}")


# cli.py:248-256 (status reads the same record through the same calls as the api)
@case("S1-PF-024", area=AREA, angle="support", needs=PF, title="status --json agrees with portfolio.api on the last sync and the live strategy",
      expected="status --json lastSync (day, status) and liveStrategy equal Portfolio.last_sync() and Portfolio.live_strategy()")
def status_matches_api(ctx: Context) -> None:
    need_record(ctx)
    doc = ctx.run("portfolio", "status", "--json").json()
    res = ask(ctx, """
        with live() as p:
            last, ls = p.last_sync(), p.live_strategy()
        out(last=None if last is None else {"day": last.summary.get("day"), "status": last.status}, live=ls)
    """)
    seen = None if doc.get("lastSync") is None else {k: doc["lastSync"].get(k) for k in ("day", "status")}
    check(seen == res["last"] and doc.get("liveStrategy") == res["live"], f"status {seen}, {doc.get('liveStrategy')}; api {res['last']}, {res['live']}")


# health.py:83-107 (fresh: the newest good sync covers the newest trading day whose window, 23:59 IST, has closed), ADR 0010
@case("S1-PF-025", area=AREA, angle="support", severity="high", needs=PFMD, title="The record is synced up to the last closed trading day",
      expected="the newest ok or partial sync day is on or after the newest trading day (store calendar) whose sync window has closed")
def synced_up_to_date(ctx: Context) -> None:
    res = ask(ctx, """
        cal = store_actions(market(), "live")
        now = datetime.now(IST)
        day = now.date() if now.strftime("%H:%M") >= "23:59" else now.date() - timedelta(days=1)
        for _ in range(30):
            if cal.is_trading_day(day.isoformat()):
                break
            day -= timedelta(days=1)
        with live() as p:
            good = p.last_good_sync_day()
        out(expected=day.isoformat(), good=good)
    """)
    check(res["good"] is not None and res["good"] >= res["expected"], f"newest good sync {res['good']}, expected {res['expected']} or later",
          "the PC was off all evening or the sync failed: run python -m portfolio sync; check the task")


# services/sync.py:271-273 and 329-336 (each run row: day, status ok/partial/failed; a failed row carries its error), core/ports.py:461-470
@case("S1-PF-026", area=AREA, angle="support", needs=PF, title="Every sync run row is well formed and a failed one says why",
      expected="each sync run: status ok, partial or failed; an ISO summary day; started not after finished; a failed row has an error")
def run_rows(ctx: Context) -> None:
    res = ask(ctx, """
        with live() as p:
            runs = p.runs("sync")
        if not runs:
            skip("no sync has run")
        bad = []
        for r in runs:
            day = r.summary.get("day")
            ok = r.status in ("ok", "partial", "failed") and isinstance(day, str) and len(day) == 10 and r.started <= r.finished
            if not (ok and (r.status != "failed" or r.summary.get("error"))):
                bad.append(f"{day}:{r.status}")
        out(bad=bad[:20])
    """)
    check(not res["bad"], f"run rows that are not well formed: {res['bad']}")


# architecture §5 (a backup after each sync), services/sync.py:242-252 (backupRetentionDays kept, the newest always), guide §2
@case("S1-PF-027", area=AREA, angle="support", needs=PF, title="A backup exists for the newest good sync day and old ones are purged",
      expected="<home>/backups/portfolio_<newest good sync day>.sqlite exists; none older than backupRetentionDays (a day's slack) but the newest")
def backups_kept(ctx: Context) -> None:
    home = need_record(ctx)
    res = ask(ctx, """
        from portfolio import config
        with live() as p:
            out(day=good_day(p), keep=config.load_config()["backupRetentionDays"])
    """)
    names = sorted(n for f in (home / "backups").glob("portfolio_*.sqlite") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", n := f.stem.removeprefix("portfolio_")))
    cutoff = date.fromisoformat(res["day"]).toordinal() - res["keep"] - 1
    old = [n for n in names[:-1] if date.fromisoformat(n).toordinal() < cutoff]
    check(res["day"] in names and not old, f"backups for {names[-3:] if names else 'none'}; newest good sync {res['day']}; older than kept {old[:5]}")


# guide §10 (restore: copy the newest good file from backups over portfolio.sqlite and run verify)
@case("S1-PF-028", area=AREA, angle="support", severity="high", needs=PF, title="The newest backup is a record that verifies",
      expected="a copy of the newest <home>/backups/portfolio_<date>.sqlite, as the restore step makes it, passes python -m portfolio verify")
def backup_verifies(ctx: Context) -> None:
    home = need_record(ctx)
    found = sorted((home / "backups").glob("portfolio_*.sqlite"))
    if not found:
        raise Skip("no backup yet")
    where = ctx.scratch / "restored"
    where.mkdir()
    shutil.copy2(found[-1], where / RECORD)
    r = ctx.run("portfolio", "verify", env=ctx.env(sandbox=False, PORTFOLIO_HOME=str(where), PORTFOLIO_CONFIG=None))
    check(r.code == 0 and r.out.startswith("verified:"), f"{found[-1].name}: {tail(r)}", "the restore path in guide §10 would not work")


# CLAUDE.md (PORTFOLIO_HOME outside OneDrive and the repo), store/sqlite.py:65-74
@case("S1-PF-029", area=AREA, angle="security", severity="high", needs=PF, title="The real record lives outside the repository and OneDrive",
      expected="PORTFOLIO_HOME resolves outside the repository and has no OneDrive folder in its path")
def home_outside(ctx: Context) -> None:
    home = ctx.real("PORTFOLIO_HOME").resolve()
    inside = home == ctx.repo.resolve() or ctx.repo.resolve() in home.parents
    check(not inside and not any("onedrive" in part.lower() for part in home.parts), f"PORTFOLIO_HOME is {home}")


# CLAUDE.md "The broker client is read only: never add an order, GTT or portfolio-write route"; adapters/angelone.py:28-36
@case("S1-PF-030", area=AREA, angle="security", severity="high", title="The portfolio code names no broker route but the six read routes",
      expected="every '/rest/...' path in portfolio/*.py is login, logout, getHolding, getPosition, getTradeBook or getRMS")
def no_order_route(ctx: Context) -> None:
    allowed = {"/rest/auth/angelbroking/user/v1/loginByPassword", "/rest/secure/angelbroking/user/v1/logout",
               "/rest/secure/angelbroking/portfolio/v1/getHolding", "/rest/secure/angelbroking/order/v1/getPosition",
               "/rest/secure/angelbroking/order/v1/getTradeBook", "/rest/secure/angelbroking/user/v1/getRMS"}
    found = set()
    for path in (ctx.repo / "portfolio").rglob("*.py"):
        if ".venv" not in path.parts:
            found |= {(path.name, m) for m in re.findall(r"/rest/[A-Za-z0-9/_.-]+", path.read_text(encoding="utf-8"))}
    check(found and all(m in allowed for _, m in found), f"routes outside the read set: {sorted(x for x in found if x[1] not in allowed)}")


# CLAUDE.md ("never log or store a secret"), adapters/angelone.py:9 (tokens never logged), guide §2 (logs/)
@case("S1-PF-031", area=AREA, angle="security", severity="high", needs=PF, title="No secret or session token is in the record's logs",
      expected="no ANGEL_*/SMTP_* value from this PC, no 'Bearer ' and no jwtToken in <home>/logs/*.log")
def logs_hold_no_secret(ctx: Context) -> None:
    logs = sorted((ctx.real("PORTFOLIO_HOME") / "logs").glob("*.log"))
    if not logs:
        raise Skip("no log yet")
    secrets = secrets_of(ctx)
    bad = [f.name for f in logs if (t := f.read_text(encoding="utf-8", errors="replace"))
           and (leaked(secrets, t) or "Bearer " in t or "jwtToken" in t)]
    check(not bad, f"logs holding a secret or a token: {bad[:10]}", "never log a secret; remove those lines")


# services/sync.py:376-378 (raw replies kept in snapshots/), adapters/angelone.py:148 (the token is kept in memory only). The client
# code is left out: it is the account's login name, which Angel One's own replies may carry, not a credential
@case("S1-PF-032", area=AREA, angle="security", severity="high", needs=PF, title="No secret or session token is in the raw replies kept",
      expected="no ANGEL_API_KEY, MPIN, TOTP secret or SMTP_* value, no jwtToken, refreshToken or feedToken in <home>/snapshots/*.json")
def snapshots_hold_no_secret(ctx: Context) -> None:
    files = sorted((ctx.real("PORTFOLIO_HOME") / "snapshots").glob("*.json"))
    if not files:
        raise Skip("no raw reply kept yet")
    secrets = secrets_of(ctx, leave_out=("ANGEL_CLIENT_CODE",))
    bad = [f.name for f in files if (t := f.read_text(encoding="utf-8", errors="replace"))
           and (leaked(secrets, t) or any(w in t for w in ("jwtToken", "refreshToken", "feedToken")))]
    check(not bad, f"raw replies holding a secret or a token: {bad[:10]}")


# services/probe.py:1-5 and 22-41 (field names and types, never values), guide §4 step 5
@case("S1-PF-033", area=AREA, angle="security", severity="high", needs=("broker",), title="probe prints field names and types, never a value",
      expected="every probe line is an endpoint's row count, a field with its type names, a MISSING or no-rows note, or the verdict; no secret value")
def probe_shows_no_value(ctx: Context) -> None:
    r = ctx.run("portfolio", "probe", timeout=300)
    shape = re.compile(r"^(\w+: \d+ row\(s\)|\w+: FAILED \S+|  \S+: [A-Za-z/]+|  MISSING expected fields: [\w, ]+|  no rows, .*|probe: .*)$")
    odd = [i for i, line in enumerate(r.out.splitlines(), 1) if line.strip() and not shape.match(line)]
    shown = leaked(secrets_of(ctx), r.out + r.err)
    check(not odd and not shown, f"exit {r.code}; lines of another shape: {odd[:10]}; secret values shown: {shown}",
          "probe must print names and types only")


# guide §4 step 5 and services/probe.py:38-41 (a field the sync relies on that is missing is a problem: exit 1)
@case("S1-PF-034", area=AREA, angle="support", needs=("broker",), title="probe finds every field the sync relies on",
      expected="python -m portfolio probe exits 0 with 'probe: ok' and no MISSING or FAILED line")
def probe_fields(ctx: Context) -> None:
    r = ctx.run("portfolio", "probe", timeout=300)
    missing = [line.strip() for line in r.out.splitlines() if "MISSING" in line or "FAILED" in line]
    check(r.code == 0 and "probe: ok" in r.out, f"exit {r.code}; {missing[:6] or r.err.strip()[-200:]}", "fix the field mapping before trusting the sync")


# api.py:165-181 and cli.py:156-162 (check: no network, no writes; unset secrets are a note naming them, never their values)
@case("S1-PF-035", area=AREA, angle="support", needs=PF, title="check passes on this PC and shows no secret",
      expected="python -m portfolio check exits 0 with 'portfolio: check ok'; a note names unset secrets only by name")
def check_on_beast(ctx: Context) -> None:
    r = ctx.run("portfolio", "check")
    shown = leaked(secrets_of(ctx), r.out + r.err)
    check(r.code == 0 and "check ok" in r.out and not shown, f"exit {r.code}; secret values shown {shown}; {r.err.strip()[-300:]}")


# cli.py:257-269 and guide §8 (status: the record and whether it verifies, the last sync, the live strategy, cash and holdings)
@case("S1-PF-036", area=AREA, angle="support", severity="low", needs=PF, title="status reads as the guide says",
      expected="exit 0; lines starting 'record ', 'last sync: ', 'live strategy: ', 'cash ' (then any ESTIMATED line)")
def status_text(ctx: Context) -> None:
    need_record(ctx)
    r = ctx.run("portfolio", "status")
    lines = r.out.splitlines()
    heads = ("record ", "last sync: ", "live strategy: ", "cash ")
    check(r.code == 0 and len(lines) >= 4 and all(line.startswith(h) for line, h in zip(lines, heads, strict=False)),
          f"exit {r.code}; line starts {[line.split(':')[0][:14] for line in lines[:5]]}")


# health.py (the portfolio's own health in the health contract: schema health/1, checks ready/intact/fresh, ok and degraded exit 0)
@case("S1-PF-037", area=AREA, angle="support", needs=PFMD, title="portfolio health --json reports the record intact and fresh",
      expected="schema health/1, layer portfolio; checks inputs (ready), record verifies (intact), last sync (fresh); none failed or unknown; exit 0")
def health_report(ctx: Context) -> None:
    r = ctx.run("portfolio", "health", "--json")
    doc = r.json()
    by = {c.get("name"): c.get("status") for c in doc.get("checks", [])} if isinstance(doc, dict) else {}
    bad = {k: v for k, v in by.items() if v not in ("ok", "degraded")}
    check(r.code == 0 and isinstance(doc, dict) and doc.get("schema") == "health/1" and {"inputs", "record verifies", "last sync"} <= set(by)
          and not bad, f"exit {r.code}; checks {by}")


# core/reconcile.py:13-14 (MISSED_SELL: Angel One holds fewer), adapters/angelone.py:287-292 (t1quantity counts only once configured)
@case("S1-PF-038", area=AREA, angle="market", severity="high", needs=PF, title="Shares waiting for T+1 settlement are never booked as a missed sale",
      expected="on a day whose kept holdings reply shows t1quantity above 0 for a share, the record booked no ESTIMATED missed sale of it "
               "(unless observedQtyFields counts t1quantity)")
def t1_not_missed_sale(ctx: Context) -> None:
    files = sorted((ctx.real("PORTFOLIO_HOME") / "snapshots").glob("holdings_*.json"))
    if not files:
        raise Skip("no holdings reply kept yet")
    t1 = {}
    for f in files:
        try:
            rows = json.loads(f.read_text(encoding="utf-8")).get("rows") or []
        except ValueError:
            continue
        t1[f.stem.removeprefix("holdings_")] = sorted({re.sub(r"-[A-Z]{2}$", "", str(r.get("tradingsymbol"))) for r in rows
                                                        if str(r.get("t1quantity") or "0").strip() not in ("", "0", "0.0")})
    res = ask(ctx, with_args("""
        from portfolio import config
        if "t1quantity" in config.load_config()["observedQtyFields"]:
            skip("observedQtyFields counts t1quantity")
        with live() as p:
            keys = {e.key for e in p.events() if e.kind == "Sell" and e.source == "ESTIMATED"}
        out(bad=sorted(f"{d}:{t}" for d, ts in ARGS["t1"].items() for t in ts if any(k.startswith(f"ADJ-{d}-{t}-ESTIMATED-") for k in keys)))
    """, t1=t1))
    check(not res["bad"], f"T+1 shares booked as missed sales: {res['bad']}", "count t1quantity (observedQtyFields) or reconcile after settlement")


# adapters/marketdata.py:60-79 (each event is the store's action: ACT-<ticker>-<ex_date>-<kind>), ADR 0004
@case("S1-PF-039", area=AREA, angle="data", needs=PFMD, title="Every corporate action in the record is one the market data store has",
      expected="each STORE_ACTION Split, Bonus, Demerger or Dividend in live matches a store action of its ticker, ex-date and kind, with the same "
               "ratio or amount per share")
def record_actions_in_store(ctx: Context) -> None:
    res = ask(ctx, """
        md = market()
        with live() as p:
            evs = [e for e in p.events() if e.source == "STORE_ACTION" and e.kind in ("Split", "Bonus", "Demerger", "Dividend")]
        if not evs:
            skip("the record holds no corporate action from the store")
        bad = []
        for e in evs:
            rows = [r for r in md.actions([e.get("ticker")], start=e.day, end=e.day, basis="raw").itertuples(index=False)
                    if r.ex_date == e.day and r.kind == e.kind.lower()]
            want = float(e.get("perShare") if e.kind == "Dividend" else e.get("ratio"))
            got = [float(r.amount if e.kind == "Dividend" else r.ratio) for r in rows]
            if not any(abs(g - want) <= 1e-9 * max(1.0, abs(want)) for g in got):
                bad.append(f"{e.get('ticker')}:{e.day}:{e.kind}")
        out(bad=bad[:20])
    """)
    check(not res["bad"], f"record actions the store does not have (or has with another value): {res['bad']}")


# ADR 0004 and ADR 0009 (each sync books the store's actions of the held tickers since the first reconciled day, each on the lots bought
# before its ex-date); services/sync.py:151-166. Only actions the store knew the day before the newest good sync count: the evening update
# (20:30) can learn of an action after that day's sync (16:30), and the next sync books it (a dividend never makes a retry sync again)
@case("S1-PF-040", area=AREA, angle="data", severity="high", needs=PFMD, title="Every store action on a held share since go-live is in the record",
      expected="for each delivery share held now, every store split, bonus, demerger or dividend the store knew the day before the newest good "
               "sync, with an ex-date from the first reconciled sync to that sync, on a share with a lot bought before the ex-date, is in the "
               "record (key ACT-<ticker>-<ex>-<kind>)")
def store_actions_in_record(ctx: Context) -> None:
    res = ask(ctx, """
        md = market()
        with live() as p:
            book, keys, last = p.book(), {e.key for e in p.events()}, good_day(p)
            rec = sorted(r.summary.get("day") for r in p.runs("sync") if r.status in ("ok", "partial") and r.summary.get("reconciled"))
        if not rec:
            skip("no sync has reconciled yet")
        lots = {}
        for part, t, pos in parts(book):
            if instruments.is_delivery(t):
                lots.setdefault(t, []).extend(l.acquired for l in pos.lots)
        known = md.as_of((date.fromisoformat(last) - timedelta(days=1)).isoformat())  # what the store had learnt before that sync
        bad = []
        for t, days in sorted(lots.items()):
            for r in known.actions([t], start=rec[0], end=last, basis="raw").itertuples(index=False):
                if rec[0] <= r.ex_date <= last and any(d < r.ex_date for d in days) and f"ACT-{t}-{r.ex_date}-{r.kind}" not in keys:
                    bad.append(f"{t}:{r.ex_date}:{r.kind}")
        out(bad=bad[:20])
    """)
    check(not res["bad"], f"store actions missing from the record: {res['bad']}", "a split or dividend not booked leaves lots and cash wrong")


# core/lots.py:147-158 and ADR 0002 (a bonus lot is zero-cost, dated the ex-date)
@case("S1-PF-041", area=AREA, angle="market", needs=PF, title="Every bonus lot is zero-cost and dated its ex-date",
      expected="each open lot whose id is a Bonus event's key (<key>:<part>) has price 0, charges 0 and the Bonus event's day")
def bonus_lots(ctx: Context) -> None:
    res = ask(ctx, """
        with live() as p:
            book = p.book()
            bonus = {e.key: e.day for e in p.events() if e.kind == "Bonus"}
        lots = [(part, t, l) for part, t, pos in parts(book) for l in pos.lots if l.lot_id.rsplit(":", 1)[0] in bonus]
        if not lots:
            skip("no bonus lot is held")
        out(bad=[f"{part}:{t}" for part, t, l in lots if l.price != 0 or l.cps != 0 or l.acquired != bonus[l.lot_id.rsplit(":", 1)[0]]])
    """)
    check(not res["bad"], f"bonus lots with a cost or another date: {res['bad']}")


# ADR 0009 table (CREDIT_OVERDUE: the record holds a split or bonus Angel One has not credited after the grace) and its Context (the
# depository credits within days): a ticker held back for an action months old is a trade the reconcile mistook for a credit
@case("S1-PF-042", area=AREA, angle="market", severity="high", needs=PF, title="No ticker is held back for a credit months after its action",
      expected="each ticker the newest sync held back (heldBack) has its newest store split or bonus within 3 x actionGraceDays of that sync day")
def held_back_recent(ctx: Context) -> None:
    res = ask(ctx, """
        from portfolio import config
        grace = config.load_config()["actionGraceDays"]
        with live() as p:
            last = p.last_sync()
            acts = {}
            for e in p.events():
                if e.kind in ("Split", "Bonus") and e.source == "STORE_ACTION":
                    acts[e.get("ticker")] = max(acts.get(e.get("ticker"), ""), e.day)
        held = (last.summary.get("heldBack") or []) if last else []
        if not held:
            skip("the newest sync held nothing back")
        day = date.fromisoformat(last.summary.get("day"))
        out(old=sorted(t for t in held if t in acts and (day - date.fromisoformat(acts[t])).days > 3 * grace))
    """)
    check(not res["old"], f"held back for an action long past: {res['old']}", "a real sale or buy is being mistaken for an uncredited split or bonus")


# core/charges.py:8-11 (brokerage per order, DP per scrip and day, split by value), services/sync.py:466-468 (charged per group)
@case("S1-PF-043", area=AREA, angle="market", needs=PF, title="Each day's NSE delivery fills are charged as the cost model says",
      expected="for each (ticker, day, side) of NSE delivery fills dated on or after the costs file's asOf, the charges booked sum to "
               "Charges.group_total of those fills (brokerage per order id, DP once a sale day), within 5 paise")
def fills_charged_by_model(ctx: Context) -> None:
    res = ask(ctx, """
        ch, model = charges(), cost_model()
        with live() as p:
            evs = [e for e in p.events() if e.kind in ("Buy", "Sell") and e.source == "FILL" and not e.get("exchange")
                   and instruments.is_delivery(e.get("ticker")) and e.day >= model.get("asOf", "0000")]
        if not evs:
            skip("no NSE delivery fill since the cost model's asOf")
        groups, booked = {}, {}
        for e in evs:
            g = (e.get("ticker"), e.day, e.kind.upper())
            row = groups.setdefault(g, {}).setdefault(e.key.removesuffix("-OWN"), {"qty": 0, "price": float(e.get("price")),
                                                                                  "order_id": e.get("orderId") or ""})
            row["qty"] += int(e.get("qty"))
            booked[g] = booked.get(g, 0.0) + float(e.get("charges"))
        out(bad=[f"{t}:{d}:{s}" for (t, d, s), rows in groups.items() if not near(booked[(t, d, s)], ch.group_total(s, list(rows.values())), 0.05)][:20])
    """)
    check(not res["bad"], f"fills charged otherwise than the model: {res['bad']}", "say whether costs.json changed since, else fix the charging")


# adapters/angelone.py:247-253 (a fill's key is its broker fill id, else a 16-hex hash of order, time, quantity and price, so a rerun finds
# the same fill once). Two keys that are both broker fill ids are two trades (an order can fill twice in one second at one price); a
# fill booked twice is one under its id and one under the hash (a reply that lacked the id once)
@case("S1-PF-044", area=AREA, angle="data", severity="high", needs=PF, title="No broker fill is booked twice under two keys",
      expected="no FILL event keyed by the hash shares ticker, side, day, order id, fill time, quantity and price with another FILL event")
def no_double_fills(ctx: Context) -> None:
    res = ask(ctx, """
        import re
        hashed = lambda k: re.fullmatch(r"FILL-\\d{4}-\\d{2}-\\d{2}-(?=[0-9]*[a-f])[0-9a-f]{16}", k) is not None
        with live() as p:
            evs = [e for e in p.events() if e.kind in ("Buy", "Sell") and e.source == "FILL" and not e.key.endswith("-OWN")]
        seen, bad = {}, []
        for e in evs:
            sig = (e.get("ticker"), e.kind, e.day, e.get("orderId"), e.get("fillTime"), e.get("qty"), e.get("price"))
            if e.get("fillTime") and sig in seen and seen[sig] != e.key and (hashed(e.key) or hashed(seen[sig])):
                bad.append(f"{e.day}:{e.get('ticker')}")
            seen[sig] = e.key
        out(bad=bad[:20])
    """)
    check(not res["bad"], f"fills booked twice: {res['bad']}")


# guide §7 (the five Excel copies, rewritten after each sync), services/exports.py:25-30 (their columns)
@case("S1-PF-045", area=AREA, angle="support", needs=PF, title="The Excel copies are there, with the documented columns and every holding",
      expected="<home>/exports has holdings, lots, journal, nav and cash .csv with their header rows; holdings.csv has one row per holding of both parts")
def exports_present(ctx: Context) -> None:
    home = need_record(ctx)
    heads = {"holdings.csv": "part,ticker,qty,avg_cost,opened,days_held,close,value,unrealised_pnl,unrealised_pct,source,priced",
             "lots.csv": "part,ticker,lot_id,qty,price,charges_per_share,acquired,long_term_from,unrealised_pnl",
             "journal.csv": "trade_id,sell_key,part,ticker,direction,qty,entry_date,entry_price,exit_date,exit_price,pl,pl_pct,charges,net_pl,term,"
                            "source,notes,reason,tags",
             "nav.csv": "date,positions_value,cash,nav,flow,twr_index", "cash.csv": "date,kind,ticker,amount"}
    wrong, rows = [], 0
    for name, head in heads.items():
        f = home / "exports" / name
        text = f.read_text(encoding="utf-8-sig") if f.is_file() else ""
        if text.splitlines()[:1] != [head]:
            wrong.append(name)
        if name == "holdings.csv":
            rows = max(0, len([x for x in text.splitlines() if x.strip()]) - 1)
    doc = ctx.run("portfolio", "status", "--json").json()
    held = len(doc.get("strategy") or {}) + len(doc.get("own") or {})
    check(not wrong and rows == held, f"missing or another header: {wrong}; holdings.csv rows {rows} for {held} holdings")


# CONVENTIONS §4 (log files <package>_<stage>_<date>.log), cli.py:32 and 123-135 (sync keeps <home>/logs/portfolio_sync_<IST date>.log)
@case("S1-PF-046", area=AREA, angle="support", severity="low", needs=PF, title="The newest good sync left its day's log",
      expected="<home>/logs/portfolio_sync_<newest good sync day>.log exists")
def sync_log_kept(ctx: Context) -> None:
    home = need_record(ctx)
    day = ask(ctx, "with live() as p:\n    out(day=good_day(p))\n")["day"]
    check((home / "logs" / f"portfolio_sync_{day}.log").is_file(), f"no portfolio_sync_{day}.log in the home's logs folder")


# ADR 0010 and services/schedule.py:1-12 (the task's action, triggers and logon type)
@case("S1-PF-047", area=AREA, angle="support", title="The installed Portfolio Sync task runs the portfolio's own Python as documented",
      expected="the task's action is portfolio\\.venv\\Scripts\\python.exe with -m portfolio sync --scheduled in the folder of one clone; triggers "
               "daily, 23:58, start-up and log-on; S4U; IgnoreNew")
def task_as_documented(ctx: Context) -> None:
    if sys.platform != "win32":
        raise Skip("Task Scheduler is Windows only")
    done = subprocess.run(["schtasks", "/Query", "/TN", "Portfolio Sync", "/XML"], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        raise Skip("the Portfolio Sync task is not installed (python -m portfolio schedule --install)")
    xml = done.stdout
    named = re.search(r"<WorkingDirectory>(.+?)</WorkingDirectory>", xml)
    clone = Path(named[1]) if named else ctx.repo  # the clone the tasks run from need not be the one under test
    want = {"own python": f"{clone}\\portfolio\\.venv\\scripts\\python.exe".lower() in xml.lower(), "args": "-m portfolio sync --scheduled" in xml,
            "folder": named is not None and (clone / "portfolio" / "__main__.py").is_file(), "23:58": "T23:58:00" in xml, "boot": "<BootTrigger>" in xml,
            "logon": "<LogonTrigger>" in xml, "S4U": "<LogonType>S4U</LogonType>" in xml, "IgnoreNew": "IgnoreNew" in xml}
    check(all(want.values()), f"not as documented: {[k for k, v in want.items() if not v]}", "python -m portfolio schedule --install again")


# guide §5 ("make it first with uv sync --frozen --project portfolio; schedule --install refuses until it exists"), ADR 0011
@case("S1-PF-048", area=AREA, angle="support", title="The portfolio's own environment exists for the scheduled task",
      expected="portfolio/.venv has its Python (Scripts\\python.exe on Windows)")
def own_venv(ctx: Context) -> None:
    exe = ctx.repo / "portfolio" / ".venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    check(exe.is_file(), f"{exe} is missing", "uv sync --frozen --project portfolio")


# CONVENTIONS §7: app/, backtest/ and hpo/ reach the portfolio only through portfolio.api, its adapters, portfolio.sim and the core, never its
# store, services or config; CLAUDE.md (the Engine uses portfolio.api only; the risk manager its public modules)
@case("S1-PF-049", area=AREA, angle="architect", severity="high", title="No other layer imports the portfolio's store, services or config",
      expected="no module outside portfolio/ and tests/ imports portfolio.store, .services, .config, .cli, .files or .credentials")
def no_reach_in(ctx: Context) -> None:
    private = ("portfolio.store", "portfolio.services", "portfolio.config", "portfolio.cli", "portfolio.files", "portfolio.credentials")
    bad = []
    for top in ("app", "backtest", "hpo", "risk", "evaluator", "strategy_sdk", "health", "news", "marketdata", "examples"):
        for path in (ctx.repo / top).rglob("*.py") if (ctx.repo / top).is_dir() else ():
            if ".venv" in path.parts:
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or "", *(f"{node.module}.{a.name}" for a in node.names)]
                else:
                    continue
                if any(n == p or n.startswith(p + ".") for n in names for p in private):
                    bad.append(path.relative_to(ctx.repo).as_posix())
    check(not bad, f"reaching into the portfolio's internals: {sorted(set(bad))[:10]}", "ask portfolio.api for it")


# CLAUDE.md "Costs: one cost model, portfolio/core/charges.py, with its rates in portfolio/config/costs.json"; tests/test_one_place.py
@case("S1-PF-050", area=AREA, angle="architect", title="The NSE delivery rates are set in one file only",
      expected="no tracked JSON file but portfolio/config/costs.json (fixed samples and tests aside) sets sttPct, nseTxnPct or dpSellInr")
def costs_in_one_place(ctx: Context) -> None:
    git = shutil.which("git")
    done = subprocess.run([git, "ls-files", "*.json"], cwd=ctx.repo, capture_output=True, text=True, check=False) if git else None
    if done is None or done.returncode != 0:
        raise Skip("git is not on PATH in this cmd (GitHub Desktop keeps its own): the tracked files can't be listed")
    files = done.stdout.split()
    bad = [f for f in files if f != "portfolio/config/costs.json" and "/sample/" not in f and not f.startswith("tests/")
           and any(f'"{k}"' in (ctx.repo / f).read_text(encoding="utf-8", errors="replace") for k in ("sttPct", "nseTxnPct", "dpSellInr"))]
    check(not bad, f"cost rates also set in {bad}")


# =====================================================================================================================
# Charges against the cost model and India's statutory rates (no account data)
# =====================================================================================================================

# core/charges.py:79-93: STT on both sides of a delivery trade, stamp duty on the buy only, DP on the sale only; api.charges uses cost_model
@case("S1-PF-051", area=AREA, angle="market", severity="high", title="Delivery: STT both sides, stamp duty on the buy, DP on the sale",
      expected="for one order of Rs 1 lakh: sell charges - buy charges = DP x (1 + GST on DP) - stamp duty; the sync's model is cost_model()")
def delivery_sides(ctx: Context) -> None:
    res = ask(ctx, """
        c, ch = cost_model(), charges()
        n = 100000.0
        diff = ch.total("SELL", n) - ch.total("BUY", n)
        out(ok=near(diff, c["dpSellInr"] * (1 + c["dpGstPct"]) - n * c["stampBuyPct"], 1e-6), same=dict(ch.c) == dict(c))
    """)
    check(res["ok"] and res["same"], f"sides as the rule {res['ok']}; the sync's model is cost_model() {res['same']}")


# Statute: STT on delivery 0.1% a side (Finance (No. 2) Act 2004 as amended), stamp duty 0.015% on a delivery buy (Indian Stamp Act
# schedule from 1 Jul 2020), SEBI turnover fee Rs 10 a crore, GST 18%; NSE transaction charge 0.00297% plus IPFT 0.0001%.
# The rates live in portfolio/config/costs.json:10-16
@case("S1-PF-052", area=AREA, angle="market", severity="high", title="The NSE delivery rates are India's statutory ones",
      expected="sttPct 0.001, stampBuyPct 0.00015, sebiPct 1e-6, gstPct 0.18, dpGstPct 0.18, nseTxnPct between 0.00297% and 0.00310%")
def statutory_delivery(ctx: Context) -> None:
    res = ask(ctx, "c = cost_model()\nout(**{k: c[k] for k in ('sttPct', 'stampBuyPct', 'sebiPct', 'gstPct', 'dpGstPct', 'nseTxnPct')})\n")
    want = {"sttPct": 0.001, "stampBuyPct": 0.00015, "sebiPct": 1e-6, "gstPct": 0.18, "dpGstPct": 0.18}
    off = [k for k, v in want.items() if abs(res[k] - v) > 1e-12]
    check(not off and 2.97e-5 <= res["nseTxnPct"] <= 3.1e-5, f"rates off the statute {[(k, res[k]) for k in off]}; nseTxnPct {res['nseTxnPct']}")


# Statute (Indian Stamp Act schedule from 1 Jul 2020: intraday 0.003%, futures 0.002%, options 0.003%, currency and interest-rate derivatives
# 0.0001%, commodity futures 0.002% and options 0.003%; STT intraday 0.025% on the sale; CTT 0.01% on non-agri commodity futures sales and
# 0.05% on commodity option sales; no STT on currency); portfolio/config.json:19-90 (segmentCosts)
@case("S1-PF-053", area=AREA, angle="market", title="Every other segment's stamp duty and STT or CTT are India's statutory rates",
      expected="INTRADAY stt 0.025% sell, stamp 0.003%; FUT stamp 0.002%; OPT stamp 0.003%; CUR_FUT and CUR_OPT stamp 0.0001%, no STT; "
               "COM_FUT CTT 0.01%, stamp 0.002%; COM_OPT CTT 0.05%, stamp 0.003%; no segment charges STT on a buy")
def statutory_segments(ctx: Context) -> None:
    seg = ask(ctx, "out(seg=charges().segments)\n")["seg"]
    want = {("INTRADAY", "sttSellPct"): 0.00025, ("INTRADAY", "stampBuyPct"): 3e-5, ("FUT", "stampBuyPct"): 2e-5, ("OPT", "stampBuyPct"): 3e-5,
            ("CUR_FUT", "stampBuyPct"): 1e-6, ("CUR_OPT", "stampBuyPct"): 1e-6, ("COM_FUT", "sttSellPct"): 1e-4, ("COM_FUT", "stampBuyPct"): 2e-5,
            ("COM_OPT", "sttSellPct"): 5e-4, ("COM_OPT", "stampBuyPct"): 3e-5}
    off = [f"{s}.{k}={(seg.get(s) or {}).get(k)}" for (s, k), v in want.items() if abs(float((seg.get(s) or {}).get(k, -1)) - v) > 1e-12]
    off += [f"{s}.sttSellPct={seg[s].get('sttSellPct')}" for s in ("CUR_FUT", "CUR_OPT") if s in seg and seg[s].get("sttSellPct")]
    off += [f"{s}.sttBuyPct" for s, r in seg.items() if isinstance(r, dict) and r.get("sttBuyPct")]
    check(not off, f"off the statute: {off}", "portfolio/config.json segmentCosts (the owner's values: Deba decides)", "low")


# core/charges.py:8-11 and 138-165: brokerage once an executed order, DP once a scrip a sale day
@case("S1-PF-054", area=AREA, angle="market", title="Two orders pay two brokerages but one DP charge; one order's rows pay one brokerage",
      expected="group_total(SELL, orders A and B) = total(SELL, A) + total(SELL, B) - one DP; group_total(BUY, two rows of order A) = total(BUY, A)")
def brokerage_and_dp(ctx: Context) -> None:
    res = ask(ctx, """
        c, ch = cost_model(), charges()
        dp = c["dpSellInr"] * (1 + c["dpGstPct"])
        two = ch.group_total("SELL", [{"qty": 10, "price": 1000.0, "order_id": "A"}, {"qty": 5, "price": 1000.0, "order_id": "B"}])
        one = ch.group_total("BUY", [{"qty": 10, "price": 1000.0, "order_id": "A"}, {"qty": 5, "price": 1000.0, "order_id": "A"}])
        out(dp_once=near(two, ch.total("SELL", 10000.0) + ch.total("SELL", 5000.0) - dp, 1e-6), one_order=near(one, ch.total("BUY", 15000.0), 1e-6))
    """)
    check(res["dp_once"] and res["one_order"], f"DP once a day {res['dp_once']}; one brokerage an order {res['one_order']}")


# core/charges.py:79-84: brokerage = max(min(flatInr, pct x value), minInr) an order
@case("S1-PF-055", area=AREA, angle="market", title="Delivery brokerage is the lower of the flat fee and the percentage, at least the minimum",
      expected="the brokerage inside total(BUY, n) is minInr on Rs 100, the formula's on Rs 10,000 and flatInr on Rs 10 lakh")
def brokerage_caps(ctx: Context) -> None:
    res = ask(ctx, """
        c, ch = cost_model(), charges()
        b = c["brokerage"]
        def brokerage(n):
            fees = n * (c["nseTxnPct"] + c["sebiPct"] + c["ipftPct"])
            return (ch.total("BUY", n) - n * c["sttPct"] - n * c["stampBuyPct"]) / (1 + c["gstPct"]) - fees
        bad = [n for n in (100.0, 10000.0, 1000000.0) if not near(brokerage(n), max(min(b["flatInr"], b["pct"] * n), b["minInr"]), 1e-6)]
        out(bad=bad, floor=near(brokerage(100.0), b["minInr"], 1e-6), cap=near(brokerage(1e6), b["flatInr"], 1e-6))
    """)
    check(not res["bad"] and res["floor"] and res["cap"], f"brokerage off at {res['bad']}; minimum on a tiny order {res['floor']}; cap {res['cap']}")


# core/charges.py:167-185: a group's charges split by value add up exactly; on a rerun a booked row keeps its charge and new rows share the
# rest, never below 0
@case("S1-PF-056", area=AREA, angle="economist", title="A group's charges split by value add up, and a rerun never charges below 0",
      expected="sum of group(BUY, rows) = group_total(BUY, rows); with a row booked above the total, the new row gets 0 and the booked keeps its charge")
def charge_shares(ctx: Context) -> None:
    res = ask(ctx, """
        ch = charges()
        rows = [{"qty": 7, "price": 333.3, "order_id": "A"}, {"qty": 3, "price": 333.35, "order_id": "A"}, {"qty": 11, "price": 333.4, "order_id": "B"}]
        split = ch.group("BUY", rows)
        again = ch.group("BUY", rows[:2], booked=[1e6, None])
        out(adds=abs(sum(split) - ch.group_total("BUY", rows)) < 1e-9, rerun=again == [1e6, 0.0], positive=all(x >= 0 for x in split))
    """)
    check(res["adds"] and res["rerun"] and res["positive"], f"adds up {res['adds']}; rerun keeps booked, gives 0 {res['rerun']}; all >= 0 {res['positive']}")


# core/charges.py:102-119 (options: flat brokerage an order, STT on the premium's sale, stamp duty on its buy)
@case("S1-PF-057", area=AREA, angle="market", title="Options pay a flat fee an order, STT on the sale of the premium and stamp duty on its buy",
      expected="NFO option, same orders: SELL - BUY = premium x sttSellPct - premium x stampBuyPct; one more order adds flatInr x (1 + GST)")
def option_charges(ctx: Context) -> None:
    res = ask(ctx, """
        c, ch = cost_model(), charges()
        r = ch.segments["OPT"]
        rows = lambda orders: [{"qty": 50, "price": 100.0 / len(orders), "order_id": o, "segment": "OPT", "exchange": "NFO"} for o in orders]
        n = 5000.0
        sides = ch.group_total("SELL", rows("A")) - ch.group_total("BUY", rows("A"))
        extra = ch.group_total("BUY", rows("AB")) - ch.group_total("BUY", rows("A"))
        out(sides=near(sides, n * r.get("sttSellPct", 0) - n * r.get("stampBuyPct", 0), 1e-6),
            flat=near(extra, c["brokerage"]["flatInr"] * (1 + c["gstPct"]), 1e-6))
    """)
    check(res["sides"] and res["flat"], f"STT and stamp by side {res['sides']}; a flat fee an order {res['flat']}")


# economist: Rs 1 lakh of NSE delivery round trip is about 0.29% (0.2% STT, 0.015% stamp, two brokerages, DP, fees: the cost model's worked
# example, tests/portfolio/test_cost_model.py:34-37)
@case("S1-PF-058", area=AREA, angle="economist", severity="low", title="A delivery round trip costs about 0.29% of the trade",
      expected="(total(BUY, 1 lakh) + total(SELL, 1 lakh)) / 1 lakh is between 0.25% and 0.35%")
def round_trip(ctx: Context) -> None:
    res = ask(ctx, "ch = charges()\nout(pct=(ch.total('BUY', 1e5) + ch.total('SELL', 1e5)) / 1e5)\n")
    check(0.0025 <= res["pct"] <= 0.0035, f"round trip {res['pct']:.4%}")


# =====================================================================================================================
# Corporate actions and the tax rules on lots (portfolio.api's Book, in memory: nothing is written)
# =====================================================================================================================

# core/book.py:253-263 (a dividend counts the lots bought before its ex-date, credits the strategy part's cash; the own part's is income only)
@case("S1-PF-059", area=AREA, angle="market", severity="high", title="A dividend is paid on the shares held before the ex-date only",
      expected="lots bought before the ex-date earn the dividend, one bought on the ex-date earns none; the strategy part's cash rises by it; the own "
               "part's is income only")
def dividend_on_lots(ctx: Context) -> None:
    res = ask(ctx, """
        b = Book("t", 100000.0)
        play(b, [buy("AAA", 10, 100.0, "2026-01-05"), buy("AAA", 4, 100.0, "2026-01-05", "own")])
        cash = b.cash
        play(b, [buy("AAA", 5, 100.0, "2026-02-02"),
                 Event("t", "strategy", "2026-02-02", "Dividend", "ACT-AAA-2026-02-02-dividend", {"ticker": "AAA", "perShare": 2.0}, "STORE_ACTION")])
        income = {(part, t): a for d, part, t, a in b.income}
        out(strategy=near(income.get(("strategy", "AAA"), 0), 20.0), own=near(income.get(("own", "AAA"), 0), 8.0), cash=near(b.cash - cash, 20.0 - 500.0))
    """)
    check(res["strategy"] and res["own"] and res["cash"], f"strategy income right {res['strategy']}; own income right {res['own']}; cash right {res['cash']}")


# core/lots.py:125-144 and core/book.py:265-289 (a split keeps each lot's date and total cost, whole shares; a fraction is paid at the
# ex-date's close, to the strategy part only: the own part holds no cash)
@case("S1-PF-060", area=AREA, angle="market", severity="high", title="A split keeps lot dates and cost, gives whole shares, pays the fraction in cash",
      expected="a 2:3 split of 10 + 7 shares: lots keep their days, total cost unchanged, whole shares summing to floor(25.5); the strategy part gets "
               "half a share at the close in cash; the own part's 3 shares become 4 and it gets no cash")
def split_on_lots(ctx: Context) -> None:
    res = ask(ctx, """
        b = Book("t", 100000.0)
        play(b, [buy("AAA", 10, 100.0, "2026-01-05"), buy("AAA", 7, 120.0, "2026-01-20"), buy("AAA", 3, 110.0, "2026-01-20", "own")])
        before = [(l.acquired, l.qty * l.price) for l in b.positions("strategy")["AAA"].lots]
        cash = b.cash
        play(b, [Event("t", "strategy", "2026-03-02", "Split", "ACT-AAA-2026-03-02-split", {"ticker": "AAA", "ratio": 1.5, "close": 80.0}, "STORE_ACTION")])
        s, o = b.positions("strategy")["AAA"], b.positions("own")["AAA"]
        out(days=[l.acquired for l in s.lots] == [d for d, _ in before], cost=near(sum(l.qty * l.price for l in s.lots), sum(v for _, v in before), 1e-6),
            whole=s.qty == 25 and all(isinstance(l.qty, int) for l in s.lots), cash=near(b.cash - cash, 40.0), own=o.qty == 4)
    """)
    check(all(res.values()), f"dates kept {res['days']}; cost kept {res['cost']}; whole shares {res['whole']}; fraction paid {res['cash']}; own {res['own']}")


# core/lots.py:147-158 (a bonus is a zero-cost lot dated the ex-date), ADR 0002 (FIFO: a later sale takes the original shares first),
# core/lots.py:61-63 (each piece's term by its own lot: the bonus shares' holding starts at allotment, here the ex-date)
@case("S1-PF-061", area=AREA, angle="market", severity="high", title="Bonus shares are a zero-cost lot, sold after the originals, each with its own term",
      expected="1:1 bonus on 10 shares: a 10-share lot at 0 dated the ex-date; selling 12 later takes the 10 originals (long term) then 2 bonus "
               "shares (short term, cost 0)")
def bonus_on_lots(ctx: Context) -> None:
    res = ask(ctx, """
        b = Book("t", 100000.0)
        play(b, [buy("AAA", 10, 100.0, "2025-01-02"),
                 Event("t", "strategy", "2025-06-02", "Bonus", "ACT-AAA-2025-06-02-bonus", {"ticker": "AAA", "ratio": 2.0}, "STORE_ACTION")])
        bonus = [(l.qty, l.price, l.cps) for l in b.positions("strategy")["AAA"].lots if l.acquired == "2025-06-02"]
        play(b, [sell("AAA", 12, 150.0, "2026-03-02")])
        out(bonus=bonus == [(10, 0.0, 0.0)],
            pieces=[(pc.qty, pc.buy_price, pc.long) for pc in b.pieces] == [(10, 100.0, True), (2, 0.0, False)])
    """)
    check(res["bonus"] and res["pieces"], f"zero-cost lot on the ex-date {res['bonus']}; FIFO pieces with their own terms {res['pieces']}")


# core/lots.py:53-63 (long term is held MORE than 12 months; 29 February's anniversary is 28 February): India's 12-month rule for listed shares
@case("S1-PF-062", area=AREA, angle="economist", severity="high", title="Long term means held more than 12 months, 29 February included",
      expected="bought 2025-01-01: sold 2026-01-01 short, 2026-01-02 long; bought 2024-02-29: sold 2025-02-28 short, 2025-03-01 long")
def twelve_months(ctx: Context) -> None:
    res = ask(ctx, """
        cases = [("2025-01-01", "2026-01-01", False), ("2025-01-01", "2026-01-02", True), ("2024-02-29", "2025-02-28", False),
                 ("2024-02-29", "2025-03-01", True)]
        out(bad=[c for c in cases if holding_is_long(c[0], c[1]) != c[2]])
    """)
    check(not res["bad"], f"wrong term for {res['bad']}")


# ADR 0014 and core/book.py:297-310 (a demerger lowers the cost by the price ratio, keeps the count; the value that left is an external flow
# of the strategy part, so the return index does not fall); core/valuation.py:13-20
@case("S1-PF-063", area=AREA, angle="economist", severity="high", title="A demerger moves cost out without a fall in the return index",
      expected="after a demerger at ratio 1.25 with the price falling by the value that left: count unchanged, cost per share / 1.25, and the TWR "
               "index from the day before to the ex-date stays 1, with no NAV jump")
def demerger_index(ctx: Context) -> None:
    res = ask(ctx, """
        b = Book("t", 1000.0)
        play(b, [buy("AAA", 10, 100.0, "2026-01-05")])
        row1, _ = nav_row("2026-01-30", 10 * 100.0, b.cash, 0.0, None)
        play(b, [Event("t", "strategy", "2026-02-02", "Demerger", "ACT-AAA-2026-02-02-demerger", {"ticker": "AAA", "ratio": 1.25, "valuePerShare": 20.0},
                       "STORE_ACTION")])
        p = b.positions("strategy")["AAA"]
        row2, jump = nav_row("2026-02-02", 10 * 80.0, b.cash, flow_between(b.flows, "2026-01-30", "2026-02-02"), row1)
        out(count=p.qty == 10, cost=near(p.lots[0].price, 80.0, 1e-9) and near(p.avg, 80.0, 1e-9), index=near(row2["twr_index"], 1.0, 1e-9), jump=not jump)
    """)
    check(all(res.values()), f"count kept {res['count']}; cost moved {res['cost']}; index flat {res['index']}; no NAV jump {res['jump']}")


# core/valuation.py:1-5 (flows at the day's end: a deposit is never a gain, a withdrawal never a loss)
@case("S1-PF-064", area=AREA, angle="economist", title="A deposit or a withdrawal never moves the return index",
      expected="nav_row with the day's flow equal to the change in NAV keeps twr_index at the previous row's")
def deposits_not_returns(ctx: Context) -> None:
    res = ask(ctx, """
        r1, _ = nav_row("2026-01-05", 0.0, 1000.0, 0.0, None)
        r2, _ = nav_row("2026-01-06", 0.0, 1500.0, 500.0, r1)
        r3, _ = nav_row("2026-01-07", 0.0, 1200.0, -300.0, r2)
        out(ok=near(r2["twr_index"], 1.0, 1e-12) and near(r3["twr_index"], 1.0, 1e-12))
    """)
    check(res["ok"], "a flow moved the index")


# guide §9 (MISSED_SELL: Angel One holds fewer -> an ESTIMATED sale) and ADR 0009 Context (the depository credits within days of the record
# date): CREDIT_OVERDUE is for an action the broker may still be crediting, not one credited long ago. portfolio.core is one of the
# portfolio's public surfaces (CONVENTIONS §7); reconcile is the sync's own step 7 (services/sync.py:452-455 passes the newest store split
# or bonus of every ticker, however old).
@case("S1-PF-065", area=AREA, angle="market", severity="high", title="A sale missed long after an old bonus is booked, not held back as an overdue credit",
      expected="shares bought 2024, a 1:1 bonus in June 2024, half sold on a day the PC was off: the next reconcile books a MISSED_SELL and holds "
               "nothing back")
def old_bonus_missed_sale(ctx: Context) -> None:
    res = ask(ctx, """
        from portfolio.core.reconcile import reconcile
        b = Book("live", 100000.0)
        seed = {"ticker": "AAA", "qty": 50, "price": 100.0, "charges": 0.0, "cashDelta": 0.0}
        play(b, [Event("live", "own", "2024-01-02", "Buy", "SEED-own-AAA", seed, "SEED"),
                 Event("live", "strategy", "2024-06-03", "Bonus", "ACT-AAA-2024-06-03-bonus", {"ticker": "AAA", "ratio": 2.0}, "STORE_ACTION")])
        events, lines, held, _ = reconcile(b, {"AAA": (50, 50.0)}, "2026-12-28", "r", lambda t: 120.0, lambda t: (110.0, 130.0, 120.0),
                                           {"AAA": (2.0, "2024-06-03")}, False)
        out(missed=any(x.kind == "Sell" for x in events), held=sorted(held), line=(lines[0].split(":")[0] if lines else ""))
    """)
    check(res["missed"] and not res["held"], f"booked a sale {res['missed']}; held back {res['held']}; line {res['line']!r}",
          "limit AWAITING_CREDIT/CREDIT_OVERDUE to an action the broker can still be crediting (e.g. ex-date after the last reconciled sync)")


# =====================================================================================================================
# The command line on copies (sandbox): scheduled mode, locks, a hand-edited or damaged record, settings and input files
# =====================================================================================================================

# ADR 0010 and cli.py:165-172 (sync --scheduled before syncAfter does nothing and exits 0)
@case("S1-PF-066", area=AREA, angle="support", writes=True, needs=PF, title="The scheduled sync before syncAfter does nothing and exits 0",
      expected="with syncAfter 23:59, sync --scheduled exits 0 saying the tradebook is not final before 23:59 IST; the record is unchanged")
def scheduled_before_sync_after(ctx: Context) -> None:
    if now_ist().strftime("%H:%M") >= "23:59":
        raise Skip("it is 23:59 IST")
    home = home_copy(ctx)
    before = events_of(home)
    r = ctx.run("portfolio", "sync", "--scheduled", env=env_at(ctx, home, PORTFOLIO_CONFIG=str(overlay(ctx, {"syncAfter": "23:59"}))))
    check(r.code == 0 and "before 23:59 IST" in r.out and events_of(home) == before, tail(r))


# cli.py:88-92 (Busy: exit 2; sync --scheduled reports it as 0), files.py:204-205 (a live holder is never taken over)
@case("S1-PF-067", area=AREA, angle="chaos", writes=True, needs=PFMD, title="A lock held by a running process makes export busy and the scheduled sync 0",
      expected="writer.lock holding a live PID: export exits 2 with 'busy' on stderr; sync --scheduled (syncAfter 00:00) exits 0 saying busy; the lock stays")
def lock_held_live(ctx: Context) -> None:
    home = home_copy(ctx)
    holder = sleeper()
    try:
        lock = lock_with(home, str(holder.pid))
        env = env_at(ctx, home)
        a = ctx.run("portfolio", "export", env=env)
        b = ctx.run("portfolio", "sync", "--scheduled", env={**env, "PORTFOLIO_CONFIG": str(overlay(ctx, {"syncAfter": "00:00"}))})
        kept = lock.is_file() and lock.read_text(encoding="utf-8").strip() == str(holder.pid)
    finally:
        holder.kill()
        holder.wait()
    check(a.code == 2 and "busy" in a.err.lower() and b.code == 0 and "busy" in b.err.lower() and kept,
          f"export {tail(a, 200)}; scheduled {tail(b, 200)}; lock kept {kept}")


# files.py:11-17, 204-206 and 232 (a lock whose process is gone is stale: taken over with a warning naming the old PID)
@case("S1-PF-068", area=AREA, angle="chaos", writes=True, needs=PFMD, title="A lock left by a dead process is taken over",
      expected="writer.lock holding a dead PID: export exits 0, warns 'took over stale lock', and leaves no lock behind")
def lock_dead_taken(ctx: Context) -> None:
    home = home_copy(ctx)
    lock = lock_with(home, str(dead_pid()))
    r = ctx.run("portfolio", "export", env=env_at(ctx, home))
    check(r.code == 0 and "took over stale lock" in r.err and not lock.exists(), tail(r))


# files.py:200-203 and CONVENTIONS §3 (a lock holding no PID written since the boot is busy: "remove it if no run is going")
@case("S1-PF-069", area=AREA, angle="chaos", writes=True, needs=PFMD, title="A lock with no process id in it is busy and says what to do",
      expected="writer.lock holding text that is no PID: export exits 2 and says 'holds no process id; remove it if no run is going'")
def lock_without_pid(ctx: Context) -> None:
    home = home_copy(ctx)
    lock_with(home, "locked by hand")
    r = ctx.run("portfolio", "export", env=env_at(ctx, home))
    check(r.code == 2 and "remove it if no run is going" in r.err, tail(r))


# files.py:235-256 (a take-over guard left by a dead process is removed, then the stale lock is taken over)
@case("S1-PF-070", area=AREA, angle="chaos", writes=True, needs=PFMD, title="A take-over guard left by a crash does not block the next run",
      expected="writer.lock and writer.lock.takeover both holding dead PIDs: export exits 0 and removes both")
def guard_left_behind(ctx: Context) -> None:
    home = home_copy(ctx)
    lock = lock_with(home, str(dead_pid()))
    guard = home / "writer.lock.takeover"
    guard.write_text(str(dead_pid()), encoding="utf-8")
    r = ctx.run("portfolio", "export", env=env_at(ctx, home))
    check(r.code == 0 and not lock.exists() and not guard.exists(), f"{tail(r)}; lock left {lock.exists()}; guard left {guard.exists()}")


# files.py:287-295 (temp files a killed lock attempt left beside the lock are removed by the next run that takes it)
@case("S1-PF-071", area=AREA, angle="chaos", writes=True, needs=PFMD, title="Temp files a killed lock attempt left are cleaned up",
      expected="a .writer.lock.<dead pid>.<thread>.tmp beside the lock is gone after an export that took the lock")
def dead_temps_removed(ctx: Context) -> None:
    home = home_copy(ctx)
    temp = home / f".writer.lock.{dead_pid()}.1.tmp"
    temp.write_text("1", encoding="utf-8")
    r = ctx.run("portfolio", "export", env=env_at(ctx, home))
    check(r.code == 0 and not temp.exists(), f"{tail(r)}; temp left {temp.exists()}")


# store/sqlite.py:148-157 and ADR 0007 ("every write is refused until the record verifies"), through portfolio.api: the Engine's way in
@case("S1-PF-072", area=AREA, angle="chaos", severity="high", writes=True, needs=PF, title="A hand-edited event makes every write through the api refused",
      expected="after an event's part is changed in a SQLite tool, Portfolio.record raises Refused naming verify, and no event is added")
def edited_record_refuses_api(ctx: Context) -> None:
    home = home_copy(ctx)
    checkpointed(home)
    tamper(home, "UPDATE events SET part = CASE part WHEN 'own' THEN 'strategy' ELSE 'own' END WHERE seq = (SELECT MIN(seq) FROM events)")
    before = events_of(home)
    res = ask(ctx, """
        from portfolio.api import Refused
        e = Event("campaign", "strategy", "2026-01-05", "CashFlow", "campaign-1", {"type": "DEPOSIT", "amount": 1.0}, "MANUAL")
        try:
            with open_portfolio("campaign", readonly=False) as p:
                p.record([e], RunRecord("campaign-run", "campaign", "x", "x", "ok", {}))
            out(refused=False, why="")
        except Refused as err:
            out(refused=True, why=str(err)[:200])
    """, env=env_at(ctx, home))
    check(res["refused"] and "verify" in res["why"] and events_of(home) == before,
          f"refused {res['refused']}: {res['why']}; events added {events_of(home) - before}")


# store/sqlite.py:278-280 (meta's head catches the last rows deleted)
@case("S1-PF-073", area=AREA, angle="chaos", writes=True, needs=PF, title="Deleting the newest event is caught",
      expected="after the last event row is deleted by hand, verify exits 1 saying the last rows were deleted")
def last_row_deleted(ctx: Context) -> None:
    home = home_copy(ctx)
    checkpointed(home)
    tamper(home, "DELETE FROM events WHERE seq = (SELECT MAX(seq) FROM events)")
    r = ctx.run("portfolio", "verify", env=env_at(ctx, home))
    check(r.code == 1 and "last rows were deleted" in r.err, tail(r))


# store/sqlite.py:267-268 (a gap in seq: "seq N is missing (a row was deleted)")
@case("S1-PF-074", area=AREA, angle="chaos", writes=True, needs=PF, title="Deleting an event in the middle is caught by its seq",
      expected="after a middle event row is deleted by hand, verify exits 1 naming the missing seq")
def middle_row_deleted(ctx: Context) -> None:
    home = home_copy(ctx)
    checkpointed(home)
    if events_of(home) < 3:
        raise Skip("the record has fewer than 3 events")
    tamper(home, "DELETE FROM events WHERE seq = (SELECT MIN(seq) + 1 FROM events)")
    r = ctx.run("portfolio", "verify", env=env_at(ctx, home))
    check(r.code == 1 and re.search(r"seq \d+ is missing", r.err), tail(r))


# store/sqlite.py:281-285 (each snapshot's hash covers its state)
@case("S1-PF-075", area=AREA, angle="chaos", writes=True, needs=PF, title="An edited snapshot is caught",
      expected="after a snapshot's stored state is changed by hand, verify exits 1 naming the snapshot; status exits 1")
def snapshot_edited(ctx: Context) -> None:
    home = home_copy(ctx)
    checkpointed(home)
    con = sqlite3.connect(home / RECORD)
    try:
        row = con.execute("SELECT portfolio, seq FROM snapshots ORDER BY seq DESC LIMIT 1").fetchone()
        if row is None:
            raise Skip("no snapshot stored")
        con.execute("UPDATE snapshots SET state = replace(state, '\"cash\":', '\"cash\": ') WHERE portfolio = ? AND seq = ?", row)
        con.commit()
    finally:
        con.close()
    env = env_at(ctx, home)
    v, s = ctx.run("portfolio", "verify", env=env), ctx.run("portfolio", "status", env=env)
    check(v.code == 1 and "snapshot" in v.err and s.code == 1, f"verify {tail(v, 200)}; status exit {s.code}")


# cli.py:110-120 and guide §10 (a record SQLite can't read is named, with where the backups are)
@case("S1-PF-076", area=AREA, angle="chaos", writes=True, needs=PF, title="A record cut short says it is damaged and where the backups are",
      expected="portfolio.sqlite cut to half its size: status and verify exit 1 with one line naming the file as damaged and the backups folder; "
               "no traceback")
def record_cut_short(ctx: Context) -> None:
    home = home_copy(ctx)
    checkpointed(home)
    path = home / RECORD
    with path.open("r+b") as f:
        f.truncate(max(4096, path.stat().st_size // 2))
    env = env_at(ctx, home)
    s, v = ctx.run("portfolio", "status", env=env), ctx.run("portfolio", "verify", env=env)
    ok = all(r.code == 1 and "damaged" in r.err and "backups" in r.err and "Traceback" not in r.err for r in (s, v))
    check(ok, f"status {tail(s, 250)}; verify {tail(v, 250)}")


# guide §10 and ADR 0007 ("every write is refused until it verifies"): a record file emptied by a crash must not be taken for a new one
@case("S1-PF-077", area=AREA, angle="chaos", severity="high", writes=True, needs=PF, title="An emptied record file is not silently replaced by a new record",
      expected="portfolio.sqlite at 0 bytes: status exits 1 pointing at the backups, and opening it to write (as a sync or the live run does) is "
               "refused instead of creating an empty record that verifies")
def emptied_record(ctx: Context) -> None:
    home = home_copy(ctx)
    checkpointed(home)
    (home / RECORD).write_bytes(b"")
    env = env_at(ctx, home)
    s = ctx.run("portfolio", "status", env=env)
    res = ask(ctx, """
        try:
            with open_portfolio("live", readonly=False) as p:
                p.events()
            out(created=True)
        except Exception as err:
            out(created=False, why=type(err).__name__)
    """, env=env)
    v = ctx.run("portfolio", "verify", env=env)
    check(s.code == 1 and "backups" in s.err and not res["created"],
          f"status {tail(s, 200)}; a writable open made a new record {res['created']}; verify then {tail(v, 120)}",
          "refuse to make the schema in a portfolio.sqlite that exists (0 bytes included); point at the backups")


# cli.py:237-246 (no record: status says so and exits 0) and store/sqlite.py:100-102 (verify: "no portfolio record ... run python -m portfolio sync first")
@case("S1-PF-078", area=AREA, angle="support", severity="low", writes=True, title="A home with no record yet is reported plainly",
      expected="an empty PORTFOLIO_HOME: status --json prints {\"record\": null} and exits 0; verify exits 1 saying to run python -m portfolio sync "
               "first; neither creates the record")
def no_record_yet(ctx: Context) -> None:
    home = ctx.scratch / "empty"
    home.mkdir()
    env = env_at(ctx, home)
    s, v = ctx.run("portfolio", "status", "--json", env=env), ctx.run("portfolio", "verify", env=env)
    check(s.code == 0 and s.json() == {"record": None} and v.code == 1 and "python -m portfolio sync" in v.err and not (home / RECORD).exists(),
          f"status {tail(s, 150)}; verify {tail(v, 150)}")


# store/sqlite.py:65-74 (a home inside the repository is refused; resolve() sees through '..')
@case("S1-PF-079", area=AREA, angle="security", writes=True, title="A home that reaches into the repository through '..' is refused",
      expected="PORTFOLIO_HOME=<repo>/portfolio/../campaign-portfolio-home: check exits 1 saying the home must be outside the repository; nothing made")
def home_into_repo(ctx: Context) -> None:
    target = ctx.repo / "campaign-portfolio-home"
    r = ctx.run("portfolio", "check", env=env_at(ctx, ctx.repo / "portfolio" / ".." / "campaign-portfolio-home"))
    made = target.exists()
    shutil.rmtree(target, ignore_errors=True)
    check(r.code == 1 and "outside the repository" in r.err and not made, f"{tail(r, 250)}; created {made}")


# store/sqlite.py:71-73 (any folder named OneDrive in the home's path is refused, not only the ONEDRIVE variable's)
@case("S1-PF-080", area=AREA, angle="security", writes=True, severity="low", title="A home in a folder named like OneDrive is refused",
      expected="PORTFOLIO_HOME=<scratch>/OneDrive - Personal/home: check exits 1 saying the home must be outside OneDrive")
def home_in_onedrive(ctx: Context) -> None:
    r = ctx.run("portfolio", "check", env=env_at(ctx, ctx.scratch / "OneDrive - Personal" / "home"))
    check(r.code == 1 and "outside OneDrive" in r.err, tail(r, 250))


# config.py:132-143 (a file the settings name must be inside the repository, the home or the overlay's folder; links and '..' resolved)
@case("S1-PF-081", area=AREA, angle="security", writes=True, title="A settings file path that climbs out of the allowed folders is refused",
      expected="an overlay with seedFile '<overlay folder>/../outside/seed.csv': check exits 1 saying it must be inside the repository, the record's "
               "home or the overlay file's folder")
def seed_path_traversal(ctx: Context) -> None:
    outside = ctx.scratch / "outside"
    outside.mkdir()
    (outside / "seed.csv").write_text("ticker,qty,entry_date,entry_price\n", encoding="utf-8")
    conf = overlay(ctx, {"seedFile": str(ctx.scratch / "conf" / ".." / "outside" / "seed.csv")})
    r = ctx.run("portfolio", "check", env=env_at(ctx, ctx.scratch / "home", PORTFOLIO_CONFIG=str(conf)))
    check(r.code == 1 and "must be inside" in r.err, tail(r, 250))


# config.py:21-30 and 68-70 (an unknown key is refused by its path, at any depth); config.py:77-82 (a broker value of the wrong type);
# core/charges.py:37-45 (a rate typed in percent is refused)
@case("S1-PF-082", area=AREA, angle="security", writes=True, title="Settings a person mistypes are refused by name",
      expected="check exits 1 naming: segmentCosts.OPT.sttSellPctt (unknown key); a costsFile with sttPct 0.1 (typed in percent); "
               "broker.timeoutSeconds '15' (a string)")
def mistyped_settings(ctx: Context) -> None:
    costs = json.loads((ctx.repo / "portfolio" / "config" / "costs.json").read_text(encoding="utf-8"))
    costs["costs"]["sttPct"] = 0.1
    bad_costs = ctx.scratch / "conf" / "costs.json"
    bad_costs.parent.mkdir(parents=True, exist_ok=True)
    bad_costs.write_text(json.dumps(costs), encoding="utf-8")
    trials = {"sttSellPctt": {"segmentCosts": {"OPT": {"sttSellPctt": 0.0015}}}, "sttPct=0.1": {"costsFile": str(bad_costs)},
              "broker.timeoutSeconds": {"broker": {"timeoutSeconds": "15"}}}
    wrong = []
    for n, (word, settings) in enumerate(trials.items()):
        r = ctx.run("portfolio", "check", env=env_at(ctx, ctx.scratch / "home", PORTFOLIO_CONFIG=str(overlay(ctx, settings, f"trial{n}.json"))))
        if r.code != 1 or word not in r.err:
            wrong.append(f"{word}: {tail(r, 150)}")
    check(not wrong, f"not refused by name: {wrong}")


# files.py:111-123 (read_json names a missing file), config.py:105-118 (the overlay PORTFOLIO_CONFIG names)
@case("S1-PF-083", area=AREA, angle="support", writes=True, severity="low", title="A PORTFOLIO_CONFIG that names no file is refused by name",
      expected="check exits 1 with one line naming the missing overlay file, no traceback")
def overlay_missing(ctx: Context) -> None:
    r = ctx.run("portfolio", "check", env=env_at(ctx, ctx.scratch / "home", PORTFOLIO_CONFIG=str(ctx.scratch / "conf" / "no-such-portfolio.json")))
    check(r.code == 1 and "no-such-portfolio.json" in r.err and "Traceback" not in r.err, tail(r, 250))


def _fresh_home(ctx: Context, seed: str, flows: str | None = None) -> Path:
    """A new home in the scratch folder with seed as seed_positions.csv and an OPENING row of today (or flows) as cash_flows.csv."""
    home = ctx.scratch / "fresh"
    home.mkdir()
    (home / "seed_positions.csv").write_text(seed, encoding="utf-8")
    flows = f"date,type,amount_inr,note\n{today_ist()},OPENING,100000,campaign\n" if flows is None else flows
    (home / "cash_flows.csv").write_text(flows, encoding="utf-8")
    return home


# CLAUDE.md Gotchas ("cash_flows.csv needs an OPENING row"), guide §4 steps 3 and 5 (put the OPENING row in, then check the inputs) and
# services/sync.py:440-441 (the first sync fails without it): check must say so before the first sync
@case("S1-PF-084", area=AREA, angle="support", writes=True, title="Before the first sync, check says the OPENING cash row is missing",
      expected="a new home with a seed file and a cash_flows.csv holding only its header: check exits 1 naming the OPENING row")
def check_needs_opening(ctx: Context) -> None:
    home = _fresh_home(ctx, "ticker,qty,entry_date,entry_price\nTCS,1,2025-01-02,3500\n", flows="date,type,amount_inr,note\n")
    r = ctx.run("portfolio", "check", env=env_at(ctx, home))
    check(r.code == 1 and "OPENING" in r.err, tail(r, 250), "check_inputs should read the cash flows as a first sync does when no record exists")


# services/inputs.py:129-130 and 98-103 (exactly one OPENING row; a row read before is append-only)
@case("S1-PF-085", area=AREA, angle="chaos", writes=True, needs=PF, title="A cash-flow file that lost its OPENING row is refused by check",
      expected="the record's cash_flows.csv with its OPENING row removed (other rows kept, a DEPOSIT added if none): check exits 1 naming OPENING")
def opening_removed(ctx: Context) -> None:
    home = home_copy(ctx)
    path = home / "cash_flows.csv"
    if not path.is_file():
        raise Skip("the record's cash_flows.csv is not in its home (an overlay names another file)")
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    kept = [lines[0], *[x for x in lines[1:] if x.strip() and ",OPENING," not in x.upper()]]
    if len(kept) == 1:
        kept.append(f"{today_ist()},DEPOSIT,1,campaign")
    path.write_text("\n".join(kept) + "\n", encoding="utf-8")
    r = ctx.run("portfolio", "check", env=env_at(ctx, home))
    check(r.code == 1 and "OPENING" in r.err, tail(r, 250))


# services/inputs.py:86-95 (a date in the future is refused naming the file, row and column)
@case("S1-PF-086", area=AREA, angle="chaos", writes=True, severity="low", title="A seed row dated in the future is refused",
      expected="check exits 1 naming row 2 and 'in the future'")
def seed_in_future(ctx: Context) -> None:
    home = _fresh_home(ctx, "ticker,qty,entry_date,entry_price\nTCS,1,2099-01-02,3500\n")
    r = ctx.run("portfolio", "check", env=env_at(ctx, home))
    check(r.code == 1 and "row 2" in r.err and "in the future" in r.err, tail(r, 250))


# services/inputs.py:174-175 (only the own part holds an intraday trade or a contract), ADR 0012
@case("S1-PF-087", area=AREA, angle="market", writes=True, severity="low", title="A seed puts no contract in the strategy part",
      expected="a seed row NFO:NIFTY30DEC2623000CE in the strategy part: check exits 1 saying only your own part holds those")
def seed_contract_strategy(ctx: Context) -> None:
    home = _fresh_home(ctx, "ticker,qty,entry_date,entry_price,part\nNFO:NIFTY30DEC2623000CE,50,2025-01-02,100,strategy\n")
    r = ctx.run("portfolio", "check", env=env_at(ctx, home))
    check(r.code == 1 and "only your own part holds those" in r.err, tail(r, 250))


def _trading_symbol(ctx: Context) -> str:
    """A share the sandbox's store priced in the last month; Skip unless today is a trading day there (the sync would do nothing)."""
    res = ask(ctx, """
        sa = store_actions(market(), "live")
        known = sorted(sa.symbols())
        pick = next((s for s in ("RELIANCE", "TCS", "INFY", "HDFCBANK", "SBIN", *known[:50]) if s in known and sa.trades(s, TODAY)), None)
        out(trading=sa.is_trading_day(TODAY), symbol=pick)
    """)
    if not res["trading"]:
        raise Skip("today is not a trading day: the sync would do nothing")
    if not res["symbol"]:
        raise Skip("the store has no share priced in the last month")
    return res["symbol"]


def _error_line(r: bench.Result) -> str:
    """exit code and the command's own error line: a real first sync's stdout lines (the account's cash, its holdings) stay out."""
    return f"exit {r.code}: " + next((x for x in r.err.splitlines() if x.startswith("error:")), "no error line")[:250]


def _first_sync(ctx: Context, seed: str) -> tuple[bench.Result, dict, int]:
    """A first sync in a new home (the sandbox's store, the real broker read-only, no mail); its status --json and event count after."""
    home = _fresh_home(ctx, seed)
    env = env_at(ctx, home, broker=True)
    r = ctx.run("portfolio", "sync", env=env, timeout=600)
    status = ctx.run("portfolio", "status", "--json", env=env).json()
    return r, status if isinstance(status, dict) else {}, events_of(home) if (home / RECORD).exists() else 0


# guide §4 step 2 ("the first sync refuses the file, naming the row, and books nothing"), services/inputs.py:196-199, services/sync.py:329-336
@case("S1-PF-088", area=AREA, angle="chaos", severity="high", writes=True, needs=BROKER_MD,
      title="A first sync with a seed share the store does not know books nothing",
      expected="a strategy seed row NOSUCHSHARE1: sync exits 1 naming row 2 and the share; the record holds no event and a failed sync run")
def first_sync_bad_ticker(ctx: Context) -> None:
    _trading_symbol(ctx)
    r, status, n = _first_sync(ctx, "ticker,qty,entry_date,entry_price\nNOSUCHSHARE1,10,2025-01-02,100\n")
    last = status.get("lastSync") or {}
    check(r.code == 1 and "row 2" in r.err and "NOSUCHSHARE1" in r.err and n == 0 and last.get("status") == "failed",
          f"{_error_line(r)}; events {n}; last sync {last.get('status')}")


# services/inputs.py:207-209 (an entry_price more than twice or less than half every price since entry_date is refused)
@case("S1-PF-089", area=AREA, angle="market", writes=True, needs=BROKER_MD, title="A first sync refuses a seed price the share never traded near",
      expected="a strategy seed row of a priced share at an absurd entry_price: sync exits 1 naming entry_price and row 2; no event booked")
def first_sync_bad_price(ctx: Context) -> None:
    symbol = _trading_symbol(ctx)
    r, _, n = _first_sync(ctx, f"ticker,qty,entry_date,entry_price\n{symbol},1,2025-01-02,99999999\n")
    check(r.code == 1 and "entry_price" in r.err and "row 2" in r.err and n == 0, f"{_error_line(r)}; events {n}")


_RACE = """
import sys, time, uuid
sys.path.insert(0, {repo!r})
from portfolio.api import Busy, Event, RunRecord, open_portfolio
name, n, done = sys.argv[1], int(sys.argv[2]), 0
with open_portfolio(name, readonly=False) as p:
    while done < n:
        e = Event(name, "strategy", "2026-01-05", "CashFlow", f"{{name}}-{{done}}", {{"type": "DEPOSIT", "amount": 1.0}}, "MANUAL")
        try:
            p.record([e], RunRecord(f"{{name}}-{{done}}-{{uuid.uuid4().hex[:6]}}", "campaign", "x", "x", "ok", {{}}))
            done += 1
        except Busy:
            time.sleep(0.01)
print(done)
"""


# architecture §5 (the writer lock around every write, one transaction per run), ADR 0008 ("a hand run and the scheduled one never run at once")
@case("S1-PF-090", area=AREA, angle="chaos", severity="high", writes=True, needs=PF, title="Two writers at once never interleave or lose an append",
      expected="two processes each appending 15 events through portfolio.api, retrying on Busy: all 30 land, run ids unique, the record verifies")
def two_writers(ctx: Context) -> None:
    home = home_copy(ctx)
    env = env_at(ctx, home)
    py, code = own_python(ctx), _RACE.format(repo=str(ctx.repo))
    procs = [subprocess.Popen([*py, "-c", code, name, "15"], env=env, cwd=ctx.repo, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
             for name in ("campaign-a", "campaign-b")]
    errs = [p.communicate(timeout=600)[1] for p in procs]
    v = ctx.run("portfolio", "verify", env=env)
    landed = count(home, "SELECT COUNT(*) FROM events WHERE portfolio IN ('campaign-a', 'campaign-b')")
    runs = count(home, "SELECT COUNT(*) FROM runs WHERE command = 'campaign'")
    distinct = count(home, "SELECT COUNT(DISTINCT id) FROM runs WHERE command = 'campaign'")
    check(all(p.returncode == 0 for p in procs) and landed == 30 and runs == distinct == 30 and v.code == 0,
          f"writers exit {[p.returncode for p in procs]} ({[e[-150:] for e in errs]}); events {landed}; runs {runs}/{distinct}; verify {tail(v, 120)}")


_HOLD = """
import sys, time
sys.path.insert(0, {repo!r})
from portfolio.api import RunRecord, open_portfolio
def build(p):
    print("holding", flush=True)
    time.sleep(300)
    return []
with open_portfolio("campaign-killed", readonly=False) as p:
    p.record_with(build, RunRecord("campaign-killed-run", "campaign", "x", "x", "ok", {{}}))
"""


# files.py:11-17 (a run killed while holding the lock leaves the lock of a dead process, which the next run takes over), architecture §5
@case("S1-PF-091", area=AREA, angle="chaos", severity="high", writes=True, needs=PF, title="A writer killed while holding the lock leaves nothing half done",
      expected="a process killed inside record_with: its run row is not in the record, the next append through the api succeeds, the record verifies")
def killed_holding_lock(ctx: Context) -> None:
    home = home_copy(ctx)
    env = env_at(ctx, home)
    p = subprocess.Popen([*own_python(ctx), "-c", _HOLD.format(repo=str(ctx.repo))], env=env, cwd=ctx.repo, stdout=subprocess.PIPE, text=True)
    try:
        line = p.stdout.readline().strip()
    finally:
        p.kill()
        p.wait()
    res = ask(ctx, """
        e = Event("campaign-after", "strategy", "2026-01-05", "CashFlow", "after-1", {"type": "DEPOSIT", "amount": 1.0}, "MANUAL")
        with open_portfolio("campaign-after", readonly=False) as p:
            added = p.record([e], RunRecord("campaign-after-run", "campaign", "x", "x", "ok", {}))
            out(added=len(added), killed=any(r.id == "campaign-killed-run" for r in p.runs()))
    """, env=env)
    v = ctx.run("portfolio", "verify", env=env)
    check(line == "holding" and res["added"] == 1 and not res["killed"] and v.code == 0,
          f"held {line == 'holding'}; next append {res['added']}; killed run recorded {res['killed']}; verify {tail(v, 120)}")


_HALF = """
import sqlite3, sys, time
con = sqlite3.connect(sys.argv[1], isolation_level=None, timeout=30)
con.execute("BEGIN IMMEDIATE")
con.execute("INSERT INTO runs (id, command, started, finished, status, summary) VALUES ('campaign-half', 'campaign', 'x', 'x', 'ok', '{}')")
print("written", flush=True)
time.sleep(300)
"""


# architecture §5 ("one transaction per run: written together or not at all"), store/sqlite.py:317-336
@case("S1-PF-092", area=AREA, angle="chaos", severity="high", writes=True, needs=PF, title="A writer killed inside its transaction leaves no trace",
      expected="a process killed after writing a run row but before COMMIT: the row is not there, status reads, verify exits 0")
def killed_mid_transaction(ctx: Context) -> None:
    home = home_copy(ctx)
    p = subprocess.Popen([sys.executable, "-c", _HALF, str(home / RECORD)], stdout=subprocess.PIPE, text=True)
    try:
        line = p.stdout.readline().strip()
    finally:
        p.kill()
        p.wait()
    env = env_at(ctx, home)
    s, v = ctx.run("portfolio", "status", "--json", env=env), ctx.run("portfolio", "verify", env=env)
    half = count(home, "SELECT COUNT(*) FROM runs WHERE id = 'campaign-half'")
    check(line == "written" and half == 0 and s.code == 0 and v.code == 0,
          f"written {line == 'written'}; half row kept {half}; status exit {s.code}; verify {tail(v, 120)}")


# adapters/angelone.py:109-131 and cli.py:138-153 (a broker that can't be reached: retries, then one line naming the failure; no secret, no traceback)
@case("S1-PF-093", area=AREA, angle="chaos", needs=("broker",), title="With the network down, probe fails in one plain line",
      expected="HTTPS_PROXY pointing at a closed port: probe exits 1 within 2 minutes with 'login failed' on stderr, no traceback, no secret")
def probe_network_down(ctx: Context) -> None:
    env = ctx.env(HTTPS_PROXY="http://127.0.0.1:9", HTTP_PROXY="http://127.0.0.1:9", https_proxy=None, http_proxy=None, NO_PROXY=None, no_proxy=None)
    r = ctx.run("portfolio", "probe", env=env, timeout=180)
    shown = leaked(secrets_of(ctx), r.out + r.err)
    check(r.code == 1 and "login failed" in r.err and "Traceback" not in r.err and not shown and r.seconds < 120,
          f"{tail(r, 250)}; {r.seconds} s; secret values shown {shown}")


# =====================================================================================================================
# Performance
# =====================================================================================================================

# architecture §8 (status, verify: a record of a few MB; the fold is incremental)
@case("S1-PF-094", area=AREA, angle="performance", needs=PF, title="status and verify answer quickly on the real record",
      expected="status --json within 20 s and verify within 60 s")
def quick_commands(ctx: Context) -> None:
    need_record(ctx)
    s, v = ctx.run("portfolio", "status", "--json"), ctx.run("portfolio", "verify")
    check(s.code == 0 and v.code == 0 and s.seconds <= 20 and v.seconds <= 60, f"status {s.seconds} s (exit {s.code}); verify {v.seconds} s (exit {v.code})")


# store/replay.py:23-36 (the book loads from the newest snapshot; only a reach-back replays everything)
@case("S1-PF-095", area=AREA, angle="performance", needs=PF, title="Loading the book through the api is fast",
      expected="open_portfolio('live').book() within 5 s; a full replay (book(upto)) within 30 s")
def quick_book(ctx: Context) -> None:
    res = ask(ctx, """
        import time
        with live() as p:
            t0 = time.perf_counter(); p.book(); t1 = time.perf_counter(); p.book(upto="9999-12-31"); t2 = time.perf_counter()
        out(load=round(t1 - t0, 2), replay=round(t2 - t1, 2))
    """)
    check(res["load"] <= 5 and res["replay"] <= 30, f"book {res['load']} s; full replay {res['replay']} s")
