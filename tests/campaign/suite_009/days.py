"""The daily sync over whole weeks: a made-up broker trades, splits, pays and fails, the store hears of it late, and whatever happened the
record must end at the broker's shares, with the money that really moved, and verify."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law

WORLD = HOLD + '''
import argparse, json, sys, tempfile, logging
from pathlib import Path
from datetime import date, timedelta
from tests.portfolio.test_sync import Env, FakeBroker, hold as shown, tb, LOG
from portfolio.core.events import Event
from portfolio.core.ports import RunRecord
from portfolio.store import replay
from portfolio.store.sqlite import SqliteStore
import os
from portfolio.services import sync as sm
NAMES = ("AAA", "BBB", "CCC"); logging.disable(logging.CRITICAL)
FULL = (sm.exports.refresh, SqliteStore.backup, os.fsync)
def light(on=True):
    """The stories need no spreadsheet copies, backups or flushes to the disk: they only make each day slow."""
    sm.exports.refresh, SqliteStore.backup, os.fsync = ((lambda *a, **k: None,) * 3) if on else FULL
light()
class World:
    """The broker's truth, day by day, and the record that the real sync keeps of it."""
    def __init__(s, g):
        s.g, s.tmp = g, tempfile.TemporaryDirectory(ignore_cleanup_errors=True); s.env = Env(Path(s.tmp.name)); s.fast(); s.d = date(2026, 9, 21); s.market = s.env.market
        s.qty, s.cost, s.px = dict.fromkeys(NAMES, 0), dict.fromkeys(NAMES, 0.0), {"AAA": 100.0, "BBB": 50.0, "CCC": 200.0}
        s.owed, s.news, s.book_rows, s.fid, s.spent, s.reports = {}, [], [], 0, 0.0, []
        s.paid, s.orders = {}, 0
    def fast(s): s.env.store._con.execute("PRAGMA synchronous=OFF")
    @property
    def day(s): return s.d.isoformat()
    def order(s, t, side, qty):
        s.orders += 1; end = (s.d + timedelta(days=6)).isoformat()
        s.env.store.append([Event("live", "strategy", s.day, "Intent", f"I-{t}-{side}-{s.day}", {"ticker": t, "side": side, "qty": qty, "reason": "rank", "executionDate": s.day, "expires": end}, "SIMULATED")], RunRecord(f"risk-{s.orders}", "risk", s.day, s.day, "ok", {}))
    def trade(s, t, side, qty, mine=True):
        """qty shares in one or two fills, asked for by the strategy or the owner's own."""
        if mine: s.order(t, side, qty)
        parts = [qty] if qty < 2 or s.g.random() < 0.6 else [qty // 2, qty - qty // 2]
        for n in parts:
            s.fid += 1; s.book_rows.append(tb(f"{t}-EQ", side, n, s.px[t], str(s.fid))); v = n * s.px[t]
            if side == "BUY": s.qty[t] += n; s.cost[t] += v
            else: s.cost[t] *= (s.qty[t] - n) / s.qty[t]; s.qty[t] -= n
            s.spent += (v if side == "BUY" else -v) * mine
    def action(s, kind, t, told=1, credit=0, **k):
        """An ex-date this morning; the store hears of it `told` days from now, the broker credits new shares `credit` days from now."""
        r = k.get("ratio", 1.0)
        if kind in ("Split", "Bonus"):
            new = round(s.qty[t] * r)
            if credit: s.owed[t] = [new - s.qty[t], credit]
            s.qty[t] = new; s.px[t] = round(s.px[t] / r, 2)
        if kind == "Dividend": s.paid[t] = s.paid.get(t, 0.0) + s.qty[t] * k["perShare"]
        s.news.append([told, Event("live", "strategy", s.day, kind, f"ACT-{t}-{s.day}-{kind}", {"ticker": t, **k}, "STORE_ACTION")])
    def busy(s, t): return t in s.owed or any(e.get('ticker') == t for _, e in s.news)
    def broker(s, **k):
        h = [shown(f"{t}-EQ", s.qty[t] - s.owed.get(t, [0])[0], s.cost[t] / (s.qty[t] - s.owed.get(t, [0])[0]), s.px[t]) for t in NAMES if s.qty[t] - s.owed.get(t, [0])[0] > 0]
        return FakeBroker(tradebook=s.book_rows, holdings=h, **k)
    def tell(s):
        """What the store knows at this day's sync."""
        for row in s.news[:]:
            if row[0] <= 0: s.market.acts.append(row[1]); s.news.remove(row)
        for t in NAMES: s.market.closes_by[t, s.day] = s.px[t]
    def sync(s, **k):
        s.tell(); r = s.env.day(s.day, s.broker(**k), k.pop("force", False) if "force" in k else False); s.reports.append(r); return r
    def night(s):
        """On to the next trading day: fills are forgotten by the broker, news and credits come a day closer."""
        n = 3 if s.d.weekday() == 4 else 1; s.d += timedelta(days=n); s.book_rows = []
        for row in s.news: row[0] -= 1
        for t in list(s.owed):
            s.owed[t][1] -= 1
            if s.owed[t][1] <= 0: del s.owed[t]
        for t in NAMES: s.px[t] = round(s.px[t] * s.g.uniform(0.97, 1.03), 2)
    def some(s, mine=True, lots=20):
        """A few trades of the day, in stocks with no action under way."""
        for t in NAMES:
            if s.busy(t) or s.g.random() < 0.4: continue
            if s.qty[t] and s.g.random() < 0.5:
                who = s.env_part(t); k = s.g.randint(1, max(1, s.parts(t, who) // lots)) * lots if s.parts(t, who) >= lots else 0
                if k: s.trade(t, "SELL", k, who == "strategy")
            else: s.trade(t, "BUY", s.g.randint(1, 6) * lots, mine if isinstance(mine, bool) else s.g.random() < 0.5)
    def book(s): return s.env.book()
    def parts(s, t, part): return s.book().held(t, part)
    def env_part(s, t): return "strategy" if s.parts(t, "strategy") else "own"
    def rest(s, days=4):
        """Quiet days at the end, so everything late has arrived."""
        for _ in range(days): s.sync(); s.night()
        s.sync()
    def held(s): b = s.book(); return {t: b.held(t, "strategy") + b.held(t, "own") for t in NAMES}
    def events(s, *kinds): return [e for _, e in s.env.store.events("live") if not kinds or e.kind in kinds]
    def close(s): s.env.store.close(); s.tmp.cleanup()
    def restart(s): s.env.store.close(); s.env.store = SqliteStore.open(s.env.home); s.fast()
def live(g, story, days=6):
    w = World(g); w.trade("AAA", "BUY", 100); w.trade("BBB", "BUY", 200); w.sync(); w.night()
    for i in range(days): story(w, i); w.night()
    w.rest(); return w
def ending(g, story, look, days=6):
    w = live(g, story, days)
    try: return look(w)
    finally: w.close()
# what may happen on a day
def plain(w, i): w.some(); w.sync()
def mixed(w, i): w.some(mine=None); w.sync()
def twice(w, i): w.some(); w.sync(); w.sync()
def missed(w, i):
    w.some(); w.g.random() < 0.6 and w.sync()
def no_trades(w, i): w.some(); w.sync(fail=("tradebook",)) if w.g.random() < 0.4 else w.sync()
def no_holdings(w, i): w.some(); w.sync(fail=("holdings",)) if w.g.random() < 0.5 else w.sync()
def no_login(w, i): w.some(); w.g.random() < 0.4 and w.sync(login_fails=True); w.sync()
def reopened(w, i): w.some(); w.sync(); w.restart()
def one(kind, t="AAA", at=2, **k):
    def story(w, i):
        if i == at and w.qty[t]: w.action(kind, t, **{a: (v(w.g) if callable(v) else v) for a, v in k.items()})
        w.some(); w.sync()
    return story
two = lambda g: float(g.choice([2, 5, 10])); up = lambda g: g.choice([2.0, 1.5, 3.0]); lag = lambda g: g.randint(1, 4)
def sold_then_bonus(w, i):
    """A bonus's ex-date on which part or all of the old shares are sold, the store told days later."""
    if i == 2:
        q = w.qty["AAA"]; w.action("Bonus", "AAA", told=w.g.randint(1, 3), credit=2, ratio=2.0)
        k = w.g.choice([q // 2, q]); k and w.trade("AAA", "SELL", k, w.env_part("AAA") == "strategy")
    w.some(); w.sync()
def torn(w, i):
    """The sync stops half way on some days (its write fails), and the next try the same evening does it all."""
    w.some()
    if w.g.random() < 0.5:
        st = w.env.store
        def fail(*a, **k): raise OSError("disk full")
        st.append, kept = fail, st.append
        try: w.sync()
        except OSError: pass
        finally: del st.append
    w.sync()
shares = lambda w: (w.held(), w.qty)
def sound(w): v = w.env.store.verify(); return bool(v.ok) or str(v)
def idle(w): n = len(w.events()); w.sync(); w.sync(); return len(w.events()), n
def money(w):
    """Opening cash, less what the strategy's shares really cost, less the charges booked, plus the dividends paid on them."""
    fees = sum(e.get("charges") for e in w.events("Buy", "Sell") if e.part == "strategy"); b = w.book()
    return b.cash, 300000.0 - w.spent - fees + sum(i[3] for i in b.income if i[1] == "strategy")
def paid(w): return sum(i[3] for i in w.book().income), sum(w.paid.values())
def no_guess(w): gone = w.book().voided; return [e.key for e in w.events() if e.source in ("ESTIMATED", "BROKER_AVG") and e.key not in gone], []
def one_life(w):
    """Every share bought was sold, moved or is still held: pieces and lots add up to the buys."""
    b = w.book(); new = sum(e.get("qty") for e in w.events("Buy")); return sum(p.qty for p in b.pieces) + sum(x.qty for p in b.parts for x in b.positions(p).values()), new
def same_again(w): b = w.book(); full = replay.load_upto(w.env.store, "live", "2099-01-01"); return full.snapshot(), b.snapshot()
'''
STORIES = {  # what the days bring -> (story, whether every fill was seen on its own day and no count changed)
    "plain trading": ("plain", True), "the owner trading beside the strategy": ("mixed", True), "two syncs every day": ("twice", True),
    "days with no sync at all": ("missed", False), "days when the tradebook would not load": ("no_trades", False),
    "days when the holdings would not load": ("no_holdings", True), "a login that fails first": ("no_login", True),
    "the record closed and opened every night": ("reopened", True), "a write that failed and was tried again": ("torn", True),
    "a split the store hears of late": ("one('Split', told=lag, ratio=two)", True), "a split the broker credits late": ("one('Split', told=1, credit=3, ratio=two)", True),
    "a bonus the store hears of late": ("one('Bonus', told=lag, ratio=up)", True), "a bonus the broker credits late": ("one('Bonus', told=1, credit=3, ratio=2.0)", True),
    "shares sold on a late bonus's ex-date": ("sold_then_bonus", True), "a dividend the store hears of late": ("one('Dividend', told=lag, perShare=2.5)", True),
}
CHECKS = {
    "the record ends at the broker's shares": ("shares", "market", "high", False),
    "the record verifies": ("sound", "architect", "high", False),
    "two more syncs the same evening add nothing": ("idle", "support", "medium", False),
    "the cash is what the trades really moved": ("money", "economist", "high", True),
    "no guessed trade is left": ("no_guess", "data", "high", True),
}
rows = [law(angle, f"After weeks of {what}, {check}", f"return ending(g, {story}, {look})", sev, 3)
        for what, (story, seen) in STORIES.items() for check, (look, angle, sev, exact) in CHECKS.items() if seen or not exact]
rows += [
    law("market", "A dividend heard of up to four days late is paid once, on the evening-before shares", "return ending(g, one('Dividend', told=lag, perShare=2.5), paid)", n=3),
    law("market", "A dividend heard of after everything was sold is still paid in full", "def story(w, i):\n    if i == 2: w.action('Dividend', 'AAA', told=2, perShare=3.0); w.trade('AAA', 'SELL', w.qty['AAA'])\n    w.sync()\nreturn ending(g, story, paid)", n=4),
    law("architect", "Every share bought is sold or still held, after weeks of plain trading", "return ending(g, plain, one_life)", n=3),
    law("architect", "The record read from its newest snapshot is the one read from its first day, after a late bonus and a sale", "return ending(g, sold_then_bonus, same_again)", n=3),
    law("architect", "The same after a late split", "return ending(g, one('Split', told=lag, ratio=two), same_again)", n=3),
    law("architect", "The same after weeks with days missed", "return ending(g, missed, same_again)", n=3),
    law("chaos", "Every trouble at once: shares still end at the broker's and the record verifies", "def story(w, i):\n    if i == 1: w.action('Split', 'AAA', told=2, credit=1, ratio=2.0)\n    if i == 2 and w.qty['BBB']: w.action('Dividend', 'BBB', told=1, perShare=1.0)\n    g.choice([plain, mixed, twice, missed, no_trades, no_holdings, no_login, reopened, torn])(w, i)\nreturn ending(g, story, lambda w: (w.held(), w.qty) if sound(w) is True else sound(w))", n=6),
]
table("S9-DAY", 1, "portfolio", "portfolio", WORLD, rows)
