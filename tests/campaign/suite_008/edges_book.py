"""The record's limits at their edge (grace days, the 1% tolerance, a year held, an order's last day, a contract's expiry, the brokerage
steps), and a plain second record in exact fractions that must agree with ours."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_002.money import PRELUDE
from tests.campaign.suite_007.law import HOLD, law

BOOKS = PRELUDE + HOLD + '''
import math
from datetime import date, timedelta
from fractions import Fraction as Fr
from pathlib import Path
from portfolio.core import fills as fl, valuation as va
REPO = Path(sys.path[0])
REAL = json.loads((REPO / "portfolio" / "config" / "costs.json").read_text(encoding="utf-8"))["costs"]
SEG = json.loads((REPO / "portfolio" / "config.json").read_text(encoding="utf-8"))["segmentCosts"]
def X(v): return Fr(str(v))
def D(n): return (date(2026, 1, 1) + timedelta(days=n)).isoformat()
def paise(g, lo, hi): return g.randint(int(lo * 100), int(hi * 100)) / 100
def first(got): return [x.split()[0] for x in got[1]], [e.kind for e in got[0]]
def plain(n, side):
    """NSE delivery charges of one order, in exact fractions, from Angel One's published rates."""
    c = {k: X(v) for k, v in REAL.items() if isinstance(v, (int, float))}; b = {k: X(v) for k, v in REAL["brokerage"].items()}; n = X(n)
    fee = max(min(b["flatInr"], b["pct"] * n), b["minInr"]); ex = n * (c["nseTxnPct"] + c["sebiPct"] + c["ipftPct"])
    return fee + ex + c["gstPct"] * (fee + ex) + n * c["sttPct"] + (n * c["stampBuyPct"] if side == "BUY" else c["dpSellInr"] * (1 + c["dpGstPct"]))
def day_later(d): return (date.fromisoformat(d) + timedelta(days=1)).isoformat()
def life(g, n=40, names=("AAA", "BBB", "CCC")):
    """A random life of the record: buys and sales that never sell more than is held, in both parts, a day apart."""
    have, out = {}, []
    for i in range(n):
        t, part = g.choice(names), g.choice(["strategy", "own"]); q = have.get((t, part), 0); p = paise(g, 5, 900); c = paise(g, 0, 50)
        if q and g.random() < 0.5: k = g.randint(1, q); out.append(sell(t, k, p, D(20 * i), part, f"k{i}", c=c)); have[t, part] = q - k
        else: k = g.randint(1, 200); out.append(buy(t, k, p, D(20 * i), part, f"k{i}", c=c)); have[t, part] = q + k
    return out
def second(events, cash=100000):
    """The plain second record: first in, first out, in exact fractions."""
    cash, lots, done = Fr(cash), {}, []
    for e in events:
        k = (e.part, e.get("ticker")); q, p, c = e.get("qty"), X(e.get("price")), X(e.get("charges"))
        if e.kind == "Buy":
            lots.setdefault(k, []).append([q, p, c / q, e.day]); cash -= (q * p + c) * (e.part == "strategy")
        else:
            cash += (q * p - c) * (e.part == "strategy"); left = q
            while left:
                l = lots[k][0]; n = min(left, l[0]); long = date.fromisoformat(e.day) > lm.anniversary(date.fromisoformat(l[3]))
                done.append([e.get("ticker"), e.part, n, float(n * (p - l[1]) - n * (l[2] + c / q)), long]); l[0] -= n; left -= n
                if not l[0]: lots[k].pop(0)
            if not lots[k]: del lots[k]
    return cash, lots, done
'''
rows = [
    # charges
    law("market", "The charges of a buy are Angel One's published rates, to the paisa, for any value", "n = paise(g, 1, 5e6); return ch.buy_charges(REAL, n), float(plain(n, 'BUY'))"),
    law("market", "The charges of a sale are Angel One's published rates, to the paisa, for any value", "n = paise(g, 1, 5e6); return ch.sell_charges(REAL, n), float(plain(n, 'SELL'))"),
    law("market", "Brokerage is the 5 rupee minimum up to 5,000 rupees exactly, then a tenth of a percent", "f = lambda n: ch.buy_charges(REAL, n) - n * (REAL['sttPct'] + REAL['stampBuyPct'] + 1.18 * (REAL['nseTxnPct'] + REAL['sebiPct'] + REAL['ipftPct'])); return [f(4999.0), f(5000.0), f(5001.0)], [5.9, 5.9, 5.90118]", n=1),
    law("market", "Brokerage is a tenth of a percent up to 20,000 rupees exactly, then a flat 20 rupees", "f = lambda n: ch.buy_charges(REAL, n) - n * (REAL['sttPct'] + REAL['stampBuyPct'] + 1.18 * (REAL['nseTxnPct'] + REAL['sebiPct'] + REAL['ipftPct'])); return [f(19999.0), f(20000.0), f(20001.0)], [23.59882, 23.6, 23.6]", n=1),
    law("market", "An order split into fills pays what the whole order pays", "q = [g.randint(1, 90) for _ in range(g.randint(1, 6))]; p = paise(g, 5, 900); s = g.choice(['BUY', 'SELL']); return ch.Charges(REAL).group_total(s, [dict(qty=x, price=p, order_id='1') for x in q]), float(plain(sum(q) * X(p), s))"),
    law("market", "Each order of a day pays its own brokerage, and a day's sales of a stock pay the depository once", "p = paise(g, 5, 900); q = [g.randint(1, 300) for _ in range(g.randint(1, 5))]; r = ch.Charges(REAL).group_total('SELL', [dict(qty=x, price=p, order_id=str(i)) for i, x in enumerate(q)]); dp = Fr('23.6'); return r, float(sum(plain(x * X(p), 'SELL') - dp for x in q) + dp)"),
    law("data", "The shares of a day's charges add up to the whole, to the last digit that matters", "rows = [dict(qty=g.randint(1, 90), price=paise(g, 5, 900), order_id=str(g.randint(1, 3))) for _ in range(g.randint(1, 8))]; s = g.choice(['BUY', 'SELL']); c = ch.Charges(REAL); return sum(c.group(s, rows)), c.group_total(s, rows)"),
    law("data", "Fills told in two syncs cost together what they cost told in one", "rows = [dict(qty=g.randint(1, 90), price=paise(g, 50, 900), order_id='1') for _ in range(g.randint(2, 8))]; k = g.randint(1, len(rows) - 1); c = ch.Charges(REAL); one = c.group('BUY', rows[:k]); return sum(c.group('BUY', rows, one + [None] * (len(rows) - k))), c.group_total('BUY', rows)"),
    law("market", "An intraday sale pays a quarter of a tenth of a percent in tax, and no depository fee", "n = paise(g, 100, 1e6); r = ch.Charges(REAL, SEG).group_total('SELL', [dict(qty=1, price=n, segment='INTRADAY', exchange='NSE', order_id='1')]); b = max(min(Fr(20), X(n) / 1000), Fr(5)); e = X(n) * (X(REAL['nseTxnPct']) + X(REAL['sebiPct'])); return r, float((b + e) * Fr('1.18') + X(n) * Fr('0.00025'))"),
    law("market", "A futures order pays a flat 20 rupees, and its tax on the sale only", "n = paise(g, 1e5, 2e6); c = ch.Charges(REAL, SEG); f = lambda s: c.group_total(s, [dict(qty=1, price=n, segment='FUT', exchange='NFO', order_id='1')]); e = (20 + X(n) * (Fr('0.000018299') + Fr('0.000001'))) * Fr('1.18'); return [f('BUY'), f('SELL')], [float(e + X(n) * Fr('0.00002')), float(e + X(n) * Fr('0.0005'))]"),
    law("market", "An option order pays a flat 20 rupees, and its tax on the premium sold", "n = paise(g, 1e3, 2e5); c = ch.Charges(REAL, SEG); f = lambda s: c.group_total(s, [dict(qty=1, price=n, segment='OPT', exchange='NFO', order_id='1')]); e = (20 + X(n) * (Fr('0.000355299') + Fr('0.000001'))) * Fr('1.18'); return [f('BUY'), f('SELL')], [float(e + X(n) * Fr('0.00003')), float(e + X(n) * Fr('0.0015'))]"),
    law("economist", "Charges never fall when the order grows", "a, b = sorted(paise(g, 1, 1e5) for _ in range(2)); s = g.choice([ch.buy_charges, ch.sell_charges]); return s(REAL, a) <= s(REAL, b) + 1e-9"),
    law("chaos", "A day's charges with a fill of zero value are still shared without an error", "c = ch.Charges(REAL); rows = [dict(qty=10, price=0.0, order_id='1')] * g.randint(1, 4); return sum(c.group('SELL', rows)), c.group_total('SELL', rows)", "low"),
    # lots and the tax year
    law("economist", "Sold on the day a year later is short term, the next day is long term", "a = date(2020, 1, 1) + timedelta(days=g.randint(0, 2500)); y = lm.anniversary(a); f = lambda d: lm.holding_is_long(a.isoformat(), d.isoformat()); return [f(y), f(y + timedelta(days=1))], [False, True]"),
    law("economist", "Bought on 29 February: short term to 28 February, long term from 1 March", "f = lambda d: lm.holding_is_long('2024-02-29', d); return [f('2025-02-28'), f('2025-03-01')], [False, True]", n=1),
    law("economist", "Bought on 28 February before a leap day: 29 February is already long term", "f = lambda d: lm.holding_is_long('2023-02-28', d); return [f('2024-02-28'), f('2024-02-29')], [False, True]", n=1),
    law("economist", "One sale over lots on both sides of a year gives each its own term", "b = book(buy('AAA', 10, 50, '2025-01-09'), buy('AAA', 10, 60, '2025-01-10'), sell('AAA', 20, 70, '2026-01-10')); return [p.long for p in b.pieces], [True, False]", n=1),
    law("data", "Our record agrees with a plain second one: cash to the paisa", "e = life(g); return abs(X(book(*e, cash=100000.0).cash) - second(e)[0]) <= Fr(len(e), 200)", n=120),
    law("data", "Our record agrees with a plain second one: the shares, prices and charges left in every lot", "e = life(g); b = book(*e); return {(p, t): [[l.qty, l.price, l.cps, l.acquired] for l in x.lots] for p in b.parts for t, x in b.positions(p).items()}, {k: [[q, float(p), float(c), d] for q, p, c, d in v] for k, v in second(e)[1].items()}", n=120),
    law("economist", "Our record agrees with a plain second one: every profit and its tax term", "e = life(g); return [[x.ticker, x.part, x.qty, x.pnl, x.long] for x in book(*e).pieces], second(e)[2]", n=120),
    law("data", "A book read back after every event ends like one that ran on", "e = life(g, 25); b = book()\nfor x in e: b = fold(Book.restore(json.loads(json.dumps(b.snapshot()))), [x])\nreturn b.snapshot(), book(*e).snapshot()", n=40),
    law("market", "Selling to the last share leaves no holding, one share less leaves one", "n = g.randint(2, 300); f = lambda k: pos(book(buy('AAA', n, 50, D(0)), sell('AAA', k, 60, D(1)))); return f(n) is None and f(n - 1)[0] == 1"),
    law("market", "A sale of one share too many is named", "n = g.randint(1, 300); f = lambda k: [x for x in book(buy('AAA', n, 50, D(0)), sell('AAA', k, 60, D(1))).flags if x.startswith('OVERSELL')]; return [f(n), f(n + 1)], [[], ['OVERSELL:AAA']]"),
    law("market", "A split scales a lot bought the day before the ex-date and not one bought on it", "r = float(g.choice([2, 5, 10])); b = book(buy('AAA', 10, 100, D(4)), buy('AAA', 10, 20, D(5)), ev('Split', D(5), 's', ticker='AAA', ratio=r)); return [l.qty for l in b.position('AAA').lots], [int(10 * r), 10]"),
    law("market", "A dividend is earned by shares bought the day before the ex-date, not on it", "b = book(buy('AAA', 10, 100, D(4)), buy('AAA', 7, 100, D(5)), ev('Dividend', D(5), 'd', ticker='AAA', perShare=2.0)); return [i[3] for i in b.income], [20.0]", n=1),
    law("market", "A dividend is earned by shares sold on the ex-date, not by shares sold the day before", "f = lambda d: [i[3] for i in book(buy('AAA', 10, 100, D(0)), sell('AAA', 4, 100, D(d)), ev('Dividend', D(5), 'd', ticker='AAA', perShare=2.0)).income]; return [f(4), f(5)], [[12.0], [20.0]]", n=1),
    law("market", "A bonus is earned by shares sold on the ex-date and learned of that evening", "n = g.randint(2, 90); k = g.randint(1, n - 1); a = [buy('AAA', n, 100, D(0)), sell('AAA', k, 100, D(5))]; x = ev('Bonus', D(5), 'x', ticker='AAA', ratio=2.0); return pos(book(*a, x))[0], 2 * n - k"),
    law("market", "A bonus is not earned by shares sold the day before the ex-date", "n = g.randint(2, 90); k = g.randint(1, n - 1); return pos(book(buy('AAA', n, 100, D(0)), sell('AAA', k, 100, D(4)), ev('Bonus', D(5), 'x', ticker='AAA', ratio=2.0)))[0], 2 * (n - k)"),
    law("market", "Everything sold on a bonus's ex-date still leaves the bonus shares, learned of that evening", "n = g.randint(2, 90); return pos(book(buy('AAA', n, 100, D(0)), sell('AAA', n, 100, D(5)), ev('Bonus', D(5), 'x', ticker='AAA', ratio=2.0)))[:1], [n]", n=20),
    # the holdings check
    law("support", "A split not yet credited is waited for to the last day of grace, and named overdue the day after", "b = book(buy('AAA', 50, 20, D(0))); f = lambda n: first(meet(b, {'AAA': (10, 100.0)}, D(5 + n), {'AAA': (5.0, D(5))}, waiting={'AAA': D(5)}))[0]; return [f(0), f(10), f(11)], [['AWAITING_CREDIT'], ['AWAITING_CREDIT'], ['CREDIT_OVERDUE']]", n=1),
    law("support", "A split the store lacks is waited for nine days and booked from the broker's count on the tenth", "b = book(buy('AAA', 10, 100, D(0))); f = lambda n: first(meet(b, {'AAA': (50, 20.0)}, D(5 + n), waiting={'AAA': D(5)})); return [f(9), f(10)], [(['AWAITING_STORE'], []), (['INFERRED_SPLIT'], ['Split'])]", n=1),
    law("market", "A gap at the same value to within one percent is a split, and beyond it a trade", "b = book(buy('AAA', 100, 100, D(0))); f = lambda avg: first(meet(b, {'AAA': (200, avg)}, D(5)))[0]; return [f(50.5), f(49.5), f(50.51), f(49.49)], [['AWAITING_STORE'], ['AWAITING_STORE'], ['MISSED_BUY'], ['MISSED_BUY']]", n=1),
    law("market", "A missing buy's price is the one that explains the broker's average, when the day traded there", "q, k = g.randint(1, 90), g.randint(1, 90); p, x = paise(g, 50, 99), paise(g, 200, 300); avg = (q * p + k * x) / (q + k); b = book(buy('AAA', q, p, D(0))); e = meet(b, {'AAA': (q + k, avg)}, D(5), bar=(x - 0.01, x + 0.01, x))[0][0]; return [e.get('qty'), e.get('price')], [k, x]"),
    law("market", "At the day's very high or low the price is still believed, a hair outside it is not", "b = book(buy('AAA', 10, 100, D(0))); f = lambda lo, hi: meet(b, {'AAA': (20, 150.0)}, D(5), bar=(lo, hi, 190.0))[0][0].get('price'); return [f(200.0, 210.0), f(180.0, 200.0), f(200.01, 210.0), f(180.0, 199.99)], [200.0, 200.0, 190.0, 190.0]", n=1),
    law("data", "A book that matches the broker books nothing", "e = life(g, 20); b = book(*e); seen = {t: (b.held(t) + b.held(t, 'own'), 1.0) for t in ('AAA', 'BBB', 'CCC') if b.held(t) + b.held(t, 'own')}; return first(meet(b, seen, D(900))), ([], [])", n=60),
    law("data", "Whatever the broker shows, the book holds just that after the check", "e = life(g, 20); b = book(*e); seen = {t: (g.randint(1, 400), paise(g, 5, 900)) for t in ('AAA', 'BBB', 'CCC', 'DDD') if g.random() < 0.7}; got = meet(b, seen, D(900), ltp=77.0); [b.apply(x) for x in got[0]]; b.close_session() if b.pending else None; skip = got[2] | set(got[3]); return {t: b.held(t) + b.held(t, 'own') for t in ('AAA', 'BBB', 'CCC', 'DDD') if t not in skip}, {t: seen.get(t, (0, 0))[0] for t in ('AAA', 'BBB', 'CCC', 'DDD') if t not in skip}", n=120),
    law("data", "The check told twice books nothing the second time", "e = life(g, 20); b = book(*e); seen = {t: (g.randint(1, 400), paise(g, 5, 900)) for t in ('AAA', 'BBB', 'CCC')}; got = meet(b, seen, D(900), ltp=77.0); [b.apply(x) for x in got[0]]; b.close_session() if b.pending else None; return [x for x in meet(b, seen, D(900), ltp=77.0, waiting=got[3])[0]], []", n=120),
    # orders and their window
    law("market", "A buy belongs to the strategy from its first day to its last, and to the owner the day before and after", "b = book(want('AAA', 'BUY', 10, D(1), D(2), D(6))); f = lambda n: rt.split_buy(b, 'AAA', D(n), 4, tomorrow); return [f(1), f(2), f(6), f(7)], [[('own', 4)], [('strategy', 4)], [('strategy', 4)], [('own', 4)]]", n=1),
    law("market", "A buy of exactly what was asked is all the strategy's, one share more is the owner's", "q = g.randint(1, 300); b = book(want('AAA', 'BUY', q, D(1), D(2), D(6))); return [rt.split_buy(b, 'AAA', D(3), n, tomorrow) for n in (q, q + 1)], [[('strategy', q)], [('strategy', q), ('own', 1)]]"),
    law("market", "A stock that left the list may still be bought the next trading day, and not the day after", "b = book(want('AAA', 'BUY', 10, D(1), D(2), D(30)), valued(D(8))); f = lambda n: rt.buy_room(b, 'AAA', D(n), tomorrow); return [f(8), f(9), f(10)], [10, 10, 0]", n=1),
    law("market", "A sale goes to the strategy up to what it asked, then the owner, then the strategy again", "s, o, k = g.randint(1, 50), g.randint(0, 50), 0; k = g.randint(0, s); b = book(buy('AAA', s, 50, D(0)), *([buy('AAA', o, 50, D(0), 'own')] if o else []), *([want('AAA', 'SELL', k, D(1), D(2), D(6))] if k else [])); q = g.randint(1, s + o); parts = dict(rt.split_sell(b, 'AAA', D(3), q)[0]); a = min(q, k); c = min(q - a, o); return (parts.get('strategy', 0), parts.get('own', 0)), (q - c, c)"),
    law("market", "A sale is flagged only when shares of the strategy go without any order of its own", "k = g.randint(0, 5); b = book(buy('AAA', 10, 50, D(0)), buy('AAA', 5, 50, D(0), 'own'), *([want('AAA', 'SELL', k, D(1), D(2), D(6))] if k else [])); return [bool(rt.split_sell(b, 'AAA', D(3), q)[1]) for q in (5, 6)], [False, k == 0]"),
    law("architect", "Two orders for one stock on two days: the newer one rules from its first day", "b = book(want('AAA', 'BUY', 10, D(1), D(2), D(30)), want('AAA', 'BUY', 3, D(8), D(9), D(30))); return [rt.buy_room(b, 'AAA', D(n), tomorrow) for n in (7, 8, 9)], [10, 10, 3]", n=1),
    # contracts
    law("market", "A share contract is over on its expiry day, a commodity one the day after", "return [[ins.expired('2026-01-29', d, t) for d in ('2026-01-28', '2026-01-29', '2026-01-30')] for t in ('NFO:AAA29JAN26FUT', 'MCX:GOLD29JAN26FUT', 'CDS:USDINR29JAN26FUT')], [[False, True, True], [False, False, True], [False, False, True]]", n=1),
    law("market", "An expired option with no price is worth nothing and an expired future its cost", "b = book(buy('NFO:AAA29JAN26CE', 10, 5, D(0), 'own'), buy('NFO:AAA29JAN26FUT', 10, 500, D(0), 'own')); x = {'NFO:AAA29JAN26CE': '2026-01-29', 'NFO:AAA29JAN26FUT': '2026-01-29'}; return [[e.get('ticker')[-2:], e.get('price')] for e in rc.close_expired(b, x, '2026-01-29', 'r', lambda t: None)[0]], [['CE', 0.0], ['UT', 500.0]]", n=1),
    # valuation
    law("economist", "A day's move of 15% exactly is no alarm, a hair more is", "f = lambda v: va.nav_row(D(1), v, 0.0, 0.0, {'nav': 100.0, 'twr_index': 1.0})[1]; return [f(115.0), f(115.01), f(85.0), f(84.99)], [False, True, False, True]", severity="low", n=1),
    law("economist", "A move explained by money paid in is no alarm", "return va.nav_row(D(1), 200.0, 0.0, 100.0, {'nav': 100.0, 'twr_index': 1.0})[1], False", n=1),
    law("economist", "The return index is the product of the plain daily returns, whatever was paid in and out", "nav, ix, prev = Fr(100000), Fr(1), dict(nav=100000.0, twr_index=1.0)\nfor i in range(40):\n    fl_ = X(g.choice([0, 0, 0, paise(g, -20000, 20000)])); new = X(round(float(nav * Fr(g.randint(950, 1050), 1000)), 2)) + fl_; ix *= (new - fl_) / nav; prev = va.nav_row(D(i), float(new), 0.0, float(fl_), prev)[0]; nav = new\nreturn near(prev['twr_index'], float(ix), 1e-8)", n=60),
    law("economist", "Money that arrives on the day of the last valuation is counted once, in that day", "f = [(D(3), 10.0), (D(5), 20.0), (D(6), 40.0)]; return [va.flow_between(f, D(3), D(5)), va.flow_between(f, D(5), D(6)), va.flow_between(f, D(2), D(6))], [20.0, 40.0, 70.0]", n=1),
    law("market", "A holding with no close is counted at what it was last worth, and named", "q = {t: g.randint(1, 90) for t in 'ABC'}; c = {t: paise(g, 5, 900) for t in q if g.random() < 0.6}; f = {t: paise(g, 5, 900) for t in q}; return va.positions_value(q, c, f), (float(sum(q[t] * X(c.get(t, f[t])) for t in q)), [t for t in q if t not in c])"),
]
table("S8-BOK", 1, "portfolio", "portfolio", BOOKS, rows)
