"""Corporate actions, holidays and the store's own states, played on a test record of its own against the real Angel One account
and a small copy of the market data store (ScratchMarket), so a split, a bonus, a dividend or a holiday can be added without
touching the real store. Day 1 adds them; each later run (`--continue`, on a later trading day) checks how they settle: a
credit Angel One never makes turns overdue, and a split only Angel One shows is inferred, then replaced when the store learns it.

Roles, from the account's holdings: DIV gets a dividend, SPLIT a 1:2 split, BONUS a 1:1 bonus (all with today's ex-date, which
Angel One will never credit, since they are not real), and HALF is seeded at half the shares and twice the price, as if Angel One
had split it and the store never heard."""

from __future__ import annotations

import math
from datetime import date, timedelta

from tests.portfolio_e2e.bench import Bench, Notebook, ScratchMarket, now_ist
from tests.portfolio_e2e.scenarios import Account, lines_of

GRACE = 1  # actionGraceDays in this record: a credit or a store wait settles after one calendar day


def roles(acct: Account) -> dict[str, str | None]:
    """The holdings that play each part, none traded today (a fill would change the quantities each check counts on)."""
    names = sorted(t for t in acct.holdings if t not in acct.bought_today)
    even = [n for n in names if acct.holdings[n][0] >= 2 and acct.holdings[n][0] % 2 == 0]
    half = even[0] if even else None
    rest = [n for n in names if n != half]
    return {"HALF": half, "DIV": rest[0] if rest else None, "SPLIT": rest[1] if len(rest) > 1 else None,
            "BONUS": rest[2] if len(rest) > 2 else None}


def _bench(root, nb: Notebook, market: ScratchMarket) -> Bench:
    b = Bench(root / "corp-test", nb, extra_env=market.env)
    b.settings["actionGraceDays"] = GRACE
    b.write_settings()
    return b


def day_one(root, nb: Notebook, acct: Account, state: dict) -> None:
    today = now_ist().date().isoformat()
    r = roles(acct)
    market = ScratchMarket(root / "corp-market")
    b = _bench(root, nb, market)
    state["corp"] = {"roles": r, "day1": today, "copied": today, "holdings": {t: list(v) for t, v in acct.holdings.items()}}

    nb.start("15. A small copy of the market data store for corporate actions")
    nb.step("copy the held stocks' last 45 days of bars and the calendar from the real store")
    copied = market.copy_from_real(sorted(acct.holdings), (now_ist().date() - timedelta(days=45)).isoformat())
    nb.expect(copied > 0, "the copy has the held stocks' bars", f"{copied} bars")
    entry = (now_ist().date() - timedelta(days=200)).isoformat()
    rows = []
    for t, (q, avg) in sorted(acct.before_today().items()):  # the sync books today's fills itself
        rows.append((t, q // 2, entry, round(avg * 2, 2), "strategy") if t == r["HALF"] else (t, q, entry, round(avg, 2), "strategy"))
    b.seed(rows)
    b.cash_flows([(today, "OPENING", 100000, "e2e opening cash")])
    nb.note("roles: " + ", ".join(f"{k} {v}" for k, v in r.items()))

    nb.start("16. A holiday")
    nb.step("mark today a holiday in the copy and sync")
    market.set_day(today, "holiday")
    code, out, err = b.run("sync")
    nb.expect(code == 0 and "nothing to do" in out, "a sync on a holiday exits 0 and does nothing", f"exit {code}: {out[-300:]}{err[-300:]}")
    nb.expect(not (b.home / "portfolio.sqlite").exists() or not b.events(), "a holiday adds nothing to the record")
    market.set_day(today, "trading")

    nb.start("17. A split only Angel One shows (the store never heard)")
    nb.step(f"first sync, with {r['HALF']} seeded at half the shares and twice the price")
    code, out, err = b.run("sync")
    nb.expect(code == 0, "the first sync exits 0", f"exit {code}: {out[-500:]}{err[-500:]}")
    if r["HALF"]:
        nb.expect(any(r["HALF"] in line for line in lines_of(out, "AWAITING_STORE")),
                  f"{r['HALF']} waits for the store (AWAITING_STORE): nothing is booked as a trade", out[-800:], severity="high")
        st = b.status()
        nb.expect((st.get("strategy") or {}).get(r["HALF"]) == acct.holdings[r["HALF"]][0] // 2, "the record keeps the seeded shares while it waits",
                  (st.get("strategy") or {}).get(r["HALF"]))
        nb.expect((st.get("lastSync") or {}).get("status") == "ok", "a store wait leaves the sync ok", st.get("lastSync"))
    else:
        nb.note("no holding with an even number of shares: the split-only-Angel-One-shows case is not set up")

    if r["DIV"]:
        nb.start("18. A dividend")
        q = acct.holdings[r["DIV"]][0]
        cash = b.status().get("cash")
        nb.step(f"add a dividend of 2.50 a share on {r['DIV']} (ex-date today) to the store and sync --force")
        market.add_action(r["DIV"], today, "dividend", amount=2.5)
        code, out, err = b.run("sync", "--force")
        nb.expect(code == 0, "the sync exits 0", f"exit {code}: {out[-400:]}{err[-400:]}")
        after = b.status().get("cash")
        nb.expect(cash is not None and after is not None and abs(after - cash - 2.5 * q) < 0.01, f"cash rises by 2.50 x {q} shares",
                  f"{cash} -> {after}", severity="high")
        nb.expect(sum(1 for row in b.export("cash.csv") if "DIVIDEND" in str(row).upper()) == 1, "cash.csv shows the dividend once",
                  b.export("cash.csv"))
        nb.step("sync --force again")
        b.run("sync", "--force")
        nb.expect(b.status().get("cash") == after, "the dividend is credited once", b.status().get("cash"), severity="high")

    for role, kind in (("SPLIT", "split"), ("BONUS", "bonus")):
        t = r[role]
        if not t:
            nb.note(f"not enough holdings for the {kind} case")
            continue
        nb.start(f"{19 if role == 'SPLIT' else 20}. A {'1:2 split' if role == 'SPLIT' else '1:1 bonus'} Angel One has not credited")
        q, avg = acct.holdings[t]
        nb.step(f"add a {kind} of {t} (ratio 2, ex-date today) to the store and sync --force")
        market.add_action(t, today, kind, ratio=2.0)
        code, out, err = b.run("sync", "--force")
        nb.expect(code == 0, "the sync exits 0", f"exit {code}: {out[-400:]}{err[-400:]}")
        st = b.status()
        nb.expect((st.get("strategy") or {}).get(t) == 2 * q, f"the record holds {2 * q} shares of {t}", (st.get("strategy") or {}).get(t),
                  severity="high")
        nb.expect(any(t in line for line in lines_of(out, "AWAITING_CREDIT")), f"{t} waits for Angel One's credit (AWAITING_CREDIT)",
                  out[-800:], "a split or bonus the broker has not credited yet must wait, not book a trade", severity="high")
        nb.expect(not any(t in line for line in lines_of(out, ("MISSED_BUY", "MISSED_SELL"))), "no trade is booked for it", out[-800:],
                  severity="high")
        lots = [row for row in b.export("lots.csv") if row["ticker"] == t]
        if role == "SPLIT":
            nb.expect(lots and all(row["acquired"] == entry for row in lots), "the split keeps the lots' buy date", lots)
            nb.expect(lots and all(math.isclose(float(row["price"]), round(avg, 2) / 2, rel_tol=1e-3) for row in lots),
                      "the split halves the lots' price", lots, severity="high")
        else:
            nb.expect(any(float(row["price"]) == 0 and row["acquired"] == today for row in lots),
                      "the bonus adds a zero-cost lot dated the ex-date", lots, severity="high")

    nb.start("21. The store busy or missing")
    nb.step("hold the store's writer lock (as a running market data update does) and sync --force")
    with market.held():
        code, out, err = b.run("sync", "--force")
        nb.expect(code == 3, "the sync exits 3 (not ready: the next try reads)", f"exit {code}: {out[-300:]}{err[-300:]}")
        code, out, err = b.run("sync", "--force", "--scheduled")
        nb.expect(code == 0, "the scheduled sync reports it as 0", f"exit {code}: {err[-300:]}")
    nb.step("point MARKETDATA_HOME at an empty folder and sync --force")
    empty = root / "corp-empty-store"
    empty.mkdir(exist_ok=True)
    code, out, err = b.run("sync", "--force", env={"MARKETDATA_HOME": str(empty)})
    nb.expect(code == 3 and "backfill" in (out + err), "no store exits 3 and says to run the market data backfill", f"exit {code}: {err[-300:]}")
    code, out, err = b.run("sync", "--force", "--scheduled", env={"MARKETDATA_HOME": str(empty)})
    nb.expect(code == 0, "the scheduled sync reports it as 0", f"exit {code}: {err[-300:]}")
    code, out, err = b.run("verify")
    nb.expect(code == 0, "the record still verifies", f"exit {code}: {out}{err}")


def later_day(root, nb: Notebook, acct: Account, state: dict) -> None:
    corp = state.get("corp")
    if not corp:
        nb.note("day 1 did not set up the corporate-action record")
        return
    today, day1, r = now_ist().date().isoformat(), corp["day1"], corp["roles"]
    market = ScratchMarket(root / "corp-market")
    b = _bench(root, nb, market)
    run_no = state.get("runs", 1)
    seeded = {t: tuple(v) for t, v in corp["holdings"].items()}

    nb.start(f"22. Corporate actions, {(date.fromisoformat(today) - date.fromisoformat(day1)).days} day(s) after they were added")
    nb.step("copy the new days' bars into the store copy and sync")
    market.copy_from_real(sorted(seeded), corp["copied"])
    corp["copied"] = today
    code, out, err = b.run("sync")
    nb.expect(code == 0, "the sync exits 0", f"exit {code}: {out[-600:]}{err[-600:]}")
    gaps = [d for d in _days_after(corp.get("last", day1), today) if d in acct.trading_days]
    if gaps:
        nb.expect("Trading days with no sync" in out and all(d in out for d in gaps), "it lists the trading days with no sync",
                  out[-600:], severity="low")
    days = (date.fromisoformat(today) - date.fromisoformat(day1)).days
    for role in ("SPLIT", "BONUS"):
        t = r[role]
        if not t:
            continue
        if seeded[t][0] != acct.holdings.get(t, (None,))[0]:
            nb.note(f"{t} changed at Angel One since day 1, so its credit wait cannot be judged")
            continue
        want = "AWAITING_CREDIT" if days <= GRACE else "CREDIT_OVERDUE"
        nb.expect(any(t in line for line in lines_of(out, want)), f"{t}: {want} after {days} day(s) (grace {GRACE})", out[-800:],
                  severity="high")
        if want == "CREDIT_OVERDUE":
            st = b.status()
            nb.expect(t in ((st.get("lastSync") or {}).get("heldBack") or []), f"{t} is held back and the sync is partial", st.get("lastSync"))
    t = r["HALF"]
    if t and seeded[t][0] == acct.holdings.get(t, (None,))[0]:
        if not corp.get("inferred"):
            nb.expect(any(t in line for line in lines_of(out, "INFERRED_SPLIT")), f"{t}: the split is inferred from Angel One after the grace",
                      out[-800:], severity="high")
            st = b.status()
            nb.expect((st.get("strategy") or {}).get(t) == seeded[t][0], f"the record now holds Angel One's {seeded[t][0]} shares of {t}",
                      (st.get("strategy") or {}).get(t), severity="high")
            nb.step(f"the store learns it was a 1:1 bonus with ex-date {day1}: add it and sync --force")
            market.add_action(t, day1, "bonus", ratio=2.0, seen=today)
            code, out, err = b.run("sync", "--force")
            nb.expect(code == 0 and any(t in line for line in lines_of(out, "STORE_ACTION")),
                      "the store's bonus replaces the inferred split (STORE_ACTION)", f"exit {code}: {out[-600:]}", severity="high")
            lots = [row for row in b.export("lots.csv") if row["ticker"] == t]
            nb.expect(any(float(row["price"]) == 0 for row in lots) and sum(int(row["qty"]) for row in lots) == seeded[t][0],
                      "the lots now carry the bonus's zero-cost shares and Angel One's quantity", lots, severity="high")
            corp["inferred"] = True
        else:
            nb.expect(not any(t in line for line in lines_of(out, ("AWAITING", "INFERRED", "MISSED"))), f"{t} has settled", out[-600:])
    if r["DIV"]:
        nb.expect(sum(1 for row in b.export("cash.csv") if "DIVIDEND" in str(row).upper()) == 1, "the day-1 dividend is still credited once",
                  b.export("cash.csv"), severity="high")
    code, out, err = b.run("verify")
    nb.expect(code == 0, "the record verifies", f"exit {code}: {out}{err}")
    corp["last"] = today
    state["runs"] = run_no + 1


def _days_after(start: str, end: str) -> list[str]:
    d0, d1 = date.fromisoformat(start), date.fromisoformat(end)
    return [(d0 + timedelta(n)).isoformat() for n in range(1, (d1 - d0).days)]
