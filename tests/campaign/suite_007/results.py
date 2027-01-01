"""The evaluator as rules: the figures of a run, the tax on it and the verdict, for any returns, trades and dates."""
# ruff: noqa: E501 - a row is one rule and its example

from functools import partial

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law

FIGURES = HOLD + '''
import json, math
from datetime import date, timedelta
from pathlib import Path
import numpy as np
import pandas as pd
from evaluator.core import metrics as M, stats as S
def days(n, start="2021-03-01"): return [d.date().isoformat() for d in pd.bdate_range(start, periods=n)]
def R(g, n=None, sd=0.02, mean=0.0005):
    n = n or g.randint(5, 300); return pd.Series(np.random.default_rng(g.randint(0, 10**9)).normal(mean, sd, n), index=days(n))
def NAV(g, n=None, **k): r = R(g, n, **k); r.iloc[0] = 0.0; return (1 + r).cumprod() * g.uniform(1e4, 1e7)
def but(d, *k): return {a: v for a, v in d.items() if a not in k}
def trades(g, n=None):
    """Closed trades: the fills and their pieces."""
    n = n or g.randint(1, 30); rows = [(g.randint(1, 100), g.uniform(10, 900), g.uniform(10, 900), g.uniform(0, 50)) for _ in range(n)]
    p = pd.DataFrame([dict(ticker=f"T{i}", qty=q, buy_price=b, sell_price=s, pnl=q * (s - b) - c) for i, (q, b, s, c) in enumerate(rows)])
    f = pd.DataFrame([dict(ticker=f"T{i}", side=side, qty=q, price=x, charges=c / 2) for i, (q, b, s, c) in enumerate(rows) for side, x in (("BUY", b), ("SELL", s))])
    return f, p
'''
few = partial(law, n=50)
table("S7-FIG", 1, "evaluator", "evaluator", FIGURES, [
    few("economist", "The growth of two spells after each other is the growth of the whole", "r = R(g); k = g.randint(1, len(r) - 1); return (1 + S.compound(r[:k])) * (1 + S.compound(r[k:])) - 1, S.compound(r), 1e-5"),
    few("architect", "The order of the days changes neither the return, the risk nor the Sharpe ratio", "r = R(g); q = pd.Series(r.sample(frac=1, random_state=1).to_numpy(), index=r.index); k = ('totalReturn', 'cagr', 'volatility', 'sharpe', 'sortino', 'cvar95'); a, b = S.perf(r, 0.05), S.perf(q, 0.05); return [a[x] for x in k], [b[x] for x in k]"),
    few("economist", "The largest fall is the one found by trying every pair of days", "r = R(g, 60); c = [1.0, *(1 + r).cumprod()]; return S.perf(r, 0.0)['maxDrawdown'], min(c[j] / c[i] - 1 for i in range(len(c)) for j in range(i, len(c)))"),
    few("economist", "Without a losing day there is no fall, and no time under water", "r = R(g).abs(); p = S.perf(r, 0.0); return [p['maxDrawdown'], p['drawdownDurationDays'], p['ulcerIndex'], p['calmar']], [0.0, 0, 0.0, None]"),
    few("economist", "Yearly growth over the days of the run gives the whole return back", "r = R(g, g.randint(100, 300)); p = S.perf(r, 0.0); return (1 + p['cagr']) ** (len(r) / 252) - 1, p['totalReturn'], 1e-5"),
    few("economist", "Twice the bet is twice the volatility and the same Sharpe ratio", "r = R(g); a, b = S.perf(r, 0.0), S.perf(r * 2, 0.0); return abs(b['volatility'] - 2 * a['volatility']) < 3e-6 and near(a['sharpe'], b['sharpe'])"),
    few("economist", "The Sharpe ratio has the sign of the mean above the riskless rate", "r, f = R(g), g.uniform(0, 0.1); return (S.perf(r, f)['sharpe'] > 0) == (r.mean() > f / 252)"),
    few("economist", "A higher riskless rate never makes a run look better", "r, f = R(g), g.uniform(0, 0.1); a, b = S.perf(r, f), S.perf(r, f + 0.02); return b['sharpe'] < a['sharpe'] and b['sortino'] <= a['sortino']"),
    few("data", "Days without a return change nothing", "r = R(g); q = r.copy(); i = g.sample(range(len(r)), 3)\nq.iloc[i] = np.nan; return S.perf(q, 0.05), S.perf(r.drop(index=r.index[i]), 0.05)"),
    few("economist", "The mean of the worst days is no better than the mean of all, nor worse than the worst", "r = R(g); return r.min() - 1e-6 <= S.perf(r, 0.0)['cvar95'] <= r.mean() + 1e-6"),
    few("economist", "Against itself a run has beta one, no alpha and captures everything", "r = R(g); return S.versus(r, r, g.uniform(0, 0.1)), dict(beta=1.0, alphaAnnual=0.0, upCapture=1.0, downCapture=1.0)"),
    few("economist", "So many times the market is that beta and no alpha", "r, k = R(g), g.uniform(-2, 3); return S.versus(r * k, r, 0.0), dict(beta=k, alphaAnnual=0.0, upCapture=k, downCapture=k)"),
    few("economist", "A steady gain each day on top of the market is all alpha", "r, x = R(g), g.uniform(-0.001, 0.001); v = S.versus(r + x, r, 0.0); return [v['beta'], v['alphaAnnual']], [1.0, x * 252]"),
    few("economist", "Money put in once and taken out once grows by its plain yearly rate", "n, a, b = g.randint(30, 2000), g.uniform(1, 1e6), g.uniform(0.5, 2); return S.xirr([('2021-01-01', -a), ((date(2021, 1, 1) + timedelta(days=n)).isoformat(), a * b)]), b ** (365 / n) - 1"),
    few("economist", "The rate does not depend on the size of the money nor on the calendar", "f = [((date(2021, 1, 1) + timedelta(days=i * 90)).isoformat(), -g.uniform(1, 9)) for i in range(5)] + [('2023-01-01', g.uniform(30, 60))]; s = [((date.fromisoformat(d) + timedelta(days=77)).isoformat(), v * 1000) for d, v in f]; return S.xirr(f), S.xirr(s)"),
    few("economist", "At the rate found, what went in is worth what came out", "f = [((date(2021, 1, 1) + timedelta(days=i * 90)).isoformat(), -g.uniform(1, 9)) for i in range(5)] + [('2023-01-01', g.uniform(10, 60))]; r = S.xirr(f); return abs(sum(v / (1 + r) ** ((date.fromisoformat(d) - date(2021, 1, 1)).days / 365) for d, v in f)) < 1e-6"),
    few("data", "Time under water is the longest wait from a peak to its return", "c = NAV(g, 60); d = [date.fromisoformat(x) for x in c.index]; best = 0\nfor i in range(len(c)):\n    if i + 1 == len(c) or c.iloc[i] < c.iloc[:i + 1].max() or c.iloc[i + 1] >= c.iloc[i]: continue\n    j = next((j for j in range(i + 1, len(c)) if c.iloc[j] >= c.iloc[i]), len(c) - 1); best = max(best, (d[j] - d[i]).days)\nreturn S.drawdown_days(c), best"),
    few("economist", "No figure depends on the size of the money", "c, b = NAV(g), NAV(g); b = pd.Series(b.to_numpy()[:len(c)], index=c.index[:len(b)]); f = lambda x: M.metrics(x, b, 0.05, None); return f(c), f(c * 8)", ),
    few("data", "Dates as text or as times, and in any order, give the same figures", "c = NAV(g); d = pd.Series(c.to_numpy(), index=pd.to_datetime(c.index)); w = c.sample(frac=1, random_state=2); f = lambda x: M.metrics(x, None, 0.05, None); return f(c) == f(d) == f(w)"),
    few("economist", "The longest time under water is never shorter than that of the deepest fall", "m = M.metrics(NAV(g), None, 0.0, None); return m['timeUnderWaterDays'] >= m['maxDrawdownDays'] >= 0"),
    few("economist", "The years one after another make the whole return", "c = NAV(g, 600); p = 1.0\nfor v in M.per_year(c).values(): p *= 1 + v\nreturn abs(p - c.iloc[-1] / c.iloc[0]) < 1e-5 * p"),
    few("economist", "A run that is the market has no excess, no error against it and beta one", "c = NAV(g, g.randint(20, 300)); m = M.metrics(c, c * 3, 0.05, None); return [m[k] for k in ('excessCagr', 'beta', 'alpha', 'trackingError', 'informationRatio')], [0.0, 1.0, 0.0, 0.0, None]"),
    few("data", "Days the market index lacks leave the run's own figures alone", "c = NAV(g, 200); b = NAV(g, 200); a, z = M.metrics(c, b, 0.05, None), M.metrics(c, b.drop(index=g.sample(list(b.index), 9)), 0.05, None); return but(a, *M.VS_BENCH_KEYS), but(z, *M.VS_BENCH_KEYS)"),
    few("economist", "Wins and losses weighed by how often they come are the mean trade", "f, p = trades(g); m = M.metrics(NAV(g), None, 0.0, f, pieces=p); w = m['winRate']; return w * (m['avgWin'] or 0) + (1 - w) * (m['avgLoss'] or 0), m['expectancy'], 1e-4"),
    few("architect", "The order of the trades changes no figure", "c = NAV(g); f, p = trades(g); a = M.metrics(c, None, 0.0, f, pieces=p); return a, M.metrics(c, None, 0.0, f.sample(frac=1, random_state=3), pieces=p.sample(frac=1, random_state=4))"),
    few("economist", "A profit factor above one is a gain over all trades, and below it a loss", "f, p = trades(g, 12); m = M.metrics(NAV(g), None, 0.0, f, pieces=p); return m['profitFactor'] is None or (m['profitFactor'] > 1) == (p.pnl.sum() > 0)"),
    few("architect", "Every day is in one financial year and one calendar year, and in the whole", "r = R(g, 300); w = S.periods(pd.DataFrame({'actual': r})); n = lambda k: sum(len(v) for a, v in w.items() if a.startswith(k)); return [n('fy:'), n('cy:'), len(w['inception']), len(w['trailing252'])], [300, 300, 300, 252]"),
    few("economist", "The returns of the market's moods together make the whole return", "r = R(g); d = pd.DataFrame({'actual': r, 'regime': [g.choice(['BULL', 'BEAR', 'FLAT']) for _ in r]}); x = S.regime_stats(d, 0.0)['byRegime']; p = 1.0\nfor v in x.values(): p *= 1 + v['return']\nreturn abs(p - 1 - S.compound(r)) < 1e-4 and sum(v['days'] for v in x.values()) == len(r)"),
])

TAX = FIGURES + '''
from evaluator.core import tax as X, verdict as V
RATES = json.loads((Path(sys.path[0]) / "evaluator" / "config.json").read_text(encoding="utf-8"))["tax"]["schedule"]
def is_long(a, b): return date.fromisoformat(b) > year_on(date.fromisoformat(a))
def year_on(d): return d.replace(year=d.year + 1) if (d.month, d.day) != (2, 29) else d.replace(year=d.year + 1, day=28)
def sold(g, n=None, years=4, gain=None, long=None):
    """Closed lots: when they were sold, what they gained and whether they were held for long."""
    rows = []
    for i in range(n or g.randint(1, 25)):
        s = date(2022, 4, 1) + timedelta(days=g.randint(0, 365 * years - 2)); lg = g.random() < 0.5 if long is None else long; p = g.uniform(-3e5, 5e5)
        rows.append(dict(ticker=f"T{i}", buy_date=(s - timedelta(days=g.randint(400, 900) if lg else g.randint(1, 300))).isoformat(), sell_date=s.isoformat(), qty=g.randint(1, 500), pnl=abs(p) if gain else -abs(p) if gain is False else p, long=lg, buy_price=g.uniform(10, 900), sell_price=g.uniform(10, 900)))
    return pd.DataFrame(rows)
def due(p, **k): return {y: r["taxInr"] for y, r in X.assess(p, RATES, **k).items()}
def paisa(a, b, t=0.06): return a.keys() == b.keys() and all(abs(a[k] - b[k]) <= t for k in a) if isinstance(a, dict) else abs(a - b) <= t
def both(*p): return pd.concat(p, ignore_index=True)
'''
table("S7-TAX", 1, "evaluator", "evaluator", TAX, [
    few("architect", "The order of the sales does not change the tax", "p = sold(g); return paisa(due(p), due(p.sample(frac=1, random_state=1)))"),
    few("economist", "Each financial year is taxed on its own", "p = sold(g); a = due(p); return all(paisa(due(p[[X.fy(d) == y for d in p.sell_date]])[y], v) for y, v in a.items())"),
    few("economist", "A lot sold in two halves on one day pays the tax of the whole", "p = sold(g); h = p.assign(pnl=p.pnl / 2, qty=p.qty / 2); return paisa(due(p), due(both(h, h))) and paisa(due(p, stt_pct=0.001), due(both(h, h), stt_pct=0.001))"),
    few("economist", "No tax is ever negative, and a year of losses pays none", "return all(v >= 0 for v in due(sold(g)).values()) and not any(due(sold(g, gain=False)).values())"),
    few("economist", "One more gain never lowers the tax of any year", "p, q = sold(g), sold(g, 1, gain=True); a, b = due(p), due(both(p, q)); return all(b[y] >= v - 0.06 for y, v in a.items())"),
    few("economist", "One more loss never raises the tax of any year", "p, q = sold(g), sold(g, 1, gain=False); a, b = due(p), due(both(p, q)); return all(b[y] <= v + 0.06 for y, v in a.items())"),
    few("economist", "A long-term loss saves no tax on short-term gains", "p, q = sold(g, long=False), sold(g, long=True, gain=False); a, b = due(p), due(both(p, q)); return all(abs(b[y] - v) <= 0.06 for y, v in a.items())"),
    few("economist", "A short-term loss saves tax on long-term gains only as far as it goes", "y = '2025-06-02'; G, L = g.uniform(2e5, 9e5), g.uniform(0, 9e5); m = lambda v, lg: dict(ticker='A', buy_date='2024-01-01', sell_date=y, qty=1, pnl=v, long=lg); a = due(pd.DataFrame([m(G, True), m(-L, False)])); return paisa(a, due(pd.DataFrame([m(max(G - L, 0.0), True)])))"),
    few("economist", "Long-term gains up to the year's exemption pay nothing, and only what is above it after", "r = X.row_at(RATES, '2026-03-31'); e, x = r['ltcgExemptionInr'], g.uniform(0, 5e5); m = lambda v: due(pd.DataFrame([dict(ticker='A', buy_date='2023-01-01', sell_date='2025-06-02', qty=1, pnl=v, long=True)]))['2025-26']; return m(e * g.random()) == 0 and paisa(m(e + x), x * r['ltcgPct'] * (1 + r['cessPct']))"),
    few("economist", "Short-term gains without losses pay the rate of the day they were sold", "p = sold(g, gain=True, long=False); want = {}\nfor d, v in zip(p.sell_date, p.pnl): want[X.fy(d)] = want.get(X.fy(d), 0) + v * X.row_at(RATES, d)['stcgPct']\nreturn paisa(due(p), {y: v * (1 + X.row_at(RATES, f'{int(y[:4]) + 1}-03-31')['cessPct']) for y, v in want.items()})"),
    few("economist", "The transaction tax is added back: the taxed gain is never below the net one", "p = sold(g); a = X.gains(p, 0.001); return bool((a >= p.pnl).all()) and near(float((a - p.pnl).sum()), float((0.001 * p.qty * (p.buy_price + p.sell_price)).sum()), 1e-5)"),
    few("data", "A financial year starts on 1 April and ends on 31 March", "y = g.randint(2000, 2098); return [X.fy(f'{y}-03-31'), X.fy(f'{y}-04-01'), X.fy(f'{y + 1}-03-31')], [f'{y - 1}-{y % 100:02d}', f'{y}-{(y + 1) % 100:02d}', f'{y}-{(y + 1) % 100:02d}']"),
    few("economist", "After tax a run is never worth more, and ends lower by exactly the tax", "c = NAV(g, 700); p = sold(g, years=2); p = p[(p.sell_date >= c.index[0]) & (p.sell_date <= c.index[-1])]; t = X.assess(p, RATES); a = X.post_tax_curve(pd.DataFrame({'date': c.index, 'nav': c.to_numpy()}), t); return bool((a <= c + 1e-6).all()) and paisa(float(c.iloc[-1] - a.iloc[-1]), sum(r['taxInr'] for r in t.values()))"),
    few("market", "No tax is taken before the year it belongs to is over", "c = NAV(g, 700); t = {'2021-22': {'taxInr': 1000.0}}; a = X.post_tax_curve(pd.DataFrame({'date': c.index, 'nav': c.to_numpy()}), t); d = (c - a).round(4); last = max(x for x in c.index if x <= '2022-03-31'); return d[d.index < last].eq(0).all() and d[d.index >= last].eq(1000.0).all()"),
    few("economist", "Money in the index starts at the capital and follows the index until it is sold", "c = NAV(g); h = X.buy_and_hold_after_tax(c, c.index[0], c.index[-1], RATES, capital=5e5, is_long=is_long); return near(h.iloc[:-1].tolist(), (c * 5e5 / c.iloc[0]).iloc[:-1].tolist()) and h.iloc[-1] <= c.iloc[-1] * 5e5 / c.iloc[0] + 1e-6"),
    few("economist", "The index's own level does not change what its holder has", "c = NAV(g); f = lambda x: X.buy_and_hold_after_tax(x, c.index[0], c.index[-1], RATES, capital=5e5, is_long=is_long).tolist(); return f(c), f(c * 16)"),
    few("economist", "An index that fell leaves no tax", "c = NAV(g); c.iloc[-1] = c.iloc[0] * g.uniform(0.3, 1.0); h = X.buy_and_hold_after_tax(c, c.index[0], c.index[-1], RATES, capital=1e7, is_long=is_long); return h.iloc[-1], c.iloc[-1] * 1e7 / c.iloc[0]"),
    few("architect", "The live estimate and the backtest take the same tax from the same trades", "p = sold(g); j = pd.DataFrame(dict(trade_id=p.ticker, ticker=p.ticker, entry_date=p.buy_date, exit_date=p.sell_date, qty=p.qty, entry_price=p.buy_price, exit_price=p.sell_price, net_pl=p.pnl, source='FILLS')); p['long'] = [is_long(a, b) for a, b in zip(p.buy_date, p.sell_date)]; e = X.estimate(j, RATES, pd.DataFrame({'date': ['2025-06-02'], 'nav': [1e6]}), [], '2026-03-31', stt_pct=0.001, is_long=is_long, anniversary=year_on); return {y: r['estimatedTaxInr'] for y, r in e.items() if r['estimatedTaxInr']}, {y: v for y, v in due(p, stt_pct=0.001).items() if v}"),
    few("support", "A trade whose first day is not known is named, never taxed", "p = sold(g, 6, gain=True); u = g.sample(list(p.ticker), 2); j = pd.DataFrame(dict(trade_id=p.ticker, ticker=p.ticker, entry_date=p.buy_date.where(~p.ticker.isin(u), 'UNKNOWN'), exit_date=p.sell_date, qty=p.qty, entry_price=p.buy_price, exit_price=p.sell_price, net_pl=p.pnl, source='FILLS')); f = lambda x: X.estimate(x, RATES, pd.DataFrame({'date': ['2025-06-02'], 'nav': [1e6]}), [], '2026-03-31', stt_pct=0.0, is_long=is_long, anniversary=year_on); a, b = f(j), f(j[~j.trade_id.isin(u)]); return a['2025-26']['excludedUnknownEntryDate'] == sorted(u) and {y: r['estimatedTaxInr'] for y, r in a.items()} == {y: r['estimatedTaxInr'] for y, r in b.items()}"),
])
slow = partial(law, n=10)  # each example taxes some years of windows
VERDICT = TAX + '''
def run(g, n=1400): return NAV(g, n, sd=0.01), NAV(g, n, sd=0.01)
def win(a, b, **k): return V.windows(a, b, RATES, is_long=is_long, **k)
'''
table("S7-VER", 1, "evaluator", "evaluator", VERDICT, [
    slow("economist", "A window is won exactly when the run beat the taxed index", "w = win(*run(g)); return len(w) > 0 and [bool(x) for x in w.won] == [e > 0 for e in w.excess] and near((w.cagr - w.benchCagr).tolist(), w.excess.tolist(), 3e-6)"),
    slow("market", "Later days change no window that was already over", "a, b = run(g); w, k = win(a, b), win(a[:1000], b[:1000]); return k.to_dict('records'), w[:len(k)].to_dict('records')"),
    slow("economist", "The index's own level changes no window", "a, b = run(g); return win(a, b).to_dict('records'), win(a, b * 8).to_dict('records')"),
    slow("data", "Every window is as long as asked and starts a step after the one before", "a, b = run(g); y = g.choice([1, 2, 3]); w = win(a, b, years=y); return all(360 * y <= (date.fromisoformat(e) - date.fromisoformat(s)).days <= 366 * y for s, e in zip(w.start, w.end)) and all(355 <= (date.fromisoformat(q) - date.fromisoformat(p)).days <= 370 for p, q in zip(w.start, w.start[1:]))"),
    slow("economist", "An index held without tax beats or equals the same index after tax", "a, b = run(g); w = win(b, b); return all(e >= -1e-6 for e in w.excess)"),
    slow("support", "An index without one day in a window is refused, not read as no gain", "a, b = run(g); return refused(win, a, b[b.index < '2022-06-01'], years=1)"),
    law("architect", "A higher share asked for never turns a fail into a pass", "w = pd.DataFrame({'won': [g.random() < 0.6 for _ in range(g.randint(0, 9))]}); s, h = g.random(), g.choice([None, -0.1, 0.0, 0.1]); return V.verdict(w, h, s)['pass'] or not V.verdict(w, h, min(1.0, s + 0.1))['pass']"),
    law("security", "Without an opened holdout nothing passes, whatever the windows say", "w = pd.DataFrame({'won': [True] * g.randint(0, 9)}); v = V.verdict(w, None, g.random()); return not v['pass'] and v['holdout'] == 'not opened'"),
    law("economist", "An excess of nothing is no pass", "w = pd.DataFrame({'won': [True] * 5}); x = g.uniform(0.0001, 1); return [V.verdict(w, e, 0.5)['pass'] for e in (0.0, -x, x)], [False, False, True]"),
])
