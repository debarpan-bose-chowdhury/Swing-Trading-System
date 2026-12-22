"""The scenarios a tester plays, in order, on one test home. Each one reads as the tester's own script: what they do, what they
expect to see, and the fix they ask for when they see something else. Later scenarios build on the record the go-live made."""

from __future__ import annotations

import logging
import math
import os
import shutil
import sqlite3
import sys
from datetime import date, timedelta
from pathlib import Path

from tests.portfolio_e2e.bench import REPO, Bench, Notebook, now_ist

log = logging.getLogger("portfolio.e2e")


class Account:
    """What the real account and the store show before the test starts: the holdings by NSE symbol, today's closes, and
    whether today is a trading day."""

    def __init__(self, holdings: dict[str, tuple[int, float]], trading_day: bool, closes: dict[str, float], actions: list[str],
                 bought_today: dict[str, int] | None = None, trading_days: list[str] | None = None, fill_price: dict[str, float] | None = None):
        self.holdings, self.trading_day, self.closes, self.actions = holdings, trading_day, closes, actions
        self.bought_today = bought_today or {}  # net delivery shares (NSE and BSE) bought today (sold: negative), from the tradebook
        self.trading_days = trading_days or []  # the store calendar's trading days over the last few weeks and the next one
        self.fill_price = fill_price or {}  # a price of today's fills per ticker (to seed a holding sold out today)

    def before_today(self) -> dict[str, tuple[int, float]]:
        """The holdings as they stood before today's fills: what a seed names (the sync books today's fills itself)."""
        out = {t: (q - self.bought_today.get(t, 0), avg) for t, (q, avg) in self.holdings.items()}
        for t, n in self.bought_today.items():
            if t not in out and n < 0:
                out[t] = (-n, self.fill_price.get(t, 0.0))
        return {t: v for t, v in out.items() if v[0] > 0 and v[1] > 0}


def read_account(bench: Bench) -> tuple[Account, tuple[str, ...]]:
    """Log in to Angel One read-only once, as the sync does, and read the holdings and positions; read the store's calendar,
    closes and recent actions. Returns the account and the secret values (kept in memory only, to mask and to look for)."""
    from portfolio import config
    from portfolio.adapters.angelone import AngelOne, observed_positions, tradebook_rows
    from portfolio.adapters.marketdata import StoreActions, open_market
    from portfolio.credentials import broker_secrets

    env = {**os.environ, **bench.env}
    cfg = config.load_config(env=env)
    secrets = broker_secrets(env)
    today = now_ist().date().isoformat()
    with open_market() as md:
        market = StoreActions(md)
        known = market.symbols()
        trading = market.is_trading_day(today)
        client = AngelOne(cfg, secrets, log)
        client.login()
        try:
            holdings, positions, trades = client.holdings(), client.positions(), client.tradebook()
        finally:
            client.logout()
        observed = observed_positions(holdings, positions, cfg["observedQtyFields"], known)
        bought: dict[str, int] = {}
        price: dict[str, float] = {}
        for f in tradebook_rows(trades, today, known):
            if f["segment"] != "DELIVERY":  # intraday trades and contracts are not in the holdings the seed is made from
                continue
            bought[f["ticker"]] = bought.get(f["ticker"], 0) + (f["qty"] if f["side"] == "BUY" else -f["qty"])
            price[f["ticker"]] = f["price"]
        span = [(date.fromisoformat(today) + timedelta(days=d)).isoformat() for d in range(-40, 8)]
        trading_days = [d for d in span if market.is_trading_day(d)]
        last_day = today
        closes = {}
        for back in range(0, 10):
            day = (date.fromisoformat(today) - timedelta(days=back)).isoformat()
            closes = market.closes(observed, day)
            if closes:
                last_day = day
                break
        start = (date.fromisoformat(today) - timedelta(days=60)).isoformat()
        actions = [f"{e.kind} {e.get('ticker')} {e.day}" for e in market.actions(observed, start, today)]
    log.info("closes from %s", last_day)
    return Account(observed, trading, closes, actions, {t: n for t, n in bought.items() if n}, trading_days, price), tuple(secrets.values())


def gap(qty: int) -> int:
    """Shares off by enough that the value differs by more than 1% (less would read as a split, not a trade)."""
    return max(1, math.ceil(qty * 0.03))


class Plan:
    """The test seed: every holding but one, two of them off by a few shares."""

    def __init__(self, acct: Account):
        base = acct.before_today()
        names = sorted(base)
        self.unseeded = names[-1] if len(names) >= 3 else None
        small = sorted((n for n in names if n != self.unseeded and base[n][0] >= 2), key=lambda n: base[n][0])
        self.short = small[0] if small else None  # seeded short: a missed buy
        self.over = small[1] if len(small) > 1 else None  # seeded over: a missed sale
        seeded = [n for n in names if n != self.unseeded]
        self.parts = {n: ("strategy" if i % 2 == 0 else "own") for i, n in enumerate(seeded)}
        self.entry = (now_ist().date() - timedelta(days=200)).isoformat()
        self.rows = []
        for n in seeded:
            q, avg = base[n]
            if n == self.short:
                q -= gap(q)
            elif n == self.over:
                q += gap(q)
            self.rows.append((n, q, self.entry, round(avg, 2), self.parts[n]))


def lines_of(text: str, word: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith(word)]


WAITS = ("AWAITING_CREDIT", "AWAITING_STORE", "CREDIT_OVERDUE")


def waiting(out: str) -> set[str]:
    """The tickers a sync left waiting on a split or bonus: the record and Angel One rightly differ there for a few days."""
    return {line.split()[1].rstrip(":,") for line in lines_of(out, WAITS) if len(line.split()) > 1}


def compare_with_broker(nb: Notebook, st: dict, acct: Account, out: str, expected: str, severity: str = "high") -> None:
    """The two parts together against Angel One's holdings, leaving out the tickers the sync says wait on a corporate action."""
    held: dict[str, int] = {}
    for part in ("strategy", "own"):
        for t, q in (st.get(part) or {}).items():
            held[t] = held.get(t, 0) + q
    broker = {t: q for t, (q, _) in acct.holdings.items()}
    wait = waiting(out)
    if wait:
        nb.note("waiting on a corporate action, so left out of the comparison: " + ", ".join(sorted(wait)))
    off = {t: (held.get(t, 0), broker.get(t, 0)) for t in sorted(set(held) | set(broker)) if held.get(t, 0) != broker.get(t, 0) and t not in wait}
    nb.expect(not off, expected, off, "reconcile should leave every quantity equal to the broker's", severity=severity)


# --- the scenarios ---------------------------------------------------------------------------------------------------------
def cli_basics(b: Bench, nb: Notebook) -> None:
    nb.start("1. The command line before anything is set up")
    nb.step("python -m portfolio --help")
    code, out, _ = b.run("--help")
    nb.expect(code == 0 and "sync" in out and "schedule" in out, "help exits 0 and names sync and schedule", f"exit {code}: {out[:300]}")
    nb.step("python -m portfolio --bogus")
    before = sorted(p.name for p in b.home.iterdir())
    code, _, err = b.run("--bogus")
    nb.expect(code == 1 and "usage" in err.lower(), "a mistyped flag exits 1 with the usage", f"exit {code}: {err[:300]}")
    nb.expect(sorted(p.name for p in b.home.iterdir()) == before, "a mistyped flag writes nothing in the home",
              sorted(p.name for p in b.home.iterdir()))
    nb.step("python -m portfolio check")
    code, out, err = b.run("check")
    nb.expect(code == 0, "check passes on the test settings (seed and cash flows not written yet count as empty)", f"exit {code}: {out}{err}",
              "check should accept a home with no record yet")
    nb.expect(not (b.home / "portfolio.sqlite").exists(), "check creates no record")


def go_live(b: Bench, nb: Notebook, acct: Account, plan: Plan) -> str:
    nb.start("2. Go-live: the first sync against the real account")
    today = now_ist().date().isoformat()
    nb.step(f"write the test seed ({len(plan.rows)} holdings) and one OPENING cash row")
    b.seed(plan.rows)
    b.cash_flows([(today, "OPENING", 100000, "e2e opening cash")])
    code, out, err = b.run("check")
    nb.expect(code == 0, "check accepts the seed and cash flows", f"exit {code}: {out}{err}")
    nb.step("python -m portfolio sync")
    code, out, err = b.run("sync")
    nb.expect(code == 0, "the first sync exits 0", f"exit {code}: {out[-600:]}{err[-600:]}", "the first sync must not fail on a real account")
    nb.expect("portfolio sync: ok" in out or "portfolio sync: partial" in out, "the sync ends with its status line", out[-400:])
    st = b.status()
    nb.expect(st.get("verified") is True, "status says the record verifies", st)
    compare_with_broker(nb, st, acct, out, "after the sync the two parts together hold exactly what Angel One holds")
    if plan.unseeded:
        nb.expect(any(plan.unseeded in line for line in lines_of(out, "UNSEEDED")), f"{plan.unseeded}, left out of the seed, is reported UNSEEDED",
                  lines_of(out, "UNSEEDED"))
        nb.expect(plan.unseeded in (st.get("own") or {}), f"{plan.unseeded} lands in your own part", st.get("own"))
    else:
        nb.note("the account has fewer than 3 holdings, so no holding is left out of the seed (UNSEEDED not shown)")
    if plan.short:
        nb.expect(any(plan.short in line for line in lines_of(out, "MISSED_BUY")), f"{plan.short}, seeded short, is booked as a MISSED_BUY",
                  out[-800:])
    if plan.over:
        nb.expect(any(plan.over in line for line in lines_of(out, "MISSED_SELL")), f"{plan.over}, seeded over, is booked as a MISSED_SELL",
                  out[-800:])
        nb.expect(len(st.get("estimatedSales") or []) == 1, "status lists one ESTIMATED sale waiting for its correction", st.get("estimatedSales"))
    if not plan.short or not plan.over:
        nb.note("no holding has 2 or more shares, so the missed buy and missed sale cases could not be set up")
    nb.step("read the Excel copies")
    for name in ("holdings.csv", "lots.csv", "journal.csv", "nav.csv", "cash.csv"):
        nb.expect((b.home / "exports" / name).exists(), f"exports/{name} is written")
    rows = b.export("holdings.csv")
    nb.expect(len(rows) == len(acct.holdings), "holdings.csv has one row per holding", f"{len(rows)} rows for {len(acct.holdings)} holdings")
    unpriced = [r["ticker"] for r in rows if not r.get("close")]
    nb.expect(not unpriced or not acct.closes, "every holding has a close from the market data store", unpriced,
              "a holding the store has a close for should be priced in holdings.csv")
    seeded = {r[0]: r for r in plan.rows}
    wrong_dates = [r["ticker"] for r in rows if r["ticker"] in seeded and r["ticker"] not in (plan.short,) and r["opened"] != plan.entry]
    nb.expect(not wrong_dates, f"seeded holdings show their seed date ({plan.entry}) as opened", wrong_dates)
    nb.step("the files a sync leaves behind")
    nb.expect(any((b.home / "logs").glob("portfolio_sync_*.log")), "a dated sync log is written in <home>/logs")
    nb.expect(any((b.home / "snapshots").glob("holdings_*.json")), "the raw holdings reply is kept in <home>/snapshots")
    nb.expect(any((b.home / "backups").glob("portfolio_*.sqlite")), "a backup is written in <home>/backups")
    code, out, err = b.run("verify")
    nb.expect(code == 0, "python -m portfolio verify exits 0", f"exit {code}: {out}{err}")
    return today


def reruns(b: Bench, nb: Notebook) -> None:
    nb.start("3. Running the sync again the same day")
    events, runs = len(b.events()), len(b.runs())
    nb.step("python -m portfolio sync (the day is already synced)")
    code, out, _ = b.run("sync")
    nb.expect(code == 0 and "nothing to do" in out, "a second sync says there is nothing to do and exits 0", f"exit {code}: {out[-300:]}")
    nb.expect(len(b.events()) == events, "it adds no events", f"{events} -> {len(b.events())}")
    nb.step("python -m portfolio sync --force")
    code, out, err = b.run("sync", "--force")
    nb.expect(code == 0, "a forced sync exits 0", f"exit {code}: {out[-300:]}{err[-300:]}")
    nb.expect(len(b.events()) == events, "a forced sync adds nothing twice", f"{events} -> {len(b.events())}",
              "every event of the day must have a key the rerun finds")
    nb.expect(len(b.runs()) == runs + 1, "a forced sync writes one more run row", f"{runs} -> {len(b.runs())}")


def correction(b: Bench, nb: Notebook, plan: Plan, acct: Account) -> None:
    nb.start("4. Correcting an estimated sale from the contract note")
    if not plan.over:
        nb.note("no ESTIMATED sale to correct on this account (see go-live)")
        return
    journal = [r for r in b.export("journal.csv") if r["ticker"] == plan.over]
    nb.expect(len(journal) >= 1, f"journal.csv shows the estimated sale of {plan.over}", journal)
    if not journal:
        return
    trade_id, price = journal[0]["trade_id"], round(acct.holdings[plan.over][1] * 1.01, 2)
    today = now_ist().date().isoformat()
    nb.step(f"add {trade_id} to inputs/corrections.csv at {price} and sync --force")
    b.input_file("corrections.csv", "trade_id,exit_price,exit_date", [(trade_id, price, today)])
    code, out, err = b.run("sync", "--force")
    nb.expect(code == 0, "the sync with the correction exits 0", f"exit {code}: {out[-400:]}{err[-400:]}")
    st = b.status()
    nb.expect(not st.get("estimatedSales"), "status lists no ESTIMATED sale any more", st.get("estimatedSales"))
    row = next((r for r in b.export("journal.csv") if r["ticker"] == plan.over), {})
    nb.expect(abs(float(row.get("exit_price") or 0) - price) < 0.01, f"journal.csv shows the corrected price {price}", row)
    nb.step("sync --force once more")
    events = len(b.events())
    b.run("sync", "--force")
    nb.expect(len(b.events()) == events, "the correction is applied once", f"{events} -> {len(b.events())}")


def moves_and_notes(b: Bench, nb: Notebook, plan: Plan) -> None:
    nb.start("5. Moving shares between the parts, and notes on a trade")
    st = b.status()
    movable = sorted(t for t, q in (st.get("strategy") or {}).items() if q >= 2)
    if not movable:
        nb.note("no strategy holding with 2 or more shares to move")
    else:
        t = movable[0]
        before_s, before_o = st["strategy"][t], (st.get("own") or {}).get(t, 0)
        today = now_ist().date().isoformat()
        nb.step(f"move 1 share of {t} to your own part (inputs/moves.csv) and sync --force")
        b.input_file("moves.csv", "date,ticker,qty,to", [(today, t, 1, "own")])
        code, out, err = b.run("sync", "--force")
        nb.expect(code == 0, "the sync with the move exits 0", f"exit {code}: {out[-400:]}{err[-400:]}")
        st = b.status()
        nb.expect((st.get("strategy") or {}).get(t, 0) == before_s - 1 and (st.get("own") or {}).get(t, 0) == before_o + 1,
                  f"{t}: one share left the strategy part and is in your own part", {"strategy": (st.get("strategy") or {}).get(t),
                                                                                     "own": (st.get("own") or {}).get(t)})
        lots = [r for r in b.export("lots.csv") if r["ticker"] == t and r["part"] == "own"]
        nb.expect(any(r["acquired"] == plan.entry for r in lots), "the moved share keeps its buy date", lots)
    trades = b.export("journal.csv")
    if not trades:
        nb.note("the journal has no sale to write a note on")
        return
    nb.step("write a note on a trade (inputs/notes.csv) and python -m portfolio export")
    events = len(b.events())
    b.input_file("notes.csv", "trade_id,notes,reason,tags", [(trades[0]["trade_id"], "e2e note", "test", "e2e")])
    code, out, err = b.run("export")
    nb.expect(code == 0, "export exits 0", f"exit {code}: {out}{err}")
    row = next((r for r in b.export("journal.csv") if r["trade_id"] == trades[0]["trade_id"]), {})
    nb.expect(row.get("notes") == "e2e note", "journal.csv shows the note", row)
    nb.expect(len(b.events()) == events, "a note adds nothing to the record", f"{events} -> {len(b.events())}")


def cash(b: Bench, nb: Notebook, today: str) -> None:
    nb.start("6. Cash flows")
    before = b.status().get("cash")
    nb.step("add a DEPOSIT of 5000 and sync --force")
    b.cash_flows([(today, "OPENING", 100000, "e2e opening cash"), (today, "DEPOSIT", 5000, "e2e deposit")])
    code, out, err = b.run("sync", "--force")
    nb.expect(code == 0, "the sync exits 0", f"exit {code}: {out[-300:]}{err[-300:]}")
    after = b.status().get("cash")
    nb.expect(before is not None and after is not None and abs(after - before - 5000) < 0.01, "cash rises by 5000", f"{before} -> {after}")
    nb.expect(any(r.get("kind") == "DEPOSIT" for r in b.export("cash.csv")) or any("5000" in str(r) for r in b.export("cash.csv")),
              "cash.csv shows the deposit", b.export("cash.csv"))
    nb.step("change the OPENING row (a row already read) and sync --force")
    b.cash_flows([(today, "OPENING", 999999, "changed"), (today, "DEPOSIT", 5000, "e2e deposit")])
    code, out, err = b.run("sync", "--force")
    nb.expect(code == 0 and "INPUT NOT READ" in out and "partial" in out, "the sync is partial and names the changed row",
              f"exit {code}: {out[-500:]}")
    nb.expect(b.status().get("cash") == after, "cash is unchanged", b.status().get("cash"))
    nb.step("put the row back and sync --force")
    b.cash_flows([(today, "OPENING", 100000, "e2e opening cash"), (today, "DEPOSIT", 5000, "e2e deposit")])
    code, out, _ = b.run("sync", "--force")
    nb.expect(code == 0 and "portfolio sync: ok" in out, "the sync is ok again", f"exit {code}: {out[-300:]}")


def scheduled(b: Bench, nb: Notebook) -> None:
    nb.start("7. The scheduled sync's own mode")
    now = now_ist()
    nb.step(f"python -m portfolio sync --scheduled at {now:%H:%M} IST")
    code, out, err = b.run("sync", "--scheduled")
    nb.expect(code == 0, "the scheduled sync exits 0 (before 15:45, or the day already synced)", f"exit {code}: {out[-300:]}{err[-300:]}")
    if now.strftime("%H:%M") < "15:45":
        nb.expect("before 15:45" in out, "before 15:45 it says the tradebook is not final and does nothing", out[-300:])
    else:
        nb.expect("nothing to do" in out, "after 15:45 on a synced day it does nothing", out[-300:])
    nb.step("python -m portfolio schedule --show")
    code, out, err = b.run("schedule", "--show")
    if sys.platform == "win32":
        if code == 0:
            nb.expect("Portfolio Sync" in out, "the installed task is shown", out[-400:])
        else:
            nb.note("the Portfolio Sync task is not installed yet (python -m portfolio schedule --install, cmd as administrator)")
    else:
        nb.expect("-m portfolio sync --scheduled" in out, "off Windows it prints the task it would install", out[-400:])


def busy(b: Bench, nb: Notebook) -> None:
    nb.start("8. Two writers at once")
    from portfolio.files import exclusive_lock  # the lock the portfolio itself takes

    nb.step("hold the record's writer lock (as a running sync would) and start another sync")
    with exclusive_lock(b.home / "writer.lock"):
        code, out, err = b.run("sync", "--force")
        nb.expect(code == 2 and "busy" in err.lower(), "the second sync exits 2, busy", f"exit {code}: {out[-200:]}{err[-300:]}")
        code, out, err = b.run("sync", "--force", "--scheduled")
        nb.expect(code == 0, "the scheduled sync reports busy as 0 (its next trigger tries again)", f"exit {code}: {err[-300:]}")
        code, out, err = b.run("status")
        nb.expect(code == 0, "status still reads the record while it is locked", f"exit {code}: {out[-200:]}{err[-200:]}")
    code, out, _ = b.run("sync", "--force")
    nb.expect(code == 0, "with the lock gone the sync runs", f"exit {code}: {out[-200:]}")


def broken_record(b: Bench, nb: Notebook) -> None:
    nb.start("9. A record edited by hand, and a restore from backup")
    scratch = b.home.parent / (b.home.name + "-scratch")
    shutil.rmtree(scratch, ignore_errors=True)
    shutil.copytree(b.home, scratch, ignore=shutil.ignore_patterns("writer.lock", "e2e-conf"))
    env = {"PORTFOLIO_HOME": str(scratch)}
    try:
        nb.step("change one event's payload in a copy of the record (as a hand edit in a SQLite tool would)")
        with sqlite3.connect(scratch / "portfolio.sqlite") as con:
            con.execute("DROP TRIGGER events_no_update")
            seq = con.execute("SELECT seq FROM events WHERE kind IN ('Buy', 'CashFlow') ORDER BY seq LIMIT 1").fetchone()[0]
            con.execute("UPDATE events SET payload = replace(payload, '1', '2') WHERE seq = ?", (seq,))
        code, out, err = b.run("verify", env=env)
        nb.expect(code == 1 and ("seq" in (out + err).lower() or "event" in (out + err).lower()), "verify exits 1 and names the bad row",
                  f"exit {code}: {out[-300:]}{err[-300:]}")
        code, out, err = b.run("sync", "--force", env=env)
        nb.expect(code == 1, "a sync refuses to write to a record that does not verify", f"exit {code}: {out[-300:]}{err[-300:]}")
        code, out, err = b.run("status", env=env)
        nb.expect(code == 1, "status exits 1 on a record that does not verify", f"exit {code}: {out[-200:]}")
        nb.step("copy the newest backup over the record, as the guide says, and verify")
        newest = sorted((scratch / "backups").glob("portfolio_*.sqlite"))[-1]
        shutil.copy2(newest, scratch / "portfolio.sqlite")
        for extra in ("portfolio.sqlite-wal", "portfolio.sqlite-shm"):
            (scratch / extra).unlink(missing_ok=True)
        code, out, err = b.run("verify", env=env)
        nb.expect(code == 0, "the restored record verifies", f"exit {code}: {out[-300:]}{err[-300:]}")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def bad_settings(b: Bench, nb: Notebook) -> None:
    nb.start("10. Settings and inputs a person can get wrong")
    conf = b.home.parent / (b.home.name + "-badconf")
    shutil.rmtree(conf, ignore_errors=True)
    conf.mkdir()
    try:
        def overlay(settings: dict) -> dict[str, str]:
            import json
            (conf / "portfolio.json").write_text(json.dumps(settings), encoding="utf-8")
            return {"PORTFOLIO_CONFIG": str(conf / "portfolio.json"), "PORTFOLIO_HOME": str(conf / "home")}

        nb.step("a seed row with a quantity written as a word")
        (conf / "seed.csv").write_text("ticker,qty,entry_date,entry_price\nAAA,ten,2026-01-01,100\n", encoding="utf-8")
        (conf / "flows.csv").write_text("date,type,amount_inr,note\n2026-01-01,OPENING,1000,x\n", encoding="utf-8")
        env = overlay({"seedFile": str(conf / "seed.csv"), "cashFlowsFile": str(conf / "flows.csv")})
        code, out, err = b.run("check", env=env)
        nb.expect(code == 1 and "row 2" in err and "ten" in err, "check exits 1 naming the file, the row and the value", f"exit {code}: {err[-300:]}")
        nb.step("a cash-flow type misspelt (OPENNING)")
        (conf / "seed.csv").write_text("ticker,qty,entry_date,entry_price\n", encoding="utf-8")
        (conf / "flows.csv").write_text("date,type,amount_inr,note\n2026-01-01,OPENNING,1000,x\n", encoding="utf-8")
        code, out, err = b.run("check", env=env)
        nb.expect(code == 1 and "OPENNING" in err, "check exits 1 naming the bad type", f"exit {code}: {err[-300:]}")
        nb.step("a misspelt setting")
        code, out, err = b.run("check", env=overlay({"actionGraceDay": 5}))
        nb.expect(code == 1 and "actionGraceDay" in err, "an unknown setting is refused by name", f"exit {code}: {err[-300:]}")
        nb.step("a seed file outside the repository, the home and the settings folder")
        outside = Path(os.environ.get("SYSTEMROOT", "C:/Windows")) / "win.ini" if sys.platform == "win32" else Path("/etc/hosts")
        code, out, err = b.run("check", env=overlay({"seedFile": str(outside)}))
        nb.expect(code == 1 and "must be inside" in err, "a file anywhere else on the disk is refused", f"exit {code}: {err[-300:]}")
        nb.step("a record home inside the repository")
        code, out, err = b.run("check", env={"PORTFOLIO_HOME": str(REPO / "e2e-home"), "PORTFOLIO_CONFIG": b.env["PORTFOLIO_CONFIG"]})
        nb.expect(code == 1 and "outside the repository" in err, "a home inside the repository is refused", f"exit {code}: {err[-300:]}")
        nb.expect(not (REPO / "e2e-home").exists(), "and nothing is created there")
        onedrive = os.environ.get("ONEDRIVE")
        if onedrive:
            nb.step("a record home inside OneDrive")
            code, out, err = b.run("check", env={"PORTFOLIO_HOME": str(Path(onedrive) / "PortfolioE2E-test"), "PORTFOLIO_CONFIG": b.env["PORTFOLIO_CONFIG"]})
            nb.expect(code == 1 and "OneDrive" in err, "a home inside OneDrive is refused", f"exit {code}: {err[-300:]}")
    finally:
        shutil.rmtree(conf, ignore_errors=True)


def secrets_missing(b: Bench, nb: Notebook) -> None:
    nb.start("11. A broker secret not set")
    env = {"MARKETDATA_CREDENTIALS": str(b.home / "no-such-credentials.env")}
    drop = ("ANGEL_MPIN",)
    nb.step("check and sync with ANGEL_MPIN unset (and no credentials file)")
    code, out, err = b.run("check", env=env, drop=drop)
    nb.expect(code == 0 and "ANGEL_MPIN" in (out + err), "check still passes and names ANGEL_MPIN as missing", f"exit {code}: {out}{err}")
    code, out, err = b.run("sync", "--force", env=env, drop=drop)
    nb.expect(code == 1 and "ANGEL_MPIN" in (out + err), "the sync exits 1 naming ANGEL_MPIN", f"exit {code}: {out[-300:]}{err[-300:]}")
    shown = nb.leaks(out + err)
    nb.expect(not shown, "no secret value is printed", f"{shown} value(s) printed", "never print a secret value")


def strategy_view(b: Bench, nb: Notebook, acct: Account) -> None:
    nb.start("12. What a strategy reads")
    from portfolio.api import open_portfolio

    today = now_ist().date().isoformat()
    st = b.status()
    nb.step("open the record read-only through portfolio.api and take the view at today's closes")
    with open_portfolio("live", b.home) as p:
        view = p.view(today, acct.closes)
        opens = p.book().open_orders if hasattr(p.book(), "open_orders") else None
    nb.expect(sorted(view.holdings()) == sorted(st.get("strategy") or {}), "the view's holdings are the strategy part",
              (sorted(view.holdings()), sorted(st.get("strategy") or {})))
    nb.expect(sorted(view.own_holdings()) == sorted(st.get("own") or {}), "your own part is listed apart", sorted(view.own_holdings()))
    nb.expect(abs(view.nav - (view.positions_value + view.cash)) < 0.01, "NAV is the strategy holdings' value plus cash", view.nav)
    nb.expect(abs(view.cash - (st.get("cash") or 0)) < 0.01, "the view's cash is the record's", (view.cash, st.get("cash")))
    del opens
    nb.step("the view cannot write")
    try:
        with open_portfolio("live", b.home) as p:
            p.record([], None)  # type: ignore[arg-type]
        nb.expect(False, "a read-only portfolio refuses to record", "it recorded", "record() must refuse on a read-only portfolio")
    except PermissionError:
        nb.expect(True, "a read-only portfolio refuses to record")


def logs_and_secrets(b: Bench, nb: Notebook, acct: Account) -> None:
    nb.start("13. Logs, raw replies and secrets")
    text = b.log_text()
    nb.step("read every log in <home>/logs")
    nb.expect(bool(text), "the logs are there", len(text))
    shown = nb.leaks(text)
    nb.expect(not shown, "no secret value is in any log", f"{shown} value(s) found", "never log a secret value")
    raw = "".join(p.read_text(encoding="utf-8", errors="replace") for p in (b.home / "snapshots").glob("*.json"))
    shown = nb.leaks(raw)
    nb.expect(not shown, "no secret value is in the raw replies kept", f"{shown} value(s) found")
    nb.expect("jwtToken" not in raw and "Bearer" not in text, "no session token is kept in a file")
    nb.step("corporate actions the store has for these holdings (last 60 days)")
    if acct.actions:
        nb.note("store actions in the last 60 days: " + "; ".join(acct.actions[:10]))
    else:
        nb.note("the store has no split, bonus or dividend for these holdings in the last 60 days, so none could be seen live")


def finish(b: Bench, nb: Notebook) -> None:
    nb.start("14. The record at the end")
    code, out, err = b.run("verify")
    nb.expect(code == 0, "verify exits 0", f"exit {code}: {out}{err}")
    code, out, err = b.run("status")
    nb.expect(code == 0 and "last sync" in out, "status reads as a person would read it", out)
    code, out, err = b.run("export")
    nb.expect(code == 0, "export exits 0", f"exit {code}: {err}")
