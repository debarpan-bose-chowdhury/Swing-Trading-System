"""The record of holdings and money: what stays true of any series of trades, splits, dividends and transfers."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002 import money
from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law

BOOK = money.PRELUDE + HOLD + '''
from datetime import date, timedelta
from portfolio.core import view as vw
from portfolio.sim import fifo_pieces
import pandas as pd
def D(n): return (date(2024, 1, 1) + timedelta(days=n)).isoformat()
def price(g): return round(g.uniform(5, 3000), 2)
def trades(g, n=12, names=("AAA", "BBB", "CCC"), parts=("strategy", "own"), start=0, fee=True):
    """A random series of buys and sales, one a day, never more sold than held."""
    out, held = [], {}
    for i in range(n):
        t, p = g.choice(names), g.choice(parts)
        c = round(g.uniform(0, 40), 2) if fee else 0.0
        q = held.get((t, p), 0)
        if q and g.random() < 0.45:
            x = g.randint(1, q); held[t, p] = q - x; out.append(sell(t, x, price(g), D(start + i), p, key=f"k{start + i}", c=c))
        else:
            x = g.randint(1, 60); held[t, p] = q + x; out.append(buy(t, x, price(g), D(start + i), p, key=f"k{start + i}", c=c))
    return out
BIG = 50_000_000.0
def run(*e, **k): return book(*e, cash=BIG, **k)
def state(b):
    """What the book holds, without its keys: cash, each holding's shares, average and lots, the profits, flows and income."""
    return [round(b.cash, 2), {f"{p}:{t}": [x.qty, x.avg, x.opened, [[l.qty, l.price, l.cps, l.acquired] for l in x.lots]] for p in b.parts for t, x in sorted(b.positions(p).items())},
            [[x.ticker, x.part, x.qty, x.pnl, x.long] for x in b.pieces], [list(f) for f in b.flows], [list(i) for i in b.income]]
def cost(b, t="AAA", part="strategy"):
    p = b.position(t, part); return sum(l.qty * l.price for l in p.lots) if p else 0.0
def shares(b, t="AAA", part="strategy"):
    p = b.position(t, part); return p.qty if p else 0
def L(g, n=None): return deque(lot(f"L{i}", g.randint(1, 90), price(g), D(i * 9), round(g.random(), 4)) for i in range(n or g.randint(1, 6)))
def worth(q): return [sum(x.qty for x in q), sum(x.qty * x.price for x in q), sum(x.qty * x.cps for x in q)]
def act(kind, day, key="x", **k): return ev(kind, day, key, source="STORE_ACTION", ticker="AAA", **k)
'''
table("S7-REC", 1, "portfolio", "portfolio", BOOK, [
    # lots
    law("economist", "A sale neither makes nor loses shares: what was sold and what is left are what was there", "q = L(g); a = worth(q)[0]; n = g.randint(1, a); p = lm.reduce_fifo(q, n, 'A', 's', 100.0, 0.0, D(900))\nreturn [sum(x.qty for x in p), worth(q)[0]], [n, a - n]"),
    law("economist", "The profit of the pieces is the money received less the cost of the shares that left", "q = L(g); a = worth(q); n = g.randint(1, a[0]); s, c = price(g), round(g.random(), 3); p = lm.reduce_fifo(q, n, 'A', 's', s, c, D(900)); b = worth(q)\nreturn sum(x.pnl for x in p), n * (s - c) - (a[1] - b[1]) - (a[2] - b[2])"),
    law("architect", "Selling in two steps on one day gives the same profit and leaves the same lots as in one", "q = L(g); w = copy.deepcopy(q); a = worth(q)[0] + 1; q.append(lot('z', 1, 5.0, D(800))); w.append(lot('z', 1, 5.0, D(800))); n = g.randint(2, a); k = g.randint(1, n - 1); go = lambda q, n: sum(x.pnl for x in lm.reduce_fifo(q, n, 'A', 's', 77.0, 0.1, D(900)))\nreturn [go(q, n), ls(q)], [go(w, k) + go(w, n - k), ls(w)]"),
    law("economist", "The oldest shares always leave first: no lot left is older than one sold", "q = L(g); n = g.randint(1, worth(q)[0]); p = lm.reduce_fifo(q, n, 'A', 's', 9.0, 0.0, D(900))\nreturn not q or max(x.buy_day for x in p) <= min(x.acquired for x in q)"),
    law("economist", "A split never changes what the shares cost, nor the charges paid for them", "q = L(g); a = worth(q); lm.split(q, g.choice([2.0, 5.0, 10.0, 1.5, 0.5, 0.1, 5 / 3])); b = worth(q)\nreturn not q or near(a[1:], b[1:])"),
    law("market", "A split gives whole shares: the holding times the ratio, rounded down, and the rest as the fraction", "q = L(g); a = worth(q)[0]; k = g.choice([2.0, 3.0, 1.5, 0.5, 0.2, 2.5]); x = lm.split(q, k)\nreturn worth(q)[0] + x, a * k"),
    law("architect", "A split of 2 and then of 5 is a split of 10", "q = L(g); w = copy.deepcopy(q); lm.split(q, 2.0); lm.split(q, 5.0); lm.split(w, 10.0)\nreturn ls(q), ls(w)"),
    law("architect", "A split and the same consolidation after it bring the old lots back", "q = L(g); w = copy.deepcopy(q); k = g.choice([2, 5, 10]); lm.split(q, float(k)); lm.split(q, 1 / k)\nreturn ls(q), ls(w)"),
    law("market", "A split never gives one lot a day other than its own, so no lot turns long term by it", "q = L(g); a = [x.acquired for x in q]; lm.split(q, g.choice([2.0, 1.5, 7.0]))\nreturn [x.acquired for x in q], a"),
    law("market", "Every lot stays within one share of its exact part of a split", "q = L(g); a = [x.qty for x in q]; k = g.choice([1.5, 2.5, 1.25, 5 / 3]); lm.split(q, k)\nreturn all(abs(x.qty - n * k) <= 1 + 1e-6 for x, n in zip(q, a))"),
    law("economist", "A bonus issue costs nothing: the whole cost stays as it was", "q = L(g); a = worth(q); lm.bonus(q, g.choice([2.0, 1.5, 1.1, 4.0]), D(900), 'b')\nreturn worth(q)[1:], a[1:]"),
    law("market", "A bonus and a split of one ratio give the same number of shares", "q = L(g); w = copy.deepcopy(q); k = g.choice([2.0, 1.5, 3.0, 1.25]); lm.split(q, k); lm.bonus(w, k, D(900), 'b')\nreturn worth(q)[0], worth(w)[0]"),
    law("market", "A bonus leaves the old lots alone", "q = L(g); a = ls(q); lm.bonus(q, 1.5, D(900), 'b')\nreturn ls(q)[:len(a)], a"),
    law("economist", "Held long is the same question whichever lot it is: later sold, never less long", "a = g.randint(0, 900); b = a + g.randint(1, 800); return lm.holding_is_long(D(a), D(b)) <= lm.holding_is_long(D(a), D(b + g.randint(0, 50)))"),
    law("economist", "A year and a day is long and a year is not, whatever the day", "d = date(2019, 1, 1) + timedelta(days=g.randint(0, 2500)); y = lm.anniversary(d)\nreturn [lm.holding_is_long(d.isoformat(), y.isoformat()), lm.holding_is_long(d.isoformat(), (y + timedelta(days=1)).isoformat())], [False, True]"),
    law("market", "Closing a short gives the opposite profit of the same trade made long", "n, a, b = g.randint(1, 50), price(g), price(g); s = lm.cover_fifo(deque([lot('s', n, a)]), n, 'F', 'k', b, 0.0, D(9)); l = lm.reduce_fifo(deque([lot('s', n, a)]), n, 'F', 'k', b, 0.0, D(9))\nreturn s[0].pnl, -l[0].pnl"),
    law("chaos", "More than is there can never be sold, and the refusal changes nothing", "q = L(g); a = ls(q); return refused(lm.reduce_fifo, q, worth(q)[0] + g.randint(1, 9), 'A', 's', 1.0, 0.0, D(1)) and ls(q) == a"),
    # the book
    law("economist", "Cash is the opening money plus every trade's own amount, to the paisa", "e = trades(g); b = run(*e); return b.cash, round(BIG + sum(x.get('cashDelta') for x in e if x.part == 'strategy'), 2)"),
    law("economist", "Money in equals money out: cash, the cost of what is held and its charges, less the profits made, are the opening money", "b = run(*trades(g, parts=('strategy',))); w = [worth(p.lots) for p in b.positions().values()]\nreturn abs(b.cash + sum(x[1] + x[2] for x in w) - sum(x.pnl for x in b.pieces) - BIG) < 0.2"),
    law("architect", "The lots always add up to the holding", "b = run(*trades(g, 20)); return all(p.qty == sum(x.qty for x in p.lots) and p.qty > 0 for s in b.parts for p in b.positions(s).values())"),
    law("architect", "A trade in one stock never touches another", "e = trades(g); a = run(*[x for x in e if x.get('ticker') == 'AAA']); b = run(*e)\nreturn [pos(a), pos(a, part='own'), [p.pnl for p in a.pieces]], [pos(b), pos(b, part='own'), [p.pnl for p in b.pieces if p.ticker == 'AAA']]"),
    law("architect", "My own shares never move the strategy's cash or holdings", "e = trades(g); a = run(*[x for x in e if x.part == 'strategy']); b = run(*e)\nreturn [a.cash, a.flows, {t: pos(a, t) for t in a.positions()}], [b.cash, b.flows, {t: pos(b, t) for t in b.positions()}]"),
    law("architect", "A book saved and read back is the same book", "b = run(*trades(g)); return Book.restore(json.loads(json.dumps(b.snapshot()))).snapshot() == b.snapshot()"),
    law("architect", "Stopping in the middle and going on from the saved book ends where one run ends", "e = trades(g); k = g.randint(1, len(e) - 1); a = run(*e[:k]); b = fold(Book.restore(json.loads(json.dumps(a.snapshot()))), e[k:])\nreturn b.snapshot() == run(*e).snapshot()"),
    law("architect", "Taking back the newest event gives the book before it", "e = trades(g); b = run(*e); b.apply(ev('Reverse', D(99), 'r', keys=[e[-1].key])); return state(b), state(run(*e[:-1]))"),
    law("architect", "Taking back any dividend gives the book without it", "e = trades(g, 8, ('AAA',), ('strategy',)); d = act('Dividend', D(30), 'd', perShare=price(g)); z = trades(g, 1, ('BBB',), start=40); b = run(*e, d, *z); b.apply(ev('Reverse', D(99), 'r', keys=['d']))\nreturn state(b), state(run(*e, *z))"),
    law("architect", "Two buys on one day: which comes first changes neither shares, average nor cash", "a, b = (buy('AAA', g.randint(1, 50), price(g), D(1), key=k, c=1.0) for k in 'xy'); x, y = run(a, b), run(b, a)\nreturn [pos(x), x.cash], [pos(y), y.cash]"),
    law("architect", "On one day a buy settles before a sale, in whatever order they arrive", "n = g.randint(1, 50); a, b = buy('AAA', n, price(g), D(1), key='b'), sell('AAA', n, price(g), D(1), key='s')\nreturn state(run(a, b)), state(run(b, a))"),
    law("economist", "A sale never changes the average of the shares that stay", "e = trades(g, 6, ('AAA',), ('strategy',)); e.append(buy('AAA', 5, 50, D(20), key='b')); a = run(*e); b = run(*e, sell('AAA', g.randint(1, shares(a) - 1), price(g), D(21), key='s')); return pos(a)[1], pos(b)[1]"),
    law("economist", "The average always lies between the lowest and the highest price paid", "ps = [price(g) for _ in range(5)]; b = run(*[buy('AAA', g.randint(1, 40), p, D(i), key=f'k{i}') for i, p in enumerate(ps)]); return min(ps) - 1e-6 <= pos(b)[1] <= max(ps) + 1e-6"),
    law("economist", "Twice the prices: twice the average and twice the profit", "e = trades(g, fee=False); k = [ev(x.kind, x.day, x.key, x.part, ticker=x.get('ticker'), qty=x.get('qty'), price=x.get('price') * 2, charges=0.0, cashDelta=x.get('cashDelta') * 2) for x in e]; a, b = run(*e), run(*k)\nreturn [[p.avg * 2 for p in a.positions().values()], [p.pnl * 2 for p in a.pieces]], [[p.avg for p in b.positions().values()], [p.pnl for p in b.pieces]]"),
    law("market", "A split on the book keeps cash and cost, and makes the average smaller by the ratio", "e = trades(g, 6, ('AAA',), ('strategy',)) + [buy('AAA', 7, 50, D(20), key='b')]; k = g.choice([2.0, 5.0, 10.0]); a, b = run(*e), run(*e, act('Split', D(30), ratio=k))\nreturn [a.cash, cost(a), pos(a)[0] * k, pos(a)[1] / k], [b.cash, cost(b), pos(b)[0], round(pos(b)[1], 6)]"),
    law("market", "Selling all after a split makes the profit of selling all before it", "n, p, s, k = g.randint(1, 50), price(g), price(g), g.choice([2, 5, 10]); b = buy('AAA', n, p, D(1)); x = run(b, sell('AAA', n, s, D(5), key='s')); y = run(b, act('Split', D(3), ratio=float(k)), sell('AAA', n * k, s / k, D(5), key='s'))\nreturn [x.cash, sum(q.pnl for q in x.pieces)], [y.cash, sum(q.pnl for q in y.pieces)]"),
    law("data", "A split learned after a later buy gives the same holding as one learned in time", "b1, b2 = buy('AAA', g.randint(1, 50), price(g), D(1), key='a'), buy('AAA', g.randint(1, 50), price(g), D(9), key='b'); s = act('Split', D(5), ratio=g.choice([2.0, 5.0])); x, y = run(b1, s, b2), run(b1, b2, s)\nreturn [shares(x), cost(x), x.cash], [shares(y), cost(y), y.cash]"),
    law("data", "And so does its average price", "b1, b2 = buy('AAA', g.randint(1, 50), price(g), D(1), key='a'), buy('AAA', g.randint(1, 50), price(g), D(9), key='b'); s = act('Split', D(5), ratio=g.choice([2.0, 5.0])); return pos(run(b1, s, b2)), pos(run(b1, b2, s))"),
    law("data", "A bonus learned after a later buy gives the same holding as one learned in time", "b1, b2 = buy('AAA', 2 * g.randint(1, 50), price(g), D(1), key='a'), buy('AAA', g.randint(1, 50), price(g), D(9), key='b'); s = act('Bonus', D(5), ratio=g.choice([2.0, 1.5])); x, y = run(b1, s, b2), run(b1, b2, s)\nreturn [shares(x), cost(x), pos(x), x.cash], [shares(y), cost(y), pos(y), y.cash]"),
    law("data", "After a bonus learned late the oldest shares still come first", "b = run(buy('AAA', 10, 100, D(1), key='a'), buy('AAA', g.randint(1, 50), price(g), D(9), key='b'), act('Bonus', D(5), ratio=2.0)); d = [x.acquired for x in b.position('AAA').lots]; return d, sorted(d)"),
    law("data", "A dividend learned after a sale pays the same money as one learned in time", "n = g.randint(2, 60); b, s = buy('AAA', n, price(g), D(1)), sell('AAA', g.randint(1, n), price(g), D(9)); d = act('Dividend', D(5), perShare=price(g)); x, y = run(b, d, s), run(b, s, d)\nreturn [x.cash, x.income], [y.cash, y.income]"),
    law("data", "A dividend learned after a later buy pays the same money too", "b1, b2 = buy('AAA', g.randint(1, 50), price(g), D(1), key='a'), buy('AAA', g.randint(1, 50), price(g), D(9), key='b'); d = act('Dividend', D(5), perShare=price(g)); return run(b1, d, b2).cash, run(b1, b2, d).cash"),
    law("data", "A dividend learned after a later split pays the same money", "b = buy('AAA', g.randint(1, 50), price(g), D(1)); d, s = act('Dividend', D(5), 'd', perShare=price(g)), act('Split', D(9), 's', ratio=g.choice([2.0, 5.0])); return run(b, d, s).cash, run(b, s, d).cash"),
    law("data", "A demerger learned after a later buy leaves the same cost and average", "b1, b2 = buy('AAA', g.randint(1, 50), price(g), D(1), key='a'), buy('AAA', g.randint(1, 50), price(g), D(9), key='b'); m = act('Demerger', D(5), ratio=1.25, valuePerShare=5.0); x, y = run(b1, m, b2), run(b1, b2, m)\nreturn [cost(x), pos(x), x.flows], [cost(y), pos(y), y.flows]"),
    law("market", "Two dividends of one day pay what their sum pays", "b = buy('AAA', g.randint(1, 50), 50, D(1)); p, q = g.randint(1, 40) / 4, g.randint(1, 40) / 4; return run(b, act('Dividend', D(5), 'd', perShare=p), act('Dividend', D(5), 'e', perShare=q)).cash, run(b, act('Dividend', D(5), 'd', perShare=p + q)).cash"),
    law("market", "A dividend pays by the share, however many lots they came in", "ns = [g.randint(1, 30) for _ in range(4)]; d = act('Dividend', D(9), perShare=g.randint(1, 40) / 4); a = run(*[buy('AAA', n, 50, D(i), key=f'k{i}') for i, n in enumerate(ns)], d); return a.cash, run(buy('AAA', sum(ns), 50, D(1)), d).cash"),
    law("economist", "A demerger takes from the cost what its ratio says, and no share", "e = [buy('AAA', g.randint(1, 50), price(g), D(i), key=f'k{i}') for i in range(3)]; k = g.choice([1.1, 1.25, 2.0]); a, b = run(*e), run(*e, act('Demerger', D(9), ratio=k, valuePerShare=1.0)); return [shares(b), cost(b), round(b.cash, 2)], [shares(a), cost(a) / k, round(a.cash, 2)]"),
    law("economist", "Shares moved to my own part and back leave the strategy where it was", "b = buy('AAA', g.randint(1, 50), price(g), D(1), c=3.0); m = ev('Move', D(2), 'm', ticker='AAA', qty=b.get('qty'), to='own', closeValue=500.0); n = ev('Move', D(3), 'n', 'own', ticker='AAA', qty=b.get('qty'), to='strategy', closeValue=500.0); x = run(b, m, n); return [state(run(b))[:3], 0.0], [state(x)[:3], sum(f[1] for f in x.flows)]"),
    law("architect", "A move between the parts makes and loses no share and no cost", "e = [buy('AAA', g.randint(1, 50), price(g), D(i), key=f'k{i}') for i in range(3)]; a = run(*e); q = g.randint(1, shares(a)); b = run(*e, ev('Move', D(9), 'm', ticker='AAA', qty=q, to='own', closeValue=1.0)); return [shares(a), cost(a), a.cash], [shares(b) + shares(b, part='own'), cost(b) + cost(b, part='own'), b.cash]"),
    law("economist", "A deposit and a withdrawal of the same money leave the cash as it was, and both are flows", "m = price(g); b = run(ev('CashFlow', D(1), 'a', type='DEPOSIT', amount=m), ev('CashFlow', D(2), 'b', type='WITHDRAWAL', amount=m)); return [b.cash, [f[1] for f in b.flows]], [BIG, [m, -m]]"),
    law("market", "A write-off at no haircut is a sale of all at the last price without charges", "n, p, s = g.randint(1, 50), price(g), price(g); b = buy('AAA', n, p, D(1)); x = run(b, ev('WriteOff', D(5), 'w', ticker='AAA', lastClose=s, haircut=0.0)); y = run(b, sell('AAA', n, s, D(5))); return [x.cash, [q.pnl for q in x.pieces], shares(x)], [y.cash, [q.pnl for q in y.pieces], shares(y)]"),
    law("support", "An estimated sale corrected to the real price gives the profit of the real sale", "n, p, s, w = g.randint(1, 50), price(g), price(g), price(g); b = buy('AAA', n, p, D(1)); x = run(b, sell('AAA', n, w, D(5), key='s', source='ESTIMATED'), ev('Correct', D(9), 'c', target='s', price=s, cashAdjust=n * (s - w))); y = run(b, sell('AAA', n, s, D(5))); return [x.cash, x.pieces[0].pnl], [y.cash, y.pieces[0].pnl]"),
    law("market", "Going short and closing it costs or earns the same as the long trade reversed", "n, a, b = g.randint(1, 50), price(g), price(g); t = 'NFO:X31DEC26FUT'; x = run(sell(t, n, a, D(1), 'own', key='s'), buy(t, n, b, D(2), 'own', key='b')); return [[p.pnl for p in x.pieces], x.position(t, 'own') is None], [[n * (a - b)], True]"),
    law("market", "However a contract is bought and sold, the profits and what is open agree with the trades", "t = 'NFO:X31DEC26FUT'; e, net, money = [], 0, 0.0\nfor i in range(12):\n    q, p, s = g.randint(1, 20), price(g), g.choice([1, -1]); net += s * q; money -= s * q * p; e.append((buy if s > 0 else sell)(t, q, p, D(i), 'own', key=f'k{i}'))\nb = run(*e); p = b.position(t, 'own'); return [net, sum(x.pnl for x in b.pieces)], [p.qty if p else 0, money + (net * sum(l.qty * l.price for l in p.lots) / abs(p.qty) if p else 0.0)]"),
    law("architect", "An open buy order shrinks by exactly what was bought, never below nothing", "n = g.randint(1, 50); q = g.randint(1, 80); b = run(want('AAA', 'BUY', n, D(1), D(2), D(6), key='i'), buy('AAA', q, 50, D(3))); return b.intent_left['i'], max(0, n - q)"),
    law("architect", "Sales fill the oldest sell orders first and no more than was sold", "a, c, q = g.randint(1, 30), g.randint(1, 30), g.randint(1, 60); b = run(buy('AAA', 99, 50, D(0)), want('AAA', 'SELL', a, D(1), D(2), D(9), key='i'), want('AAA', 'SELL', c, D(1), D(2), D(9), key='j'), sell('AAA', q, 50, D(3))); return [b.intent_left['i'], b.intent_left['j']], [max(0, a - q), max(0, c - max(0, q - a))]"),
    # the events' own text
    law("security", "One event always gives one text, whatever the order of its fields", "e = trades(g, 1)[0]; p = list(e.payload.items()); g.shuffle(p); return canonical(Event('t', e.part, e.day, e.kind, e.key, dict(p), e.source)) == canonical(e)"),
    law("security", "Any changed field changes the text", "e = trades(g, 1)[0]; p = dict(e.payload); k = g.choice(['qty', 'price', 'charges', 'cashDelta']); p[k] += 1; return canonical(Event('t', e.part, e.day, e.kind, e.key, p, e.source)) != canonical(e)"),
    law("data", "An event read back from its text is the same event", "e = trades(g, 1)[0]; return canonical(Event(**json.loads(canonical(e)))) == canonical(e)"),
    law("chaos", "No event with a broken number gets in", "e = trades(g, 1)[0]; p = dict(e.payload); p[g.choice(['qty', 'price', 'charges', 'cashDelta'])] = g.choice([float('nan'), float('inf'), None, '5', True, -float('inf')]); return refused(validate, Event('t', e.part, e.day, e.kind, e.key, p, e.source))"),
    # charges
    law("economist", "More traded never costs less", "a = g.uniform(1, 5e6); b = a + g.uniform(0, 1e5); return ch.buy_charges(C, a) <= ch.buy_charges(C, b) + 1e-9 and ch.sell_charges(C, a) <= ch.sell_charges(C, b) + 1e-9"),
    law("economist", "The charges of a day's rows add up to the group's, to the last paisa", "rows = [dict(qty=g.randint(1, 90), price=price(g), order_id=g.choice('abc')) for _ in range(g.randint(1, 7))]; c = ch.Charges(C); s = g.choice(['BUY', 'SELL']); return sum(c.group(s, rows)), c.group_total(s, rows)"),
    law("architect", "The order of the day's rows never changes the charge", "rows = [dict(qty=g.randint(1, 90), price=price(g), order_id=g.choice('abc')) for _ in range(5)]; w = rows[:]; g.shuffle(w); c = ch.Charges(C); return c.group_total('SELL', rows), c.group_total('SELL', w)"),
    law("economist", "One order filled in pieces is charged as one", "n, p = g.randint(2, 90), price(g); k = g.randint(1, n - 1); c = ch.Charges(C); return c.group_total('SELL', [dict(qty=k, price=p, order_id='a'), dict(qty=n - k, price=p, order_id='a')]), ch.sell_charges(C, n * p)"),
    law("support", "A second sync of the day books what the whole day costs, and leaves the first rows as they were", "rows = [dict(qty=g.randint(1, 90), price=price(g), order_id='a') for _ in range(5)]; c = ch.Charges(C); k = g.randint(1, 4); first = c.group('BUY', rows[:k]); all_ = c.group('BUY', rows, first + [None] * (5 - k)); return [all_[:k], sum(all_)], [first, c.group_total('BUY', rows)]"),
    law("economist", "No row is ever charged less than nothing", "rows = [dict(qty=g.randint(1, 9), price=price(g), order_id=g.choice('ab')) for _ in range(6)]; return min(ch.Charges(C).group(g.choice(['BUY', 'SELL']), rows)) >= 0"),
    # the backtest's pieces
    law("architect", "The backtest's pieces and the live book's pieces are the same", "e = trades(g, parts=('strategy',)); f = pd.DataFrame([dict(trade_date=x.day, ticker=x.get('ticker'), bucket='L', side=x.kind.upper(), qty=x.get('qty'), price=x.get('price'), charges=x.get('charges'), book_entry_date='') for x in e]); p = fifo_pieces(f); return [[a, b, c, d] for a, b, c, d in zip(p.ticker, p.qty.tolist(), p.pnl, p.long.tolist())], [[x.ticker, x.qty, x.pnl, x.long] for x in run(*e).pieces]"),
])
