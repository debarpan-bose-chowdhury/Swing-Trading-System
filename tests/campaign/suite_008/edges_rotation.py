"""The example strategy at its edges: stocks that tie, a score exactly at its limit, the week a regime takes over, the last day of the
tax hold-back, and buys that use the cash, the cap or the heat to the rupee."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law

ROT = HOLD + '''
import json, math, statistics
from collections import defaultdict
from datetime import date, timedelta
from fractions import Fraction as Fr
from types import SimpleNamespace as NS
import numpy as np
import pandas as pd
from examples.momentum_rotation import book as B, regime as G, select as L
from marketdata.api import Calendar
CAL = Calendar({})
def X(v): return Fr(str(v))
def wk(n, last="2026-06-30"): return [d.date().isoformat() for d in pd.bdate_range(end=last, periods=n)]
W300 = wk(300)
def walk(g, n, sd=0.02): return (100 * np.exp(np.cumsum(np.random.default_rng(g.randint(0, 10**9)).normal(0, sd, n)))).tolist()
def table_of(**c): n = len(next(iter(c.values()))); return pd.DataFrame(c, index=W300[-n:], dtype=float)
def gates(adj, value=None, lookback=5, trend=5, skip=0, vol=0, liq=3, how="median", least=10.0): return L.gates(adj, value if value is not None else adj * 0 + 1e9, adj.index[-1], lookback, trend, skip, vol, liq, how, least)
def frame(**v): return pd.DataFrame({"rankBy": v}, dtype=float)
P = NS(buckets=("LargeCap", "MidCap", "SmallCap"), clamp=dict(LargeCap=(0.1, 0.18), MidCap=(0.14, 0.22), SmallCap=(0.18, 0.28)), tax_deferral=True, tax_window_days=28, tax_min_gain=0.1, tax_require_above_trend=False, tax_trend_days=150,
       band_relative=0.25, band_absolute=0.025, band_floor=0.025, reentry_above_stop_close=False, atr_period=5, atr_multiplier=3.5, risk_per_position=0.0125)
def lim(base=1e6, cash=1e6, **k): return B.NoLimits(**(dict(base_inr=base, cash_room_inr=cash, name_cap_inr={}) | k))
class Ctx:
    def __init__(self, day="2026-06-30", limits=None, charge=0.0): self.day, self.limits, self.scratch, self.warned, self.nav, self.cash, self.rate = day, limits or lim(), {}, [], 1e6, 1e6, charge
    def warn(self, w): self.warned.append(w)
    def charge(self, side, v): return self.rate * v
def own(t="A", qty=100, close=100.0, bucket="MidCap", stop=80.0, avg=None, entry="2026-01-05"): return dict(ticker=t, bucket=bucket, qty=qty, avg=avg or close, entry_date=entry, close=close, adj=close, has_row=True, value=qty * close, track_start=entry, stop=stop, hwm=close, breach=None)
def want(t="A", n=10000.0, close=100.0, s=0.2, rank=1, bucket="MidCap"): return dict(ticker=t, bucket=bucket, rank=rank, close=close, adj=close, s=s, n=n, limitedBy="RISK_TARGET")
def buy(tgts, held=(), ctx=None, cap=1.0, cool=None, top=None, sells=None, nav=1e6, p=P): return B.buys(ctx or Ctx(), p, list(held), sells or {}, cool or {}, tgts, top or {}, nav, cap)
def got(r): return {x["ticker"]: x["qty"] for x in r[0]}
def cut(held, cap, nav=1e6, ctx=None): c = B.new_cands(); B.reduce_to_cap(ctx or Ctx(), P, held, cap, nav, c, {}); return {t: x[0]["qty"] for t, x in c.items()}
def hold_back(entry, day, gain=0.5, row=None): return B.deferral(Ctx(day), P, own(avg=100.0 / (1 + gain), entry=entry), row)[0]
'''
once = lambda *a, **k: law(*a, n=1, **k)
some = lambda *a, n=40, **k: law(*a, n=n, **k)
rows = [
    # the order of stocks
    some("market", "Stocks of one score come in the order of their names, however the table is sorted", "t = g.sample('ABCDEFGH', 8); v = {k: g.choice([0.1, 0.2]) for k in t}; return L.order_momentum(frame(**v)), sorted(t, key=lambda k: (-v[k], k))"),
    some("market", "In a bear market the confirmed stocks come first, then the score, then the name", "t = g.sample('ABCDEFGH', 8); s = {k: g.choice([0.1, 0.2]) for k in t}; c = {k: g.randint(0, 1) for k in t}; return L.order_bear(pd.Series(s), pd.Series(c)), sorted(t, key=lambda k: (c[k], -s[k], k))"),
    some("market", "With a reserve, a held stock stays to its last rank and the free places go to the best", "r = g.sample('ABCDEFGHIJ', 10); n, k = g.randint(1, 5), g.randint(5, 10); held = set(g.sample(r, g.randint(0, 6))); got_ = L.keep_held({'M': r[:k]}, {'M': n}, held)['M']; stay = [t for t in r[:k] if t in held]; new = [t for t in r[:k] if t not in held][:max(0, n - len(stay))]; return k <= n or got_ == [t for t in r if t in stay + new]"),
    once("market", "A held stock exactly at the last rank of the reserve stays, one place lower it goes", "f = lambda h: L.keep_held({'M': list('ABCDE')}, {'M': 2}, {h})['M']; return [f('E'), f('F')], [['A', 'E'], ['A', 'B']]"),
    once("market", "More held stocks in the reserve than places are all kept and none is added", "return L.keep_held({'M': list('ABCDE')}, {'M': 2}, set('CDE'))['M'], list('CDE')"),
    # the gates
    some("data", "The momentum is the plain change over the window, leaving out the latest days", "c = walk(g, 40); k, s = g.randint(2, 20), g.randint(0, 9); return gates(table_of(A=c), lookback=k, skip=s).frame.momentum['A'], c[-1 - s] / c[-1 - s - k] - 1"),
    once("data", "A stock with exactly the rows the windows need is judged, with one fewer it is not", "f = lambda n: gates(table_of(A=walk(g, n)), lookback=10, trend=5).short; return [f(12), f(11)], [False, True]"),
    once("market", "A median turnover of exactly the least is enough, a rupee less is not", "a = table_of(A=walk(g, 20), B=walk(g, 20)); v = a * 0 + 1e8; v['B'] = 1e8 - 1; x = gates(a, v).liquid; return [bool(x['A']), bool(x['B'])], [True, False]"),
    once("data", "One day without a turnover in the window leaves the stock out", "a = table_of(A=walk(g, 20), B=walk(g, 20)); v = a * 0 + 1e9; v.loc[a.index[-3], 'A'] = np.nan; v.loc[a.index[-4], 'B'] = np.nan; x = gates(a, v).complete; return [bool(x['A']), bool(x['B'])], [False, True]"),
    once("data", "A stock without a row on the day is not judged, whatever its past", "a = table_of(A=walk(g, 20), B=walk(g, 20)); a.iloc[-1, 0] = np.nan; x = gates(a); return [bool(x.has_row['A']), list(x.frame.index)], [False, ['B']]"),
    some("economist", "Momentum per unit of volatility agrees with the plain mean and deviation", "c = walk(g, 40); k = g.randint(5, 20); r = [b / a - 1 for a, b in zip(c[-1 - k:], c[-k:])]; return gates(table_of(A=c), lookback=10, vol=k).frame.rankBy['A'], (c[-1] / c[-11] - 1) / statistics.stdev(r)"),
    once("data", "A price that never moved has no score by volatility and is left out", "return bool(gates(table_of(A=[100.0] * 40), lookback=10, vol=10).complete['A']), False"),
    some("economist", "The bear score agrees with a plain second version", "c = walk(g, 80); w = dict(short=20, long=63, hit=20, vol=20, dd=63); k = dict(mom20=0.4, mom63=0.35, hit20=0.2, vol20=-0.35, dd63=0.1); s, t = L.bear_scores(table_of(A=c), ['A'], k, w, 0.0); r = [b / a - 1 for a, b in zip(c, c[1:])][-20:]; a, b = c[-1] / c[-21] - 1, c[-1] / c[-64] - 1; return [s['A'], int(t['A'])], [0.4 * a + 0.35 * b + 0.2 * sum(x > 0 for x in r) / 20 - 0.35 * statistics.pstdev(r) + 0.1 * (c[-1] / max(c[-64:]) - 1), 0 if a > 0 and b > 0 else 1]"),
    once("market", "A return of exactly the limit confirms nothing", "c = [100.0] * 80; s, t = L.bear_scores(table_of(A=c, B=c[:-1] + [100.01]), ['A', 'B'], dict(mom20=1, mom63=0, hit20=0, vol20=0, dd63=0), dict(short=20, long=63, hit=20, vol=20, dd=63), 0.0); return t.to_dict(), {'A': 1, 'B': 0}"),
    # the regime
    some("market", "A bear market takes over at once, any other after its weeks in a row: a plain second count", "n = g.randint(1, 5); raw = [g.choice(['BULL', 'TREND', 'WEAK', 'BEAR']) for _ in range(30)] if g.random() < 0.5 else [r for _ in range(8) for r in [g.choice(['BULL', 'TREND', 'BEAR'])] * g.randint(1, 6)]; now, out = 'Unknown', []\nfor i, r in enumerate(raw):\n    if r == 'BEAR' or (i + 1 >= n and len(set(raw[i + 1 - n:i + 1])) == 1): now = r\n    out.append(now)\nreturn [x[2] for x in G.weekly_rows(pd.Series(raw, pd.date_range('2025-01-03', periods=len(raw), freq='7D')), n)], out"),
    once("market", "On its last week of waiting a regime takes over, a week earlier seven days are left", "r = G.weekly_rows(pd.Series(['BEAR', 'BULL', 'BULL', 'BULL', 'BULL'], pd.date_range('2025-01-03', periods=5, freq='7D')), 4); return [x[2] for x in r] + [x[4] for x in r], ['BEAR'] * 4 + ['BULL', 0, 21, 14, 7, 0]"),
    once("market", "An index exactly on its averages is above neither: a bear market", "return G.raw_regimes(pd.Series([100.0] * 30, pd.bdate_range('2025-01-01', periods=30)), 5, 10, 5, 0.0, 0).iloc[-1], 'BEAR'"),
    once("data", "The regime is unknown for exactly the slowest window and its extra days", "r = G.raw_regimes(pd.Series(walk(g, 60), pd.bdate_range('2025-01-01', periods=60)), 5, 20, 10, 0.0, 9); return [int((r == 'Unknown').sum()), r.iloc[28] == 'Unknown', r.iloc[29] == 'Unknown'], [29, True, False]"),
    some("market", "The raw regime agrees with the plain averages", "c = walk(g, 60, 0.01); r = G.raw_regimes(pd.Series(c, pd.bdate_range('2025-01-01', periods=60)), 5, 20, 10, 0.0, 0).iloc[-1]; s, f, u = c[-1] > sum(c[-20:]) / 20, c[-1] > sum(c[-5:]) / 5, c[-1] > c[-11]; return r, 'BULL' if s and f and u else 'TREND' if s else 'WEAK' if f else 'BEAR'"),
    some("data", "The last day of each week of the calendar is found, over every new year", "d = pd.bdate_range(f'{g.randint(2008, 2030)}-12-10', periods=30); d = d[[g.random() < 0.8 for _ in d]]; want_ = {}\nfor x in d: want_[tuple(x.isocalendar())[:2]] = x\nreturn list(G.week_ends(d)) == sorted(want_.values())"),
    once("data", "Before the week has ended its row is not there", "c = pd.Series(walk(g, 64), pd.bdate_range('2025-01-06', periods=64)); d = c.index[-1].date().isoformat(); a, b = (G.rows_as_of(c, d, x, 2, (5, 20, 10), 0.0, 0) for x in (True, False)); return [len(a) - len(b), a[-1][0]], [1, d]"),
    # the tax hold-back
    once("economist", "A hold-back starts 28 days before the anniversary, not 29, and not on the day itself", "return [hold_back('2025-07-10', d) for d in ('2026-06-11', '2026-06-12', '2026-07-09', '2026-07-10')], ['SELL', 'HOLD', 'HOLD', 'SELL']"),
    once("economist", "A gain of exactly the least starts a hold-back", "return [B.deferral(Ctx('2026-07-01'), P, own(close=c, avg=a, entry='2025-07-10'), None)[0] for c, a in ((110.0, 100.0), (109.99, 100.0), (55.0, 50.0), (220.0, 200.0), (33.0, 30.0))], ['HOLD', 'SELL', 'HOLD', 'HOLD', 'HOLD']", severity="low"),
    some("economist", "What is held back is sold in the first session after twelve months: the long rate, and no day later", "e = date(2022, 1, 3) + timedelta(days=g.randint(0, 1400)); a = B.anniversary(e); row = dict(anniversary=a.isoformat()); d = a - timedelta(days=5)\nwhile True:\n    if CAL.is_trading_day(d) and hold_back(e.isoformat(), d.isoformat(), row=row) == 'RELEASE': break\n    d += timedelta(days=1)\ns = CAL.add_sessions(d, 1); return s > a and not any(CAL.is_trading_day(a + timedelta(days=i)) for i in range((d - a).days))"),
    once("economist", "Bought on 29 February, the anniversary is the 28th, and the sale falls after it", "return [B.anniversary(date(2024, 2, 29)).isoformat(), hold_back('2024-02-29', '2025-02-27', row=dict(anniversary='2025-02-28')), hold_back('2024-02-29', '2025-02-28', row=dict(anniversary='2025-02-28'))], ['2025-02-28', 'HOLD', 'RELEASE']"),
    # the regime's cap
    once("market", "Invested exactly to the cap sells nothing", "return cut([own('A', 3000), own('B', 2000)], 0.5), {}"),
    some("market", "After the cap's sales the rest is within the cap, and one share fewer sold would not be", "h = [own(t, g.randint(100, 3000), float(g.randint(20, 300)), stop=10.0) for t in 'ABCD']; c = g.choice([0.2, 0.4, 0.5]); s = cut(h, c); left = sum((x['qty'] - s.get(x['ticker'], 0)) * x['close'] for x in h); low = min((x['close'] for x in h if 0 < s.get(x['ticker'], 0) < x['qty']), default=0); return left <= c * 1e6 + 1e-3 and (not low or left + low > c * 1e6)"),
    once("market", "Of holdings with one risk the smaller company goes first, then the name", "return list(cut([own('B', 1000, bucket='SmallCap'), own('A', 1000, bucket='SmallCap'), own('C', 1000, bucket='LargeCap')], 0.1)), ['A', 'B']"),
    # the buys
    some("market", "A buy is the plain least of its target, the cash, the cap and the heat, in whole shares", "c, t, k, cap, heat, s = float(g.randint(20, 900)), g.uniform(1e3, 1e5), g.uniform(1e3, 1e5), g.uniform(0.001, 0.1), g.uniform(100, 2e4), g.uniform(0.1, 0.28); q = math.floor(min(t, k, cap * 1e6, heat / s) / c); return got(buy([want(n=t, close=c, s=s)], ctx=Ctx(limits=lim(cash=k, heat_room_inr=heat)), cap=cap)), {'A': q} if q else {}"),
    once("market", "Cash for exactly ten shares buys ten", "return [got(buy([want(n=1e5)], ctx=Ctx(limits=lim(cash=k)))) for k in (1000.0, 999.99)], [{'A': 10}, {'A': 9}]"),
    some("security", "All buys together never pass the cash, the cap or the heat", "t = [want(x, g.uniform(1e3, 2e5), float(g.randint(20, 900)), g.uniform(0.1, 0.28), i) for i, x in enumerate('ABCDEF')]; k, h, cap = g.uniform(1e4, 3e5), g.uniform(1e3, 5e4), g.uniform(0.05, 0.4); b = buy(t, ctx=Ctx(limits=lim(cash=k, heat_room_inr=h), charge=0.001), cap=cap)[0]; v = [x['qty'] * x['close'] for x in b]; return sum(v) * 1.001 <= k + 1e-6 and sum(v) <= cap * 1e6 + 1e-6 and sum(a * x['s'] for a, x in zip(v, b)) <= h + 1e-6", n=100),
    once("market", "A new order of exactly the least is placed, a rupee below it is refused and says why", "f = lambda m: buy([want(n=5000.0)], ctx=Ctx(limits=lim(min_new_inr=m))); return [got(f(5000.0)), got(f(5001.0)), f(5001.0)[1][0]['reason']], [{'A': 50}, {}, 'BELOW_MIN_NOTIONAL']"),
    once("market", "On the last day of its wait a stopped stock is not bought, the session after it is", "f = lambda d: got(buy([want()], ctx=Ctx(d), cool={'A': dict(trigger_date='2026-06-10', release_after='2026-06-24')})); return [f('2026-06-24'), f('2026-06-25')], [{}, {'A': 100}]"),
    once("market", "The wait of ten sessions ends ten trading days on, and none is the day itself", "return [B.add_sessions(CAL, '2026-06-10', 10), B.add_sessions(CAL, '2026-06-10', 0), B.add_sessions(CAL, '2026-06-12', 1)], ['2026-06-24', '2026-06-10', '2026-06-15']"),
    some("market", "A holding is trimmed or topped up only outside the band: a plain second rule", "q, n = g.randint(100, 1500), g.uniform(1e4, 1.5e5); h = own(qty=q); c = B.new_cands(); _, _, top = B.plan_sells(Ctx(), NS(**{**vars(P), 'tax_deferral': False}), [h], dict(deferred={}), c, [want(n=n)], {}, 1e6); gap = n - q * 100; out = abs(gap) > max(0.25 * n, 25000); return [{t: x[0]['qty'] for t, x in c.items()}, top], [{'A': math.floor(-gap / 100)} if out and gap < 0 else {}, {'A': gap} if out and gap > 0 else {}]"),
    once("market", "A gap of exactly the band trades nothing, on either side", "f = lambda q: (lambda c: [B.plan_sells(Ctx(), P, [own(qty=q)], dict(deferred={}), c, [want(n=50000.0)], {}, 1e6)[2], dict(c)])(B.new_cands()); return [f(250), f(750)], [[{}, {}], [{}, {}]]", severity="low"),
    once("market", "A stock to be stopped and capped is sold once, for the stop, with the larger number", "c = B.new_cands(); B.add(c, 'A', 'REGIME_CAP', 40); B.add(c, 'A', 'STOP', 100); r = B.resolve(c, {'A': own()})['A']; return [r['reason'], r['qty'], r['detail']['alsoTriggered']], ['STOP', 100, ['REGIME_CAP']]"),
]
table("S8-ROT", 1, "strategy_sdk", "backtest", ROT, rows)
