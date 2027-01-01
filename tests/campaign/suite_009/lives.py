"""Whole lives of the record: many trades, moves and company actions in both parts, each action heard at a random later moment; the book
must end as the one that heard everything in time, and stay sound when it is saved, read back, reversed or corrected on the way."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import law
from tests.campaign.suite_008.late import LATE

LIFE = LATE + '''
import random as rnd
def rate(g, kind): return {"Dividend": dict(perShare=g.randint(1, 80) / 4), "Bonus": dict(ratio=g.choice([2.0, 1.5, 3.0]), close=50.0), "Demerger": dict(ratio=g.choice([1.25, 2.0]), valuePerShare=float(g.randint(1, 50))), "Split": dict(ratio=g.choice([2.0, 5.0]))}[kind]
def act_on(t, kind, day, key, **k): return ev(kind, day, key, source="STORE_ACTION", ticker=t, **k)
def life(g, late, later, n=8, names=("AAA",), parts=("strategy", "own")):
    """(first buys, the actions heard late, the later events in the order they happened). Quantities are legal for the book told in time."""
    first = [buy(t, 20 * g.randint(2, 9), price(g), D(2 * i + (p == "own")), p, key=f"b{t}{p}{i}", c=2.0) for t in names for p in parts for i in range(g.randint(1, 2))]
    acts = [act_on(t, k, D(5 + 2 * i), f"late{t}{i}", **rate(g, k)) for t in names for i, k in enumerate(late)]
    b, out, waiting = run(*first), [], sorted(acts, key=lambda e: e.day)
    for i in range(n):
        d = D(5 + i)
        while waiting and waiting[0].day <= d: b.apply(waiting.pop(0))
        t, p, kind = g.choice(names), g.choice(parts), g.choice(later); held = b.held(t, p); e = None
        if kind == "Buy": e = buy(t, g.randint(1, 60), price(g), d, p, key=f"k{i}", c=1.0)
        elif kind == "Sell" and held: e = sell(t, g.choice([held, g.randint(1, held)]), price(g), d, p, key=f"k{i}", c=1.0)
        elif kind == "Move" and held > 9: e = ev("Move", d, f"k{i}", part=p, ticker=t, qty=g.randint(1, held // 8), to="own" if p == "strategy" else "strategy", closeValue=100.0)
        elif kind == "Dividend" and (b.held(t) or b.held(t, "own")) and not any(a.kind == "Dividend" and a.day == d and a.get("ticker") == t for a in acts): e = act_on(t, "Dividend", d, f"k{i}", perShare=g.randint(1, 20) / 4)
        if e is not None: out.append(e); b = fold(b, [e])
    return first, acts, out
def in_time(first, acts, later): return fold(run(*first), sorted([*acts, *later], key=lambda e: (e.day, e.source != "STORE_ACTION")))
def heard(g, first, acts, later, save=False):
    """The same life with each action heard at some later moment, in any order; None when a move then has too few shares to take."""
    line, after = list(later), 0
    for a in sorted(acts, key=lambda e: e.day):  # two changes of the shares come in their order: the store never had them closer than ten days
        low = max(sum(e.day < a.day for e in line), after if a.kind != "Dividend" else 0); at = g.randint(low, len(line)); line.insert(at, a)
        if a.kind != "Dividend": after = at + 1
    b, unpaid = run(*first), []
    for e in [*line, None]:
        try:
            if e is not None and e.kind != "Dividend": b = fold(b, [e])
            elif e is not None: unpaid.append(e)
            for d in unpaid[:]:  # as the sync does: a dividend nobody earns yet is asked again next time
                if any(b.earning(d.get("ticker"), p, d.day) for p in b.parts): b = fold(b, [d]); unpaid.remove(d)
        except ValueError as x:
            if "fewer than" in str(x): return None
            raise
        if save and g.random() < 0.5: b = Book.restore(json.loads(json.dumps(b.snapshot())))
    return b
def match(g, late, later, save=False, n=8, **k):
    x = life(g, late, later, n, **k); b = heard(g, *x, save=save)
    return True if b is None else (short(b), short(in_time(*x)))
def short(b):
    """whole() without the average, which is a lot average after a late action, and with what each lot holds."""
    w, sold = whole(b), {}
    for p in b.pieces: q = sold.setdefault((p.ticker, p.part, p.sell_key, p.lot_id, p.long), [0, 0.0]); q[0] += p.qty; q[1] += p.pnl
    def lots(rows):  # one bought lot that came back in two moves is one lot
        out = {}
        for q, *k in rows: out[tuple(k)] = out.get(tuple(k), 0) + q
        return sorted([*k, q] for k, q in out.items())
    return [w[0], {k: [v[0], v[2], lots(v[3])] for k, v in w[1].items()}, [[*k, *v] for k, v in sorted(sold.items())], *w[3:]]
def fix(target, price, day, adjust): return Event("t", "strategy", D(8), "Correct", "c", {"target": target, "price": price, "day": day, "cashAdjust": adjust}, "MANUAL")
'''
ACTS = {"a bonus": "('Bonus',)", "a demerger": "('Demerger',)", "a dividend": "('Dividend',)", "a bonus and a dividend": "('Bonus', 'Dividend')",
        "a dividend and a demerger": "('Dividend', 'Demerger')", "a demerger and a bonus": "('Demerger', 'Bonus')", "three dividends": "('Dividend',) * 3"}
MIXES = {"sales": "('Sell',)", "buys and sales": "('Buy', 'Sell')", "sales and moves": "('Sell', 'Move')", "sales and dividends": "('Sell', 'Dividend')",
         "buys, sales, moves and dividends": "('Buy', 'Sell', 'Move', 'Dividend')"}
rows = [law("data", f"A life of {m} that hears of {a} late ends as if told in time", f"return match(g, {k}, {x})", "high", 80) for a, k in ACTS.items() for m, x in MIXES.items()]
rows += [law("architect", f"The same when the book is saved and read back on the way: {a}", f"return match(g, {k}, {MIXES['buys, sales, moves and dividends']}, save=True)", "high", 80) for a, k in ACTS.items()]
rows += [law("market", f"Three stocks, each with its own late news, do not disturb each other: {a}", f"return match(g, {k}, {MIXES['buys, sales, moves and dividends']}, n=14, names=('AAA', 'BBB', 'CCC'))", "high", 50) for a, k in ACTS.items()]
ALL = MIXES["buys, sales, moves and dividends"]
rows += [law("architect", f"{a[0].upper() + a[1:]} taken back after many trades leaves the book it never touched",
             f"f, a, z = life(g, {k}, ('Buy',)); b = in_time(f, a, z); b.apply(ev('Reverse', D(40), 'r', keys=[x.key for x in a])); return short(b), short(run(*f, *z))", "high", 80) for a, k in ACTS.items()]
rows += [
    law("architect", "The newest snapshot and what came after it give the same book as the whole log", f"x = life(g, ('Bonus', 'Dividend'), {ALL}, 10); es = [*x[0], *x[2]]; k = g.randint(1, len(es)); w = [*es[k:], *x[1]]\ntry: whole = run(*es, *x[1]).snapshot()\nexcept ValueError: return True\nreturn fold(Book.restore(json.loads(json.dumps(run(*es[:k]).snapshot())), keep_log=True), w).snapshot(), whole"),
    law("economist", "However late the news, every share is bought, given, sold or still held", f"x = life(g, ('Bonus',), ('Buy', 'Sell')); b = heard(g, *x); given = sum(l.qty for p in b.parts for h in b.positions(p).values() for l in h.lots if l.lot_id.startswith('late')) + sum(p.qty for p in b.pieces if p.lot_id.startswith('late')); got = sum(e.get('qty') for e in [*x[0], *x[2]] if e.kind == 'Buy')\nreturn sum(h.qty for p in b.parts for h in b.positions(p).values()) + sum(p.qty for p in b.pieces), got + given"),
    law("economist", "However late the news, a bonus changes no total cost: pieces and lots carry what the buys cost", f"x = life(g, ('Bonus',), ('Buy', 'Sell')); b = heard(g, *x); return sum(l.qty * l.price for p in b.parts for h in b.positions(p).values() for l in h.lots) + sum(p.qty * p.buy_price for p in b.pieces), sum(e.get('qty') * e.get('price') for e in [*x[0], *x[2]] if e.kind == 'Buy')"),
    law("economist", "A demerger takes its share of the cost from sold and held shares alike", f"f, a, _ = life(g, ('Demerger',), ('Buy',), 1); q = sum(e.get('qty') for e in f if e.part == 'strategy'); z = [sell('AAA', g.randint(1, q), price(g), D(6), key='s')]; b = run(*f, *z, *a); c = sum(e.get('qty') * e.get('price') for e in f if e.part == 'strategy')\nreturn cost(b) + sum(p.qty * p.buy_price for p in b.pieces), c / a[0].get('ratio')"),
    law("market", "The profit of a life told late is the profit told in time, sale by sale", f"x = life(g, ('Bonus', 'Demerger'), ('Buy', 'Sell')); f = lambda b: {{k: round(sum(p.pnl for p in b.pieces if p.sell_key == k), 4) for k in {{p.sell_key for p in b.pieces}}}}; return f(heard(g, *x)), f(in_time(*x))"),
    law("market", "The long term share of every sale is the same told late", f"x = life(g, ('Bonus',), ('Buy', 'Sell')); z = [buy('AAA', 50, 10.0, D(400), key='y'), sell('AAA', 60, 20.0, D(401), key='w')]; f = lambda b: sorted((p.sell_key, p.qty, p.long) for p in b.pieces); return f(heard(g, x[0], x[1], [*x[2], *z])), f(in_time(x[0], x[1], [*x[2], *z]))"),
    law("support", "A bonus heard late twice under one key is the store's business: told once it is counted once", "f, a, z = life(g, ('Bonus',), ('Sell',)); b = run(*f, *z, *a); n = sum(h.qty for p in b.parts for h in b.positions(p).values()); w = in_time(f, a, z); return n, sum(h.qty for p in w.parts for h in w.positions(p).values())"),
    law("data", "An oversold remainder is settled by the late bonus and does not stay behind", "q = 20 * g.randint(1, 9); b = run(buy('AAA', q, 50, D(1)), sell('AAA', 2 * q, 25, D(6), key='s'), act_on('AAA', 'Bonus', D(5), 'x', ratio=2.0)); return [b.oversold, pos(b), sum(p.qty for p in b.pieces)], [[], None, 2 * q]"),
    law("data", "An oversold remainder larger than the bonus stays named", "q = 20 * g.randint(1, 9); k = g.randint(1, 30); b = run(buy('AAA', q, 50, D(1)), sell('AAA', 2 * q + k, 25, D(6), key='s'), act_on('AAA', 'Bonus', D(5), 'x', ratio=2.0)); return [b.oversold[0][4], pos(b)], [k, None]"),
    law("data", "A sale before the ex-date takes no part in a late bonus", "q = 20 * g.randint(2, 9); k = g.randint(1, q - 1); b = run(buy('AAA', q, 50, D(1)), sell('AAA', k, 25, D(4), key='s'), sell('AAA', 1, 25, D(6), key='t'), act_on('AAA', 'Bonus', D(5), 'x', ratio=2.0)); return pos(b)[0] if pos(b) else 0, 2 * (q - k) - 1"),
    law("market", "Everything moved to the owner before a late dividend is heard: the strategy, who held it, is paid", "q = 20 * g.randint(1, 9); b = run(buy('AAA', q, 50, D(1)), ev('Move', D(6), 'm', ticker='AAA', qty=q, to='own', closeValue=1.0), act_on('AAA', 'Dividend', D(5), 'd', perShare=2.0)); return b.income, [(D(5), 'strategy', 'AAA', 2.0 * q)]"),
    law("market", "Moved before the ex-date: the new holder is paid", "q = 20 * g.randint(1, 9); b = run(buy('AAA', q, 50, D(1)), ev('Move', D(4), 'm', ticker='AAA', qty=q, to='own', closeValue=1.0), sell('AAA', 1, 50, D(6), 'own'), act_on('AAA', 'Dividend', D(5), 'd', perShare=2.0)); return b.income, [(D(5), 'own', 'AAA', 2.0 * q)]"),
    law("market", "Moved there and back before the news: the strategy's bonus is counted once and no share is lost", "q = 20 * g.randint(1, 9); m = lambda d, p, t, k: ev('Move', D(d), k, part=p, ticker='AAA', qty=q, to=t, closeValue=1.0); f = [buy('AAA', q, 50, D(1))]; a = [act_on('AAA', 'Bonus', D(5), 'x', ratio=2.0)]; z = [m(6, 'strategy', 'own', 'm'), m(7, 'own', 'strategy', 'n')]; return short(run(*f, *z, *a)), short(in_time(f, a, z))"),
    law("market", "Shares moved and then sold by the owner before a late bonus: each part keeps its own", "q = 20 * g.randint(2, 9); k = g.randint(1, q); f = [buy('AAA', q, 50, D(1))]; a = [act_on('AAA', 'Bonus', D(5), 'x', ratio=2.0)]; z = [ev('Move', D(6), 'm', ticker='AAA', qty=k, to='own', closeValue=1.0), sell('AAA', k, 60, D(7), 'own', key='s')]; return short(run(*f, *z, *a)), short(in_time(f, a, z))"),
    law("market", "A late split after moves scales both parts", "q = 20 * g.randint(2, 9); k = 10 * g.randint(1, q // 10 - 1); f = [buy('AAA', q, 50, D(1))]; a = [act_on('AAA', 'Split', D(5), 'x', ratio=5.0)]; b = run(*f, ev('Move', D(6), 'm', ticker='AAA', qty=k, to='own', closeValue=1.0), *a); return [b.held('AAA'), b.held('AAA', 'own')], [5 * (q - k), 5 * k]"),
    law("market", "A late split before a booked dividend pays the dividend on the new shares", "q = 20 * g.randint(1, 9); r = g.choice([2.0, 5.0, 10.0]); b = run(buy('AAA', q, 50, D(1)), act_on('AAA', 'Dividend', D(7), 'd', perShare=1.5), act_on('AAA', 'Split', D(5), 'x', ratio=r)); return [b.income[0][3], b.cash], [1.5 * q * r, BIG - 50 * q + 1.5 * q * r]"),
    law("market", "A late split after a booked dividend of an earlier day leaves it alone", "q = 20 * g.randint(1, 9); b = run(buy('AAA', q, 50, D(1)), act_on('AAA', 'Dividend', D(4), 'd', perShare=1.5), act_on('AAA', 'Split', D(5), 'x', ratio=5.0)); return b.income[0][3], 1.5 * q"),
    law("market", "On one ex-date a booked dividend keeps the old count when the split is heard after it", "q = 20 * g.randint(1, 9); b = run(buy('AAA', q, 50, D(1)), act_on('AAA', 'Dividend', D(5), 'd', perShare=1.5), act_on('AAA', 'Split', D(5), 'x', ratio=5.0)); return b.income[0][3], 1.5 * q"),
    law("architect", "A late split taken back takes the extra dividend back too", "q = 20 * g.randint(1, 9); f = [buy('AAA', q, 50, D(1)), act_on('AAA', 'Dividend', D(7), 'd', perShare=1.5)]; b = run(*f, act_on('AAA', 'Split', D(5), 'x', ratio=5.0)); b.apply(ev('Reverse', D(9), 'r', keys=['x'])); return state(b), state(run(*f))"),
    law("architect", "A sale taken back after a late bonus: the bonus stays whole", "q = 20 * g.randint(2, 9); k = g.randint(1, q); f = [buy('AAA', q, 50, D(1))]; a = act_on('AAA', 'Bonus', D(5), 'x', ratio=2.0); b = run(*f, sell('AAA', k, 60, D(6), key='s'), a); b.apply(ev('Reverse', D(9), 'r', keys=['s'])); return short(b), short(run(*f, a))"),
    law("architect", "An oversold sale taken back leaves nothing behind", "q = 20 * g.randint(2, 9); f = [buy('AAA', q, 50, D(1))]; b = run(*f, sell('AAA', q + 5, 60, D(6), key='s')); b.apply(ev('Reverse', D(9), 'r', keys=['s'])); return [b.oversold, short(b)], [[], short(run(*f))]"),
    law("architect", "An unrelated trade can be taken back though an earlier sale was oversold and later explained by a bonus", "q = 20 * g.randint(2, 9); b = run(buy('AAA', q, 50, D(1)), sell('AAA', 2 * q, 25, D(6), key='s'), act_on('AAA', 'Bonus', D(5), 'x', ratio=2.0), buy('BBB', 5, 10, D(7), key='y')); b.apply(ev('Reverse', D(9), 'r', keys=['y'])); return [pos(b, 'BBB'), pos(b), sum(p.qty for p in b.pieces)], [None, None, 2 * q]", "medium"),
    law("architect", "A sale of more than was held, long ago, does not stop another trade from being taken back", "q = g.randint(2, 90); b = run(buy('AAA', q, 50, D(1)), sell('AAA', q + 1, 25, D(6), key='s'), buy('BBB', 5, 10, D(9), key='y')); b.apply(ev('Reverse', D(12), 'r', keys=['y'])); return pos(b, 'BBB') is None", "medium"),
    law("support", "A guessed sale corrected after a late bonus: the price reaches every piece", "q = 20 * g.randint(2, 9); k = g.randint(1, q); z = sell('AAA', k, 60, D(6), key='s', source='ESTIMATED'); b = run(buy('AAA', q, 50, D(1)), z, act_on('AAA', 'Bonus', D(5), 'x', ratio=2.0), fix('s', 70.0, D(6), 10.0 * k)); return [sum(p.qty * p.sell_price for p in b.pieces), b.cash], [70.0 * k, BIG - 50 * q + 70.0 * k]"),
    law("support", "A guessed sale corrected before a late bonus keeps its price", "q = 20 * g.randint(2, 9); k = g.randint(1, q); z = sell('AAA', k, 60, D(6), key='s', source='ESTIMATED'); b = run(buy('AAA', q, 50, D(1)), z, fix('s', 70.0, D(6), 10.0 * k), act_on('AAA', 'Bonus', D(5), 'x', ratio=2.0)); return [sum(p.qty * p.sell_price for p in b.pieces), b.cash], [70.0 * k, BIG - 50 * q + 70.0 * k]"),
    law("support", "A guessed sale corrected to a day before the ex-date earns no late bonus", "q = 20 * g.randint(2, 9); k = g.randint(1, q - 1); z = sell('AAA', k, 60, D(6), key='s', source='ESTIMATED'); b = run(buy('AAA', q, 50, D(1)), z, fix('s', 60.0, D(4), 0.0), act_on('AAA', 'Bonus', D(5), 'x', ratio=2.0)); return pos(b)[0], 2 * (q - k)", "medium"),
    law("chaos", "A late action of a stock never held changes nothing at all", f"x = life(g, (), {ALL}); b = in_time(*x); w = b.snapshot(); [b.apply(act_on('ZZZ', k, D(6), 'n' + k, **rate(g, k))) for k in ('Bonus', 'Split', 'Demerger', 'Dividend')]; return b.snapshot(), w"),
    law("chaos", "A bonus too small for one new share leaves the holding and pays the fraction, sold since or not", "n = g.randint(1, 9); k = g.randint(1, n); b = run(buy('AAA', n, 50, D(1)), sell('AAA', k, 60, D(6), key='s'), act_on('AAA', 'Bonus', D(5), 'x', ratio=1.1, close=100.0)); return [b.held('AAA'), b.cash], [n - k, round(BIG - 50 * n + 60 * k + 0.1 * n * 100, 2)]"),
    law("chaos", "Forty trades, then a bonus of the first week heard last", "return match(g, ('Bonus',), ('Buy', 'Sell'), n=40)", n=40),
    law("chaos", "Forty trades, moves and dividends, then all the news of the first week", f"return match(g, ('Dividend', 'Bonus', 'Dividend'), {ALL}, n=40)", n=40),
]
table("S9-LIF", 1, "portfolio", "portfolio", LIFE, rows)
