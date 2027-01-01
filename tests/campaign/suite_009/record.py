"""The stored record over weeks: a random life written night by night, with reruns, crashes, copies, tampering and corrections between the
nights, must give the book of the same life told in one go; and a simulated portfolio must follow its orders to the share, day after day."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import law
from tests.campaign.suite_009.lives import LIFE

RECORD = LIFE + '''
import shutil, sqlite3, tempfile
from contextlib import closing
from pathlib import Path
from portfolio.api import Pending, RunRecord, open_portfolio, simulate
from portfolio.services.simulate import open_with_cash, seed
from portfolio.store.sqlite import SqliteStore
_T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
def home(): return Path(tempfile.mkdtemp(dir=_T.name)).resolve()
def no(f, *a, **k): return refused(f, *a, kind=Exception, **k)
def rr(n, status="ok", command="test", day=None): return RunRecord(f"r{n}", command, f"2026-01-01T{n // 60:02d}:{n % 60:02d}:00", f"2026-01-01T{n // 60:02d}:{n % 60:02d}:30", status, {"day": day} if day else {})
OPENED = ev("CashFlow", D(0), "OPEN", source="MANUAL", type="OPENING", amount=1_000_000.0)
def tale(g, n=8, names=("AAA",)):
    """A life in the order it happened, from the opening cash on."""
    f, a, l = life(g, g.sample(["Dividend", "Split", "Bonus", "Demerger"], 2), ["Buy", "Buy", "Sell", "Move", "Dividend"], n, names); return [OPENED, *f, *sorted([*a, *l], key=lambda e: (e.day, e.source != "STORE_ACTION"))]
def cut(g, es):
    """The life in nights: a night holds whole days."""
    out = []
    for e in es:
        if out and (e.day == out[-1][-1].day or g.random() < 0.5): out[-1].append(e)
        else: out.append([e])
    return out
def put(h, events, n, name="t"):
    with open_portfolio(name, h, readonly=False) as p: return len(p.record(events, rr(n)))
def write(h, parts, first=0): return [put(h, p, first + i) for i, p in enumerate(parts)]
def snap(b): return json.loads(json.dumps(b.snapshot()))
def now(h, upto=None, name="t"):
    with open_portfolio(name, h) as p: return snap(p.book(upto))
def straight(es): return snap(fold(Book("t", 0.0, keep_log=True), es))
def fine(h):
    with SqliteStore.open(h, readonly=True) as s: v = s.verify(); return v.ok
def rows(h):
    with open_portfolio("t", h) as p: return [len(p.events()), len(p.runs())]
def sql(h, *lines):
    """Somebody changes the file with another program, guards taken off."""
    with closing(sqlite3.connect(h / "portfolio.sqlite")) as c:
        for (n,) in c.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall(): c.execute(f"DROP TRIGGER {n}")
        for x in lines: c.execute(x)
        c.commit()
def undo(keys, day, key="rev"): return ev("Reverse", day, key, source="MANUAL", keys=list(keys))
def last(h):
    with open_portfolio("t", h) as p: return p.events()[-1]
'''
few = lambda *a, n=4, **k: law(*a, n=n, **k)
once = lambda *a, **k: law(*a, n=1, **k)
rows = [
    few("architect", "A life written night by night is the life told in one go", "es = tale(g); h = home(); write(h, cut(g, es)); return now(h), straight(es)", n=8),
    few("architect", "However the nights are cut, the record holds the same book", "es = tale(g); a, b = home(), home(); write(a, cut(g, es)); write(b, cut(g, es)); return now(a), now(b)", n=6),
    few("architect", "One event a night gives the same book as all in one night", "es = tale(g, 6); a, b = home(), home(); write(a, [[e] for e in es]); write(b, [es]); return now(a), now(b)"),
    few("architect", "After every night the file proves itself whole", "h = home(); out = []\nfor i, p in enumerate(cut(g, tale(g))): put(h, p, i); out.append(fine(h))\nreturn all(out)"),
    few("support", "A night run twice adds nothing the second time and changes nothing", "ns = cut(g, tale(g)); h = home(); write(h, ns); a = now(h); k = [put(h, p, 100 + i) for i, p in enumerate(ns)]; return [k, now(h), fine(h)], [[0] * len(ns), a, True]"),
    few("support", "Each night sends again the last three: the book is the same", "ns = cut(g, tale(g)); a, b = home(), home(); write(a, ns); [put(b, sum(ns[max(0, i - 2):i + 1], []), i) for i in range(len(ns))]; return now(b), now(a)"),
    few("support", "Every night leaves its row, also one that brought nothing", "ns = cut(g, tale(g)); h = home(); write(h, ns); put(h, [], 200); put(h, ns[-1], 201); return rows(h), [sum(map(len, ns)), len(ns) + 2]"),
    few("data", "The book as of any past day is the life up to that day", "es = tale(g); h = home(); write(h, cut(g, es)); d = g.choice(es).day; return now(h, d), straight([e for e in es if e.day <= d])", n=6),
    few("data", "The book as of a past day is the same before and after later nights", "es = tale(g); ns = cut(g, es); k = g.randint(1, len(ns)); h = home(); write(h, ns[:k]); d = ns[k - 1][-1].day; a = now(h, d); write(h, ns[k:], 50); return now(h, d), a", n=6),
    few("data", "As of today is now", "es = tale(g); h = home(); write(h, cut(g, es)); return now(h, es[-1].day), now(h)"),
    few("chaos", "A night that fails at its last event writes none of it, and runs well when mended", "es = tale(g); ns = cut(g, es); h = home(); write(h, ns[:-1]); a, n = now(h), rows(h); x = no(put, h, [*ns[-1], undo(['nobody'], es[-1].day)], 90); return [x, now(h), rows(h), put(h, ns[-1], 91), now(h)], [True, a, n, len(ns[-1]), straight(es)]"),
    few("chaos", "A night stopped while it writes leaves the night before", "import portfolio.store.sqlite as Q\nes = tale(g); ns = cut(g, es); h = home(); write(h, ns[:-1]); a, n = now(h), rows(h); old = Q.SqliteStore._snapshot\ndef die(*a, **k): raise KeyboardInterrupt()\nQ.SqliteStore._snapshot = die\ntry: x = refused(put, h, ns[-1], 90, kind=KeyboardInterrupt)\nfinally: Q.SqliteStore._snapshot = old\nreturn [x, now(h), rows(h), fine(h), put(h, ns[-1], 90), now(h)], [True, a, n, True, len(ns[-1]), straight(es)]"),
    few("chaos", "Without any saved book the log alone gives the same one", "es = tale(g); h = home(); write(h, cut(g, es)); a = now(h); sql(h, 'DELETE FROM snapshots'); return [now(h), fine(h)], [a, True]"),
    few("chaos", "With only some of the saved books left, the same", "es = tale(g); h = home(); write(h, cut(g, es)); a = now(h); sql(h, f'DELETE FROM snapshots WHERE rowid % 3 = {g.randint(0, 2)}'); return [now(h), fine(h)], [a, True]"),
    few("security", "An amount changed on any night of the past is found, and no night is written after it", "es = tale(g); ns = cut(g, es); h = home(); write(h, ns[:-1]); k = g.randint(1, sum(map(len, ns[:-1]))); sql(h, f\"UPDATE events SET payload = replace(payload, '0', '1') || ' ' WHERE seq = {k}\"); return [fine(h), no(put, h, ns[-1], 90)], [False, True]"),
    few("security", "Any night's event taken out is found, the last one too", "es = tale(g); h = home(); write(h, cut(g, es)); sql(h, f'DELETE FROM events WHERE seq = {g.choice([len(es), g.randint(1, len(es))])}'); return fine(h), False", n=6),
    few("security", "A saved book somebody made richer is found", "es = tale(g); h = home(); write(h, cut(g, es)); sql(h, \"UPDATE snapshots SET state = replace(state, '\\\"cash\\\":', '\\\"cash\\\":1') WHERE seq = (SELECT MAX(seq) FROM snapshots)\"); return fine(h), False"),
    few("security", "The file's own guards refuse a change or a removal of what is written", "es = tale(g, 3); h = home(); write(h, [es])\ndef go(x):\n    with closing(sqlite3.connect(h / 'portfolio.sqlite')) as c: c.execute(x); c.commit()\nreturn [no(go, \"UPDATE events SET day = '2020-01-01'\"), no(go, 'DELETE FROM events'), now(h)], [True, True, straight(es)]", n=2),
    few("support", "A copy made halfway and put back goes on to the same book", "es = tale(g); ns = cut(g, es); k = g.randint(1, len(ns)); h, c = home(), home(); write(h, ns[:k])\nwith SqliteStore.open(h, readonly=True) as s: s.backup(c / 'portfolio.sqlite')\nwrite(h, ns[k:], 50); write(c, ns[k:], 50); return [now(c), fine(c)], [now(h), True]"),
    few("support", "A copy does not change when the record goes on", "es = tale(g); ns = cut(g, es); h, c = home(), home(); write(h, ns[:-1]); a = now(h)\nwith SqliteStore.open(h, readonly=True) as s: s.backup(c / 'portfolio.sqlite')\nwrite(h, ns[-1:], 50); return now(c), a"),
    few("security", "Opened to read, nothing can be written, and the file stays as it is", "es = tale(g, 3); h = home(); write(h, [es]); b = (h / 'portfolio.sqlite').read_bytes()\nwith open_portfolio('t', h) as p: x = no(p.record, [buy('AAA', 1, 1.0, es[-1].day, key='new')], rr(9)); p.book(); p.runs()\nreturn x and (h / 'portfolio.sqlite').read_bytes() == b", n=2),
    few("data", "The same key with another amount is refused and the night with it", "es = tale(g); h = home(); write(h, cut(g, es)); a = now(h); e = buy('AAA', 5, 10.0, es[-1].day, key='OPEN'); return [no(put, h, [buy('BBB', 1, 5.0, es[-1].day, key='fresh'), e], 90), now(h)], [True, a]"),
    few("support", "A night's run id used twice is refused", "es = tale(g); ns = cut(g, es); h = home(); write(h, ns[:-1]); return [no(put, h, ns[-1], 0), put(h, ns[-1], 99)], [True, len(ns[-1])]"),
    few("architect", "The last trade reversed on a later night is a life without it", "es = tale(g); t = buy('AAA', 9, 40.0, D(20), key='last', c=1.0) if g.random() < 0.5 else ev('CashFlow', D(20), 'last', source='MANUAL', type='DEPOSIT', amount=50.0); h = home(); write(h, [*cut(g, es), [t], [undo(['last'], D(21))]]); return short(open_portfolio('t', h).book()), short(fold(Book('t', 0.0, keep_log=True), es))"),
    few("architect", "Reversed on the last night or right away: the same shares and cash", "es = tale(g); x = buy('CCC', 7, 30.0, es[-1].day, key='x', c=1.0); y = [buy('DDD', 3, 20.0, D(20), key='y', c=1.0)]; a, b = home(), home(); write(a, [[*es, x], [undo(['x'], D(21))], y]); write(b, [[*es, x], y, [undo(['x'], D(21))]])\nf = lambda h: short(open_portfolio('t', h).book())\nreturn f(a), f(b)"),
    few("architect", "Two portfolios written by turns keep to themselves", "from dataclasses import replace\nes = tale(g); ns = cut(g, es); h = home()\nfor i, p in enumerate(ns): put(h, p, 2 * i); put(h, [replace(e, portfolio='u', payload=e.payload) for e in p], 2 * i + 1, 'u')\na, b = now(h), now(h, name='u'); b['portfolio'] = 't'; return [a, b, fine(h)], [straight(es), a, True]"),
    once("security", "An event of another portfolio is refused", "h = home(); put(h, [OPENED], 0); return no(put, h, [OPENED], 1, 'u')"),
    few("data", "The trades told a name apart or mixed give each name the same", "es = tale(g, 10, ('AAA', 'BBB')); h = home(); write(h, cut(g, es)); b = open_portfolio('t', h).book(); f = lambda b, t: [b.held(t), b.held(t, 'own')]; one = lambda t: fold(Book('t', 0.0, keep_log=True), [e for e in es if e.get('ticker') in (None, t)]); return [f(b, t) for t in ('AAA', 'BBB')], [f(one(t), t) for t in ('AAA', 'BBB')]"),
    few("economist", "Cash at the end is the opening cash, every trade and each dividend on the shares held the day before", "f, a, l = life(g, ['Dividend', 'Dividend'], ['Buy', 'Sell', 'Dividend'], 8); es = [OPENED, *f, *sorted([*a, *l], key=lambda e: (e.day, e.source != 'STORE_ACTION'))]; h = home(); write(h, cut(g, es)); own = lambda d: sum(e.get('qty') * (1 if e.kind == 'Buy' else -1) for e in es if e.kind in ('Buy', 'Sell') and e.part == 'strategy' and e.day < d); return open_portfolio('t', h).book().cash, 1e6 + sum(e.get('cashDelta') for e in es if e.kind in ('Buy', 'Sell') and e.part == 'strategy') + sum(e.get('perShare') * own(e.day) for e in es if e.kind == 'Dividend')"),
    few("support", "The realised journal of the record is that of the life told in one go", "es = tale(g); h = home(); write(h, cut(g, es))\nwith open_portfolio('t', h) as p: return p.journal_rows(), p.journal_rows(fold(Book('t', 0.0, keep_log=True), es))"),
    few("support", "The last good sync is the newest that worked, whatever failed after it", "h = home(); put(h, [OPENED], 0); st = [g.choice(['ok', 'partial', 'failed']) for _ in range(8)]\nwith open_portfolio('t', h, readonly=False) as p:\n    for i, s in enumerate(st): p.record([], rr(10 + i, s, 'sync', D(i)))\n    good = [D(i) for i, s in enumerate(st) if s != 'failed']; return [p.last_good_sync_day(), p.last_sync().status], [max(good) if good else None, st[-1]]"),
    few("architect", "The strategy that is live is the last one that went live, and the same one again is no change", "h = home(); put(h, [OPENED], 0); pick = [(g.choice('ab'), g.choice(['1', '2'])) for _ in range(6)]\nwith open_portfolio('t', h, readonly=False) as p: got = [p.go_live(*x, D(i + 1), rr(10 + i)) for i, x in enumerate(pick)]; l = p.live_strategy()\nreturn [got, l['strategy'], l['version']], [[i == 0 or pick[i - 1] != x for i, x in enumerate(pick)], *pick[-1]]"),
]
table("S9-REC", 1, "the record", "portfolio", RECORD, rows)

PAPER = RECORD + '''
COST = C | {"slippageBpsPerSide": {"LargeCap": 0, "SmallCap": 50}}
def wd(n):
    d, out = date(2026, 1, 5), []
    while len(out) < n: out.append(d.isoformat()) if d.weekday() < 5 else None; d += timedelta(days=1)
    return out
DAYS = wd(30)
class Shop:
    """Open prices and company actions, both by day; asked as the store is asked."""
    def __init__(self, opens, acts=()): self.opens, self.acts = opens, list(acts)
    def open_on(self, t, day): return self.opens.get((t, day))
    def actions(self, held, since, asof): return [a for a in self.acts if a.get("ticker") in held and since < a.day <= asof]
def opens(g, names="AB", gap=0.0): return {(t, d): round(g.uniform(50, 150), 2) for t in names for d in DAYS if g.random() >= gap}
def paper(cash=100_000.0, name="paper"):
    h = home(); p = open_portfolio(name, h, readonly=False); open_with_cash(p, DAYS[0], cash); return p
def do(p, shop, i, orders, tag="", carry=7, warn=None, costs=None): return simulate(p, shop, DAYS[i], f"{DAYS[i]}{tag}", orders, costs or COST, carry, 30, warn or (lambda w: None))
def order(i, t, side, q, wait=1, bucket="LargeCap"): return Pending(DAYS[i], DAYS[i + wait], t, side, q, bucket)
def orders(g, n, names="AB"):
    """One order a day for a while: buys, and sales of what the earlier orders bought."""
    have, out = dict.fromkeys(names, 0), []
    for i in range(n):
        t = g.choice(names); sale = have[t] > 0 and g.random() < 0.5; q = have[t] if sale else g.randint(1, 50); have[t] = 0 if sale else have[t] + q; out.append(order(i, t, "SELL" if sale else "BUY", q))
    return out, have
def held(b): return {t: p.qty for t, p in b.positions("strategy").items()}
def has(x): return {t: q for t, q in x.items() if q}
'''
papers = [
    few("market", "Orders filled day after day leave exactly the shares ordered", "o, have = orders(g, 12); p, s = paper(1e6), Shop(opens(g)); [do(p, s, i, o) for i in range(14)]; return held(p.book()), has(have)"),
    few("market", "Each order is filled once, at the next day's open", "o, _ = orders(g, 8); p, s = paper(1e6), Shop(opens(g)); [do(p, s, i, o) for i in range(12)]; f = [(e.day, e.get('ticker'), e.get('qty'), e.get('price')) for e in p.events() if e.kind in ('Buy', 'Sell')]; return sorted(f), sorted((x.execution_date, x.ticker, x.qty, s.opens[x.ticker, x.execution_date]) for x in o)"),
    few("economist", "The cash is the opening cash and every fill, charges and all", "o, _ = orders(g, 10); p, s = paper(1e6), Shop(opens(g)); [do(p, s, i, o) for i in range(12)]; return p.book().cash, 1e6 + sum(e.get('cashDelta') for e in p.events() if e.kind in ('Buy', 'Sell'))"),
    few("support", "Every day run twice gives the book of every day run once", "o, _ = orders(g, 8); s = Shop(opens(g)); a, b = paper(1e6), paper(1e6); [do(a, s, i, o) for i in range(10)]; [do(b, s, i, o, t) for i in range(10) for t in ('x', 'y')]; f = lambda p: [held(p.book()), p.book().cash]; return f(a), f(b)"),
    few("support", "The last day run again with other orders follows the new ones only", "p, s = paper(1e6), Shop(opens(g)); q = g.randint(1, 40); do(p, s, 1, [order(0, 'A', 'BUY', 9)], 'x'); b = do(p, s, 1, [order(0, 'B', 'BUY', q)], 'y'); return [held(b), b.cash], [{'B': q}, 1e6 + p.events()[-1].get('cashDelta')]"),
    few("support", "A few days missed: the orders still young enough are filled the first day back", "k = g.randint(1, 4); p, s = paper(1e6), Shop(opens(g)); do(p, s, 0, []); b = do(p, s, 1 + k, [order(0, 'A', 'BUY', 10)]); return [held(b), p.events()[-1].get('price')], [{'A': 10}, s.opens['A', DAYS[1 + k]]]"),
    few("market", "An order older than the carry window is never filled", "p, s = paper(1e6), Shop(opens(g)); do(p, s, 0, []); return held(do(p, s, g.randint(6, 20), [order(0, 'A', 'BUY', 10)])), {}"),
    few("market", "A day without a price fills on the first day with one", "k = g.randint(2, 4); x = {d: v for d, v in opens(g, 'A').items() if d[1] >= DAYS[k]}; p = paper(1e6); [do(p, Shop(x), i, [order(0, 'A', 'BUY', 10)]) for i in range(8)]; f = [e for e in p.events() if e.kind == 'Buy']; return [(e.day, e.get('price')) for e in f], [(DAYS[k], x['A', DAYS[k]])]"),
    few("market", "A stop that says sell every day sells once", "p, s = paper(1e6), Shop(opens(g)); o = [order(0, 'A', 'BUY', 20), *[order(i, 'A', 'SELL', 20) for i in range(3, 8)]]; [do(p, s, i, o) for i in range(12)]; return [[e.kind for e in p.events() if e.kind in ('Buy', 'Sell')], held(p.book())], [['Buy', 'Sell'], {}]"),
    few("market", "Never more sold than held, whatever the orders say", "o = [order(i, g.choice('AB'), g.choice(['BUY', 'SELL', 'SELL']), g.randint(1, 60)) for i in range(12)]; p, s = paper(1e6), Shop(opens(g, gap=0.2)); b = [do(p, s, i, o) for i in range(14)]; return all(q > 0 for x in b for q in held(x).values())", n=6),
    few("economist", "Never more spent than there is, whatever the orders say", "o = [order(i, t, 'BUY', g.randint(1, 200)) for i in range(10) for t in 'AB']; p, s = paper(20_000.0), Shop(opens(g)); b = [do(p, s, i, o) for i in range(12)]; return all(x.cash >= 0 for x in b)", n=6),
    few("support", "An order cut or dropped for want of cash says so", "w = []; p, s = paper(1000.0), Shop(opens(g)); b = do(p, s, 1, [order(0, 'A', 'BUY', 500)], warn=w.append); return held(b).get('A', 0) < 500 and len(w) == 1"),
    few("market", "A split between two days turns the shares into new ones once, also when the day is run again", "q = g.randint(1, 40); a = ev('Split', DAYS[3], 'sp', source='STORE_ACTION', ticker='A', ratio=5.0); from dataclasses import replace\np, s = paper(1e6), Shop(opens(g), [replace(a, portfolio='paper')]); [do(p, s, i, [order(0, 'A', 'BUY', q)], t) for i in range(8) for t in 'xy']; return held(p.book()), {'A': 5 * q}"),
    few("economist", "A dividend is paid once on the shares held the day before", "from dataclasses import replace\nq = g.randint(1, 40); a = replace(ev('Dividend', DAYS[3], 'dv', source='STORE_ACTION', ticker='A', perShare=2.5), portfolio='paper'); f = lambda acts: [p := paper(1e6), [do(p, Shop(s, acts), i, [order(0, 'A', 'BUY', q)]) for i in range(8)], p.book().cash][-1]; s = opens(g); return f([a]) - f([]), 2.5 * q"),
    few("data", "A dividend the store learns of days later is still paid, once", "from dataclasses import replace\nq = g.randint(1, 40); a = replace(ev('Dividend', DAYS[3], 'dv', source='STORE_ACTION', ticker='A', perShare=2.5), portfolio='paper'); s = opens(g); k = g.randint(4, 9); f = lambda acts, k: [p := paper(1e6), [do(p, Shop(s, acts if i >= k else []), i, [order(0, 'A', 'BUY', q)]) for i in range(12)], p.book().cash][-1]; return f([a], k), f([a], 0)"),
    few("data", "A dividend from before the portfolio began is not paid", "from dataclasses import replace\na = replace(ev('Dividend', DAYS[0], 'dv', source='STORE_ACTION', ticker='A', perShare=2.5), portfolio='paper'); p = paper(1e6); s = opens(g); [do(p, Shop(s, [a]), i, [order(0, 'A', 'BUY', 5)]) for i in range(6)]; return [e for e in p.events() if e.kind == 'Dividend'], []"),
    few("economist", "Costlier slippage never leaves more cash", "o, _ = orders(g, 8); s = Shop(opens(g)); f = lambda b: [p := paper(1e6), [do(p, s, i, o, costs=COST | {'slippageBpsPerSide': {'LargeCap': b}}) for i in range(10)], p.book().cash][-1]; return f(0) > f(10) > f(50)"),
    few("architect", "Closed and opened again each day, the portfolio is the same", "o, _ = orders(g, 8); s = Shop(opens(g)); a, b = paper(1e6), paper(1e6); [do(a, s, i, o) for i in range(10)]; h = b.home; b.close()\nfor i in range(10):\n    with open_portfolio('paper', h, readonly=False) as x: do(x, s, i, o)\nreturn [held(a.book()), a.book().cash], [held(x := open_portfolio('paper', h).book()), x.cash]"),
    few("architect", "A portfolio started as a copy of a book holds its strategy part and its cash, none of the owner's", "b = in_time(*life(g, ['Dividend'], ['Buy', 'Sell'])); p = open_portfolio('shadow', home(), readonly=False); seed(p, b, D(20), lambda d: True); c = p.book(); return [held(c), c.cash, c.positions('own')], [held(b), round(b.cash, 2), {}]"),
    few("data", "The day's book of a rerun of an earlier day knows nothing of later days", "o, _ = orders(g, 8); p, s = paper(1e6), Shop(opens(g)); b = [[held(x), x.cash] for x in (do(p, s, i, o) for i in range(10))]; k = g.randint(1, 8); x = p.book(DAYS[k]); return [held(x), x.cash], b[k]"),
    few("support", "The record of a paper portfolio proves itself whole after reruns and actions", "o, _ = orders(g, 6); p, s = paper(1e6), Shop(opens(g, gap=0.2)); [do(p, s, i, o, t) for i in range(8) for t in 'xy']; return fine(p.home)"),
]
table("S9-PAP", 1, "the simulated portfolio", "portfolio", PAPER, papers)
