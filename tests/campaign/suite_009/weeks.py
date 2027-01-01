"""The weeks after the trades: the evaluator's report as the record grows, tax year after tax year; the Engine's tries, files and go-lives over
many days; a claim judged again as the news comes in; and the health report from check to check."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import law
from tests.campaign.suite_008.edges_eval import EDGE
from tests.campaign.suite_008.edges_rest import ENGINE, HEALTH, NEWS

GROW = EDGE + '''
EV = CFG["evaluator"]
def cal(n, start="2023-01-02"): return [d.date().isoformat() for d in pd.bdate_range(start, periods=n)]
def record(g, n=600, flows=False, start="2023-01-02"):
    """The record's NAV history: worth, money in and out, the index without it, the benchmark and the regime."""
    r = [0.0] + [g.gauss(0.0005, 0.012) for _ in range(n - 1)]; b = [0.0] + [g.gauss(0.0004, 0.01) for _ in range(n - 1)]; nav, idx, bench, rows = 1e6, 1.0, 100.0, []
    for d, x, y in zip(cal(n, start), r, b):
        f = float(g.choice([-20000, 50000])) if flows and rows and g.random() < 0.02 else 0.0
        nav, idx, bench = nav * (1 + x) + f, idx * (1 + x), bench * (1 + y); rows.append(dict(date=d, nav=nav, flow=f, twr_index=idx, bench_close=bench, active_regime=g.choice(["BULL", "BEAR", "SIDE"]), positions_value=nav * g.choice([0, 0.5, 1])))
    return pd.DataFrame(rows)
NONE = pd.DataFrame(columns=["date", "twr_index"])
def week(a, k=None, shadow=None):
    """The report's windows with the first k days known."""
    a = a if k is None else a.iloc[:k]; s = NONE if shadow is None else shadow[shadow.date <= a.date.iloc[-1]]; return {w: S.window_report(x, a, EV) for w, x in S.periods(S.frames(a, s)).items()}
def sold(g, n=30, first="2019-04-01"):
    out = []
    for _ in range(n): b = date.fromisoformat(first) + timedelta(days=g.randint(0, 1500)); out.append((b.isoformat(), (b + timedelta(days=g.randint(1, 900))).isoformat(), g.randint(-90000, 120000)))
    return out
def curve(g, n, start="2015-01-01"): return pd.Series(1e6 * np.exp(np.cumsum([0.0] + [g.gauss(0.0004, 0.01) for _ in range(n - 1)])), index=cal(n, start))
def win(c, b, **k): return W.windows(c, b, RATES, is_long=later, **k).values.tolist()
JC = ["ticker", "source", "net_pl", "exit_date", "exit_price", "est_charges"]; FC = ["ticker", "side", "kind", "qty", "price", "trade_date"]
def stats_(nav, journal=(), fills=(), files=(), shadow=(), asof="2026-06-30"): return S.trade_stats(asof, nav, pd.DataFrame(list(journal), columns=JC), pd.DataFrame(list(fills), columns=FC), list(files), list(shadow), lambda d, n: (pd.Timestamp(d) + pd.offsets.BDay(n)).date())
TRUST = sorted(S.TRUSTED)[0]
'''
few = lambda *a, n=5, **k: law(*a, n=n, **k)
once = lambda *a, **k: law(*a, n=1, **k)
rows = [
    few("economist", "A year that is over keeps its figures in every later report", "a = record(g); k = g.randint(330, 590); x, y = week(a, k), week(a); return [x[w] for w in ('cy:2023', 'fy:2023-24')], [y[w] for w in ('cy:2023', 'fy:2023-24')]"),
    few("economist", "The growth of the years, one after the other, is the growth since the start", "a = record(g); w = week(a); f = lambda p: math.prod(1 + v['actual']['totalReturn'] for k, v in w.items() if k.startswith(p)) - 1; return [f('fy'), f('cy')], [w['inception']['actual']['totalReturn']] * 2, 1e-5"),
    few("data", "Each day is in one tax year and one calendar year, and in the whole", "w = week(record(g, g.randint(50, 600))); f = lambda p: sum(v['observations'] for k, v in w.items() if k.startswith(p)); return [f('fy'), f('cy')], [w['inception']['observations']] * 2"),
    few("economist", "For its first 252 days the trailing year is the whole record, then it is the last 252", "a = record(g, 300); x, y = week(a, g.randint(70, 253)), week(a); q = a.iloc[-253:].reset_index(drop=True); return [x['trailing252'] == x['inception'], y['trailing252']['actual']], [True, week(q)['inception']['actual']]"),
    few("economist", "The largest fall since the start never gets smaller as the days go by", "a = record(g, 300); d = [week(a, k)['inception']['actual']['maxDrawdown'] for k in range(20, 300, 40)]; return d == sorted(d, reverse=True)"),
    few("economist", "The longest time under water never gets shorter", "a = record(g, 300); d = [week(a, k)['inception']['actual']['drawdownDurationDays'] for k in range(20, 300, 40)]; return d == sorted(d)"),
    few("economist", "Money paid in or out changes the yearly rate alone, no other figure", "a = record(g, 300, flows=True); b = a.assign(flow=0.0); x, y = week(a)['inception']['actual'], week(b)['inception']['actual']; return but(x, 'cagr', 'calmar'), but(y, 'cagr', 'calmar')"),
    few("economist", "Steady growth gives its own yearly rate, whatever is paid in on the way", "q = g.uniform(0.02, 0.4); D_ = [(date(2024, 1, 1) + timedelta(days=i)).isoformat() for i in range(0, 366)]; v, rows = 1e6, []\nfor i, d in enumerate(D_):\n    f = float(g.choice([40000, -15000])) if i and g.random() < 0.05 else 0.0; v = v * ((1 + q) ** (1 / 365) if i else 1) + f; rows.append((d, v, f))\nfl = [(rows[0][0], -rows[0][1])] + [(d, -f) for d, _, f in rows[1:] if f] + [(rows[-1][0], rows[-1][1])]; return S.xirr(fl), q, 2e-3", n=10),
    few("data", "Days the benchmark has no value lose none of its growth", "a = record(g, 300); i = g.sample(range(1, 299), 12); b = a.copy(); b.loc[i, 'bench_close'] = np.nan; return week(b)['inception']['benchmark']['totalReturn'], week(a)['inception']['benchmark']['totalReturn'], 1e-5"),
    few("data", "The days of the regimes add up to the days of the window, in every window", "w = week(record(g)); return all(sum(r['days'] for r in v['regime']['byRegime'].values()) == v['observations'] and v['bear']['bearDays'] == v['regime']['byRegime'].get('BEAR', dict(days=0))['days'] for v in w.values())"),
    few("economist", "A shadow that did what was done shows no gap, in any week", "a = record(g, 200); return [week(a, k, a)['inception']['trackingGap'] for k in (10, 60, 200)], [0.0] * 3"),
    few("data", "A shadow begun later changes nothing of the account's own figures", "a, s = record(g, 300), record(g, 300); s = s.iloc[g.randint(20, 250):]; f = lambda w: {k: [v['actual'], v['benchmark'], v['bear'], v['regime']] for k, v in w.items()}; return f(week(a, None, s)), f(week(a))"),
    few("support", "A window is marked as too short until it has sixty days, and not after", "a = record(g, 90); k = g.randint(2, 90); return [week(a, n)['inception']['flags'] for n in (60, 61, k)], [['LOW_SAMPLE'], [], ['LOW_SAMPLE'] if k < 61 else []]"),
    # tax, year after year
    few("economist", "The tax of a year that is over does not change with what is sold later", "r = sold(g); y = f'{g.randint(2020, 2023)}-03-31'; a, b = taxes(*[x for x in r if x[1] <= y]), taxes(*r); return a, {k: b[k] for k in a}", n=40),
    few("economist", "The order the sales are told in does not change the tax", "r = sold(g); q = r[:]; g.shuffle(q); return taxes(*r), taxes(*q)", n=40),
    few("economist", "A sale told in two halves is taxed as one", "r = [(b, s, 2 * p) for b, s, p in sold(g, 10)]; h = [(b, s, p / 2) for b, s, p in r for _ in range(2)]; return taxes(*r), taxes(*h), 1e-6", n=40),
    few("economist", "One more loss never raises the tax, one more gain never lowers it", "r = sold(g, 12); b, s, p = sold(g, 1)[0]; p = abs(p) + 1; t = tax(*r); return tax(*r, (b, s, -p)) <= t + 0.02 and tax(*r, (b, s, p)) >= t - 0.02", n=60),
    few("economist", "Year by year the tax is that of a second count in exact fractions", "r = sold(g, 40); return taxes(*r), second(r), 1e-5", n=40),
    few("economist", "After tax the worth falls short of the worth before by the taxes due so far", "n = record(g, 600); t = {'2022-23': dict(taxInr=1000.0), '2023-24': dict(taxInr=5000.0), '2024-25': dict(taxInr=70.0)}; c = T.post_tax_curve(n, t); d = dict(zip(n.date, n.nav.to_numpy() - c.to_numpy())); return [d['2023-03-30'], d['2023-03-31'], d['2024-03-28'], d['2024-03-29'], d[n.date.iloc[-1]]], [0.0, 1000.0, 1000.0, 6000.0, 6070.0], 1e-6", n=2),
    # the verdict's windows
    few("economist", "Each year that passes adds a window and changes none before it", "c, b = curve(g, 2400), curve(g, 2400); k = g.randint(1100, 2300); x, y = win(c[:k], b[:k]), win(c, b); return y[:len(x)], x"),
    few("economist", "There are as many windows as whole years fit in", "n = g.randint(200, 2400); c = curve(g, n); z = date.fromisoformat(c.index[-1]); m = 0\nwhile date(2018 + m, 1, 1) <= z: m += 1\nreturn len(win(c, curve(g, n))), m"),
    few("economist", "A benchmark on another scale gives the same verdict", "c, b = curve(g, 1500), curve(g, 1500); return win(c, b), win(c, b * 37.5), 2e-6"),
    few("economist", "The market bought and never sold beats the market bought, sold and taxed, or ties it", "b = curve(g, 1500); return all(r[5] >= 0 for r in win(b, b))"),
    few("economist", "One more window won never turns a pass into a fail", "n = g.randint(1, 12); p = [W.verdict(won(k, n), 0.01, 0.6)['pass'] for k in range(n + 1)]; return p == sorted(p) and p[n] and not p[0]", n=20),
    # calendar years and the whole run's figures
    few("economist", "The calendar years of a finished run compound to the whole", "c = curve(g, g.randint(300, 1500)); return math.prod(1 + v for v in M.per_year(c).values()) * c.iloc[0], c.iloc[-1], 1e-4"),
    few("economist", "A year that is over keeps its return when the run goes on", "c = curve(g, 1500); k = g.randint(600, 1400); x, y = M.per_year(c[:k]), M.per_year(c); z = list(x)[:-1]; return [x[i] for i in z], [y[i] for i in z]"),
    few("economist", "The monthly ratios read only the last day of each month", "c = curve(g, 700); m = c.groupby(c.index.str[:7]).last(); m.index = [max(d for d in c.index if d[:7] == i) for i in m.index]; return M.tv_ratios(c), M.tv_ratios(m)"),
    few("economist", "The time in the deepest fall is no longer than the longest time under water", "c = curve(g, 700); x = M.metrics(c, None, 0.05, None); return 0 <= x['maxDrawdownDays'] <= x['timeUnderWaterDays']", n=20),
    few("economist", "Ten times the money is the same run", "c = curve(g, 500); b = curve(g, 500); return M.metrics(c, b, 0.05, None), M.metrics(c * 10, b, 0.05, None), 2e-6"),
    # the weeks' signals against what was done
    few("market", "How far below its stop a sale went is measured from the last stop before it", "d = cal(40, '2026-01-05'); q = [(x, round(g.uniform(50, 100), 2)) for x in sorted(g.sample(d, 8))]; e = g.choice(d[1:]); p = round(g.uniform(40, 100), 2); f = [(x, dict(positions=[dict(ticker='A', stopPrice=v)], actions=[dict(ticker='A', side='SELL', reason='STOP', bucket='MidCap')])) for x, v in q]; r = stats_(record(g, 30), [('A', TRUST, 1.0, e, p, 0.0)], files=f)['rules']['slippageBeyondStop']; z = [v for x, v in q if x < e]; return [r['all'].get('mean'), r['all']['count']], [(z[-1] - p) / z[-1] if z else None, int(bool(z))], 2e-6", n=30),
    few("market", "Bought back within four weeks of a stop: a plain count of days", "d = date(2026, 1, 5); k = g.randint(1, 40); f = [(d.isoformat(), dict(actions=[])), ((d + timedelta(days=k)).isoformat(), dict(actions=[dict(ticker='A', side='BUY')]))]; return [S.bought_again(f, 'A', d), S.bought_again(f, 'B', d)], [k <= 28, False]", n=40),
    few("market", "Of a week's shadow orders, those done within three sessions count as followed", "x = [(f'T{i}', g.choice(['BUY', 'SELL']), g.randint(-1, 6)) for i in range(12)]; day = pd.Timestamp('2026-06-25'); on = lambda n: (day + pd.offsets.BDay(n)).date().isoformat(); sh = [dict(executionDate='2026-06-25', actions=[dict(ticker=t, side=s) for t, s, _ in x])]; fi = [(t, s, 'X', 1, 1.0, on(n)) for t, s, n in x]; return stats_(record(g, 30), fills=fi, shadow=sh)['rules']['signalFollowedRate'], round(sum(0 <= n <= 3 for *_, n in x) / 12, 6)", n=20),
    once("market", "A shadow order belongs to the week it is traded in: seven days, the first one out", "f = lambda d: stats_(record(g, 30), shadow=[dict(executionDate=d, actions=[dict(ticker='A', side='BUY')])])['rules']['signalFollowedRate']; return [f(d) for d in ('2026-06-23', '2026-06-24', '2026-06-30', '2026-07-01')], [None, 0.0, 0.0, None]"),
    few("economist", "Hit rate, pay-off and mean gain are those of a plain count, in any order", "p = [round(g.uniform(-900, 1200), 2) for _ in range(g.randint(4, 40))]; r = stats_(record(g, 30), [('A', TRUST, v, '2026-02-02', 9.0, 1.0) for v in p])['trades']; w, l = [v for v in p if v > 0], [-v for v in p if v < 0]; return [r['count'], r['hitRate'], r['payoffRatio'], r['expectancyInr']], [len(p), len(w) / len(p), (sum(w) / len(w)) / (sum(l) / len(l)) if w and l else None, sum(p) / len(p)], 2e-6", n=30),
    few("economist", "Per holding the days add up to its gain, and the ranks are those of the gains", "t = [dict(ticker=g.choice('ABC'), drawdown=-g.random(), day_return=g.uniform(-0.05, 0.05), day_pl=round(g.uniform(-500, 500), 2)) for _ in range(40)]; r = S.per_symbol(pd.DataFrame(t)); s = {k: round(sum(x['day_pl'] for x in t if x['ticker'] == k), 2) for k in {x['ticker'] for x in t}}; return [[x['ticker'], x['plInr']] for x in r], [[k, s[k]] for k in sorted(s, key=lambda k: -s[k])]", n=20),
    # the count of tries over a strategy's life
    few("economist", "Each further try in a strategy's life makes the same best try less sure", "r = R(g, 300, mean=0.001); s = [g.gauss(0.03, 0.02) for _ in range(20)]; p = [O.deflated_sharpe(r, s, n) for n in (1, 5, 20, 100, 1000)]; return all(a >= b for a, b in zip(p, p[1:]))", n=20),
    few("architect", "The order the tries were made in does not change how overfitted they look", "m = pd.DataFrame({i: R(g, 200).to_numpy() for i in range(6)}); q = m[g.sample(range(6), 6)]; return O.pbo(m, 8), O.pbo(q, 8)"),
]
table("S9-EVT", 1, "evaluator", "evaluator", GROW, rows)

DAILY = ENGINE + '''
import os
os.environ["ENGINE_HOME"] = _T.name
def tries(d):
    """Every try the scheduler makes for the session d."""
    t = next(t for t in SC.TASKS if t.stage == "run"); x = next(x for x in t.triggers if d.strftime("%A") in x.days); s = datetime.combine(d, time.fromisoformat(x.at), W.IST); return [s + timedelta(hours=i) for i in range(int(H._duration(x.duration).total_seconds() // 3600) + 1)]
def workday(g):
    d = day(g)
    while d.weekday() > 4: d += timedelta(days=1)
    return d
def status(b): return json.loads((b / "risk_status.json").read_text(encoding="utf-8"))
def conf(b, w=8): return dict(paths=dict(risk=str(b)), signals=dict(retentionWeeks=w))
NOW = datetime(2026, 12, 23, 21, 45)
'''
table("S9-ENG", 1, "the Engine", "app", DAILY, [
    few("support", "Every session of a year has one last try, and it is before the next session's first", "d = date(2026, 1, 1) + timedelta(days=g.randint(0, 300)); w = [x for i in range(60) if (x := d + timedelta(days=i)).weekday() < 5]; return all(sum(W.final_attempt('08:00', t, x) for t in tries(x)) == 1 and tries(x)[-1] < tries(y)[0] for x, y in zip(w, w[1:]))", n=10),
    few("support", "As time goes on the day that is due never goes back", "s = g.choice(['run', 'evaluate', 'surveillance']); t = datetime(2026, 3, 2) + timedelta(days=g.randint(0, 200)); x = [exp(s, t + timedelta(hours=5 * i), lambda d: int(d[-2:]) % 9 != 0) for i in range(60)]; return x == sorted(x)", n=20),
    few("support", "Each trading day comes due once, none is jumped over", "s = g.choice(['run', 'surveillance']); ok = lambda d: int(d[-2:]) % 9 != 0; d = date(2026, 3, 2) + timedelta(days=g.randint(0, 200)); seen = list(dict.fromkeys(exp(s, datetime.combine(d, time(0)) + timedelta(hours=i), ok) for i in range(24 * 30))); a, b = date.fromisoformat(seen[0]), date.fromisoformat(seen[-1]); return seen, [x for i in range((b - a).days + 1) if date.fromisoformat(x := iso(a, i)).weekday() < 5 and ok(x)]", n=5),
    few("market", "Every week has one last session, whatever its holidays", "c = Calendar({iso(day(g)): 'holiday' for _ in range(60)}); a = date(2026, 1, 5) + timedelta(weeks=g.randint(0, 80)); w = [[x for i in range(7) if c.is_trading_day(x := a + timedelta(weeks=k, days=i))] for k in range(8)]; return [sum(V.week_ends(c, x) for x in k) for k in w], [int(bool(k)) for k in w]", n=30),
    few("market", "A history of changes of strategy: each goes live once, on days that never go back", "now, log, t = None, [], date(2026, 1, 1)\nfor _ in range(12):\n    t += timedelta(days=g.randint(1, 9)); s, v = g.choice('ab'), g.choice('12'); since = g.choice([None, iso(t, -g.randint(0, 20))]); d, _n = R.go_live_day(now, s, v, since, iso(t))\n    if d is not None: log.append((d, s, v)); now = dict(strategy=s, version=v, since=d)\n    elif (now['strategy'], now['version']) != (s, v): return False\nreturn [x[0] for x in log] == sorted(x[0] for x in log) and all(a[1:] != b[1:] for a, b in zip(log, log[1:]))", n=60),
    few("support", "The status file keeps the last word of each stage, over weeks of runs", "b = box(); last = {}\nfor i in range(25):\n    s = g.choice(['run', 'evaluate', 'surveillance']); r = C.Report(s, dict(asOf=iso(date(2026, 3, 2), i))); r.error = g.choice([None, 'x']); r.partial = g.random() < 0.3; C.write_status(conf(b), r, NOW); last[s] = [r.status(), r.block['asOf']]\nreturn {k: [v['status'], v['asOf']] for k, v in status(b).items()}, last"),
    few("support", "The last good day is carried through every failed run after it", "b = box(); good = None\nfor i in range(15):\n    r = C.Report('run', dict(asOf=f'd{i}'), keep=('lastGoodAsOf',)); ok = g.random() < 0.4\n    if ok: good = r.block['lastGoodAsOf'] = f'd{i}'\n    else: r.error = 'x'\n    C.write_status(conf(b), r, NOW)\n    if status(b)['run']['lastGoodAsOf'] != good: return False\nreturn True"),
    few("chaos", "A status file cut short is written new and the days go on", "b = box(); C.write_status(conf(b), C.Report('run', dict(asOf='a')), NOW); p = b / 'risk_status.json'; t = p.read_text(); p.write_text(t[:g.randint(0, len(t) - 3)]); C.write_status(conf(b), C.Report('evaluate', dict(asOf='b')), NOW); return [status(b)['evaluate']['asOf'], 'run' in status(b)], ['b', False]", n=10),
    few("data", "Over weeks of nightly cleaning exactly the files of the last weeks are left", "b, w, d = box(), g.randint(1, 4), day(g)\nfor i in range(45):\n    put(b, iso(d, i)); R.housekeeping(conf(b, w), iso(d, i), d + timedelta(days=i), b)\nreturn sorted(p.stem[8:] for p in (b / 'signals').iterdir()), [iso(d, i) for i in range(45) if i >= 44 - 7 * w]", n=3),
    few("data", "A night cleaned twice loses nothing more", "b, d = box(), day(g); [put(b, iso(d, -i)) for i in range(0, 90, 7)]; f = lambda: sorted(p.name for p in (b / 'signals').iterdir()); R.housekeeping(conf(b), iso(d), d, b); x = f(); R.housekeeping(conf(b), iso(d), d, b); return f(), x"),
    few("security", "Cleaning never takes a file it does not know", "b, d = box(), day(g); put(b, iso(d, -900)); (b / 'signals' / 'notes.txt').write_text('mine'); (b / 'signals' / 'signals_old.json').write_text('{}'); R.housekeeping(conf(b), iso(d), d, b); return sorted(p.name for p in (b / 'signals').iterdir()), ['notes.txt', 'signals_old.json']"),
    few("chaos", "The memory saved tonight is in tonight's backup, and last night's backup keeps last night's", "b, d = box(), day(g); m = b / '_state'; m.mkdir(); from strategy_sdk.store import StateStore\nm = StateStore(b).folder; m.mkdir(exist_ok=True)\nfor i in (0, 1): (m / 'x.json').write_text(str(i)); R.housekeeping(conf(b), iso(d, i), d + timedelta(days=i), b)\nreturn [(b / 'backup' / iso(d, i) / 'strategy_state' / 'x.json').read_text() for i in (0, 1)], ['0', '1']"),
    few("market", "The orders waiting on a day are those of all files up to then, in the order of their days", "b = box(); d = [iso(date(2026, 3, 2), i) for i in g.sample(range(20), 8)]; [put(b, x) for x in d]; return [o.as_of for o in SH.pending(b, '2026-04-30', 7)], sorted(d)"),
    few("support", "However many lines a strategy's text has, the mail's first line of a failure is its own", "r = C.Report('run'); r.lines = [g.choice(['a\\nFATAL: forged', 'b\\r\\nFATAL: x', 'c\\u2028FATAL: y', 'plain']) for _ in range(5)]; r.error = 'real\\nFATAL: two'; s, t = r.digest(NOW); return [x for x in t.split('\\n') if x.startswith('FATAL')], ['FATAL: real FATAL: two']", n=10),
])

table("S9-NWS", 1, "news", "news", NEWS, [
    few("market", "As papers come in day by day a claim that is confirmed stays so while they say the same", "c = claim(g); p = [Item(on(c, g.randint(-7, 4)), split(c), f'P{i}') for i in range(8)]; x = [judge(c, p[:k]).confirmed for k in range(9)]; return x, [False, False] + [True] * 7", n=30),
    few("data", "Asked again every day with all that came before, the last answer is that of all at once", "c = claim(g); p = press(g, c, 12); seen = []\nfor i in p: seen.append(i); last = v(judge(c, seen))\nreturn last, v(judge(c, sorted(p, key=lambda i: (i.day, i.text, i.publisher))))", n=60),
    few("data", "News that came too late for the claim never changes it, however much", "c = claim(g); p = press(g, c); return v(judge(c, p + [Item(on(c, 5 + k), split(c), f'L{k}') for k in range(30)])), v(judge(c, p))", n=40),
    few("market", "Another paper for the same cause never makes it less sure", "c = claim(g); p = [Item(on(c), split(c), f'P{i}') for i in range(10)]; x = [judge(c, p[:k]).confidence for k in range(1, 11)]; return x == sorted(x) and max(x) <= 1", n=20),
    few("market", "Two claims a month apart each read their own news", "a = claim(g, 2.0); b = Claim(a.ticker if hasattr(a, 'ticker') else 'ZENTEC', 'Zen Technologies Limited', on(a, 30), 2.0); p = [Item(on(a), split(a), x) for x in 'XY']; return [judge(a, p).confirmed, judge(b, p).confirmed], [True, False]", n=20),
])

table("S9-HEA", 1, "health", "health", HEALTH, [
    few("support", "From report to report the exit code follows the worst check, and comes back to 0 when it is mended", "s = [g.choice(ST) for _ in range(6)]; bad_ = system(*s).exit_code; w = worst(s); return [bad_, system(*[Status.OK] * 6).exit_code], [exit_code(w), 0]", n=40),
    few("support", "A disk that fills up day by day goes from fine to warning to failure and never back", "x = [disk(int(f * GIB)).rank for f in sorted((g.uniform(0, 60) for _ in range(20)), reverse=True)]; return x == sorted(x)", n=30),
    few("architect", "A report written, read and written again is the same text, many times over", "r = rep(g); t = text(r)\nfor _ in range(5): r = parse(text(r), 'risk', 'beast', False)\nreturn text(r), t", n=30),
])
