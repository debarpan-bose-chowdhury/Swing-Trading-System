"""One strategy's day from targets to orders, the score blocks and the momentum strategy's sizing, as rules for any prices and holdings."""
# ruff: noqa: E501 - a row is one rule and its example

from functools import partial

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_006.parts import MOM
from tests.campaign.suite_006.session import DAYPART
from tests.campaign.suite_007.law import HOLD, law

ONE = DAYPART + HOLD + '''
def world(g):
    """New prices, a portfolio value, holdings and target weights that add up to at most one."""
    for t in CLOSE: CLOSE[t] = round(g.uniform(5, 3000), 2)
    nav = g.uniform(1e5, 1e7); w = [g.random() for _ in CLOSE]; s = sum(w) / g.uniform(0.3, 1)
    return nav, {t: g.randint(1, int(nav / CLOSE[t] / 3) + 1) for t in CLOSE if g.random() < 0.5}, {t: x / s for t, x in zip(CLOSE, w)}
def aim(w): return [T(t, x, stop=CLOSE[t] * 0.9) for t, x in w.items()]
def said(d): return sorted(orders(d))
def end(h, d):
    q = dict(h)
    for o in d.orders: q[o.ticker] = q.get(o.ticker, 0) + (o.qty if o.side == "BUY" else -o.qty)
    return q
def no(f, *a, **k): return refused(f, *a, kind=StrategyCheckFailed, **k)
'''
table("S7-DAY", 1, "strategy_sdk", "strategy_sdk", ONE, [
    law("market", "After the orders every target is met to less than a share", "nav, h, w = world(g); q = end(h, go(*aim(w), held=h, nav=nav)); return all(abs(w[t] * nav - q.get(t, 0) * CLOSE[t]) < CLOSE[t] * 1.0001 for t in w)"),
    law("security", "Bought shares never pass their target", "nav, h, w = world(g); d = go(*aim(w), held=h, nav=nav); q = end(h, d); return all(q[o.ticker] * CLOSE[o.ticker] <= w[o.ticker] * nav * (1 + 1e-6) for o in d.orders if o.side == 'BUY')"),
    law("market", "Once the targets are met, the same targets trade nothing", "nav, h, w = world(g); q = end(h, go(*aim(w), held=h, nav=nav)); return said(go(*aim(w), held={t: n for t, n in q.items() if n}, nav=nav, cash='met')) == []"),
    law("security", "No sale is ever more than is held", "nav, h, w = world(g); return all(o.qty <= h.get(o.ticker, 0) for o in go(*aim(w), held=h, nav=nav).orders if o.side == 'SELL')"),
    law("architect", "The order the targets are listed in changes no order but their place", "nav, h, w = world(g); a = aim(w); b = a[:]; g.shuffle(b); return said(go(*a, held=h, nav=nav)) == said(go(*b, held=h, nav=nav))"),
    law("market", "Sales come before buys, and each by its priority", "nav, h, w = world(g); a = [T(t, x, stop=CLOSE[t] * 0.9, p=g.randint(0, 5)) for t, x in w.items()]; o = go(*a, held=h, nav=nav).orders; k = [(x.side == 'BUY', x.priority) for x in o]; return k == sorted(k)"),
    law("economist", "Money and prices all times two give the same orders", "nav, h, w = world(g); a = said(go(*aim(w), held=h, nav=nav))\nfor t in CLOSE: CLOSE[t] *= 2\nreturn said(go(*aim(w), held=h, nav=nav * 2)) == a"),
    law("market", "A holding without a target is left alone", "nav, h, w = world(g); t = g.choice(list(CLOSE)); h[t] = 5; del w[t]; return not [o for o in go(*aim(w), held=h, nav=nav).orders if o.ticker == t]"),
    law("market", "A target in shares is met exactly", "nav, h, w = world(g); n = {t: int(x * nav / CLOSE[t]) for t, x in w.items()}; q = end(h, go(*[T(t, n=x, stop=CLOSE[t] * 0.9) for t, x in n.items()], held=h, nav=nav, cash='met')); return all(q.get(t, 0) == x for t, x in n.items())"),
    law("market", "A wider band never trades more stocks", "nav, h, w = world(g); b = g.uniform(0, 0.1); f = lambda x: {o.ticker for o in go(*aim(w), held=h, nav=nav, band=NoTradeBand(absolute_pct=x), cash='met').orders}; return f(b + 0.05) <= f(b)"),
    law("market", "The band holds back small changes only, and never a new stock", "nav, h, w = world(g); b = g.uniform(0, 0.2); d = {o.ticker for o in go(*aim(w), held=h, nav=nav, band=NoTradeBand(absolute_pct=b), cash='met').orders}; e = {o.ticker for o in go(*aim(w), held=h, nav=nav, cash='met').orders}; return all(t in h and abs(w[t] - h[t] * CLOSE[t] / nav) <= b + 1e-9 for t in e - d)"),
    law("market", "A stock on its way out is sold as its exit says, whatever its target asks", "nav, h, w = world(g); t = g.choice(list(CLOSE)); h[t] = g.randint(1, 50); w[t] = max(w[t], h[t] * CLOSE[t] / nav); s = sum(w.values()); w = {k: v / max(1, s) for k, v in w.items()}\nif w[t] * nav < h[t] * CLOSE[t]: return True\nd = go(*aim(w), held=h, nav=nav, exits=ExitPlan({t: Exit('STOP')})); return [x for x in orders(d) if x[0] == t] == [[t, 'SELL', h[t]]]"),
    law("security", "Weights above the whole portfolio are refused", "nav, h, w = world(g); s = sum(w.values()); w = {t: min(1.0, x / s * g.uniform(1.01, 1.5)) for t, x in w.items()}; return sum(w.values()) <= 1.000001 or no(go, *aim(w), held=h, nav=nav)"),
    law("security", "A buy without a stop below the price is refused", "nav, h, w = world(g); t = g.choice(list(CLOSE)); return no(go, T(t, 0.5, stop=g.choice([None, 0.0, -1.0, CLOSE[t], CLOSE[t] * 1.1, float('nan')])), held={}, nav=nav)"),
])

SCORE = HOLD + '''
import numpy as np
import pandas as pd
from strategy_sdk.core import scores as Z
def table_(g, n=60, k=6):
    r = np.random.default_rng(g.randint(0, 10**9)); return pd.DataFrame(50 * np.exp(r.normal(0.0005, 0.02, (n, k)).cumsum(axis=0)), index=[d.date().isoformat() for d in pd.bdate_range("2026-01-01", periods=n)], columns=list("ABCDEF")[:k])
ALL = {"momentum": lambda p, n: Z.momentum(p, n, 2), "volatility": Z.volatility, "moving_average": Z.moving_average, "drawdown": Z.drawdown, "hit_rate": Z.hit_rate}
def L(s): return s.to_dict()
'''
few = partial(law, n=60)
table("S7-SCO", 1, "strategy_sdk", "strategy_sdk", SCORE, [
    few("data", "Days before the window change no score", "p, n = table_(g), g.randint(2, 40); q = p.copy(); q.iloc[:60 - n - 3] *= 9; return all(near(L(f(p, n)), L(f(q, n))) for f in ALL.values())"),
    few("economist", "A stock's price level changes no score but its average", "p, n = table_(g), g.randint(2, 40); k = [g.choice([0.1, 1, 8, 100]) for _ in p]; return all(near(L(f(p * k, n)), L(f(p, n) * (k if m == 'moving_average' else 1))) for m, f in ALL.items())"),
    few("architect", "A stock is scored alike alone or among others, in any order", "p, n = table_(g), g.randint(2, 40); c = list(p); g.shuffle(c); t = g.choice(c); return all(near(L(f(p, n)), L(f(p[c], n))) and near(f(p, n)[t], f(p[[t]], n)[t]) for f in ALL.values())"),
    few("data", "A missing price takes away that stock's score only", "p, n = table_(g), g.randint(5, 40); t = g.choice(list(p)); q = p.copy(); q.loc[q.index[-3], t] = np.nan; return all(near(L(f(q, n).drop(t)), L(f(p, n).drop(t))) for f in ALL.values()) and all(np.isnan(ALL[m](q, n)[t]) for m in ALL)"),
    few("data", "Fewer days than the window gives no score, not one of a shorter window", "n = g.randint(5, 40); p = table_(g, n - 1); return all(f(p, n).isna().all() for f in ALL.values())"),
    few("market", "Skipping days is the momentum of so many days ago", "p, n, k = table_(g), g.randint(2, 30), g.randint(1, 20); return L(Z.momentum(p, n, k)), L(Z.momentum(p[:-k], n))"),
    few("economist", "The momentum of two spells after each other is that of the whole", "p, a, b = table_(g), g.randint(1, 25), g.randint(1, 25); return L((1 + Z.momentum(p, b)) * (1 + Z.momentum(p, a, b)) - 1), L(Z.momentum(p, a + b))"),
    few("economist", "Steady growth has no volatility and only days of gain", "x = g.uniform(0.0005, 0.02); p = pd.DataFrame({'A': 100 * (1 + x) ** np.arange(60)}); return [Z.volatility(p, 30)['A'], Z.hit_rate(p, 30)['A'], Z.drawdown(p, 30)['A']], [0.0, 1.0, 0.0]"),
    few("economist", "An average lies between the lowest and the highest price of its days", "p, n = table_(g), g.randint(1, 50); m = Z.moving_average(p, n); return bool((m >= p[-n:].min() - 1e-9).all() and (m <= p[-n:].max() + 1e-9).all())"),
    few("economist", "No stock is above its high, and a longer look never finds a smaller fall", "p, n = table_(g), g.randint(2, 30); a, b = Z.drawdown(p, n), Z.drawdown(p, n + g.randint(1, 20)); return bool((a <= 0).all() and (b <= a + 1e-12).all())"),
    few("market", "Above a level is the same as a distance above nought", "p, n = table_(g), g.randint(2, 40); m = Z.moving_average(p, n); m.iloc[0] = np.nan; return L(Z.above(p, m)), {t: bool(v > 0) for t, v in Z.distance(p, m).items()}"),
    few("market", "A higher hurdle never lets more stocks over", "p = table_(g); m, b = Z.moving_average(p, 20), g.uniform(0, 0.05); return not (Z.above(p, m, b + 0.02) & ~Z.above(p, m, b)).any()"),
    few("data", "Only real numbers are left as scores, each as it was", "v = {t: g.choice([g.uniform(-1, 1), float('nan'), float('inf'), None]) for t in 'ABCDEF'}; return L(Z.finite(pd.Series(v, dtype=object))), {t: x for t, x in v.items() if x is not None and abs(x) < 9}"),
    few("market", "A stock that never moved has no score per risk, not an endless one", "p = table_(g); p['A'] = 100.0; s = Z.per_risk(Z.momentum(p, 20), Z.volatility(p, 20)); return bool(np.isnan(s['A'])) and bool(np.isfinite(s.drop('A')).all())"),
])

SIZE = HOLD + MOM + '''
def many(g, k=3): return g.sample(["AAA", "BBB", "CCC"], g.randint(1, k))
def holdings(g): return [held(t, value=100.0 * g.randint(10, 3000), stop=round(g.uniform(70, 99), 2)) for t in many(g)]
def worth(h): return sum(x["value"] for x in h)
'''
table("S7-MOM", 1, "examples", "strategy_sdk", SIZE, [
    law("security", "The targets together never pass the cap nor a group's share", "s, c = g.uniform(0.05, 1), g.uniform(0.05, 1); x = B.size_targets(ctx(), P, {'large': pick(*many(g))}, {'large': s}, c, 1e6); return sum(t['n'] for t in x) <= min(s, c) * 1e6 + 1"),
    law("market", "A target is never above what the risk share allows at the narrowest stop", "x = B.size_targets(ctx(), P, {'large': pick(*many(g))}, {'large': 1.0}, 1.0, 1e6); return all(t['n'] <= 1e6 * P.risk_per_position / P.clamp['large'][0] + 1 for t in x)"),
    law("economist", "Twice the capital is twice each target", "s = g.uniform(0.05, 1); k = pick(*many(g)); f = lambda b: [t['n'] for t in B.size_targets(ctx(lim(cash=b, base=b)), P, {'large': k}, {'large': s}, 1.0, b)]; return f(2e6), [2 * n for n in f(1e6)]"),
    law("security", "After the cut to the cap no more is held than it allows, to a share", "h, c = holdings(g), g.uniform(0, 0.5); q = cut(ctx(), h, c); left = worth(h) - 100 * sum(sum(v) for v in q.values()); return left <= c * 1e6 + 100"),
    law("market", "Below the cap nothing is cut, and never more than is held", "h = holdings(g); c = g.uniform(0, 0.5); q = cut(ctx(), h, c); n = {x['ticker']: x['qty'] for x in h}; return all(sum(v) <= n[t] for t, v in q.items()) and (bool(q) or worth(h) <= c * 1e6 + 100)"),
    law("security", "Buys and their charges never pass the cash", "c, f = g.uniform(0, 3e5), g.choice([0.0, 0.01]); out = buy(ctx(lim(cash=c), charge=f), [tg(t, g.uniform(1000, 2e5)) for t in many(g)])[0]; return sum(q for _, q, _ in out) * 100 * (1 + f) <= c + 1e-6"),
    law("security", "Buys never put more at risk than the room for it", "r = g.uniform(0, 3e4); out = buy(ctx(lim(heat=r)), [tg(t, g.uniform(1000, 2e5)) for t in many(g)])[0]; return sum(q for _, q, _ in out) * 100 * 0.08 <= r + 1e-6"),
    law("architect", "Every target is bought or told why not", "t = many(g); out, no = buy(ctx(lim(cash=g.uniform(0, 3e5))), [tg(x, g.uniform(50, 2e5)) for x in t]); return sorted([x[0] for x in out] + [x[0] for x in no]) == sorted(t)"),
])
