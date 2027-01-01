"""What is put right nights later: estimates corrected, trades reversed and told again, fills heard of late, orders filled bit by bit; the
stored record must end as if the truth had been told in time."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import law
from tests.campaign.suite_009.record import RECORD

MENDED = RECORD + '''
from decimal import Decimal
def guess(qty, p, day, key="s"): return sell("AAA", qty, p, day, key=key, source="ESTIMATED", c=1.0)
def right(on, key="fix", target="s", **k): return Event("t", "strategy", on, "Correct", key, {"target": target, **k}, "MANUAL") if "day" in k else ev("Correct", on, key, source="MANUAL", target=target, **k)
def at(h): return open_portfolio("t", h).book()
def gains(b): return sorted([p.ticker, p.qty, p.buy_day, p.sell_day, p.pnl] for p in b.pieces)
def like(h, es): return [at(h).cash, gains(at(h)), {t: p.qty for t, p in at(h).positions().items()}], [(b := fold(Book("t", 0.0, keep_log=True), es)).cash, gains(b), {t: p.qty for t, p in b.positions().items()}]
START = [OPENED, buy("AAA", 100, 50.0, D(1), key="b", c=2.0)]
LATER = [buy("BBB", 9, 20.0, D(6), key="l1", c=1.0), buy("AAA", 10, 70.0, D(7), key="l2", c=1.0), sell("BBB", 4, 30.0, D(8), key="l3", c=1.0)]
def orders_(g, n=6): return [want("AAA", "BUY", g.randint(5, 60), D(i), D(i + 1), D(i + 1 + g.randint(0, 6)), key=f"w{i}") for i in range(0, 2 * n, 2)]
'''
few = lambda *a, n=4, **k: law(*a, n=n, **k)
rows = [
    few("economist", "An estimated sale corrected nights later ends as the sale at its real price", "q, p, r = g.randint(1, 100), price(g), price(g); h = home(); write(h, [START, [guess(q, p, D(5))], LATER, [right(D(9), price=r, cashAdjust=round(q * (r - p), 2))]]); return like(h, [*START, guess(q, r, D(5)), *LATER])"),
    few("economist", "Corrected to another day, the gain falls on that day", "h = home(); q = g.randint(1, 100); write(h, [START, [guess(q, 60.0, D(5))], LATER, [right(D(9), day=D(3))]]); return like(h, [*START, guess(q, 60.0, D(3)), *LATER])"),
    few("support", "The night of the correction run twice corrects once", "h = home(); c = [right(D(9), price=80.0, cashAdjust=200.0)]; write(h, [START, [guess(10, 60.0, D(5))], LATER, c]); a = now(h); return [put(h, c, 50), now(h)], [0, a]"),
    few("architect", "A correction reversed brings back the estimate", "h = home(); ns = [START, [guess(g.randint(1, 100), 60.0, D(5))], LATER]; write(h, ns); a = short(at(h)); write(h, [[right(D(9), price=price(g), cashAdjust=5.0)], [undo(['fix'], D(10))]], 20); return short(at(h)), a"),
    few("security", "Only an estimate can be corrected: a broker's fill never, and the night is not written", "h = home(); write(h, [START, [sell('AAA', 10, 60.0, D(5), key='s', c=1.0)]]); a = now(h); return [no(put, h, [right(D(9), price=80.0)], 9), no(put, h, [right(D(9), target='nobody', price=80.0)], 10), now(h)], [True, True, a]"),
    few("data", "An estimate corrected after a later split keeps the gain of its own sale", "h = home(); q, r = g.randint(1, 50), price(g); x = act_on('AAA', 'Split', D(7), 'x', ratio=5.0); write(h, [START, [guess(q, 60.0, D(5))], [x], [right(D(9), price=r, cashAdjust=round(q * (r - 60.0), 2))]]); return like(h, [*START, guess(q, r, D(5)), x])"),
    few("data", "A correction and its reversal many times over leave nothing behind", "h = home(); write(h, [START, [guess(20, 60.0, D(5))]]); a = short(at(h)); [write(h, [[right(D(9), key=f'c{i}', price=price(g), cashAdjust=1.5)], [undo([f'c{i}'], D(9), f'u{i}')]], 20 + 2 * i) for i in range(4)]; return [short(at(h)), fine(h)], [a, True]", n=3),
    few("architect", "Names taken back after weeks leave the record of the others", "es = tale(g, 10, ('AAA', 'BBB')); h = home(); write(h, cut(g, es)); k = [e.key for e in es if e.get('ticker') == 'BBB']; put(h, [undo(k, D(30))], 90) if k else 0; return short(at(h)), short(fold(Book('t', 0.0, keep_log=True), [e for e in es if e.key not in k]))", n=6),
    few("architect", "A whole night taken back and told again under new keys is the same book", "from dataclasses import replace\nes = tale(g); ns = cut(g, es); h = home(); write(h, ns); z = [e for e in ns[-1] if e.key != 'OPEN']; put(h, [undo([e.key for e in z], z[-1].day), *[replace(e, key=e.key + 'x') for e in z]], 90) if z else 0; f = lambda b: [b.cash, {t: p.qty for p_ in ('strategy', 'own') for t, p in b.positions(p_).items()}, gains(b)]; return f(at(h)), f(fold(Book('t', 0.0, keep_log=True), es))", n=6),
    few("support", "What was taken back does not come again under its old key", "h = home(); write(h, [START, [e := buy('CCC', 5, 9.0, D(4), key='e', c=1.0)], [undo(['e'], D(5))]]); return [put(h, [e], 9), at(h).held('CCC')], [0, 0]", n=1),
    few("security", "Taking back a buy whose shares were sold is refused, and the night is not written", "q = g.randint(1, 100); h = home(); write(h, [START, [sell('AAA', q, 60.0, D(5), key='s', c=1.0)]]); a = now(h); return [no(put, h, [undo(['b'], D(6))], 9), now(h), put(h, [undo(['s', 'b'], D(6))], 10), at(h).cash], [True, a, 1, 1e6]"),
    few("data", "The book of a day before the reversal still shows what was taken back later", "h = home(); write(h, [START, LATER]); a = now(h, D(8)); put(h, [undo(['l1', 'l3'], D(10))], 9); return [now(h, D(8)), at(h).held('BBB')], [a, 0]", n=1),
    few("data", "A fill of another stock heard of nights late changes nothing else", "q = g.randint(1, 30); e = buy('CCC', q, 11.0, D(3), key='c', c=1.0); a, b = home(), home(); write(a, [START, [e], LATER]); write(b, [START, LATER, [e]]); return short(at(b)), short(at(a))"),
    few("data", "Fills heard of in any order leave the same cash and the same shares", "es = [buy(g.choice('AB') * 3, g.randint(1, 50), price(g), D(2 + i), key=f'f{i}', c=1.0) for i in range(10)]; q = es[:]; g.shuffle(q); a, b = home(), home(); write(a, [[OPENED], *[[e] for e in es]]); write(b, [[OPENED], *[[e] for e in q]]); f = lambda h: [at(h).cash, at(h).held('AAA'), at(h).held('BBB')]; return f(a), f(b)"),
    few("economist", "Hundreds of trades add up to the paisa", "es = [buy('AAA', g.randint(1, 9), round(g.uniform(1, 99), 2), D(2 + i // 10), key=f'f{i}', c=round(g.uniform(0, 9), 2)) for i in range(300)]; h = home(); write(h, [[OPENED], es[:150], es[150:]]); return at(h).cash, float(Decimal(1000000) - sum((Decimal(str(e.get('qty'))) * Decimal(str(e.get('price'))) + Decimal(str(e.get('charges'))) for e in es), Decimal(0))), 1e-9", n=2),
    few("economist", "Money in and out over weeks is listed once each, by its day", "es = [ev('CashFlow', D(2 + i), f'm{i}', source='MANUAL', type=(t := g.choice(['DEPOSIT', 'WITHDRAWAL'])), amount=float(g.randint(1, 9000))) for i in range(10)]; h = home(); write(h, [[OPENED], *[[e] for e in es], es]); return [list(x) for x in at(h).flows][-10:], [[e.day, e.get('amount') * (1 if e.get('type') == 'DEPOSIT' else -1)] for e in es]"),
    # orders filled bit by bit
    few("market", "Of an order's shares those not yet bought stay open until its last day, over all nights", "q = g.randint(20, 60); w = want('AAA', 'BUY', q, D(2), D(3), D(12), key='w'); f = [g.randint(1, 5) for _ in range(5)]; h = home(); write(h, [[OPENED, w]]); left = []\nfor i, n in enumerate(f): put(h, [buy('AAA', n, 50.0, D(3 + i), key=f'f{i}', c=1.0)], 10 + i); left.append(at(h).intent_left['w'])\nreturn left, [q - sum(f[:i + 1]) for i in range(5)]"),
    few("market", "An order is open on its last day and gone the day after", "w = orders_(g, 1)[0]; h = home(); write(h, [[OPENED, w], []]); d = date.fromisoformat(w.get('expires')); return [[x.key for x in at(h).open_intents(y.isoformat())] for y in (d, d + timedelta(days=1))], [['w0'], []]"),
    few("market", "Of a stock's buy orders only the newest is open, whatever night it is", "w = orders_(g); h = home(); write(h, [[OPENED], *[[x] for x in w]]); d = D(g.randint(0, 20)); b = at(h); last = [x for x in w if x.day <= d][-1:]; return [x.key for x in b.open_intents(d) if x.day <= d], [x.key for x in last if x.get('expires') >= d]", n=8),
    few("market", "An order taken back is open no longer, and the one before it is again", "h = home(); a, b = want('AAA', 'BUY', 9, D(2), D(3), D(12), key='a'), want('AAA', 'BUY', 7, D(4), D(5), D(12), key='b'); write(h, [[OPENED, a], [b]]); f = lambda: [x.key for x in at(h).open_intents(D(6))]; x = f(); put(h, [undo(['b'], D(5))], 9); return [x, f()], [['b'], ['a']]", n=1),
    few("data", "The worth of a day told again the same night stands once, and every day has its own", "h = home(); v = lambda i, n: ev('Valued', D(i), f'V{i}-{n}', source='MANUAL', closes={}, positionsValue=0.0, nav=float(n), flow=0.0, twrIndex=1.0, rebalance=False); write(h, [[OPENED], *[[v(i, n)] for i in range(1, 7) for n in (1, 2)]]); return {d: e.get('nav') for d, e in at(h).valuations.items()}, {D(i): 2.0 for i in range(1, 7)}", n=1),
]
table("S9-FIX", 1, "the record", "portfolio", MENDED, rows)
