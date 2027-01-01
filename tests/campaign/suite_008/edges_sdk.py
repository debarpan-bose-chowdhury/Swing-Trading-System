"""The strategy kit at its edges: equal scores, places that are just full, windows that are just long enough, stops touched to the paisa,
bands and weights at their limit, and plain second versions of each calculation."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_006.session import DAYPART
from tests.campaign.suite_007.law import HOLD, law

KIT = DAYPART + HOLD + '''
import math, statistics
from fractions import Fraction as Fr
import numpy as np
from marketdata.core.calendar import Calendar
from strategy_sdk.core import ranking as RK, schedules as SC, scores as SQ, signals as SG, universes as UN
from strategy_sdk.core.errors import SettingsInvalid
from strategy_sdk.core.params import Param
def X(v): return Fr(str(v))
def no(f, *a, **k): return refused(f, *a, kind=Exception, **k)
def day(i): return (date(2024, 1, 1) + timedelta(days=i)).isoformat()
def table_(g, n, k=4, gaps=0.0):
    """Prices of k stocks over n days, some of them missing."""
    return pd.DataFrame({t: [None if g.random() < gaps else round(g.uniform(50, 150), 2) for _ in range(n)] for t in "ABCD"[:k]}, index=[day(i) for i in range(n)], dtype=float)
def nums(s): return [None if x != x else x for x in s.tolist()]
def ranked(scores, held=(), n=3, keep=None, groups=None):
    u = Universe(groups or {t: "All" for t in scores}); r = RK.top_n(pd.Series(scores, dtype=float), u, n, keep, held); return r
def pick(r, *w): return [x.ticker for x in r.rows if x.status in (w or ("new", "kept"))]
def bars(g, n):
    c = [g.uniform(50, 150) for _ in range(n)]; i = [day(k) for k in range(n)]
    return pd.Series([x * g.uniform(1, 1.05) for x in c], i), pd.Series([x * g.uniform(0.95, 1) for x in c], i), pd.Series(c, i)
class M2(Mkt):
    """A market with the same prices or traded values on many days."""
    def __init__(self, f): self.f = f; self.last, self.first = DAY, None
    def panel(self, field, tickers, start, end): x = self.f; return x[(x.index >= str(start or "0")) & (x.index <= str(end))].reindex(columns=list(tickers))
def weekdays(n):
    d, out = date.fromisoformat(DAY), []
    while len(out) < n: out.append(d.isoformat()) if d.weekday() < 5 else None; d -= timedelta(days=1)
    return out[::-1]
def traded(rows): return pd.DataFrame(rows, index=weekdays(len(next(iter(rows.values())))), dtype=float)
def left(f, rows, *a, **k): c = context(market=M2(traded(rows))); return sorted(f(c, Universe({t: "All" for t in rows}), *a, **k).members)
'''
rows = [
    # ranking: ties and places
    law("market", "Equal scores are ranked by the alphabet, in whatever order they come", "t = list('ABCDEF'); g.shuffle(t); return pick(ranked({x: 1.0 for x in t})), ['A', 'B', 'C']", n=20),
    law("market", "A stock that ties with the last place is out when the alphabet says so, held or not", "h = g.choice([(), ('D',)]); return pick(ranked(dict(A=3, B=2, C=1, D=1), h, 3)), ['A', 'B', 'C']", n=6),
    law("market", "A held stock ranked exactly at the reserve stays, one place lower it goes", "s = {f'S{i}': 10.0 - i for i in range(9)}; f = lambda i: [x.status for x in ranked(s, [f'S{i}'], 3, 6).rows if x.ticker == f'S{i}']; return [f(5), f(6)], [['kept'], ['out']]", n=1),
    law("market", "A reserve equal to the places is the same as none", "s = {f'S{i}': float(g.randint(0, 5)) for i in range(12)}; h = g.sample(sorted(s), 4); return pick(ranked(s, h, 4, 4)), pick(ranked(s, h, 4))"),
    law("market", "The picks agree with a plain second version, ties and reserve included", "s = {f'S{i:02d}': float(g.randint(0, 6)) for i in range(g.randint(1, 20))}; h = {t for t in s if g.random() < 0.4}; n = g.randint(0, 6); k = n + g.randint(0, 6); o = sorted(s, key=lambda t: (-s[t], t)); kept = [t for t in o[:k] if t in h]; new = [t for t in o if t not in h][:max(0, n - len(kept))]; r = ranked(s, h, n, k); return [sorted(pick(r, 'kept')), sorted(pick(r, 'new'))], [sorted(kept), sorted(new)]"),
    law("market", "As many scored stocks as places takes them all, one place less leaves the last out", "s = {f'S{i}': float(i) for i in range(5)}; return [len(pick(ranked(s, n=n))) for n in (5, 4, 6)], [5, 4, 5]", n=1),
    law("market", "No places at all picks nobody", "return pick(ranked({'A': 1.0, 'B': 2.0}, n=0)), []", n=1),
    law("market", "Minus zero and zero are one score, settled by the alphabet", "return pick(ranked({'B': 0.0, 'A': -0.0}, n=1)), ['A']", n=1),
    law("architect", "Each size group fills its own places, whatever the others score", "s = {f'S{i:02d}': g.uniform(0, 1) for i in range(20)}; u = {t: g.choice(['L', 'M']) for t in s}; r = ranked(s, n=dict(L=3, M=2), groups=u); return all(sorted(pick(r), key=lambda t: (-s[t])) and [t for t in sorted(s, key=lambda t: -s[t]) if u[t] == q][:k] == [x.ticker for x in r.rows if x.group == q and x.status == 'new'] for q, k in (('L', 3), ('M', 2)))"),
    law("market", "Shares of exactly one pass and a hair more is refused", "r = ranked({'A': 1.0, 'B': 1.0}, groups={'A': 'L', 'B': 'M'}); f = lambda a, b: no(RK.group_weights, r, dict(L=a, M=b)); return [f(0.5, 0.5), f(0.7, 0.3), f(0.5, 0.50001)], [False, False, True]", n=1),
    law("market", "Three groups of a tenth, a fifth and seven tenths add up to one without an error", "g3 = [0.1, 0.2, 0.7]; g.shuffle(g3); r = ranked(dict(A=1, B=1, C=1), groups=dict(A='L', B='M', C='S')); return sum(t.weight for t in RK.group_weights(r, dict(zip('LMS', g3))).items), 1.0", n=6),
    law("economist", "A group without picks: its share stays cash, or goes to the others in proportion", "r = ranked(dict(A=1, B=1), groups=dict(A='L', B='M')); sh = dict(L=0.5, M=0.3, S=0.2); f = lambda u: [t.weight for t in RK.group_weights(r, sh, unused=u).items]; return [f('cash'), f('spread')], [[0.5, 0.3], [0.625, 0.375]]", n=1),
    law("economist", "Equal weights add up to the total they were given", "k = g.randint(1, 30); t = g.uniform(0, 1); return sum(x.weight for x in RK.equal_weight(ranked({f'S{i:02d}': 1.0 for i in range(k)}, n=k), t).items), t"),
    # scores against plain versions
    law("economist", "Momentum agrees with a plain division, gaps included", "n = g.randint(2, 30); p = table_(g, n, gaps=0.1); k = g.randint(1, n - 1); s = g.randint(0, n - 1 - k); e = [None if p[t].iloc[-1 - s] != p[t].iloc[-1 - s] or p[t].iloc[-1 - s - k] != p[t].iloc[-1 - s - k] else p[t].iloc[-1 - s] / p[t].iloc[-1 - s - k] - 1 for t in p]; return nums(SQ.momentum(p, k, s)), e", n=60),
    law("data", "Momentum needs its look back, its skip and one day more, and not a day less", "k, s = g.randint(1, 20), g.randint(0, 9); f = lambda n: SQ.momentum(table_(g, n), k, s).notna().all(); return [bool(f(k + s)), bool(f(k + s + 1))], [False, True]", n=40),
    law("economist", "Volatility agrees with the plain sample deviation of the returns", "n = g.randint(3, 30); p = table_(g, n); k = g.randint(2, n - 1); return nums(SQ.volatility(p, k)), [statistics.stdev(b / a - 1 for a, b in zip(p[t].tolist()[-k - 1:], p[t].tolist()[-k:])) for t in p]", n=60),
    law("data", "Volatility of so many days needs one price more, and not a day less", "k = g.randint(2, 20); f = lambda n: bool(SQ.volatility(table_(g, n), k).notna().all()); return [f(k), f(k + 1)], [False, True]", n=40),
    law("economist", "The moving average agrees with the plain mean, and is missing with any day missing", "n = g.randint(1, 30); p = table_(g, n, gaps=0.05); k = g.randint(1, n); w = [p[t].tolist()[-k:] for t in p]; return nums(SQ.moving_average(p, k)), [None if any(x != x for x in v) else sum(v) / k for v in w]", n=60),
    law("economist", "The fall from the high agrees with the plain one, and is zero at a new high", "n = g.randint(1, 30); p = table_(g, n); k = g.randint(1, n); return nums(SQ.drawdown(p, k)), [p[t].iloc[-1] / max(p[t].tolist()[-k:]) - 1 for t in p]", n=60),
    law("economist", "A day without a change is no gain in the hit rate", "return nums(SQ.hit_rate(pd.DataFrame({'A': [10.0, 10.0, 11.0, 10.0, 10.0]}), 4)), [0.25]", n=1),
    law("economist", "The hit rate agrees with a plain count", "n = g.randint(2, 30); p = table_(g, n); k = g.randint(1, n - 1); return nums(SQ.hit_rate(p, k)), [sum(b > a for a, b in zip(p[t].tolist()[-k - 1:], p[t].tolist()[-k:])) / k for t in p]", n=60),
    law("market", "A price exactly at its average is not above it, a paisa more is", "v = g.randint(1000, 90000) / 100; f = lambda p: bool(SQ.above(pd.DataFrame({'A': [p]}), pd.Series({'A': v}))['A']); return [f(v), f(round(v + 0.01, 2))], [False, True]"),
    law("market", "A price exactly at its average and the buffer is not above it", "v = float(g.randint(1, 900)); b = g.choice([0.01, 0.02, 0.05, 0.1]); p = float(X(v) * (1 + X(b))); f = lambda p: bool(SQ.above(pd.DataFrame({'A': [p]}), pd.Series({'A': v}), b)['A']); return [f(p), f(p + 0.01)], [False, True]", "low"),
    law("economist", "A stock that never moved has no score per risk", "return nums(SQ.per_risk(pd.Series({'A': 0.1, 'B': 0.1}), pd.Series({'A': 0.0, 'B': 0.2}))), [None, 0.5]", n=1),
    # stops
    law("market", "The average true range agrees with a plain one, and needs one bar more than its days", "n = g.randint(3, 40); h, l, c = bars(g, n); k = g.randint(1, n - 1); a = SG.atr(h, l, c, k).tolist(); t = [None] + [max(h.iloc[i] - l.iloc[i], abs(h.iloc[i] - c.iloc[i - 1]), abs(l.iloc[i] - c.iloc[i - 1])) for i in range(1, n)]; e = [None if i < k else sum(t[i - k + 1:i + 1]) / k for i in range(n)]; return [None if x != x else x for x in a], e", n=60),
    law("market", "The trailing stop agrees with a plain walk, day by day, and never falls", "n = g.randint(5, 50); h, l, c = bars(g, n); k = g.randint(1, 4); s = g.randint(0, n - 1); m = g.uniform(1, 4); lo, hi = 0.05, 0.2; a = SG.atr(h, l, c, k).tolist(); p = SG.trailing_stop(h, l, c, day(s), m, k, lo, hi); top = best = 0; e = []\nfor i in range(s, n):\n    top = max(top, c.iloc[i]); w = hi * top if a[i] != a[i] else max(lo * top, min(m * a[i], hi * top)); best = max(best, top - w); e.append(best)\nreturn p.stop.tolist(), e", n=80),
    law("market", "A close exactly at the stop sells, a paisa above it does not", "P = lambda c: SG.StopPath((day(0), day(1)), np.array([100.0, c]), np.array([100.0, 100.0]), np.array([1.0, 1.0]), np.array([90.0, 90.0])); return [P(c).first_breach(None, day(1)) is not None for c in (90.0, 90.01, 89.99)], [True, False, True]", n=1),
    law("market", "A stop passed on the day of the last look is not told again, the next day's is", "P = SG.StopPath(tuple(day(i) for i in range(4)), np.array([100.0, 80.0, 95.0, 80.0]), np.full(4, 100.0), np.ones(4), np.full(4, 90.0)); return [P.first_breach(day(0), day(3)), P.first_breach(day(1), day(3)), P.first_breach(day(3), day(3)), P.first_breach(None, day(3))], [(day(1), 90.0), (day(3), 90.0), None, (day(3), 90.0)]", n=1),
    law("market", "The width of a stop stays between its least and its most, both allowed", "c = 100.0; f = lambda a: SG.stop_width(a, c, 2.0, 0.05, 0.2); return [f(0.0), f(2.5), f(2.6), f(10.0), f(10.1), f(float('nan'))], [0.05, 0.05, 0.052, 0.2, 0.2, 0.2]", n=1),
    law("data", "A stop on adjusted prices comes back to rupees through the same day's closes", "r, k, s = g.uniform(50, 900), g.choice([1, 2, 5, 10]), g.uniform(0.5, 0.99); return SG.to_raw(r / k * s, r, r / k), r * s"),
    # orders from weights
    law("market", "Each order is the whole shares its weight pays for, in exact fractions", "for_ = {t: round(g.uniform(5, 3000), 2) for t in CLOSE}; CLOSE.update(for_); nav = g.randint(10**5, 10**7) * 1.0; w = {t: g.randint(0, 333) / 1000 for t in CLOSE}; d = go(*[T(t, x, stop=0.01) for t, x in w.items()], nav=nav, cash='none'); e = {t: math.floor(X(x) * X(nav) / X(CLOSE[t])) for t, x in w.items()}; return {o.ticker: o.qty for o in d.orders}, {t: n for t, n in e.items() if n}"),
    law("market", "A weight that pays for exactly so many shares buys that many", "p = g.randint(20, 20000) / 20; k = g.randint(1, 99); CLOSE['AAA'] = p; w = Fr(g.choice([1, 2, 5, 10, 20, 30, 70]), 100); nav = float(k * X(p) / w); return orders(go(T('AAA', float(w), stop=0.01), nav=nav)), [['AAA', 'BUY', k]]"),
    law("market", "Weights of exactly one in all pass, a thousandth more does not", "CLOSE.update(AAA=100.0, BBB=50.0, CCC=200.0); x = g.randint(1, 998); y = g.randint(1, 999 - x); z = 1000 - x - y; f = lambda c: no(go, T('AAA', x / 1000), T('BBB', y / 1000), T('CCC', c / 1000)); return [f(z), f(z + 1)], [False, True]", n=60),
    law("economist", "A change of exactly the band does not trade, one share more does", "CLOSE.update(AAA=100.0); b = g.randint(1, 40); k = g.randint(b + 1, 400); up = g.choice([1, -1]); f = lambda n: len(orders(go(T('AAA', n=k + up * n), held={'AAA': k}, band=NoTradeBand(absolute_pct=b / 1000), cash='x'))); return [f(b), f(b + 1)], [0, 1]"),
    law("economist", "A band relative to the weight holds to its very edge", "CLOSE.update(AAA=100.0); w = g.randint(1, 9) * 100; r = g.choice([0.1, 0.2, 0.25]); m = int(w * X(r)); f = lambda n: len(orders(go(T('AAA', n=w), held={'AAA': w - n}, band=NoTradeBand(relative=r)))); return [f(m), f(m + 1)], [0, 1]", "low", n=60),
    law("market", "A stop a paisa below the close is a stop, one at the close is none", "CLOSE.update(AAA=100.0); f = lambda s: no(go, T('AAA', 0.1, stop=s)); return [f(99.99), f(100.0), f(0.0)], [False, True, True]", n=1),
    law("market", "An exit of every share held passes, one share more is refused", "CLOSE.update(AAA=100.0); k = g.randint(1, 400); f = lambda q: no(go, held={'AAA': k}, exits=ExitPlan({'AAA': Exit('TRIM', q)}), cash='x'); return [f(k), f(k + 1)], [False, True]", n=40),
    law("market", "Target shares worth exactly the portfolio pass, one more is refused", "CLOSE.update(AAA=100.0); k = g.randint(1, 400); f = lambda q: no(go, T('AAA', n=q), nav=k * 100.0); return [f(k), f(k + 1)], [False, True]", n=40),
    law("architect", "After its orders a portfolio at its targets asks for nothing more", "CLOSE.update({t: round(g.uniform(5, 900), 2) for t in CLOSE}); w = {t: g.randint(0, 333) / 1000 for t in CLOSE}; a = [T(t, x, stop=0.01) for t, x in w.items()]; d = go(*a, cash='x', nav=1e6); return orders(go(*a, cash='x', nav=1e6, held={o.ticker: o.qty for o in d.orders})), []", n=100),
    # universe filters
    law("data", "So many days of prices are enough, one day less is not", "k = g.randint(2, 12); v = [1.0] * 15; x = {'A': [None] * (15 - k) + v[:k], 'B': [None] * (16 - k) + v[:k - 1]}; return left(UN.require_history, x, k), ['A']", n=20),
    law("data", "A stock without a price on the day is left out whatever it had before", "return left(UN.require_history, {'A': [1.0] * 10, 'B': [1.0] * 9 + [None]}, 3), ['A']", n=1),
    law("market", "Traded value of exactly the least is enough, a rupee less is not", "m = float(g.randint(10, 10**7)); s = g.choice(['mean', 'median']); return left(UN.require_liquidity, {'A': [m] * 5, 'B': [m] * 4 + [m - 1], 'C': [m - 1] * 5}, m, 5, s), ['A', 'B'] if s == 'median' else ['A']", n=40),
    law("data", "A day without trading in the window leaves the stock out, one before it does not", "return left(UN.require_liquidity, {'A': [None] + [9.0] * 5, 'B': [9.0] * 3 + [None] + [9.0] * 2}, 1.0, 5), ['A']", n=1),
    law("market", "The liquidity filter agrees with a plain median or mean", "k = g.randint(1, 8); x = {t: [float(g.randint(1, 100)) for _ in range(10)] for t in 'ABCDEF'}; s = g.choice(['mean', 'median']); m = float(g.randint(20, 80)); return left(UN.require_liquidity, x, m, k, s), sorted(t for t, v in x.items() if getattr(statistics, s)(v[-k:]) >= m)", n=60),
    # schedules
    law("market", "The days of a year a weekly and a monthly strategy rebalances on, from a plain list", "c = Calendar({(date(2024, 1, 1) + timedelta(days=i)).isoformat(): 'holiday' for i in range(400) if g.random() < 0.1}); d = [date(2024, 1, 1) + timedelta(days=i) for i in range(400)]; o = [x for x in d if x.weekday() < 5 and x.isoformat() not in c.holidays]; w = {}; [w.__setitem__(x.isocalendar()[:2], x) for x in o]; w = sorted(w.values()); m = {}; [m.__setitem__((x.year, x.month), x) for x in w]; z = date(2024, 12, 20); f = lambda q: [x for x in d if x < z and SC.rebalances(c, x, q)]; return [f('weekly'), f('monthly'), f('daily')], [[x for x in w if x < z], [x for x in sorted(m.values()) if x < z], [x for x in o if x < z]]", n=15),
    law("market", "The next session is never the day itself, nor a weekend or a holiday", "c = Calendar({(date(2024, 1, 1) + timedelta(days=i)).isoformat(): g.choice(['holiday', 'special']) for i in range(200) if g.random() < 0.2}); x = date(2024, 1, 1) + timedelta(days=g.randint(0, 150)); n = date.fromisoformat(SC.next_session(c, x)); b = [x + timedelta(days=i) for i in range(1, (n - x).days)]; return n > x and n.weekday() < 5 and c.is_trading_day(n) and not any(y.weekday() < 5 and c.is_trading_day(y) for y in b)"),
    # settings
    law("support", "A whole setting takes its lowest and highest value and nothing beyond", "a = g.randint(-20, 20); s = g.randint(1, 5); b = a + s * g.randint(1, 9); p = Param.int(a, b, default=a, step=s); return [no(p.check, 'x', v) for v in (a, b, a - s, b + s, a - 1)], [False, False, True, True, True]"),
    law("support", "A stepped setting takes every point of its grid in the form a file holds it", "s = g.choice([0.1, 0.05, 0.25, 0.01, 0.3]); n = g.randint(1, 60); a = g.randint(0, 20) / 10; p = Param.float(a, float(X(a) + n * X(s)), default=a, step=s); return [p.check('x', float(X(a) + k * X(s))) for k in range(n + 1)], [float(X(a) + k * X(s)) for k in range(n + 1)]"),
    law("support", "A stepped setting has exactly the points its range holds", "s = g.choice([0.1, 0.05, 0.25, 0.01, 0.3]); n = g.randint(0, 60); a = g.randint(0, 20) / 10; return len(Param.float(a, float(X(a) + n * X(s)), default=a, step=s).grid()), n + 1"),
]
table("S8-SDK", 1, "strategy_sdk", "strategy_sdk", KIT, rows)
