"""The backtest at its edges: a lock to the tick, a volume cap to the share, an order on its last day, the day before the holdout,
gaps of exactly the most days allowed, and a plain second broker next to ours."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.fills import QUEUE
from tests.campaign.suite_007.law import law

SIM = QUEUE + '''
import tempfile
from fractions import Fraction as Fr
import numpy as np
import pandas as pd
from backtest import data as BD
from backtest.engine import clock as CK, risk_facts as RF
from backtest.engine.feed import Feed
from backtest.engine.holdout import Holdout, HoldoutError
from backtest.pit import PitData
from marketdata.api import Calendar
def X(v): return Fr(str(v))
def tick(v): return float(round(X(v) * 20) / Fr(20))
def lock(side, p, c, band=20, own=None): return CircuitLock(dict.fromkeys(B3, band), lambda t: own).locked(side, flat(c), p, "A", "MidCap")
def wk(n, first="2026-03-02"): return [d.date().isoformat() for d in pd.bdate_range(first, periods=n)]
def bars(days, close=100.0, volume=1000):
    c = pd.Series(list(close) if isinstance(close, (list, tuple)) else [close] * len(days), dtype=float); return pd.DataFrame(dict(Ticker="A", Date=days, Open=c - 1, High=c + 1, Low=c - 2, Close=c, AdjClose=c, Volume=volume))
def feed(days, bench=None, **stocks): return Feed(PitData(stocks or {"A": bars(days)}, bars(bench or days, [1000.0 + i for i in range(len(bench or days))]), {"LargeCap": sorted(stocks or ["A"])}))
def one(t="A", side="BUY", q=100, p=1): return Order(t, "MidCap", side, q, "x", p)
def pin(start=None, days=730):
    p = Path(tempfile.mkdtemp()) / "h.json"; start and p.write_text(json.dumps(dict(start=start, strategies={}))); return Holdout(p, days)
'''
once = lambda *a, **k: law(*a, n=1, **k)
rows = [
    # fills at the limit
    law("market", "The true limit price, rounded to the tick, is a lock on its side only", "p = tick(g.uniform(20, 3000)); b = g.choice([5, 10, 20]); up = g.random() < 0.5; c = tick(X(p) * (1 + Fr(b if up else -b, 100))); return [lock('BUY', p, c, b), lock('SELL', p, c, b)], [up, not up]"),
    law("market", "A flat day two ticks short of the limit is no lock", "p = tick(g.uniform(20, 3000)); b = g.choice([5, 10, 20]); s = g.choice([1, -1]); c = float(X(tick(X(p) * (1 + s * Fr(b, 100)))) - s * Fr(1, 10)); return [lock('BUY', p, c, b), lock('SELL', p, c, b)], [False, False]"),
    once("market", "A flat day without a change locks nobody", "return [lock('BUY', 100.0, 100.0), lock('SELL', 100.0, 100.0)], [False, False]"),
    once("market", "A stock's own band of 5 percent locks where the 20 of its group would not", "return [lock('BUY', 100.0, 105.0, 20, 5), lock('BUY', 100.0, 105.0, 20, None), lock('BUY', 100.0, 105.0, 20, float('nan'))], [True, False, False]"),
    law("market", "The day's share of the volume is the whole number the plain fraction gives", "p = g.choice([0.01, 0.02, 0.05, 0.1, 0.15, 0.25]); v = g.randint(0, 10**6) if g.random() < 0.5 else 100 * g.randint(0, 5000); return VolumeCap({'A': p}).max_qty('A', v), math.floor(X(p) * v)", n=3000),
    law("market", "Seven, fourteen or twenty nine percent of a round volume loses no share to rounding", "p = g.choice([0.07, 0.14, 0.28, 0.29, 0.57, 0.58]); v = 100 * g.randint(1, 5000); return VolumeCap({'A': p}).max_qty('A', v), math.floor(X(p) * v)", n=3000, severity="low"),
    law("market", "An order of exactly the cap fills whole and leaves nothing, one share more leaves that share", "q = g.randint(1, 500); b = flat(50.0, q * 20); o = dict(ticker='A', bucket='MidCap', side='BUY', qty=q); f = lambda k: do(o | dict(qty=q + k), b, volume_cap=VolumeCap({'MidCap': 0.05})); return [[n(x), x[1]] for x in (f(0), f(1))], [[q, 0], [q, 1]]"),
    law("security", "Cash for exactly the shares and their charges buys them all, a paisa less buys one fewer", "q, p = g.randint(2, 400), tick(g.uniform(20, 900)); o = dict(ticker='A', bucket='MidCap', side='BUY', qty=q); need = -do(o, flat(p))[0]['cash_delta']; return [n(do(o, flat(p), c)) for c in (need + 1e-6, need - 0.01)], [q, q - 1]"),
    once("market", "A sale of exactly what is held sells all, and nothing waits", "o = dict(ticker='A', bucket='MidCap', side='SELL', qty=10); return [[n(x), x[1]] for x in (do(o, flat(50.0), held=10), do(o, flat(50.0), held=9))], [[10, 0], [9, 0]]"),
    law("economist", "Slippage by size is the plain square root, in basis points", "v, a, k = g.uniform(1e3, 1e7), g.uniform(1e5, 1e9), g.uniform(1, 200); return SqrtSlippage(C, {'MidCap': k}).bps('MidCap', v, a), Q.slippage(C, 'MidCap', 1.0) + k * math.sqrt(v / a) / 1e4, 1e-12"),
    # the queue
    law("market", "An order fills on the last day of its life and is gone the day after", "L = g.randint(1, 9); r = []\nfor i in (L, L + 1):\n    b, k = brk(L), Book(); b.submit(DAYS[0], DAYS[1], [one()]); b.fill(DAYS[i], Shop(g), k); r.append([k.held('A'), len(b.pending())])\nreturn r, [[100, 0], [0, 0]]"),
    once("market", "An order due on a day fills that day and waits the day before", "b, k, s = brk(), Book(), Shop(g := __import__('random').Random(1)); b.submit(DAYS[0], DAYS[2], [one()]); b.fill(DAYS[1], s, k); a = k.held('A'); b.fill(DAYS[2], s, k); return [a, k.held('A')], [0, 100]"),
    law("market", "What the cap left over dies with its order, not later", "b, k, s = brk(3, volume_cap=CAP), Book(), Shop(g); b.submit(DAYS[0], DAYS[1], [one(q=10**6)])\nfor d in DAYS[1:]: b.fill(d, s, k)\nreturn sorted({x[0] for x in k.log}), DAYS[1:4]", n=60),
    law("market", "Two orders of one stock and side in one list: only the first of them fills", "p, q = g.sample(range(1, 500), 2); b, k, s = brk(), Book(), Shop(g); b.submit(DAYS[0], DAYS[1], [one(q=p), one(q=q)])\nfor d in DAYS[1:5]: b.fill(d, s, k)\nreturn k.held('A'), p", n=60),
    law("market", "A sale frees its money for the buy listed after it, not for the one before", "s = Shop(g); r = []\nfor o in ([one('A', 'SELL', 100), one('B', q=1)], [one('B', q=1), one('A', 'SELL', 100)]):\n    b, k = brk(1), Book(0.0, {'A': 100}); b.submit(DAYS[0], DAYS[1], o); b.fill(DAYS[1], s, k); r.append(k.held('B'))\nreturn r, [1, 0]", n=60),
    law("architect", "Our broker with every model off agrees with a plain second one, day by day", "s, b, k = Shop(g, {(t, d) for t in 'ABCDEF' for d in DAYS if g.random() < 0.2}), brk(3), Book(g.uniform(1e5, 1e6), {'A': 300, 'B': 50}); cash, have, last, queue = k.cash, dict(k.q), {}, []\nfor i, d in enumerate(DAYS[:-1]):\n    wait, done = [], set()\n    for at, due, o in queue:\n        key = (o.ticker, o.side)\n        if i - at > 3 or last.get(key, -1) >= due or key in done: continue\n        f = do(dict(ticker=o.ticker, bucket=o.bucket, side=o.side, qty=o.qty), dict(Open=s.open(o.ticker, d)), cash, have.get(o.ticker, 0))[0]\n        if f is None: wait.append((at, due, o)); continue\n        cash += f['cash_delta']; have[o.ticker] = have.get(o.ticker, 0) + (f['qty'] if o.side == 'BUY' else -f['qty']); last[key] = i; done.add(key)\n    queue = wait; b.fill(d, s, k)\n    if not near(cash, k.cash) or any(have.get(t, 0) != k.held(t) for t in 'ABCDEF'): return d\n    new = ask(g) if g.random() < 0.6 else []; b.submit(d, DAYS[i + 1], new); queue += [(i, i + 1, o) for o in new]\nreturn True", n=100),
    law("security", "Whatever the models hold back, no more is ever bought or sold than was ordered", "b, k, s = brk(9, volume_cap=CAP), Book(held={'A': 5000}), Shop(g); q = g.randint(1, 9000); b.submit(DAYS[0], DAYS[1], [one(side='SELL', q=q), one('B', q=q)])\nfor d in DAYS[1:]: b.fill(d, s, k)\nreturn k.held('A') >= max(0, 5000 - q) and k.held('B') <= q", n=100),
    # what a day may see
    law("data", "A day sees its own close and no later row, in every reader", "d = wk(12); c = [g.uniform(50, 90) for _ in d]; f = feed(d, A=bars(d, c)); i = g.randint(0, 11); a = f.at(d[i]); return [a.panels()[0]['A'].tolist(), len(a.index_closes()), f.bar('A', d[i])['Close'], f.prev_close('A', d[i])], [c[:i + 1], i + 1, c[i], c[i - 1] if i else None]", n=60),
    law("data", "At the open, the mean turnover counts the twenty days before and not the day itself", "d = wk(30); c = [g.uniform(50, 90) for _ in d]; v = [g.randint(1, 999) for _ in d]; f = feed(d, A=bars(d, c, v)); i = g.randint(1, 29); w = [x * y for x, y in zip(c, v)][max(0, i - 20):i]; return f.adv_value('A', d[i]), sum(w) / len(w)", n=60),
    law("data", "For the risk check, the median turnover counts the day itself", "import statistics\nd = wk(30); c = [g.uniform(50, 90) for _ in d]; v = [g.randint(1, 999) for _ in d]; f = feed(d, A=bars(d, c, v)); i = g.randint(0, 29); return RF.median_value(f, 'A', d[i], 20), statistics.median([x * y for x, y in zip(c, v)][max(0, i - 19):i + 1])", n=60),
    once("data", "On a day without a row there is no price, and the last close is the one before", "d = wk(5); f = feed(d, A=bars(d[:2] + d[3:], [1.0, 2.0, 4.0, 5.0])); return [f.open('A', d[2]), f.bar('A', d[2]), f.prev_close('A', d[2]), f.prev_close('A', d[3]), f.has_row('A', d[2])], [None, None, 2.0, 2.0, False]"),
    # sessions
    once("data", "A gap in the index of exactly the most days is carried, one day more is refused", "d = wk(20); k = BD.BENCHMARK_MAX_GAP; f = lambda m: refused(CK.sessions, Calendar({}), feed(d, d[:5] + d[5 + m:]), d[0], None); return [f(k), f(k + 1)], [False, True]"),
    law("data", "A day that is carried has the close before the gap, every other day its own", "d = wk(20); i = g.randint(1, 17); m = g.randint(1, min(BD.BENCHMARK_MAX_GAP, 18 - i)); f = feed(d, d[:i] + d[i + m:]); s = CK.sessions(Calendar({}), f, d[0], None); return [s, {f.bench_close(x) for x in d[i - 1:i + m]}, sorted(f.carried)], [d, {999.0 + i}, d[i:i + m]]", n=40),
    once("data", "A run from a day to the same day is one session, and none on a weekend or a holiday", "d = wk(10); f = lambda a: CK.sessions(Calendar({d[3]: 'holiday'}), feed([x for x in d if x != d[3]]), a, a); return [f(d[2]), f(d[3]), f('2026-03-07')], [[d[2]], [], []]"),
    once("data", "A range that starts on the index's last day has that one session, and after it none", "d = wk(6); f = lambda a: CK.sessions(Calendar({}), feed(d), a, None); return [f(d[-1]), f('2026-03-10')], [[d[-1]], []]"),
    # the holdout's edge
    law("security", "Cut at the holdout, the day before stays and its first day is gone, in prices, index and turnover", "d = wk(15); i = g.randint(1, 14); p = PitData({'A': bars(d), 'B': bars(d[i:])}, bars(d), {'LargeCap': ['A', 'B']}, {'A': np.arange(15.0)}); c = BD.cut(p, d[i]); return [c.last_date('A'), c.index.Date.iloc[-1], len(c.traded_value('A')), c.last_date('B'), len(p.series['A'])], [d[i - 1], d[i - 1], i, None, 15]", n=40),
    once("security", "A holdout that starts on a Monday or after a holiday cuts at the same plain day", "return [BD.day_before(x) for x in ('2024-12-11', '2026-03-01', '2024-03-01', '2027-01-01')], ['2024-12-10', '2026-02-28', '2024-02-29', '2026-12-31']"),
    once("security", "The holdout's start is the data's end less its days, and it is not written by looking", "h = pin(); a = h.peek_start('2026-12-11'); return [a, h.path.exists()], [('2024-12-11', False), False]"),
    law("security", "Once pinned, no later data moves the holdout", "h = pin('2024-12-11'); e = (date(2025, 1, 1) + timedelta(days=g.randint(0, 2000))).isoformat(); return [h.start(e), h.peek_start(e), json.loads(h.path.read_text())['start']], ['2024-12-11', ('2024-12-11', True), '2024-12-11']", n=20),
    once("security", "The first opening needs no reason, the second does, and a blank is none", "h = pin('2024-12-11'); a = h.record('m', 1, 'x', {}); f = lambda r: refused(h.check_open, 'm', r, kind=HoldoutError); return [a, f(None), f('  '), f('new costs'), h.openings('m'), h.openings('other')], [1, True, True, False, 1, 0]"),
    once("security", "A start written as another kind of date is refused, not compared as text", "return [refused(pin(x).peek_start, '2026-12-11') for x in ('11-12-2024', '20241211', '2024-12-11T00:00', '2024-12-11')], [True, True, True, False]"),
    # surveillance in the backtest
    once("market", "Lists of the day are no day old, Friday's are one trading day old on Monday", "c = Calendar({}); f = lambda a, d: RF.surveillance({'data': {'asOf': a, 'gsm': {'A': 1}}}, d, c).age_days; return [f('2026-03-06', '2026-03-06'), f('2026-03-06', '2026-03-09')], [0, 1]"),
]
table("S8-SIM", 1, "backtest", "backtest", SIM, rows)
