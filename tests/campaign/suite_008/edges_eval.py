"""The evaluator at its edges: tax on the day a rate changes and the last day of a year, the exemption to the rupee, windows that just
fit, verdict limits met exactly, and plain second versions of the tax and of each figure."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import law
from tests.campaign.suite_007.results import FIGURES

EDGE = FIGURES + '''
import itertools, statistics
from fractions import Fraction as Fr
from evaluator.core import overfitting as O, tax as T, verdict as W
CFG = json.loads((Path(sys.path[0]) / "evaluator" / "config.json").read_text(encoding="utf-8"))
RATES = CFG["tax"]["schedule"]
_DAYS = days(400)
def days(n): return _DAYS[:n]
def X(v): return Fr(str(v))
def later(a, b):
    """Held more than twelve months, as the law counts them."""
    a, b = date.fromisoformat(a), date.fromisoformat(b); y = a.replace(year=a.year + 1, day=28) if (a.month, a.day) == (2, 29) else a.replace(year=a.year + 1); return b > y
def P(*rows): return pd.DataFrame([dict(ticker=f"T{i}", buy_date=b, sell_date=s, qty=1, pnl=float(p), long=later(b, s)) for i, (b, s, p) in enumerate(rows)])
def taxes(*rows): return {y: r["taxInr"] for y, r in T.assess(P(*rows), RATES).items()}
def tax(*rows): return sum(taxes(*rows).values())
def second(rows):
    """The tax of each year in exact fractions: short losses against long gains, one exemption for the lowest rate, the year end's cess."""
    out = {}
    at = lambda d: [r for r in RATES if r["from"] <= d][-1] if RATES[0]["from"] <= d else RATES[0]
    for y in {T.fy(s) for _, s, _ in rows}:
        mine = [(at(s), later(b, s), X(p)) for b, s, p in rows if T.fy(s) == y]; end = at(f"{int(y[:4]) + 1}-03-31")
        S_, L_ = sum(p for _, l, p in mine if not l), sum(p for _, l, p in mine if l)
        if S_ < 0 < L_: L_, S_ = max(L_ + S_, 0), 0
        S_ = max(S_, 0); due = Fr(0)
        for long, total, key in ((False, S_, "stcgPct"), (True, L_, "ltcgPct")):
            g = [(X(r[key]), p) for r, l, p in mine if l == long and p > 0]; whole = sum(p for _, p in g); free = Fr(end["ltcgExemptionInr"]) if long else 0
            if total <= 0 or not whole: continue
            for rate, p in sorted(g): p = p * total / whole; used = min(free, p); free -= used; due += rate * (p - used)
        out[y] = round(float(due * (1 + X(end["cessPct"]))), 2)
    return out
def span(first, last, years=3, step=1): return [(a.isoformat(), b.isoformat()) for a, b in W._spans(date.fromisoformat(first), date.fromisoformat(last), years, step)]
def won(k, n): return pd.DataFrame(dict(won=[i < k for i in range(n)]))
GATE = CFG["overfitting"]
'''
rows = [
    # the day a rate or a year turns
    law("economist", "The last day of March belongs to the old tax year, the first of April to the new one", "y = g.randint(2007, 2040); return [T.fy(f'{y}-03-31'), T.fy(f'{y}-04-01')], [f'{y - 1}-{y % 100:02d}', f'{y}-{(y + 1) % 100:02d}']", n=40),
    law("economist", "A gain on 22 July 2024 pays 15 percent, on the 23rd 20 percent, and both the year's cess", "return [tax(('2024-05-01', d, 100000)) for d in ('2024-07-22', '2024-07-23')], [15600.0, 20800.0]", n=1),
    law("economist", "A long gain on 22 July 2024 pays 10 percent, on the 23rd 12.5, above the year's one exemption of 1.25 lakh", "return [tax(('2020-05-01', d, 225000)) for d in ('2024-07-22', '2024-07-23')], [10400.0, 13000.0]", n=1),
    law("economist", "A long gain of the exemption to the rupee pays nothing, the next hundred rupees pay", "return [tax(('2020-05-01', '2025-06-02', p)) for p in (125000, 125100)], [0.0, 13.0]", n=1),
    law("economist", "The exemption of the year before July 2024 is one lakh to the rupee", "return [tax(('2020-05-01', '2023-06-02', p)) for p in (100000, 100100)], [0.0, 10.4]", n=1),
    law("economist", "A long gain of 31 March 2018 pays nothing, one of 2 April pays above a lakh", "return [tax(('2015-05-01', d, 200000)) for d in ('2018-03-31', '2018-04-02')], [0.0, 10400.0]", n=1),
    law("economist", "Sold on the day a year after buying pays the short rate, the next day the long one", "return [tax(('2025-05-02', d, 225000)) for d in ('2026-05-02', '2026-05-03')], [46800.0, 13000.0]", n=1),
    law("economist", "The year's one exemption goes to the gains of the lower rate first", "return tax(('2020-01-01', '2024-06-03', 125000), ('2020-01-01', '2024-08-01', 100000)), 13000.0", n=1),
    law("economist", "Two halves of a gain in two years each have their own exemption", "return [tax(('2020-01-01', '2026-03-31', 250000)), tax(('2020-01-01', '2026-03-31', 125000), ('2020-01-01', '2026-04-01', 125000))], [16250.0, 0.0]", n=1),
    law("economist", "A short loss that equals the long gain leaves no tax, a rupee more neither", "p = g.randint(130000, 900000); return [tax(('2020-01-01', '2025-06-02', p), ('2025-05-01', '2025-06-02', -q)) for q in (p, p + 1)], [0.0, 0.0]", n=60),
    law("economist", "A long loss lowers no short gain's tax", "p, q = g.randint(1, 10**6), g.randint(1, 10**6); return tax(('2025-05-01', '2025-06-02', p), ('2020-01-01', '2025-06-02', -q)), tax(('2025-05-01', '2025-06-02', p))", n=60),
    law("economist", "The tax of any year agrees with a plain second version, in exact fractions", "r = []\nfor _ in range(g.randint(1, 12)):\n    s = date(2016, 1, 1) + timedelta(days=g.randint(0, 3900)); b = s - timedelta(days=g.randint(1, 900)); r.append((b.isoformat(), s.isoformat(), g.randint(-300000, 400000)))\na, b = taxes(*r), second(r); return a.keys() == b.keys() and all(abs(a[y] - b[y]) <= 0.011 for y in a)", n=80),
    law("economist", "The same gain in two sales or in one pays the same tax", "a, b = g.randint(1, 10**5), g.randint(1, 10**5); l = g.choice(['2020-01-01', '2025-05-01']); return abs(tax((l, '2025-06-02', a), (l, '2025-06-02', b)) - tax((l, '2025-06-02', a + b))) <= 0.011", n=60),
    law("economist", "The order of the sales in the file changes no tax", "r = [(g.choice(['2020-01-01', '2024-05-01']), g.choice(['2024-06-03', '2024-08-01', '2024-12-02']), g.randint(-10**5, 3 * 10**5)) for _ in range(8)]; w = r[:]; g.shuffle(w); return tax(*r), tax(*w)", n=80),
    law("economist", "A year's tax comes off on its last day in the record, and off every day after", "nav = pd.DataFrame(dict(date=['2025-03-27', '2025-03-28', '2025-04-01', '2025-04-02'], nav=1000.0)); return T.post_tax_curve(nav, {'2024-25': {'taxInr': 100.0}}).tolist(), [1000.0, 900.0, 900.0, 900.0]", n=1),
    law("economist", "The tax of the year still running comes off on the last day", "nav = pd.DataFrame(dict(date=['2025-04-01', '2025-04-02'], nav=1000.0)); return T.post_tax_curve(nav, {'2025-26': {'taxInr': 100.0}}).tolist(), [1000.0, 900.0]", n=1),
    law("economist", "The index held and sold pays exactly the tax of the same gain", "k = g.uniform(1.0, 3.0); d = g.choice(['2024-07-01', '2025-06-02', '2025-06-03', '2026-02-02']); c = pd.Series([100.0, 100.0 * k], ['2024-06-02', d]); cap = 1e6; r = T.buy_and_hold_after_tax(c, '2024-06-02', d, RATES, capital=cap, is_long=later); return abs(r.iloc[-1] - (cap * k - tax(('2024-06-02', d, cap * (k - 1))))) < 0.02", n=60),
    # windows and the verdict
    law("economist", "Three years to the day make a window, a day less makes none", "return [span('2020-01-15', x) for x in ('2023-01-15', '2023-01-14')], [[('2020-01-15', '2023-01-15')], []]", n=1),
    law("economist", "Ten years give eight windows of three years, a day less gives seven", "return [len(span('2010-04-01', x)) for x in ('2020-04-01', '2020-03-31')], [8, 7]", n=1),
    law("economist", "A record that starts on 29 February has its windows on 28 February, and on the 29th in leap years", "return [a for a, _ in span('2020-02-29', '2028-02-29')], ['2020-02-29', '2021-02-28', '2022-02-28', '2023-02-28', '2024-02-29', '2025-02-28']", n=1),
    law("economist", "The windows are counted as a plain count does, for any length", "a = date(2008, 1, 1) + timedelta(days=g.randint(0, 2000)); b = a + timedelta(days=g.randint(0, 6000)); y, s = g.randint(1, 5), g.randint(1, 3); k = 0\nwhile date(a.year + k * s + y, a.month, min(a.day, 28)) <= b - timedelta(days=a.day - min(a.day, 28)): k += 1\nreturn a.day > 28 or len(span(a.isoformat(), b.isoformat(), y, s)) == k"),
    law("economist", "Exactly the share of windows that must be won is a pass, one window less is not", "k, n = g.choice([(3, 5), (6, 10), (9, 15), (12, 20)]); f = lambda k: W.verdict(won(k, n), 0.01, 0.6)['windows']; return [f(k), f(k - 1)], ['passed', 'failed']", n=12),
    law("economist", "A holdout that only equals the index fails, a hair above it passes", "return [W.verdict(won(5, 5), x, 0.6)['pass'] for x in (0.0, 1e-9, None)], [False, True, False]", n=1),
    law("economist", "No window at all is no pass", "return W.verdict(won(0, 0), 0.5, 0.6)['pass'], False", n=1),
    # the four overfitting limits
    law("architect", "Each of the four limits is met by its exact value and missed by a hair", "f = lambda v, l, most: O._check(v, l, most, 'pbo')['passed']; return [f(GATE['pboMax'], GATE['pboMax'], True), f(GATE['pboMax'] + 1e-9, GATE['pboMax'], True), f(GATE['plateauMin'], GATE['plateauMin'], False), f(GATE['plateauMin'] - 1e-9, GATE['plateauMin'], False)], [True, False, True, False]", n=1),
    law("architect", "A neighbour exactly the tolerance below the best is on the plateau", "b = g.randint(-50, 90) / 100; t = g.choice([0.01, 0.02, 0.1]); v = float(X(b) - X(t)); return [O.plateau(b, [v], t), O.plateau(b, [v - 0.0001], t)], [1.0, 0.0]"),
    law("architect", "Four neighbours of five near the best are exactly enough", "s = O.plateau(1.0, [1.0, 1.0, 1.0, 1.0, 0.0], 0.1); return O._check(s, GATE['plateauMin'], False, 'plateau')['passed'], True", n=1),
    law("architect", "The chance of overfitting agrees with a plain count of the splits", "b, c = 4, g.randint(2, 5); n = b * g.randint(2, 6); m = np.random.default_rng(g.randint(0, 10**6)).normal(0, 1, (n, c)); q = np.split(m, b); sh = lambda x: x.mean(0) / x.std(0, ddof=1); bad = []\nfor k in itertools.combinations(range(b), b // 2):\n    i = sh(np.concatenate([q[j] for j in k])); o = sh(np.concatenate([q[j] for j in range(b) if j not in k])); r = sum(o < o[i.argmax()]) + 1; bad.append(r / (c + 1) <= 0.5)\nreturn O.pbo(pd.DataFrame(m), b), sum(bad) / len(bad)", n=60),
    law("architect", "The order of the tries changes no chance of overfitting", "m = pd.DataFrame(np.random.default_rng(g.randint(0, 10**6)).normal(0, 1, (40, 5))); o = list(range(5)); g.shuffle(o); return O.pbo(m, 4), O.pbo(m[o], 4)", n=40),
    law("architect", "As many days as the test needs are enough, one less is refused", "m = lambda n: pd.DataFrame(np.random.default_rng(1).normal(0, 1, (n, 3))); return [refused(O.pbo, m(n), 4) for n in (8, 7)], [False, True]", n=1),
    law("architect", "More tries never make the same result look surer", "r = pd.Series(np.random.default_rng(g.randint(0, 10**6)).normal(0.001, 0.01, 300)); s = [g.uniform(-0.1, 0.1) for _ in range(5)]; a, b = sorted(g.sample(range(1, 500), 2)); return O.deflated_sharpe(r, s, b) <= O.deflated_sharpe(r, s, a) + 1e-12", n=80),
    law("architect", "With one try the surer result is the plain chance that the true ratio is above zero", "r = pd.Series(np.random.default_rng(g.randint(0, 10**6)).normal(0.0005, 0.01, 300)); x = r.to_numpy(); s = x.mean() / x.std(ddof=1); d = (x - x.mean()) / x.std(); z = s * math.sqrt(299) / math.sqrt(1 - (d**3).mean() * s + ((d**4).mean() - 1) / 4 * s * s); return O.deflated_sharpe(r, [s], 1), statistics.NormalDist().cdf(z)", n=60),
    law("architect", "Six years and the gap between are the least for a fold, a day less has none", "f = lambda n: refused(O.retention, pd.Series([0.001] * n), 10); return [f(252 * 6 + 10), f(252 * 6 + 9)], [False, True]", n=1),
    law("architect", "A steady gain keeps all of it out of sample", "return O.retention(pd.Series([g.uniform(0.0001, 0.002)] * (252 * 7)), g.randint(0, 20)), 1.0", n=20),
    # the figures, in plain second versions
    law("economist", "The yearly return agrees with the plain power of the whole return", "n = NAV(g); return M.metrics(n, None, 0.0, None)['cagr'], round((n.iloc[-1] / n.iloc[0]) ** (252 / (len(n) - 1)) - 1, 6)", n=60),
    law("economist", "The deepest fall agrees with a plain walk, its first day included", "n = NAV(g); top = low = 0\nfor v in n: top = max(top, v); low = min(low, v / top - 1)\nreturn M.metrics(n, None, 0.0, None)['maxDrawdown'], round(low, 6)", n=60),
    law("economist", "The longest time below a high agrees with a plain walk", "n = NAV(g); top, at, best = 0, None, 0; d = [date.fromisoformat(x) for x in n.index]\nfor i, v in enumerate(n):\n    if v >= top: top, at = v, i\n    nxt = next((j for j in range(at + 1, len(n)) if n.iloc[j] >= top), len(n) - 1); best = max(best, (d[nxt] - d[at]).days if at + 1 < len(n) and n.iloc[at + 1] < top else 0)\nreturn S.drawdown_days(n), best", n=10),
    law("economist", "A return to the old high to the paisa ends the time below it", "c = pd.Series([100.0, 90.0, 100.0, 99.0], ['2026-01-01', '2026-01-02', '2026-01-05', '2026-01-06']); return S.drawdown_days(c), 4", n=1),
    law("economist", "The ratios agree with the plain mean and deviation of the daily returns", "n = NAV(g, g.randint(20, 200)); r = [b / a - 1 - 0.055 / 252 for a, b in zip(n.tolist(), n.tolist()[1:])]; m = statistics.mean(r); dn = math.sqrt(sum(min(x, 0) ** 2 for x in r) / len(r)); x = M.metrics(n, None, 0.055, None); return [x['sharpe'], x['sortino']], [round(m / statistics.stdev(r) * math.sqrt(252), 6), round(m / dn * math.sqrt(252), 6)]", n=60),
    law("economist", "A curve that only grows by the same step has no deviation and no ratio", "n = pd.Series([100.0 * 1.01**i for i in range(30)], days(30)); return M.metrics(n, None, 0.0, None)['sharpe'], None", n=1),
    law("economist", "The index against itself: beta one, no alpha, no error, all of its ups and downs", "n = NAV(g, 60); x = M.metrics(n, n, 0.055, None); return [x[k] for k in ('beta', 'alpha', 'trackingError', 'upCapture', 'downCapture', 'excessCagr')], [1.0, 0.0, 0.0, 1.0, 1.0, 0.0]", n=40),
    law("economist", "Beta and alpha agree with a plain least squares line", "n, b = NAV(g, 80), NAV(g, 80); r, q = n.pct_change().dropna().to_numpy(), b.pct_change().dropna().to_numpy(); k = ((r - r.mean()) * (q - q.mean())).sum() / ((q - q.mean()) ** 2).sum(); d = 0.055 / 252; x = M.metrics(n, b, 0.055, None); return [x['beta'], x['alpha']], [round(k, 6), round(((r - d).mean() - k * (q - d).mean()) * 252, 6)]", n=60),
    law("economist", "Trades of no gain are neither won nor lost", "f, p = trades(g, 6); p.loc[0, 'pnl'] = 0.0; w = (p.pnl > 0).sum(); x = M.metrics(NAV(g, 30), None, 0.0, f, pieces=p); return x['winRate'], round(w / 6, 6)", n=40),
    law("economist", "The trade figures agree with plain sums", "f, p = trades(g); x = M.metrics(NAV(g, 40), None, 0.0, f, pieces=p); q = p.pnl.tolist(); a, b = [v for v in q if v > 0], [v for v in q if v < 0]; r = lambda v: None if v is None else round(v, 6); return [x[k] for k in ('profitFactor', 'avgWin', 'avgLoss', 'expectancy', 'trades')], [r(sum(a) / -sum(b)) if b else None, r(sum(a) / len(a)) if a else None, r(sum(b) / len(b)) if b else None, r(sum(q) / len(q)), len(q)]", n=80),
    law("economist", "The years multiply up to the whole return", "n = NAV(g, 300); x = 1.0\nfor v in M.per_year(n).values(): x *= 1 + v\nreturn near(x, n.iloc[-1] / n.iloc[0], 1e-4)", n=60),
    law("economist", "The rate of a deposit doubled in exactly so many years is the plain root", "y = g.randint(1, 9); a = date(2015, 1, 1); b = a + timedelta(days=365 * y); return S.xirr([(a.isoformat(), -1000.0), (b.isoformat(), 2000.0)]), 2 ** (1 / y) - 1", n=9),
    law("economist", "The rate that is found brings every payment to zero", "a = date(2020, 1, 1); f = [(a.isoformat(), -g.uniform(1e4, 1e5))] + [((a + timedelta(days=g.randint(1, 1500))).isoformat(), -g.uniform(0, 1e4)) for _ in range(5)] + [((a + timedelta(days=1600)).isoformat(), g.uniform(1e5, 3e5))]; r = S.xirr(f); return abs(sum(v / (1 + r) ** ((date.fromisoformat(d) - a).days / 365) for d, v in f)) < 0.01", n=80),
]
table("S8-EVF", 1, "evaluator", "evaluator", EDGE, rows)
