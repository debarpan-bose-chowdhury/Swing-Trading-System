"""The risk manager's limits at their edge: one step inside passes, one step outside is cut, and exact fractions give the same count."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_001.risk import PRELUDE
from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law

EDGE = PRELUDE + HOLD + '''
import math
from datetime import date, timedelta
from fractions import Fraction as Fr
from risk.core.account import Drawdown
from risk.core.drawdown import Stepper, replay_drawdown, volatility_cap
def X(v): return Fr(str(v))
def paise(g, lo, hi): return g.randint(int(lo * 100), int(hi * 100)) / 100
OPEN = dict(nameCapPct=dict(LargeCap=1.0, MidCap=1.0, SmallCap=1.0), heatCapPct=1.0, cashBufferPct=0.0001, minOrder=dict(newInr=0.01, adjustInr=0.01, newPctOfNav=0.0001, adjustPctOfNav=0.0001))
def one(a, f, q, stop=None, t="AAA"):
    """The quantity left of one buy and the rule that cut it."""
    v = review(account(**(OPEN | a)), [B(t, q, f.closes[t] - 0.01 if stop is None else stop)], f).verdicts[-1]; return v.qty_out, v.rule
def many(f, k):
    """Whether limit f(k) lets k shares through and stops k + 1, with the rule's name."""
    return f(k), f(k + 1)
def steps(levels=((0.1, 0.6), (0.2, 0.3), (0.3, 0.0)), weeks=2, per=1, restart=None):
    return parse(drawdown=dict(kind="steps", levels=[dict(drawdownPct=d, maxInvestedPct=i) for d, i in levels], reRiskAfterWeeks=weeks, rungsPerWeek=per, restartFrom=restart)).drawdown
def cushion(dd=0.3, m=3.33, restart=None): return parse(drawdown=dict(kind="cushion", maxDrawdownPct=dd, multiplier=m, restartFrom=restart)).drawdown
def parse(**k): return account(**k)
def bad(**k): return refused(account, **k, kind=Exception)
def series(vals, start="2026-01-05", step=1): return [((date.fromisoformat(start) + timedelta(days=i * step)).isoformat(), float(v)) for i, v in enumerate(vals)]
def st(rule, vals, reb=(), **k): s = series(vals, **k); return replay_drawdown(rule, s, {s[i][0] for i in reb if i < len(s)})
def sub(d, **k): x = json.loads(json.dumps(DEFAULT[d])); x.update(k); return {d: x}
'''
CUTS = [  # title, rule, account changes and facts for a cap of exactly k shares at price p on NAV n
    ("position size", "NAME_CAP", "dict(nameCapPct=dict(LargeCap=float(c), MidCap=1.0, SmallCap=1.0))", "facts(nav=n, closes={'AAA': p})", "n"),
    ("total invested", "INVESTED_CAP", "dict(maxInvestedPct=float(c))", "facts(nav=n, closes={'AAA': p})", "n"),
    ("share of the day's trading", "LIQUIDITY", "sub('liquidity', maxParticipationPct=dict(LargeCap=float(c), MidCap=0.01, SmallCap=0.01))", "facts(nav=n * 1000, closes={'AAA': p}, adv={'AAA': n})", "n"),
]
rows = []
for what, rule, acc, fac, _ in CUTS:
    rows += [
        law("market", f"The {what} limit lets through exactly the shares that fit and not one more", f"p = paise(g, 5, 900); n = paise(g, 1e5, 9e6); c = Fr(g.randint(10, 240), 1000); k = math.floor(c * X(n) / X(p)); f = {fac}; a = {acc}; return [one(a, f, q) for q in (max(k, 1), k + 1, k + 50)], [(k, None) if k else (0, '{rule}'), (k, '{rule}'), (k, '{rule}')]"),
        law("data", f"A {what} limit that comes out at a whole number of shares allows that number", f"k = g.randint(1, 900); c = Fr(g.choice([5, 10, 20, 40, 50, 80, 125, 200]), 1000); p = g.randint(1, 20000) / 20; n = float(k * X(p) / c); f = {fac}; a = {acc}; return (one(a, f, k), one(a, f, k + 1)), ((k, None), (k, '{rule}'))"),
        law("chaos", f"A {what} limit below one share refuses the buy, and a hair above one share allows one", f"p = float(g.randint(100, 5000)); c = Fr(1, 10); n = p * 10; f = lambda n: {fac}; a = {acc}; return (one(a, f(n - 1), 5), one(a, f(n + 1), 5)), ((0, '{rule}'), (1, '{rule}'))"),
    ]
rows += [
    law("market", "The risk limit counts the rupees down to the stop, and lets through exactly what fits", "p = paise(g, 50, 900); s = round(p - paise(g, 1, 40), 2); n = paise(g, 1e6, 9e6); c = Fr(g.randint(5, 50), 10000); k = math.floor(c * X(n) / (X(p) - X(s))); f = facts(nav=n, closes={'AAA': p}); a = dict(heatCapPct=float(c)); k2 = min(k, math.floor(X(n) * Fr(9999, 10000) / X(p))); return one(a, f, k + 1, s)[0], k2"),
    law("data", "A risk limit that comes out at a whole number of shares allows that number", "k = g.randint(1, 500); d = g.randint(1, 400) / 20; p = 500.0; c = Fr(1, 100); n = float(k * X(d) / c); f = facts(nav=n, cash=1e12, closes={'AAA': p}); a = account(**(OPEN | dict(heatCapPct=0.01, nameCapPct=dict.fromkeys(('LargeCap', 'MidCap', 'SmallCap'), 1.0)))); r = review(a, [B('AAA', k, p - d)], replace_nav(f, n)).verdicts[-1]; fits = math.floor(X(n) / X(p)); return r.qty_out, min(k, fits)".replace("replace_nav(f, n)", "f")),
    law("market", "The rupee limit of one order lets through exactly the shares that fit", "p = paise(g, 5, 900); m = paise(g, 1000, 90000); k = math.floor(X(m) / X(p)); f = facts(nav=1e8, closes={'AAA': p}); a = dict(maxOrderInr=m); return one(a, f, k + 1), (k, 'MAX_ORDER')"),
    law("data", "An order worth exactly the rupee limit passes whole", "p = g.randint(1, 20000) / 20; k = g.randint(1, 300); m = float(k * X(p)); return one(dict(maxOrderInr=m), facts(nav=1e9, closes={'AAA': p}), k), (k, None)"),
    law("market", "The smallest new order: worth exactly the minimum passes, a share less does not", "p = g.randint(20, 20000) / 20; k = g.randint(2, 300); m = float(k * X(p)); a = dict(minOrder=dict(newInr=m, adjustInr=1.0, newPctOfNav=1.0, adjustPctOfNav=1.0)); f = facts(nav=1e9, closes={'AAA': p}); return (one(a, f, k), one(a, f, k - 1)), ((k, None), (0, 'MIN_ORDER'))"),
    law("market", "The smallest addition to a holding has its own minimum, at its exact value", "p = g.randint(20, 20000) / 20; k = g.randint(2, 300); m = float(k * X(p)); a = dict(minOrder=dict(newInr=1e8, adjustInr=m, newPctOfNav=1.0, adjustPctOfNav=1.0)); f = facts(nav=1e9, cash=5e8, holdings=[('AAA', 10, p, p - 0.01, None)], closes={'AAA': p}); return (one(a, f, k), one(a, f, k - 1)), ((k, None), (0, 'MIN_ORDER'))"),
    law("economist", "The minimum as a share of NAV binds at its exact value when it is the lower one", "p = g.randint(20, 2000) / 20; k = g.randint(2, 300); n = float(k * X(p) / Fr(3, 100)); a = dict(minOrder=dict(newInr=1e9, adjustInr=1e9, newPctOfNav=0.03, adjustPctOfNav=0.03)); f = facts(nav=n, cash=n, closes={'AAA': p}); return (one(a, f, k), one(a, f, k - 1)[0]), ((k, None), 0)"),
    law("market", "The cash left after the buffer buys exactly the shares it pays for with charges", "p = paise(g, 5, 900); cash = paise(g, 5000, 200000); rate = Fr(g.randint(0, 30), 10000); k = math.floor((X(cash) - Fr(1, 10000) * 10**7) / (X(p) * (1 + rate))); f = facts(nav=1e7, cash=cash, closes={'AAA': p}, charges=Rate(float(rate))); return one({}, f, k + 1), (max(k, 0), 'CASH')"),
    law("data", "Cash for exactly so many shares buys that many", "p = g.randint(1, 20000) / 20; k = g.randint(1, 400); cash = float(k * X(p) + 1000); f = facts(nav=1e7, cash=cash, closes={'AAA': p}); return (one({}, f, k), one({}, f, k + 1)), ((k, None), (k, 'CASH'))"),
    law("chaos", "No cash, or less than the buffer, buys nothing and is no error", "f = facts(nav=1e6, cash=g.choice([0.0, -5e4, 99.99]), closes={'AAA': 50.0}); return one({}, f, 10), (0, 'CASH')"),
    law("support", "So many orders a day: the last one allowed passes and the next is dropped", "n = g.randint(1, 4); ts = ['AAA', 'BBB', 'CCC', 'DDD']; r = review(account(**(OPEN | dict(maxOrdersPerDay=n))), [B(t, 1, 99.0, i) for i, t in enumerate(ts)], facts()); return [v.rule for v in r.verdicts], [None] * n + ['MAX_ORDERS_PER_DAY'] * (4 - n)"),
    law("support", "A sale counts toward the day's orders and is made even past the limit", "f = facts(holdings=[('AAA', 10, 100.0, 90.0, None), ('BBB', 10, 100.0, 90.0, None)]); r = review(account(**(OPEN | dict(maxOrdersPerDay=1))), [S('AAA', 10), S('BBB', 10), B('CCC', 1, 99.0)], f); return [[v.ticker, v.status] for v in r.verdicts], [['AAA', 'APPROVED'], ['BBB', 'APPROVED'], ['CCC', 'REFUSED']]", n=1),
    law("market", "A stop at the close or above it is refused; a paisa below the close is accepted", "p = paise(g, 5, 900); f = facts(nav=1e7, closes={'AAA': p}); return [one({}, f, 1, s)[1] for s in (p, p + 0.01, round(p - 0.01, 2))], ['BAD_STOP', 'BAD_STOP', None]"),
    law("market", "A stop at zero is a stop, and one below zero is not", "f = facts(nav=1e7); return [one({}, f, 1, s)[1] for s in (0.0, -0.01)], [None, 'BAD_STOP']", n=1),
    law("market", "A price band at the blocking band is blocked, the next wider one is not", "b = g.choice([2, 5, 10]); wider = {2: 5, 5: 10, 10: 20}[b]; a = sub('surveillance', blockEntryBandPct=b); return [one(a, facts(s=surv(bands={'AAA': x})), 1)[1] for x in (b, wider)], ['SURVEILLANCE', None]"),
    law("support", "A surveillance list as old as allowed still counts, and a day older blocks every buy", "n = g.randint(0, 30); a = sub('surveillance', maxListAgeDays=n); return [one(a, facts(s=surv(age=x)), 1)[1] for x in (n, n + 1)], [None, 'NO_SURVEILLANCE_DATA']"),
    law("support", "A surveillance list as old as allowed still forces its exits, and a day older does not", "n = g.randint(0, 30); a = account(**sub('surveillance', maxListAgeDays=n)); f = lambda x: facts(holdings=[('AAA', 10, 100.0, 90.0, None)], s=surv({'GSM': ['AAA']}, age=x)); return [len(review(a, [], f(x)).orders) for x in (n, n + 1)], [1, 0]"),
    law("economist", "A NAV of a paisa is capital and a NAV of zero is none", "return [one({}, facts(nav=x, cash=1e6), 1)[1] for x in (0.0, -1.0)], ['NO_CAPITAL', 'NO_CAPITAL']", n=1),
    law("economist", "Capital set aside at exactly the NAV changes nothing; below it the limits shrink with it", "n = paise(g, 1e6, 9e6); a = lambda c: limits(account(capitalCapInr=c), facts(nav=n)).base_inr; return [a(n), a(n + 0.01), a(round(n - 0.01, 2))], [n, n, round(n - 0.01, 2)]"),
    # the forced cut
    law("market", "Invested exactly at the cap sells nothing", "k = g.randint(50, 400); p = g.randint(20, 2000) / 20; c = Fr(g.choice([20, 40, 50, 80]), 100); n = float(k * X(p) / c); f = facts(nav=n, cash=n - float(k * X(p)), holdings=[('AAA', k, p, p * 0.9, None)], closes={'AAA': p}); return len(review(account(maxInvestedPct=float(c)), [], f).orders), 0"),
    law("market", "Invested above the cap sells the fewest shares that bring it back", "k = g.randint(50, 400); p = paise(g, 20, 900); c = Fr(g.randint(20, 90), 100); n = float(k * X(p)); ex = X(n) - c * X(n); q = math.ceil(ex / X(p)); f = facts(nav=n, cash=0.0, holdings=[('AAA', k, p, round(p * 0.9, 2), None)], closes={'AAA': p}); r = review(account(maxInvestedPct=float(c), minOrder=dict(newInr=1.0, adjustInr=0.01, newPctOfNav=0.03, adjustPctOfNav=0.0001)), [], f); return [o.qty for o in r.orders], [q]"),
    law("market", "A forced trim worth exactly the smallest adjustment is made, and a smaller one is only reported", "p = 100.0; f = facts(nav=100000.0, cash=0.0, holdings=[('AAA', 1000, p, 90.0, None)]); a = lambda m: account(maxInvestedPct=0.9, minOrder=dict(newInr=1.0, adjustInr=m, newPctOfNav=1.0, adjustPctOfNav=1.0)); r = [review(a(m), [], f) for m in (10000.0, 10000.01)]; return [[o.qty for o in x.orders] for x in r] + [list(r[1].warnings)], [[100], [], ['CAP_NOT_REACHED:10000']]", n=1),
    law("data", "An excess of a paisa is rounding and sells nothing", "f = facts(nav=100000.0, cash=10000.0, holdings=[('AAA', 1, 90000.01, 80000.0, None)], closes={'AAA': 90000.01}); return len(review(account(maxInvestedPct=0.9), [], f).orders), 0", n=1),
    law("market", "A holding worth exactly the excess goes whole, and nothing else is touched", "k = g.randint(10, 90); f = facts(nav=k * 100.0 * 4, cash=0.0, holdings=[('AAA', k, 100.0, None, None), ('BBB', 3 * k, 100.0, 99.0, None)]); return [[o.ticker, o.qty] for o in review(account(maxInvestedPct=0.75), [], f).orders], [['AAA', k]]"),
    # the order of equal risks
    law("market", "Two holdings equally at risk: the smaller company goes first, then the alphabet", "b = {'AAA': g.choice(['LargeCap', 'MidCap', 'SmallCap']), 'BBB': g.choice(['LargeCap', 'MidCap', 'SmallCap'])}; f = facts(nav=20000.0, cash=0.0, holdings=g.sample([('AAA', 100, 100.0, 90.0, None), ('BBB', 100, 100.0, 90.0, None)], 2), bucket=b); o = ['SmallCap', 'MidCap', 'LargeCap']; return [x.ticker for x in review(account(maxInvestedPct=0.5), [], f).orders], [min(b, key=lambda t: (o.index(b[t]), t))]"),
    law("market", "Two holdings without a stop: the larger goes first, and equal ones by company size and alphabet", "q = [g.choice([100, 200]) for _ in range(2)]; f = facts(nav=sum(q) * 100.0, cash=0.0, holdings=g.sample([('AAA', q[0], 100.0, None, None), ('BBB', q[1], 100.0, None, None)], 2)); r = review(account(maxInvestedPct=0.99, minOrder=dict(newInr=1.0, adjustInr=1.0, newPctOfNav=1.0, adjustPctOfNav=1.0)), [], f).orders; return [x.ticker for x in r], ['BBB' if q[1] > q[0] else 'AAA']"),
    law("architect", "Buys of equal priority are funded in the order the strategy names them, and the last one takes what cash is left", "ts = ['AAA', 'BBB', 'CCC', 'DDD']; g.shuffle(ts); f = facts(nav=1e6, cash=30100.0); return [(o.ticker, o.qty) for o in review(account(**OPEN), [B(t, 120, 99.0, 1) for t in ts], f).orders], [(ts[0], 120), (ts[1], 120), (ts[2], 60)]", "medium"),
    law("architect", "Sales of equal priority are all made, whatever order they were handed in", "ts = ['AAA', 'BBB', 'CCC']; f = facts(holdings=[(t, 50, 100.0, 90.0, None) for t in ts]); p = [S(t, g.randint(1, 50), 1) for t in ts]; w = p[:]; g.shuffle(w); a = account(); return sorted((o.ticker, o.qty) for o in review(a, p, f).orders), sorted((o.ticker, o.qty) for o in review(a, w, f).orders)"),
    # the drawdown rule
    law("economist", "The cushion at its floor is flat and locked, a hair above the floor it is not", "m = g.randint(5, 50) / 100; r = cushion(m, 3.0); x = lambda d: st(r, [100.0, 100.0 * (1 - d)]); return [x(m).cap, x(m).locked, x(m - 0.0001).locked], [0.0, True, False]"),
    law("economist", "The cushion's cap is the plain formula, in exact fractions", "m, k = g.randint(10, 50), g.randint(100, 500); v = [g.randint(5000, 20000) for _ in range(6)]; r = st(cushion(m / 100, k / 100), v); peak, cap, lock = 0, None, False\nfor x in v:\n    peak = max(peak, x); d = Fr(round(Fr(peak - x, peak) * 10**6), 10**6)\n    if not lock: cap = 1 if d <= 0 else 0 if d >= Fr(m, 100) else min(1, max(0, Fr(k, 100) * (Fr(m, 100) - d) / (1 - d))); lock = cap <= 0\nreturn near(r.cap, float(cap), 2e-6) and r.locked == lock"),
    law("economist", "A new high leaves the cap at 100% and a repeat of the high too", "r = st(cushion(0.3, g.choice([1.0, 2.0, 3.33])), [100.0, 110.0, 110.0]); return (r.cap, r.drawdown_pct), (1.0, 0.0)"),
    law("economist", "A ladder's rung is entered exactly at its drawdown", "i = g.randrange(3); d = [0.1, 0.2, 0.3][i]; x = lambda d: st(steps(), [100000.0, round(100000.0 * (1 - d), 4)]).rung; return [x(d - 0.0001), x(d), x(d + 0.0001)], [i, i + 1, i + 1]"),
    law("economist", "A ladder climbs back only on a rebalance day, and not a week early", "w = g.randint(1, 4); v = [100.0, 89.0] + [99.0] * 60; r = lambda n: st(steps(weeks=w), v[:n + 1], reb=range(2, 62)).rung; first = next(i for i in range(2, 60) if r(i) == 0); s = series(v); a, b = date.fromisoformat(s[1][0]), date.fromisoformat(s[first][0]); mon = lambda d: d - timedelta(days=d.weekday()); return (mon(b) - mon(a)).days // 7, w", n=4),
    law("economist", "A ladder never climbs on a day that is no rebalance day", "return st(steps(weeks=1), [100.0, 89.0] + [99.0] * g.randint(8, 60)).rung, 1", n=20),
    law("economist", "A ladder climbs so many rungs a week and never above what the drawdown allows", "per = g.randint(1, 3); v = [100.0, 79.0] + [95.0] * 8; return st(steps(weeks=1, per=per), v, reb=[9]).rung, max(0, 2 - per)", n=10),
    law("economist", "The last rung stays flat however well the index does", "r = st(steps(), [100.0, 70.0] + [500.0] * g.randint(1, 80), reb=range(2, 80)); return (r.cap, r.locked, r.rung), (0.0, True, 3)", n=30),
    law("support", "A restart dated the day of the lock lifts nothing, the day after it does", "s = series([100.0, 60.0, 61.0, 62.0]); r = lambda d: replay_drawdown(cushion(0.3, 3.0, d), s, set()).locked; return [r(s[1][0]), r(s[2][0]), r(s[3][0]), r('2026-01-09')], [True, False, False, True]", n=1),
    law("support", "A restart resets the high to that day, so the next fall is measured from there", "s = series([100.0, 60.0, 50.0, 45.0]); r = replay_drawdown(cushion(0.3, 3.0, s[2][0]), s, set()); return (r.peak, round(r.drawdown_pct, 6), r.locked), (50.0, 0.1, False)", n=1),
    law("architect", "Stepping day by day gives the same as the whole series at once", "v = [100.0]; [v.append(v[-1] * (1 + g.uniform(-0.06, 0.05))) for _ in range(80)]; r = g.choice([cushion(0.3, 3.0), steps()]); s = series(v); reb = {d for d, _ in s if g.random() < 0.2}; z = Stepper(r)\nfor d, x in s: z.step(d, x, d in reb)\nreturn dataclasses.asdict(z.state()), dataclasses.asdict(replay_drawdown(r, s, reb))", n=60),
    law("economist", "The ladder agrees with a plain second version over random years", "v = [1000.0]; [v.append(round(v[-1] * (1 + g.uniform(-0.05, 0.05)), 2)) for _ in range(150)]; s = series(v); reb = {d for d, _ in s if date.fromisoformat(d).weekday() == 0}; lv, caps_ = [0.1, 0.2, 0.3], [1, 0.6, 0.3, 0]; rung = peak = 0; lock = False; ch = None; mon = lambda d: (x := date.fromisoformat(d)) - timedelta(days=x.weekday())\nfor d, x in s:\n    peak = max(peak, x); dd = round((peak - x) / peak, 6); fl = sum(dd >= l for l in lv)\n    if fl > rung: rung, ch = fl, d\n    if d in reb and not lock and fl < rung < 3 and (mon(d) - mon(ch)).days >= 14: rung, ch = max(fl, rung - 1), d\n    lock = lock or rung == 3\nr = replay_drawdown(steps(), s, reb); return (r.rung, r.cap, r.locked), (rung, float(caps_[rung]), lock)", n=120),
    # the volatility cap
    law("economist", "The volatility cap starts on the day its window is full, not a day before", "w = g.randint(2, 60); v = [100.0 * (1.1 if i % 2 else 1.0) for i in range(w + 1)]; return [volatility_cap(0.1, w, series(v[:-1])), volatility_cap(0.1, w, series(v)) < 1], [1.0, True]"),
    law("economist", "The volatility cap is the target over the plain yearly deviation of the last returns", "w = g.randint(2, 40); v = [100.0]; [v.append(v[-1] * (1 + g.uniform(-0.04, 0.04))) for _ in range(w + g.randint(0, 20))]; x = [math.log(b / a) for a, b in zip(v[-w - 1:], v[-w:])]; m = sum(x) / w; sd = math.sqrt(sum((i - m) ** 2 for i in x) / (w - 1)) * math.sqrt(252); return volatility_cap(0.2, w, series(v)), min(1.0, 0.2 / sd)"),
    law("economist", "A flat index has no volatility and no cap", "return volatility_cap(0.1, 10, series([100.0] * 30)), 1.0", n=1),
    law("market", "Of two equal caps the drawdown is named first, then the volatility", "s = tuple(series([100.0] * 1 + [100.0, 85.0])); a = account(drawdown=dict(kind='steps', levels=[dict(drawdownPct=0.1, maxInvestedPct=0.5), dict(drawdownPct=0.3, maxInvestedPct=0.0)], reRiskAfterWeeks=2, rungsPerWeek=1, restartFrom=None), maxInvestedPct=0.5); f = facts(nav=10000.0, cash=0.0, holdings=[('AAA', 100, 100.0, 90.0, None)], twr=s); return {o.reason for o in review(a, [], f).orders}, {'RISK_DRAWDOWN'}", n=1),
]
SETTINGS = [  # title, a passing value, a refused one
    ("the highest drawdown may be just under 100%", "sub('drawdown', maxDrawdownPct=0.999)", "sub('drawdown', maxDrawdownPct=1.0)"),
    ("the highest drawdown may be just above 0", "sub('drawdown', maxDrawdownPct=0.001)", "sub('drawdown', maxDrawdownPct=0.0)"),
    ("everything may be invested, and no more", "dict(maxInvestedPct=1.0)", "dict(maxInvestedPct=1.0001)"),
    ("the invested cap is above zero", "dict(maxInvestedPct=0.0001)", "dict(maxInvestedPct=0.0)"),
    ("one name may be all of it, and no more", "sub('nameCapPct', LargeCap=1.0)", "sub('nameCapPct', LargeCap=1.0001)"),
    ("the risk limit may be all of it, and no more", "dict(heatCapPct=1.0)", "dict(heatCapPct=1.0001)"),
    ("a quarter of a day's trading is the most", "sub('liquidity', maxParticipationPct=dict(LargeCap=0.25, MidCap=0.25, SmallCap=0.25))", "sub('liquidity', maxParticipationPct=dict(LargeCap=0.25, MidCap=0.25, SmallCap=0.2501))"),
    ("a list may be 30 days old at most", "sub('surveillance', maxListAgeDays=30)", "sub('surveillance', maxListAgeDays=31)"),
    ("a list may have to be today's", "sub('surveillance', maxListAgeDays=0)", "sub('surveillance', maxListAgeDays=-1)"),
    ("the volatility window is two days at least", "sub('volatilityCap', windowDays=2)", "sub('volatilityCap', windowDays=1)"),
    ("one order a day is the fewest", "dict(maxOrdersPerDay=1)", "dict(maxOrdersPerDay=0)"),
    ("the order limit is above zero", "dict(maxOrderInr=0.01)", "dict(maxOrderInr=0.0)"),
    ("the capital is above zero", "dict(capitalCapInr=0.01)", "dict(capitalCapInr=0.0)"),
    ("the turnover is averaged over a day at least", "sub('liquidity', advDays=1)", "sub('liquidity', advDays=0)"),
    ("the smallest order is above zero", "sub('minOrder', newInr=0.01)", "sub('minOrder', newInr=0.0)"),
    ("the multiplier is above zero", "sub('drawdown', multiplier=0.01)", "sub('drawdown', multiplier=0.0)"),
]
rows += [law("support", f"Account settings at their edge: {t}", f"return bad(**{ok}), bad(**{no})\n".replace("return ", "return [").replace("\n", "], [False, True]"), "medium", 1) for t, ok, no in SETTINGS]
LEVELS = "dict(drawdown=dict(kind='steps', levels=[dict(drawdownPct=d, maxInvestedPct=i) for d, i in {}], reRiskAfterWeeks=2, rungsPerWeek=1, restartFrom=None))"
rows += [law("support", f"A ladder's settings at their edge: {t}", f"return [bad(**{LEVELS.format(ok)}), bad(**{LEVELS.format(no)})], [False, True]", "medium", 1) for t, ok, no in (
    ("six rungs are the most", "[(0.1 * k, 0.6 - 0.1 * k if k < 6 else 0) for k in range(1, 7)]", "[(0.1 * k, 0.8 - 0.1 * k if k < 7 else 0) for k in range(1, 8)]"),
    ("a single rung is enough, none is not", "[(0.2, 0)]", "[]"),
    ("rungs a hair apart are two rungs, equal ones are refused", "[(0.1, 0.5), (0.100001, 0)]", "[(0.1, 0.5), (0.1, 0)]"),
    ("each rung invests less than the one before", "[(0.1, 0.5), (0.2, 0.499), (0.3, 0)]", "[(0.1, 0.5), (0.2, 0.5), (0.3, 0)]"),
    ("the last rung, and only the last, is flat", "[(0.1, 0.5), (0.2, 0)]", "[(0.1, 0.5), (0.2, 0.1)]"),
)]
table("S8-RSK", 1, "risk", "risk", EDGE, rows)
