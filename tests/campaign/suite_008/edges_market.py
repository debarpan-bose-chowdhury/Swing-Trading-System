"""Market data at its limits: the calendar's turning points, the price checks, adjustment, size groups, renames, the total return
index file and the request limits, each at its exact edge and against a plain second version."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import law
from tests.campaign.suite_007.prices import ADJ

DATA = ADJ + '''
import math
from datetime import datetime, timezone
from fractions import Fraction as Fr
from types import SimpleNamespace as NS
from marketdata.core import links as LK, names as NM, universe as U, validate as V
from marketdata.core.calendar import IST, Calendar, rebalance_dates
from marketdata.core.models import SourceLimits
from marketdata.services import actions as AC, owner as OW, ratelimit as RL, tri_file as TF
def d8(s): return date.fromisoformat(s)
def X(v): return Fr(str(v))
def cal(g, year=2024, p=0.06):
    """A random year: weekday holidays and weekend sessions."""
    days = [date(year, 1, 1) + timedelta(days=i) for i in range(430)]
    return Calendar({x.isoformat(): ("holiday" if x.weekday() < 5 else "special") for x in days if g.random() < (p if x.weekday() < 5 else p / 3)})
def trades(c, x): s = x.isoformat(); return s in c.open or (x.weekday() < 5 and s not in c.holidays)
def one(close, prev=None, day="2024-03-05", sym="AAA", **k):
    return pd.DataFrame([dict(dict(symbol=sym, date=day, open=close, high=close, low=close, close=close, prev_close=prev, volume=100, value=close * 100.0, open_interest=None), **k)])
def last(close, day="2024-03-04", sym="AAA"): return pd.DataFrame([dict(symbol=sym, date=day, close=close)])
RULES = {"maxJumpWithoutAction": 0.25, "minStocksPerDay": 3}
def said(rows, prev=None, acts=(), c=None): return [x.rule for x in V.check_bars(rows, prev, list(acts), RULES, c)[1]]
GROUPS = [dict(name="Large", minMarketCap=1000, topN=3), dict(name="Mid", minMarketCap=100, topN=3), dict(name="Small", minMarketCap=10, topN=4)]
def groups(caps, listed=None, as_of="2024-03-05", days=365, when=None, g=GROUPS):
    c = pd.DataFrame([dict(symbol=s, date=(when or {}).get(s, as_of), market_cap=v) for s, v in caps.items()])
    i = pd.DataFrame([dict(symbol=s, listed=(listed or {}).get(s, "2000-01-01")) for s in caps])
    return U.live_buckets(c, i, as_of, dict(minInceptionDays=days, capBuckets=g))
class Clock:
    def __init__(self): self.t, self.went = 1000.0, []
    def __call__(self): return self.t
    def sleep(self, s): self.t += s
def limiter(per=1.0, gap=0.0, budget=None):
    c = Clock(); return RL.TokenBucket(NS(calls_per_second=per, min_gap_seconds=gap, hourly_budget=budget), c, c.sleep), c
def ends(s, e): return pd.Series(e, index=s)
def owner(kind, size): return act(5, kind, size, "owner")
def size_ok(kind, size, close=100.0): return not refused(OW.check_size, owner(kind, size), ends(["2024-01-01"], [close]))
class Shop:
    """A store that holds one stock's bars after a day, and index values."""
    def __init__(self, bars=None, tri=None): self.b, self.x = bars, tri
    def instruments(self, kind): return pd.DataFrame(dict(instrument_id=[1], symbol=["AAA" if kind == "equity" else "NIFTY 50"]))
    def bars(self, ids, a, z): b = self.b; return b[(b.date >= (a or "0")) & (b.date <= (z or "9"))].reset_index(drop=True)
    def tri(self, name, a, z): return pd.DataFrame(self.x or [], columns=["date", "value"])
    def bar_dates(self, a, z, ids=None): return [x for x in self.b.date if a <= x <= z]
def shown(ratio, low, high, close=100.0):
    b = pd.DataFrame([dict(date=D(5), open=low, high=high, low=low, close=high)]); return not refused(OW.check_shown, Shop(b), owner("split", ratio), ends(["2024-01-01"], [close]))
def tri(values, price=None, stored=None, today="2024-12-31"):
    f = lambda m: pd.DataFrame(sorted(m.items()), columns=["date", "value"]); v = f(values); v["index"] = "NIFTY 50"
    p = f(price or {}); p["close"] = p.pop("value"); return not refused(TF.check_tri, Shop(p, sorted((stored or {}).items())), v, "f.csv", today)
def R(links): return LK.resolve(pd.DataFrame(links, columns=["old", "new"]))
'''
rows = [
    # calendar
    law("market", "A session is final from eight in the evening to the second, and not a second before", "c = Calendar({}); f = lambda h, m, s: c.last_final_session(datetime(2024, 3, 5, h, m, s, tzinfo=IST)).isoformat(); return [f(19, 59, 59), f(20, 0, 0)], ['2024-03-04', '2024-03-05']", n=1),
    law("support", "The final session is the same whatever clock the computer runs on", "t = datetime(2024, 3, 5, tzinfo=IST) + timedelta(minutes=g.randint(0, 200000)); c = cal(g); return c.last_final_session(t), c.last_final_session(t.astimezone(timezone(timedelta(hours=g.randint(-11, 12)))))"),
    law("market", "The last final session agrees with a plain walk back over the days", "c = cal(g); t = datetime(2024, 2, 1, tzinfo=IST) + timedelta(minutes=g.randint(0, 400000)); x = t.date()\nif t.hour < 20: x -= timedelta(days=1)\nwhile not trades(c, x): x -= timedelta(days=1)\nreturn c.last_final_session(t), x"),
    law("market", "The week's rebalance day is the last weekday that trades, from a plain list of the week", "c = cal(g, p=0.3); x = date(2024, 1, 8) + timedelta(days=g.randint(0, 350)); w = [x - timedelta(days=x.weekday()) + timedelta(days=i) for i in range(5)]; t = [y for y in w if trades(c, y)]; return c.live_rebalance_date(x), (t[-1] if t else None)"),
    law("market", "The orders go in on the first weekday that trades after the rebalance day", "c = cal(g, p=0.3); x = date(2024, 1, 8) + timedelta(days=g.randint(0, 350)); y = x + timedelta(days=1)\nwhile y.weekday() > 4 or not trades(c, y): y += timedelta(days=1)\nreturn c.execution_date(x), y"),
    law("market", "Each month of a year has exactly one monthly rebalance, its last weekly one", "c = cal(g, p=0.1); w = [c.live_rebalance_date(date(2024, 1, 1) + timedelta(days=7 * i)) for i in range(57)]; w = [x for x in w if x and x < date(2025, 1, 1)]; m = {}; [m.__setitem__(x.month, x) for x in w]; return [x for x in w if c.scheduled(x, 'monthly')], [m[k] for k in sorted(m)]", n=60),
    law("market", "A week without any session is skipped by the monthly rule", "c = Calendar({(date(2024, 1, 29) + timedelta(days=i)).isoformat(): 'holiday' for i in range(5)}); return [c.scheduled(date(2024, 1, x), 'monthly') for x in (19, 26)], [False, True]", n=1),
    law("market", "Counting sessions and adding them are each other's opposite", "c = cal(g); a = date(2024, 1, 8) + timedelta(days=g.randint(0, 200)); n = g.randint(1, 60); z = c.add_sessions(a, n); return len(c.sessions_between(a.isoformat(), z.isoformat())) == n and trades(c, z)"),
    law("market", "No session lies between a day and itself", "c = cal(g); a = (date(2024, 1, 8) + timedelta(days=g.randint(0, 200))).isoformat(); return c.sessions_between(a, a), []"),
    law("market", "A weekend session is a trading day and never the week's rebalance day", "c = Calendar({'2024-03-02': 'special'}); return [c.is_trading_day('2024-03-02'), c.live_rebalance_date(date(2024, 3, 2)).isoformat(), c.execution_date(date(2024, 3, 1)).isoformat()], [True, '2024-03-01', '2024-03-04']", n=1),
    law("data", "The rebalance days of a list of sessions are those the calendar gives", "c = cal(g, p=0.15); x = [date(2024, 1, 1) + timedelta(days=i) for i in range(366)]; i = pd.DatetimeIndex([y for y in x if trades(c, y)]); a = [y.date() for y in rebalance_dates(i)]; w = sorted({c.live_rebalance_date(y) for y in x[:-2]} - {None}); return [y for y in a if y < date(2024, 12, 28)], [y for y in w if y < date(2024, 12, 28)]", n=40),
    # the price checks
    law("data", "A move of exactly the limit is no jump, a hair more is", "return [said(one(c), last(100.0)) for c in (125.0, 125.01, 75.0, 74.99)], [[], ['JUMP'], [], ['JUMP']]", n=1),
    law("data", "A dividend excuses exactly the fall it explains, and not a paisa more", "a = [Action('AAA', '2024-03-05', 'dividend', None, 20.0, 'x')]; return [said(one(c), last(100.0), a) for c in (60.0, 59.99)], [[], ['JUMP']]", n=1),
    law("data", "A split on the day excuses any move; one a day before or after excuses none", "f = lambda x: said(one(20.0), last(100.0), [Action('AAA', x, 'split', 5.0, None, 'x')]); return [f('2024-03-05'), f('2024-03-04'), f('2024-03-06')], [[], ['JUMP'], ['JUMP']]", n=1),
    law("data", "An open or a close at the day's very high and low is a good bar, a paisa outside it is not", "c = g.randint(1000, 90000) / 100; return [said(one(c)), said(one(c, high=round(c - 0.01, 2), open=round(c - 0.01, 2), low=round(c - 0.01, 2))), said(one(c, low=round(c + 0.01, 2), high=round(c + 0.01, 2), open=round(c + 0.01, 2)))], [[], ['OHLC'], ['OHLC']]", n=8),
    law("data", "A price of a paisa is a price, zero is not", "return [said(one(x)) for x in (0.01, 0.0)], [[], ['NON_POSITIVE']]", n=1),
    law("data", "A bar with no volume is kept on a trading day and left out on a closed one", "c = Calendar({'2024-03-05': 'holiday'}); return [said(one(10.0, volume=0), c=Calendar({})), said(one(10.0, volume=0), c=c), said(one(10.0, volume=1), c=c)], [[], ['NON_TRADING_DAY'], []]", n=1),
    law("data", "A day with exactly the fewest stocks is accepted, one short is refused", "f = lambda n: len(V.check_day(pd.concat([one(10.0, sym=f'S{i}', day='2024-03-05') for i in range(n)], ignore_index=True), RULES)); return [f(3), f(2)], [0, 1]", n=1),
    law("data", "The checks find the same jumps as a plain second version", "n = g.randint(2, 25); c = [g.uniform(50, 150) for _ in range(n)]; b = pd.concat([one(x, day=D(i)) for i, x in enumerate(c)], ignore_index=True).sample(frac=1, random_state=g.randint(0, 999)); return sorted(x.date for x in V.check_bars(b, None, [], RULES)[1]), [D(i) for i in range(1, n) if abs(c[i] / c[i - 1] - 1) > 0.25]", n=12),
    law("data", "Of a stock told twice on one day neither bar is believed", "return said(pd.concat([one(10.0), one(10.0)], ignore_index=True)), ['DUP_IN_BATCH', 'DUP_IN_BATCH']", n=1),
    # adjustment against a plain second version
    law("data", "Prices adjusted for splits, bonuses and demergers agree with a plain walk back over the days", "b = bars(g); a = some(g, 4, ('split', 'bonus', 'demerger')); f = []\nfor x in b.date:\n    k = Fr(1)\n    for y in a:\n        if b.date[0] < y.ex_date and x < y.ex_date <= b.date.iloc[-1]: k /= X(y.ratio)\n    f.append(float(k))\nreturn F(b, a, 'splits'), f", n=40),
    law("data", "Prices adjusted for dividends too agree with a plain walk back over the days", "b = bars(g); a = some(g, 5); f = []; c = dict(zip(b.date, b.close))\nfor x in b.date:\n    k = 1.0\n    for y in a:\n        if b.date[0] < y.ex_date and x < y.ex_date <= b.date.iloc[-1]: k *= 1 / y.ratio if y.ratio else 1 - y.amount / [c[z] for z in b.date if z < y.ex_date][-1]\n    f.append(k)\nreturn F(b, a, 'total'), f", n=40),
    law("data", "An action on the first bar's day, or after the last one, changes nothing", "b = bars(g, 20); return [F(b, [act(0)], 'splits'), F(b, [act(20)], 'splits')], [[1.0] * 20] * 2"),
    law("data", "An action on the last bar's day changes every bar but that one", "b = bars(g, 20); return F(b, [act(19, size=2.0)], 'splits'), [0.5] * 19 + [1.0]"),
    law("data", "A dividend a paisa below the close is taken, one equal to it is refused", "b = bars(g, 10); b['close'] = 100.0; f = lambda a: refused(A.factors, list(b.date), b.close.to_numpy(), [act(5, 'dividend', a)], 'total'); return [f(99.99), f(100.0)], [False, True]", n=1),
    law("data", "A demerger moves the prices and not the count of shares", "b = bars(g, 12); x = A.adjust_frame(b, [act(6, 'demerger', 1.25)], 'splits'); return col(x, 'volume'), [float(v) for v in b.volume]"),
    law("market", "The day's return over an ex-date is the true one, whatever the action", "b = bars(g, 12); k = g.choice([2, 5, 1.5]); c = cut(b, 6, k); x = A.adjust_frame(c, [act(6, 'split', k)], 'splits'); return (x.close / x.close.shift()).tolist()[1:], (b.close / b.close.shift()).tolist()[1:]", n=40),
    # matching
    law("data", "A listed split three days from the price break is that break, four days off it is another", "f = lambda n: len(A.confirm([act(10 + n)], [act(10, src=A.IMPLIED_SOURCE)], 0.005)[0]); return [f(3), f(-3), f(4), f(-4)], [1, 1, 2, 2]", n=1),
    law("data", "Two listed splits equally far from the break: the earlier one is it, in any order", "x = [act(8), act(12)]; g.shuffle(x); return sorted(a.ex_date for a in A.confirm(x, [act(10, src=A.IMPLIED_SOURCE)], 0.005)[0]), [D(10), D(12)]", n=6),
    law("data", "A ratio within the tolerance stays the company's own, beyond it the exchange's price rules", "f = lambda r: A.confirm([act(10, size=r)], [act(10, size=2.0, src=A.IMPLIED_SOURCE)], 0.005)[0][0].ratio; return [f(2.009), f(2.011)], [2.009, 2.0]", n=1),
    law("data", "A price break of just the tolerance from a round ratio is a split, beyond it none", "f = lambda k: len(A.implied_actions(pd.DataFrame(dict(symbol='AAA', date=[D(0), D(1)], close=[100.0, 50.0], prev_close=[100.0, 100.0 / k])))); return [f(2.0), f(2.0099), f(2.0101)], [1, 1, 0]", n=1),
    law("data", "Of two round ratios the nearer one is taken", "k = g.choice([1.5, 5 / 3, 1.75, 2, 2.5, 3, 4, 5, 6, 8, 10, 20, 50, 100]); e = g.uniform(-0.004, 0.004); r = A.implied_actions(pd.DataFrame(dict(symbol='AAA', date=[D(0), D(1)], close=[100.0, 1.0], prev_close=[100.0, 100.0 / (k * (1 + e))])))[0].ratio; return r, float(k)"),
    law("data", "An old close above the new previous close is a split, below it a consolidation", "f = lambda p: A.implied_actions(pd.DataFrame(dict(symbol='AAA', date=[D(0), D(1)], close=[100.0, p], prev_close=[100.0, p])))[0].ratio; return [f(20.0), f(1000.0)], [5.0, 0.1]", n=1),
    # the owner's entries
    law("support", "The largest split an owner may enter is 1,000 to one, both ways, and a bonus 100 to one", "return [size_ok(k, r) for k, r in (('split', 1000.0), ('split', 1001.0), ('split', 0.001), ('split', 0.00099), ('bonus', 100.0), ('bonus', 101.0))], [True, False, True, False, True, False]", n=1),
    law("support", "A dividend an owner enters is below the last close by a paisa at least", "return [size_ok('dividend', x) for x in (99.99, 100.0)], [True, False]", n=1),
    law("support", "A ratio that changes a price by a hundredth of a percent is an action, a smaller one is a slip", "return [size_ok('split', x) for x in (1.00011, 1.00009, 0.99989, 0.99991)], [True, False, True, False]", n=1),
    law("data", "An owner's split is believed when the next prices lie nearer to it than half way", "return [shown(4.0, 100 / r, 100 / r) for r in (4.0, 2.7, 2.66, 5.9, 6.1)], [True, True, False, True, False]", n=1),
    law("data", "A day whose range touches the ratio shows the split", "r = g.choice([2.0, 5.0, 10.0]); return shown(r, 100 / r * 0.9, 100 / r), True", n=3),
    law("data", "A split typed ten times too large, or turned round, is not shown by the prices", "r = g.choice([2.0, 5.0, 10.0]); return [shown(r * 10, 100 / r, 100 / r), shown(1 / r, 100 / r, 100 / r)], [False, False]", n=3),
    # one event told twice
    law("data", "Two equal splits five days apart are one event, six days apart two when the share traded between", "b = pd.DataFrame(dict(date=[D(i) for i in range(40)])); f = lambda n: len(AC.twins(Shop(b), {(1, D(10), 'shares'): 2.0, (1, D(10 + n), 'shares'): 2.0}, {(1, D(10), 'shares'): 1, (1, D(10 + n), 'shares'): 2})); return [f(5), f(6)], [1, 0]", n=1),
    law("data", "A demerger that took 3% off the price is measured, one that took less is none", "def f(o): return AC.measured(Shop(pd.DataFrame([dict(date=D(1), open=103.0, close=103.0), dict(date=D(2), open=o, close=o)])), 1, D(2))\nreturn [f(100.0), f(100.1)], [1.03, None]", n=1),
    law("data", "A demerger whose fall came after the open is measured at the close, from 30% on", "def f(c): return AC.measured(Shop(pd.DataFrame([dict(date=D(1), open=100.0, close=100.0), dict(date=D(2), open=90.0, close=c)])), 1, D(2))\nreturn [f(63.0), f(62.99)], [round(100 / 90, 6), round(100 / 62.99, 6)]", n=1),
    law("data", "A split seen only in the prices is kept from 2.5 on when no news was asked, both ways", "f = lambda r: AC.decide(act(5, 'split', r, 'tape'), None)[0] is not None; return [f(2.5), f(2.49), f(0.4), f(0.41)], [True, False, True, False]", n=1),
    # size groups
    law("market", "A company worth exactly a group's floor is in it, a rupee less in the one below", "return groups(dict(A=1000, B=999, C=100, D=99, E=10, F=9)), dict(Large=['A'], Mid=['B', 'C'], Small=['D', 'E'])", n=1),
    law("market", "A company listed exactly so many days ago is in, a day later is not", "return groups(dict(A=2000, B=2000), dict(A='2023-03-06', B='2023-03-07'), days=365)['Large'], ['A']", n=1),
    law("market", "Companies of equal worth at the edge of a full group are taken by the alphabet", "s = ['D', 'B', 'C', 'A', 'E']; g.shuffle(s); return groups({x: 5000 for x in s})['Large'], ['A', 'B', 'C']", n=10),
    law("market", "A company past the group's size is left out, not moved down a group", "return groups(dict(A=5000, B=4000, C=3000, D=2000, E=500)), dict(Large=['A', 'B', 'C'], Mid=['E'], Small=[])", n=1),
    law("market", "The size groups agree with a plain second version, whatever order the file is in", "c = {f'S{i}': g.choice([5, 10, 50, 100, 500, 1000, 5000]) for i in range(30)}; x = sorted(c, key=lambda s: (-c[s], s)); k = list(c); g.shuffle(k); return groups({s: c[s] for s in k}), dict(Large=[s for s in x if c[s] >= 1000][:3], Mid=[s for s in x if 100 <= c[s] < 1000][:3], Small=[s for s in x if 10 <= c[s] < 100][:4])", n=60),
    law("data", "The list of the newest day on or before the date is used, never a later one", "c = pd.DataFrame([dict(symbol=s, date=x, market_cap=2000.0) for s, x in (('OLD', '2024-03-01'), ('NOW', '2024-03-05'), ('NEXT', '2024-03-06'))]); i = pd.DataFrame(dict(symbol=['OLD', 'NOW', 'NEXT'], listed='2000-01-01')); f = lambda x: U.live_buckets(c, i, x, dict(minInceptionDays=1, capBuckets=GROUPS))['Large']; return [f('2024-03-04'), f('2024-03-05'), f('2024-03-06')], [['OLD'], ['NOW'], ['NEXT']]", n=1),
    law("data", "The median of the last sessions agrees with a plain one, and needs its fewest days", "n, w, m = 30, g.randint(1, 20), 0; m = g.randint(1, w); v = [[g.uniform(1, 1e6) if g.random() < 0.7 else None for _ in range(4)] for _ in range(n)]; p = pd.DataFrame(v, index=[D(i) for i in range(n)], columns=list('ABCD'), dtype='float32'); k = g.randint(0, n - 1); r = U.trailing_median(p, [D(k)], w, m).iloc[0].tolist(); e = []\nfor j in range(4):\n    x = sorted(v[i][j] for i in range(max(0, k - w + 1), k + 1) if v[i][j] is not None); e.append(float('nan') if len(x) < m else (x[len(x) // 2] + x[(len(x) - 1) // 2]) / 2)\nreturn all(a != a and b != b or abs(a - b) <= 1e-4 * abs(b) for a, b in zip(r, e))", n=80),
    # renames
    law("data", "A chain of renames ends at the newest name, from any link", "n = g.randint(1, 12); k = [(f'N{i}', f'N{i + 1}') for i in range(n)]; g.shuffle(k); return dict(R(k)), {f'N{i}': f'N{n}' for i in range(n)}", n=40),
    law("data", "The stock's name on the day of a rename is already the new one, the day before the old one", "i = pd.DataFrame(dict(instrument_id=[1], symbol=['NEW'], first=['2000-01-01'])); l = pd.DataFrame(dict(old=['OLD'], new=['NEW'], date=['2024-03-05'])); return [NM.names_at(i, l, x)[1] for x in ('2024-03-04', '2024-03-05')], ['OLD', 'NEW']", n=1),
    law("data", "A rename on the very day of a stock's first bar belongs to another company", "i = pd.DataFrame(dict(instrument_id=[1], symbol=['NEW'], first=['2024-03-05'])); l = lambda x: pd.DataFrame(dict(old=['OLD'], new=['NEW'], date=[x])); return [NM.names_at(i, l(x), '2024-01-01')[1] for x in ('2024-03-05', '2024-03-06')], ['NEW', 'OLD']", n=1),
    law("data", "An exact rename beats a guessed one of the same old name, whichever is newer", "l = pd.DataFrame(dict(old=['A', 'A'], new=['X', 'Y'], date=['2024-01-01', '2024-06-01'], inferred=[False, True], refused=False)).sample(frac=1, random_state=g.randint(0, 99)); return NM.kept_links(l).new.tolist(), ['X']", n=10),
    law("data", "Names on any day agree with a plain walk back through the renames", "n = g.randint(1, 8); x = sorted(g.sample(range(10, 900), n)); i = pd.DataFrame(dict(instrument_id=[1], symbol=[f'N{n}'], first=[D(0)])); l = pd.DataFrame(dict(old=[f'N{k}' for k in range(n)], new=[f'N{k + 1}' for k in range(n)], date=[D(k) for k in x])); t = g.randint(1, 950); return NM.names_at(i, l, D(t))[1], f'N{sum(k <= t for k in x)}'"),
    # the total return index file
    law("economist", "A total return value of today is accepted, tomorrow's is refused", "return [tri({x: 30000.0}, today='2024-03-05') for x in ('2024-03-05', '2024-03-06')], [True, False]", n=1),
    law("economist", "A jump of 35% between near values is believed, more is not", "f = lambda v: tri({'2024-03-04': 1000.0, '2024-03-05': v}); return [f(1350.0), f(1351.0), f(1000 / 1.35 + 0.01), f(740.0)], [True, False, True, False]", n=1),
    law("economist", "Two values twelve days apart are compared, thirteen days apart are not", "f = lambda x: tri({'2024-03-01': 1000.0, x: 2000.0}); return [f('2024-03-13'), f('2024-03-14')], [False, True]", n=1),
    law("economist", "A total return that gains half a percent on its price index in a day is the most believed", "p = {'2024-03-04': 1000.0, '2024-03-05': 1000.0}; f = lambda v: tri({'2024-03-04': 1500.0, '2024-03-05': v}, p); return [f(1507.4), f(1507.6), f(1499.8), f(1499.6)], [True, False, True, False]", n=1),
    law("economist", "Five values equal to the price index are the price index, four can't tell", "f = lambda n: tri({D(i): 1000.0 for i in range(n)}, {D(i): 1000.0 for i in range(n)}); return [f(4), f(5)], [True, False]", n=1),
    # the request limits
    law("support", "Calls never come nearer than the gap, and never more in an hour than the budget", "b = g.randint(2, 6); per = g.choice([0.5, 2.0, 5.0]); r, c = limiter(per, g.choice([0.0, 3.0]), b); gap = max(1 / per, r.limits.min_gap_seconds); t = []\nfor _ in range(25): r.take(); t.append(c.t); c.t += g.choice([0, 0, 1, 700])\nreturn all(y - x >= gap - 1e-9 for x, y in zip(t, t[1:])) and all(sum(x <= z < x + 3600 - 1e-9 for z in t) <= b for x in t)", n=60),
    law("support", "A call the whole budget allows goes, one more request never can", "r, c = limiter(1.0, 0.0, 10); return [refused(r.take, 10), refused(r.take, 11)], [False, True]", n=1),
    law("support", "The budget is free again an hour after the call to the second", "r, c = limiter(1000.0, 0.0, 1); r.take(); a = c.t; r.take(); return c.t - a, 3600.0", n=1),
    law("support", "The breaker opens on exactly the fifth refusal in a row", "b = RL.Breaker(5); o = []\nfor _ in range(5): b.record(False, True); o.append(b.open)\nreturn o, [False] * 4 + [True]", n=1),
    law("support", "One good answer starts the count again, another kind of failure does not", "def f(x):\n    b = RL.Breaker(5); [b.record(False, True) for _ in range(4)]; b.record(*x); b.record(False, True); return b.open\nreturn [f((True,)), f((False, False))], [False, True]", n=1),
    law("chaos", "A breaker agrees with a plain count over any run of answers", "b = RL.Breaker(3); s = o = 0; x = []\nfor _ in range(30):\n    k = g.choice(['ok', 'limit', 'fail']); b.record(k == 'ok', k == 'limit'); s = 0 if k == 'ok' else s + (k == 'limit'); o = o or s >= 3; x.append(b.open == bool(o))\nreturn all(x)"),
]
table("S8-MKT", 1, "marketdata", "marketdata", DATA, rows)
