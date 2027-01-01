"""The backtest's fills, its order queue, the charges and the holdout lock, as rules for any order, bar and cash."""
# ruff: noqa: E501 - a row is one rule and its example

from functools import partial

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law

FILL = HOLD + '''
import json, math
from pathlib import Path
from backtest.engine.execution import CircuitLock, Models, SqrtSlippage, VolumeCap, execute
from portfolio.core import charges as Q
C = json.loads((Path(sys.path[0]) / "portfolio" / "config" / "costs.json").read_text(encoding="utf-8"))["costs"]
B3 = ("LargeCap", "MidCap", "SmallCap")
K = dict.fromkeys(B3, 50.0)
def bar(g, o=None): o = o or round(g.uniform(5, 3000), 2); return dict(Open=o, High=o * 1.02, Low=o * 0.97, Close=o * 1.01, Volume=g.randint(0, 50000))
def order(g, side=None): return dict(ticker="AAA", bucket=g.choice(B3), side=side or g.choice(["BUY", "SELL"]), qty=g.randint(1, 3000))
def do(o, b, cash=1e12, held=10**9, prev=None, adv=1e8, **m): return execute(o, b, prev, adv, cash, held, Models(C, **m))
def n(x): return x[0]["qty"] if x[0] else 0
def flat(p, v=1000): return dict(Open=p, High=p, Low=p, Close=p, Volume=v)
'''
table("S7-FIL", 1, "backtest", "backtest", FILL, [
    law("security", "A buy and its charges never cost more than the cash", "o, b, c = order(g, 'BUY'), bar(g), g.uniform(0, 1e6); f = do(o, b, c)[0]; return f is None or c + f['cash_delta'] >= 0"),
    law("market", "A buy short of cash is the largest that fits: one share more would not", "o, b, c = order(g, 'BUY'), bar(g), g.uniform(0, 1e6); x = do(o, b, c); q = n(x) + 1; p = b['Open'] * (1 + Q.slippage(C, o['bucket'], 1.0)); return n(x) == o['qty'] or q * p + Q.buy_charges(C, q * p) > c"),
    law("security", "A sale is never more than is held", "o, h = order(g, 'SELL'), g.randint(0, 3000); return n(do(o, bar(g), held=h)), min(o['qty'], h)"),
    law("market", "A buy pays at least the open and a sale gets at most it", "o, b = order(g), bar(g); f = do(o, b)[0]; return f['price'] >= b['Open'] - 1e-4 if o['side'] == 'BUY' else f['price'] <= b['Open'] + 1e-4"),
    law("market", "More cash never buys less", "o, b, c = order(g, 'BUY'), bar(g), g.uniform(0, 1e6); return n(do(o, b, c + g.uniform(0, 1e5))) >= n(do(o, b, c))"),
    law("market", "No fill is more than its share of the day's volume", "o, b, p = order(g), bar(g), g.uniform(0.001, 0.2); return n(do(o, b, volume_cap=VolumeCap(dict.fromkeys(B3, p)))) <= p * b['Volume']"),
    law("architect", "What the volume held back and what was filled is the whole order", "o, b, h = order(g), bar(g), g.randint(0, 3000); x = do(o, b, held=h, volume_cap=VolumeCap(dict.fromkeys(B3, 0.05))); return n(x) + x[1], o['qty'] if o['side'] == 'BUY' else min(o['qty'], h)"),
    law("architect", "A volume limit the order does not reach changes nothing", "o, b = order(g), bar(g) | dict(Volume=10**7); c = g.uniform(0, 1e6); return do(o, b, c, volume_cap=VolumeCap(dict.fromkeys(B3, 0.5))) == do(o, b, c)"),
    law("market", "Slippage by size is never below the fixed one and grows with the order", "s, k = SqrtSlippage(C, K), g.choice(B3); v, a = g.uniform(1e3, 1e7), g.uniform(1e5, 1e9); return Q.slippage(C, k, 1.0) <= s.bps(k, v, a) <= s.bps(k, v * 2, a)"),
    law("economist", "Slippage by size depends on the share of the turnover only", "s, k = SqrtSlippage(C, K), g.choice(B3); v, a = g.uniform(1e3, 1e7), g.uniform(1e5, 1e9); return s.bps(k, v, a), s.bps(k, v * 7, a * 7)"),
    law("data", "Without an open nothing fills, nothing waits twice and it is said", "o, b = order(g), bar(g); b['Open'] = g.choice([None, float('nan'), 0.0, -1.0]); return do(o, b) == (None, 0, 'SHADOW_NO_OPEN:AAA')"),
    law("market", "Locked at the upper limit no buy fills and a sale does; at the lower one the other way", "p, up = g.uniform(50, 900), g.random() < 0.5; o = order(g); x = do(o, flat(p * (1.2 if up else 0.8), 10**6), prev=p, circuit=CircuitLock(dict.fromkeys(B3, 20), lambda t: None)); stuck = (o['side'] == 'BUY') == up; return [n(x), x[1]], [0, o['qty']] if stuck else [o['qty'], 0]"),
    law("market", "A day whose price moved at all is not locked", "p = g.uniform(50, 900); b = flat(p * g.choice([0.8, 1.2])); k = g.choice(['High', 'Low']); b[k] *= 1.001 if k == 'High' else 0.999; o = order(g); return not CircuitLock(dict.fromkeys(B3, 20), lambda t: None).locked(o['side'], b, p, 'AAA', o['bucket'])"),
    law("market", "A stock's own band beats that of its group", "p = g.uniform(50, 900); m = g.uniform(6, 15); c = lambda own: CircuitLock(dict.fromkeys(B3, 20), lambda t: own).locked('BUY', flat(p * (1 + m / 100)), p, 'AAA', 'SmallCap'); return [c(5), c(None), c(float('nan'))], [True, False, False]"),
    law("economist", "Bought and sold at one open, what is lost is the charges and the slippage", "o, b = order(g, 'BUY'), bar(g); x = do(o, b)[0]; y = do(o | dict(side='SELL'), b)[0]; s = Q.slippage(C, o['bucket'], 1.0); return -(x['cash_delta'] + y['cash_delta']), x['charges'] + y['charges'] + 2 * s * b['Open'] * o['qty']"),
    law("economist", "A dearer order never costs less to place, and two halves never less than the whole", "v = g.uniform(1, 1e6); return all(f(C, v) <= f(C, v * 1.1) and f(C, v) <= 2 * f(C, v / 2) + 1e-9 for f in (Q.buy_charges, Q.sell_charges))"),
    law("economist", "A sale filled in parts pays what one fill pays, and the parts add up", "h = Q.Charges(C); q = [g.randint(1, 300) for _ in range(g.randint(1, 6))]; p = g.uniform(10, 900); r = [dict(qty=x, price=p, order_id='1') for x in q]; s = h.group('SELL', r); return near(sum(s), h.total('SELL', sum(q) * p)) and all(x >= 0 for x in s)"),
    law("data", "Charges once booked stay, and the day still adds up", "h = Q.Charges(C); r = [dict(qty=g.randint(1, 300), price=g.uniform(10, 900), order_id=str(i % 3)) for i in range(6)]; k = g.randint(1, 5); a = h.group('BUY', r[:k]); b = h.group('BUY', r, [*a, *[None] * (6 - k)]); return b[:k] == a and near(sum(b), h.group_total('BUY', r))"),
])

QUEUE = FILL + '''
from datetime import date, timedelta
from backtest.engine.broker import Broker
from backtest.engine.orders import Order
DAYS = [(date(2026, 1, 5) + timedelta(days=i)).isoformat() for i in range(12)]
class Shop:
    """Prices and volumes of any stock on any day; gone: (stock, day) without a price."""
    def __init__(self, g, gone=()): self.p = {(t, d): round(g.uniform(20, 900), 2) for t in "ABCDEF" for d in DAYS}; self.v = {k: g.randint(500, 20000) for k in self.p}; self.gone = set(gone)
    def open(self, t, d): return None if (t, d) in self.gone else self.p[t, d]
    def bar(self, t, d): return None if (t, d) in self.gone else flat(self.p[t, d], self.v[t, d])
    def prev_close(self, t, d): return None
    def adv_value(self, t, d, n=20): return 1e8
class Book:
    def __init__(self, cash=1e9, held=None): self.cash, self.q, self.last_fill, self.log = cash, dict(held or {}), {}, []
    def held(self, t): return self.q.get(t, 0)
    def apply(self, f, why):
        self.cash += f["cash_delta"]; self.q[f["ticker"]] = self.held(f["ticker"]) + (f["qty"] if f["side"] == "BUY" else -f["qty"])
        self.last_fill[f["ticker"], f["side"]] = f["date"]; self.log.append((f["date"], f["ticker"], f["side"], f["qty"]))
def ask(g, stocks="ABCDEF", side=None): return [Order(t, g.choice(B3), side or g.choice(["BUY", "SELL"]), g.randint(1, 2000), "x") for t in g.sample(stocks, g.randint(1, len(stocks)))]
def brk(life=7, **m): return Broker(life, Models(C, **m))
CAP = VolumeCap(dict.fromkeys(B3, 0.05))
'''
table("S7-QUE", 1, "backtest", "backtest", QUEUE, [
    law("market", "Nothing fills on the day it was ordered, nor before its day", "b, k, s = brk(), Book(held=dict.fromkeys('ABCDEF', 9999)), Shop(g); i = g.randint(1, 4); b.submit(DAYS[0], DAYS[i], ask(g))\nfor d in DAYS[:i]: b.fill(d, s, k)\nn0 = len(k.log); b.fill(DAYS[i], s, k); return n0 == 0 and len(k.log) > 0"),
    law("security", "The cash is never below nought, whatever is ordered", "b, k, s = brk(volume_cap=CAP), Book(g.uniform(0, 5e5), dict.fromkeys('ABC', 500)), Shop(g)\nfor d, e in zip(DAYS, DAYS[1:]):\n    b.submit(d, e, ask(g)); b.fill(e, s, k)\n    if k.cash < -1e-6 or min(k.q.values()) < 0: return False\nreturn True"),
    law("architect", "With a volume limit, what filled and what still waits is what was ordered", "b, k, s = brk(volume_cap=CAP), Book(), Shop(g); o = ask(g, side='BUY'); b.submit(DAYS[0], DAYS[1], o)\nfor d in DAYS[1:g.randint(2, 7)]: b.fill(d, s, k)\nw = {x.ticker: x.qty for x in b.open_orders()}; return {x.ticker: k.held(x.ticker) + w.get(x.ticker, 0) for x in o}, {x.ticker: x.qty for x in o}"),
    law("market", "An order older than its life is gone", "L = g.randint(1, 5); gone = [(t, d) for t in 'ABCDEF' for d in DAYS[:L + 1]]; b, k, s = brk(L), Book(), Shop(g, gone); b.submit(DAYS[0], DAYS[1], ask(g))\nfor d in DAYS[1:]: b.fill(d, s, k)\nreturn not k.log and not b.open_orders()"),
    law("market", "Without a price it waits, and fills at the first price it gets", "i = g.randint(2, 6); gone = [(t, d) for t in 'ABCDEF' for d in DAYS[:i]]; b, k, s = brk(), Book(), Shop(g, gone); o = ask(g, side='BUY'); b.submit(DAYS[0], DAYS[1], o)\nfor d in DAYS[1:8]: b.fill(d, s, k)\nreturn sorted(k.log) == sorted((DAYS[i], x.ticker, 'BUY', x.qty) for x in o)"),
    law("market", "A stock fills once a day on each side, however often it was ordered", "b, k, s = brk(volume_cap=CAP), Book(held=dict.fromkeys('ABCDEF', 9999)), Shop(g)\nfor d, e in zip(DAYS, DAYS[1:]): b.submit(d, e, ask(g) + ask(g)); b.fill(e, s, k)\nx = [(d, t, v) for d, t, v, _ in k.log]; return len(x) == len(set(x))"),
    law("architect", "With cash enough the order of the list does not matter", "o = ask(g); w = o[:]; g.shuffle(w); s, out = Shop(g), []\nfor q in (o, w): b, k = brk(), Book(held=dict.fromkeys('ABCDEF', 700)); b.submit(DAYS[0], DAYS[1], q); b.fill(DAYS[1], s, k); out.append([k.q, k.cash])\nreturn out[0], out[1]"),
    law("architect", "Taking the queue out and putting it back changes nothing", "b, k, s = brk(volume_cap=CAP), Book(), Shop(g); b.submit(DAYS[0], DAYS[1], ask(g, side='BUY')); b.fill(DAYS[1], s, k); a = b.pending(); b.requeue(b.pending()); return b.pending() == a"),
    law("market", "A new order takes the place of what was left of the old one", "b, k, s = brk(volume_cap=CAP), Book(), Shop(g); b.submit(DAYS[0], DAYS[1], [Order('A', 'LargeCap', 'BUY', 5000, 'x')]); b.fill(DAYS[1], s, k); q = g.randint(1, 50); b.submit(DAYS[1], DAYS[2], [Order('A', 'LargeCap', 'BUY', q, 'y')]); return [x.qty for x in b.open_orders()] == [q]"),
    law("market", "What is left of a sale never sells a stock bought later", "b, k, s = brk(volume_cap=CAP), Book(held={'A': 3000}), Shop(g); b.submit(DAYS[0], DAYS[1], [Order('A', 'LargeCap', 'SELL', 3000, 'x')]); b.fill(DAYS[1], s, k); k.q['A'] = 0; b.fill(DAYS[2], s, k); k.q['A'] = 400; b.fill(DAYS[3], s, k); return k.held('A'), 400"),
])

LOCK = HOLD + '''
import json, tempfile
from datetime import date, timedelta
from pathlib import Path
from backtest.engine.holdout import Holdout, HoldoutError
def fresh(**k): return Holdout(Path(tempfile.mkdtemp()) / "holdout.json", **k)
def day(g): return (date(2020, 1, 1) + timedelta(days=g.randint(0, 4000))).isoformat()
def sealed(f, *a): return refused(f, *a, kind=HoldoutError)
'''
some = partial(law, n=25)  # each example writes files; all of them in a temp folder, never the repository's holdout.json
table("S7-HLD", 1, "backtest", "backtest", LOCK, [
    some("security", "Once pinned, the start never moves, however much data comes later", "h = fresh(); a = h.start(day(g)); return all(h.start(day(g)) == a and Holdout(h.path).peek_start(day(g)) == (a, True) for _ in range(5))"),
    some("architect", "The start is so many calendar days before the data's end", "n, e = g.randint(1, 1500), day(g); return fresh(days=n).start(e), (date.fromisoformat(e) - timedelta(days=n)).isoformat()"),
    some("security", "A look at the start writes nothing and tells what would be pinned", "h, e = fresh(), day(g); a = h.peek_start(e); return not h.path.exists() and a == (h.start(e), False)"),
    some("security", "Openings are only ever added, each strategy counted on its own, and the start stays", "h = fresh(); s = h.start('2026-12-11'); n = {}\nfor i in range(8):\n    k = g.choice('ABC'); n[k] = n.get(k, 0) + 1\n    if h.record(k, '1.0', 'x', {'i': i}, reason='again' if n[k] > 1 else None) != n[k]: return False\nreturn {k: h.openings(k) for k in n} == n and h.start('2030-01-01') == s"),
    some("security", "A second opening without a reason is refused and leaves the file as it was", "h = fresh(); h.start(day(g)); h.record('A', '1', 'x', None); b = h.path.read_bytes(); return all(sealed(h.record, 'A', '1', 'x', None, r) and sealed(h.check_open, 'A', r) for r in (None, '', '   ')) and h.path.read_bytes() == b"),
    some("data", "A start that is no plain date is refused, never compared as text", "h = fresh(); h.path.write_text(json.dumps({'start': g.choice(['11-12-2024', '2024-13-01', '2024-1-1', 20241211, '', '2024-12-11T00:00']), 'strategies': {}})); return refused(h.peek_start, day(g)) and refused(h.record, 'A', '1', 'x', None)"),
    some("chaos", "A file cut short is refused and kept as it is, never taken for a new one", "h = fresh(); h.start(day(g)); h.record('A', '1', 'x', None); b = h.path.read_bytes().rstrip(); c = b[:g.randint(1, len(b) - 1)]; h.path.write_bytes(c); return refused(h.start, day(g)) and refused(h.record, 'A', '1', 'x', None, 'again') and h.path.read_bytes() == c"),
])
