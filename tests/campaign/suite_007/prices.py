"""Prices, splits, renames, the calendar and the size groups: what stays true of any stock's history."""
# ruff: noqa: E501 - a row is one rule

from functools import partial

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law

ADJ = HOLD + '''
from datetime import date, timedelta
import numpy as np
import pandas as pd
from marketdata.core import adjust as A
from marketdata.core.models import BAR_COLS, Action
def D(n): return (date(2024, 1, 1) + timedelta(days=n)).isoformat()
def act(n, kind="split", size=2.0, src="x", t="AAA"): return Action(t, D(n), kind, None if kind == "dividend" else float(size), float(size) if kind == "dividend" else None, src)
def bars(g, n=30, t="AAA", lo=50, hi=900, step=0.03):
    c = [g.uniform(lo, hi)]
    for _ in range(n - 1): c.append(c[-1] * (1 + g.uniform(-step, step)))
    c = np.array(c); o = c * np.array([1 + g.uniform(-0.01, 0.01) for _ in c]); v = [g.randint(900, 1100) for _ in c]
    return pd.DataFrame({"symbol": t, "date": [D(i) for i in range(n)], "open": o, "high": np.maximum(o, c) * 1.01, "low": np.minimum(o, c) * 0.99, "close": c, "prev_close": [c[0]] + list(c[:-1]), "volume": v, "value": c * v, "open_interest": np.nan})[list(BAR_COLS)]
def some(g, n=4, kinds=("split", "bonus", "demerger", "dividend")):
    return [act(d, k, g.uniform(0.1, 5) if k == "dividend" else g.choice([1.5, 2, 5, 10])) for d, k in zip(g.sample(range(-3, 34), n), (g.choice(kinds) for _ in range(n)))]
def F(b, a, mode): return list(A.factors(list(b.date), b.close.to_numpy(), a, mode))
def col(x, c="close"): return x[c].tolist()
def cut(b, day, k):
    """The same bars with a real split of k from row `day` on."""
    b = b.copy(); m = np.arange(len(b)) >= day
    for c in ("open", "high", "low", "close"): b.loc[m, c] /= k
    b["prev_close"] = [b.close[0]] + list(b.close[:-1]); b["volume"] = b.volume.astype(float); b.loc[m, "volume"] *= k
    return b
def key(a): return sorted([x.symbol, x.ex_date, x.kind, round(x.ratio or x.amount, 9)] for x in a)
'''
table("S7-ADJ", 1, "marketdata", "marketdata", ADJ, [
    law("economist", "The newest price is never changed by any adjustment", "b = bars(g); return [F(b, some(g), m)[-1] for m in ('raw', 'splits', 'total')], [1.0, 1.0, 1.0]"),
    law("architect", "The order in which splits and dividends arrive never matters", "b, a = bars(g), some(g, 6); w = a[:]; g.shuffle(w); return F(b, a, 'total'), F(b, w, 'total')"),
    law("architect", "Two splits on different days work like their factors multiplied", "b = bars(g); x, y = act(g.randint(1, 14)), act(g.randint(15, 29), size=5); return F(b, [x, y], 'splits'), [p * q for p, q in zip(F(b, [x], 'splits'), F(b, [y], 'splits'))]"),
    law("market", "A real split, once adjusted, leaves the price history without a break", "b = bars(g); d, k = g.randint(1, 29), g.choice([2, 5, 10, 1.5]); z = A.adjust_frame(cut(b, d, k), [act(d, size=k)], 'splits'); return col(z), [c / k for c in col(b)]"),
    law("market", "And the traded value stays what it was: price times volume", "b = bars(g); d, k = g.randint(1, 29), g.choice([2, 5, 10]); z = A.adjust_frame(cut(b, d, k), [act(d, size=k)], 'splits'); return (z.close * z.volume).tolist(), (b.close * b.volume).tolist()"),
    law("market", "The previous close of every row is the adjusted close of the row before", "b = bars(g); z = A.adjust_frame(b, some(g), g.choice(['splits', 'total'])); return col(z, 'prev_close')[1:], col(z)[:-1]"),
    law("market", "Adjusting never turns a bar inside out: low, open and close, high keep their order", "z = A.adjust_frame(bars(g), some(g, 6), 'total'); return ((z.low <= z[['open', 'close']].min(axis=1)) & (z.high >= z[['open', 'close']].max(axis=1)) & (z.low > 0)).all()"),
    law("economist", "A daily return away from any action is the same before and after adjusting", "b, a = bars(g), some(g); z = A.adjust_frame(b, a, 'total'); skip = {x.ex_date for x in a}; i = [k for k in range(1, 30) if b.date[k] not in skip]; r = lambda f: (f.close / f.close.shift(1)).iloc[i].tolist(); return r(z), r(b)"),
    law("economist", "On the ex-date the total return counts the dividend as money received", "b = bars(g); d, m = g.randint(1, 29), g.uniform(0.1, 5); z = A.adjust_frame(b, [act(d, 'dividend', m)], 'total'); p = b.close[d - 1]; return z.close[d] / z.close[d - 1], b.close[d] / (p - m)"),
    law("economist", "With dividends counted the past is never dearer than without", "b, a = bars(g), some(g, 6); return all(t <= s + 1e-12 for t, s in zip(F(b, a, 'total'), F(b, a, 'splits')))"),
    law("architect", "An action before the first day or after the last changes nothing", "b = bars(g); return F(b, [act(g.randint(-9, 0)), act(g.randint(30, 60), size=5)], 'splits'), [1.0] * 30"),
    law("data", "An ex-date on a holiday works from the next session on", "b = bars(g); d = g.randint(1, 28); w = b.drop(index=d).reset_index(drop=True); return F(w, [act(d)], 'splits'), F(w, [act(d + 1)], 'splits')"),
    law("market", "A demerger lowers old prices but never the volume", "b = bars(g); z = A.adjust_frame(b, [act(g.randint(1, 29), 'demerger', 1.25)], 'splits'); return col(z, 'volume'), col(b, 'volume')"),
    law("market", "A bonus and a split of one size do the same to prices and volume", "b = bars(g); d = g.randint(1, 29); x, y = (A.adjust_frame(b, [act(d, k, 2)], 'total') for k in ('split', 'bonus')); return [col(x), col(x, 'volume')], [col(y), col(y, 'volume')]"),
    law("architect", "Raw means raw", "b = bars(g); return A.adjust_frame(b, some(g), 'raw').equals(b)"),
    law("architect", "Adjusting never changes the bars it was given", "b = bars(g); w = b.copy(deep=True); A.adjust_frame(b, some(g), 'total'); return b.equals(w)"),
    law("data", "More days at the end, with no action in them, change no earlier adjusted price", "b = bars(g); a = [x for x in some(g, 5) if x.ex_date <= D(19)]; return F(b[:20], a, 'total'), F(b, a, 'total')[:20]"),
    law("chaos", "Days in the wrong order or twice are refused", "b = bars(g); i, j = g.sample(range(30), 2); d = list(b.date); d[i] = d[j]; return refused(A.factors, d, b.close.to_numpy(), [act(5)], 'splits')"),
    law("chaos", "A dividend as large as the price is refused, not turned into a price of nothing", "b = bars(g); d = g.randint(1, 29); return refused(A.factors, list(b.date), b.close.to_numpy(), [act(d, 'dividend', b.close[d - 1] * g.uniform(1, 3))], 'total')"),
    # found splits
    law("data", "A split is found from the exchange's previous close, on its day and with its ratio", "b = bars(g); d, k = g.randint(1, 29), g.choice([2, 5, 10, 1.5]); z = cut(b, d, k); z.loc[d, 'prev_close'] = z.close[d - 1] / k; return key(A.implied_actions(z)), [['AAA', D(d), 'split', k]]"),
    law("data", "No split is found where none was, however the price moves within a day's limits", "b = bars(g, step=0.2); return A.implied_actions(b), []"),
    law("data", "Splits are found alike whatever the order of the rows", "b = pd.concat([cut(bars(g), 9, 2), cut(bars(g, t='BBB'), 12, 5)]); b.loc[(b.symbol == 'AAA') & (b.date == D(9)), 'prev_close'] /= 2; w = b.sample(frac=1, random_state=1); return key(A.implied_actions(b)), key(A.implied_actions(w))"),
    law("data", "A split the source missed is found in price and volume", "d, k = g.randint(12, 18), g.choice([2, 5, 10]); return key(A.tape_actions(cut(bars(g), d, k))[0]), [['AAA', D(d), 'split', k]]"),
    law("data", "A quiet stock has no split on its tape", "return A.tape_actions(bars(g, step=0.15))[0], []"),
    law("market", "A consolidation is found too, as a ratio below one", "d, k = g.randint(12, 18), g.choice([2, 5, 10]); return key(A.tape_actions(cut(bars(g), d, 1 / k))[0]), [['AAA', D(d), 'split', round(1 / k, 9)]]"),
    law("data", "Prices ten times as high give the same splits", "b = cut(bars(g), g.randint(12, 18), 5); w = b.copy(); w['close'] *= 10; return key(A.tape_actions(b)[0]), key(A.tape_actions(w)[0])"),
    law("market", "A crash on one day of wild trading is no split", "b = bars(g); d = g.randint(12, 18); m = np.arange(30) >= d; b.loc[m, 'close'] /= 2; b.loc[d, 'volume'] *= 9; return A.tape_actions(b)[0], []"),
    law("data", "When source and exchange agree nothing changes and nothing is noted", "a = [act(d, g.choice(['split', 'bonus']), g.choice([2, 5])) for d in g.sample(range(0, 300, 10), 4)]; i = [Action(x.symbol, x.ex_date, 'split', x.ratio, None, 'i') for x in a]; u, n = A.confirm(a, i, 0.01); return [key(u), n], [key(a), []]"),
    law("data", "A source's split some days off moves to the exchange's day", "d, off = g.randint(5, 50), g.choice([-3, -2, -1, 1, 2, 3]); u, n = A.confirm([act(d + off)], [act(d, src='i')], 0.01); return [key(u), len(n)], [[['AAA', D(d), 'split', 2.0]], 1]"),
    law("data", "Dividends always pass the check untouched", "a = [act(d, 'dividend', g.uniform(1, 9)) for d in g.sample(range(60), 5)]; u, n = A.confirm(a, [act(99)], 0.01); return key([x for x in u if x.kind == 'dividend']), key(a)"),
    law("data", "Checking twice is checking once", "i = [act(d, src='i', size=g.choice([2, 5])) for d in g.sample(range(0, 300, 10), 3)]; a = [act(d, size=g.choice([2, 5])) for d in g.sample(range(0, 300, 5), 3)]; u, _ = A.confirm(a, i, 0.01); v, n = A.confirm(u, i, 0.01); return [key(v), n], [key(u), []]"),
    law("data", "After the check every split the exchange shows is there, once", "i = [act(d, src='i', size=g.choice([2, 5])) for d in g.sample(range(0, 300, 10), 3)]; a = [act(d, size=g.choice([2, 5])) for d in g.sample(range(0, 300, 5), 3)]; u, _ = A.confirm(a, i, 0.01); return all(sum(x.ex_date == y.ex_date and x.ratio == y.ratio for x in u) == 1 for y in i)"),
    law("architect", "Of a source's repeated actions the first counts, and taking the first twice changes nothing", "a = [act(g.randint(0, 5), g.choice(['split', 'bonus']), g.choice([2, 5])) for _ in range(9)]; f, c = A.first_per_kind(a); return [A.first_per_kind(f), len({(x.ex_date, x.kind) for x in a})], [(f, []), len(f)]"),
])

CAL = HOLD + '''
from datetime import date, datetime, time, timedelta
import pandas as pd
from marketdata.core.calendar import IST, Calendar, rebalance_dates
def day(g): return date(2026, 1, 1) + timedelta(days=g.randint(0, 700))
def cal(g, holidays=40, special=5):
    d = {}
    for _ in range(holidays): d[day(g).isoformat()] = "holiday"
    for _ in range(special): d[day(g).isoformat()] = "special"
    return Calendar(d)
'''
table("S7-CAL", 1, "marketdata", "marketdata", CAL, [
    law("market", "Counting on by sessions is the same in one go or in two", "c, d = cal(g), day(g); a, b = g.randint(0, 9), g.randint(0, 9); return c.add_sessions(d, a + b) == c.add_sessions(c.add_sessions(d, a), b)"),
    law("market", "The n-th session after a day is the n-th of the list", "c, d = cal(g), day(g); n = g.randint(1, 15); return c.sessions_between(d.isoformat(), (d + timedelta(days=90)).isoformat())[n - 1] == c.add_sessions(d, n).isoformat()"),
    law("market", "Two halves of a span hold the sessions of the whole, none twice", "c = cal(g); a, b, d = sorted(x.isoformat() for x in (day(g), day(g), day(g))); return c.sessions_between(a, b) + c.sessions_between(b, d) == c.sessions_between(a, d)"),
    law("market", "Every session listed is a trading day, and no trading day is left out", "c, a = cal(g), day(g); b = a + timedelta(days=60); s = set(c.sessions_between(a.isoformat(), b.isoformat())); return all((d.isoformat() in s) == c.is_trading_day(d) for d in (a + timedelta(days=n) for n in range(1, 61)))"),
    law("market", "A week has at most one rebalance day, whichever of its days is asked", "c, d = cal(g), day(g); m = d - timedelta(days=d.weekday()); return len({c.live_rebalance_date(m + timedelta(days=n)) for n in range(7)}) == 1"),
    law("market", "The rebalance day is a weekday session, and no later weekday of its week is one", "c = cal(g); r = c.live_rebalance_date(day(g)); return r is None or (r.weekday() < 5 and c.is_trading_day(r) and not any(c.is_trading_day(r + timedelta(days=n)) for n in range(1, 5 - r.weekday())))"),
    law("market", "Every month that trades has exactly one monthly rebalance day among its weekly ones", "c = cal(g); w = [date(2026, 1, 1) + timedelta(days=n) for n in range(0, 690)]; r = sorted({x for x in map(c.live_rebalance_date, w) if x}); m = [x for x in r if c.scheduled(x, 'monthly')]; k = [(x.year, x.month) for x in m]; return k == sorted({(x.year, x.month) for x in r if x <= m[-1]})", n=40),
    law("market", "Orders go out on a weekday session after the rebalance day, and none was passed over", "c, d = cal(g), day(g); e = c.execution_date(d); return e > d and e.weekday() < 5 and c.is_trading_day(e) and not any((d + timedelta(days=n)).weekday() < 5 and c.is_trading_day(d + timedelta(days=n)) for n in range(1, (e - d).days))"),
    law("data", "The last finished session never lies ahead, and never goes back as time passes", "c, d = cal(g), day(g); t = datetime.combine(d, time(g.randint(0, 23), g.randint(0, 59)), IST); u = t + timedelta(hours=g.randint(0, 90)); a, b = c.last_final_session(t), c.last_final_session(u); return a <= t.date() and a <= b and c.is_trading_day(a)"),
    law("data", "The same moment told in another time zone gives the same session", "from datetime import timezone\nc, d = cal(g), day(g); t = datetime.combine(d, time(g.randint(0, 23), g.randint(0, 59)), IST); return c.last_final_session(t) == c.last_final_session(t.astimezone(timezone(timedelta(hours=g.randint(-11, 12)))))"),
    law("architect", "The rebalance days read from prices are those of the calendar", "c = cal(g, 30, 0); s = c.days(date(2026, 1, 5), date(2026, 12, 27)); a = [x.date() for x in rebalance_dates(pd.DatetimeIndex(s))]; return a == sorted({c.live_rebalance_date(x) for x in s if c.live_rebalance_date(x)})", n=40),
])

LNK = HOLD + '''
import pandas as pd
from marketdata.core.links import combine, resolve, taken_back
from marketdata.core.names import kept_links, names_at, older_names
def T(*rows): return pd.DataFrame(list(rows), columns=["old", "new", "date"])
def D(n): return f"2026-{1 + n // 28:02d}-{1 + n % 28:02d}"
def tangle(g, n=8, names="ABCDEFGHIJ"):
    olds = g.sample(names, n); return T(*[(o, g.choice([x for x in names if x != o]), D(g.randint(0, 300))) for o in olds])
def chain(g, n=6):
    """One company's names in turn: N0 -> N1 -> ... with rising days."""
    days = sorted(g.sample(range(300), n)); return T(*[(f"N{i}", f"N{i + 1}", D(d)) for i, d in enumerate(days)]), days
def full(t): return t.assign(inferred=False, refused=False)
'''
table("S7-LNK", 1, "marketdata", "marketdata", LNK, [
    law("data", "Following the names always ends, at a name that leads no further", "t = combine(tangle(g)); r = resolve(t); return all(v not in set(t.old) for v in r.values())"),
    law("architect", "The order of the rename rows never matters", "t = tangle(g); return resolve(combine(t)) == resolve(combine(t.sample(frac=1, random_state=g.randint(0, 99))))"),
    law("architect", "Cleaning the list twice is cleaning it once", "t = combine(tangle(g)); return combine(t).values.tolist() == t.values.tolist()"),
    law("data", "A list without loops loses nothing", "t, _ = chain(g); w = t.sample(frac=1, random_state=1); return [set(combine(w).old), set(taken_back(w).old)] == [set(t.old)] * 2"),
    law("market", "Every old name of a company leads to its newest", "t, _ = chain(g); return resolve(combine(t)) == {f'N{i}': 'N6' for i in range(6)}"),
    law("market", "A company that came back to its first name is found under it by all its names", "t, d = chain(g, 3); t = T(*t.itertuples(index=False), ('N3', 'N0', D(d[-1] + 5))); r = older_names(t, None); return [r.get(f'N{i}', f'N{i}') for i in range(4)] == ['N0'] * 4"),
    law("market", "Seen from any past day, the old names lead to the name of that day", "t, d = chain(g); k = g.randint(0, 5); r = older_names(t, D(d[k])); return [r[f'N{i}'] for i in range(k + 1)] == [f'N{k + 1}'] * (k + 1) and f'N{k + 1}' not in r"),
    law("market", "On any past day a company is called what it was called then", "t, d = chain(g); i = pd.DataFrame({'instrument_id': [1], 'symbol': ['N6'], 'first': ['2025-01-01']}); k = g.randint(0, 299); return names_at(i, t, D(k)) == {1: f'N{sum(x <= k for x in d)}'}"),
    law("data", "A refused rename never counts", "t = tangle(g); f = full(t); f.loc[3, 'refused'] = True; return t.old[3] not in set(kept_links(f).old)"),
    law("data", "An exact rename goes before a guessed one, however old it is", "a, b = sorted(g.sample(range(300), 2)); f = full(T(('A', 'X', D(a)), ('A', 'Y', D(b)))); f['inferred'] = [False, True]; return kept_links(f).new.tolist() == ['X'] and kept_links(f[::-1]).new.tolist() == ['X']"),
    law("data", "Of two lists the first one's word counts", "a, b = tangle(g, 3), tangle(g, 5); t = combine(a, b); w = dict(zip(a.old, a.new)); return all(w.get(o, n) == n for o, n in zip(t.old, t.new))"),
])

UNI = HOLD + '''
from datetime import date, timedelta
import pandas as pd
from marketdata.core import universe as U
D = [(date(2026, 1, 1) + timedelta(days=n)).isoformat() for n in range(40)]
NAMES = [f"T{i:02d}" for i in range(14)]
def traded(g, n=40, hole=0.1): return pd.DataFrame([(s, d, float(g.randint(1, 500))) for s in NAMES for d in D[:n] if g.random() > hole], columns=["symbol", "date", "value"])
def mem(v, sizes=None, dates=None, **k): return U.pit_membership(v, sizes or {"L": 3, "M": 4}, 10, 3, None, dates=dates or [D[20], D[39]], **k)
def caps(g, n=30): return pd.DataFrame({"symbol": [f"S{i:02d}" for i in range(n)], "date": D[9], "market_cap": [float(g.randint(1, 40)) for _ in range(n)]})
def ins(g, c): return pd.DataFrame({"symbol": c.symbol, "listed": [(date(2026, 1, 10) - timedelta(days=g.randint(0, 900))).isoformat() for _ in c.symbol]})
R = {"minInceptionDays": 365, "capBuckets": [{"name": "L", "minMarketCap": 25, "topN": 4}, {"name": "M", "minMarketCap": 10, "topN": 5}, {"name": "S", "minMarketCap": 3, "topN": 6}]}
'''
table("S7-UNI", 1, "marketdata", "marketdata", UNI, [
    law("economist", "What happens later never changes a past list", "v = traded(g); w = v[v.date <= D[20]]; return mem(v, dates=[D[20]]).at(D[20]) == mem(w, dates=[D[20]]).at(D[20])", n=40),
    law("architect", "The order of the rows never changes a list", "v = traded(g); return mem(v).table.equals(mem(v.sample(frac=1, random_state=g.randint(0, 99))).table)", n=40),
    law("economist", "No stock is in two groups, and no group is larger than asked", "m = mem(traded(g)).at(D[39]); return not m['L'] & m['M'] and len(m['L']) == 3 and len(m['M']) == 4", n=40),
    law("economist", "Everyone in the large group trades at least as much as everyone in the next", "v = traded(g, hole=0); m = mem(v, dates=[D[39]]).at(D[39]); md = v[v.date > D[29]].groupby('symbol').value.median(); return min(md[list(m['L'])]) >= max(md[list(m['M'])])", n=40),
    law("architect", "All traded values eight times as high give the same lists", "v = traded(g); return mem(v).table.equals(mem(v.assign(value=v.value * 8)).table)", n=40),
    law("economist", "A larger list holds everyone of the smaller", "v = traded(g); return mem(v, {'L': 3}).at(D[39])['L'] <= mem(v, {'L': 6}).at(D[39])['L']", n=40),
    law("market", "A rename changes no list but the name", "v = traded(g); t = g.choice(NAMES); w = v.assign(symbol=[('NEW' if s == t and d > D[15] else s) for s, d in zip(v.symbol, v.date)]); a = mem(v, final=None).at(D[39]); b = mem(w, final={t: 'NEW'}).at(D[39]); return {k: {('NEW' if s == t else s) for s in x} for k, x in a.items()} == b", n=40),
    law("market", "A stock nobody traded for weeks is on no list", "v = traded(g); t = g.choice(NAMES); v = v[(v.symbol != t) | (v.date <= D[31])]; m = mem(v, {'L': 14}).at(D[39]); return t not in m['L']", n=40),
    law("market", "The live groups: nobody twice, each within its bounds and its number", "c = caps(g); i = ins(g, c); b = U.live_buckets(c, i, D[9], R); cap = dict(zip(c.symbol, c.market_cap)); return len(set(sum(b.values(), []))) == sum(map(len, b.values())) and all(lo <= cap[s] < hi for k, lo, hi in (('L', 25, 1e9), ('M', 10, 25), ('S', 3, 10)) for s in b[k]) and [len(b[k]) <= n for k, n in (('L', 4), ('M', 5), ('S', 6))] == [True] * 3"),
    law("architect", "The order of the live list's rows never matters", "c = caps(g); i = ins(g, c); return U.live_buckets(c, i, D[9], R) == U.live_buckets(c.sample(frac=1, random_state=3), i.sample(frac=1, random_state=4), D[9], R)"),
    law("market", "A company listed less than a year is in no live group, and every other one is in", "c = caps(g); i = ins(g, c); b = U.live_buckets(c, i, D[9], R | {'capBuckets': [{'name': 'A', 'minMarketCap': 0, 'topN': 99}]}); old = {s for s, d in zip(i.symbol, i.listed) if (date(2026, 1, 10) - date.fromisoformat(d)).days >= 365}; return set(b['A']) == old"),
    law("economist", "Within a live group the larger company comes first", "c = caps(g); b = U.live_buckets(c, ins(g, c), D[9], R); cap = dict(zip(c.symbol, c.market_cap)); return all([(-cap[s], s) for s in x] == sorted((-cap[s], s) for s in x) for x in b.values())"),
    law("data", "An older day's caps never mix into today's", "c = caps(g); i = ins(g, c); o = caps(g).assign(date=D[5]); return U.live_buckets(pd.concat([o, c]), i, D[9], R) == U.live_buckets(c, i, D[9], R)"),
])

BAR = ADJ + '''
from marketdata.core.validate import check_bars, check_day, too_many_rejects
Q = {"maxJumpWithoutAction": 0.3, "minStocksPerDay": 3, "rejectShareRollback": 0.1}
def chk(b, prev=None, a=()): return check_bars(b, prev, list(a), Q)
def told(r): return sorted((x.symbol, x.date, x.rule, x.severity) for x in r)
def spoil(g, b):
    """One bar made wrong, and the row it is in."""
    b = b.copy(); i = g.randrange(len(b)); c, v = g.choice([("close", 0.0), ("low", 1e9), ("high", 0.01), ("close", float("nan")), ("open", -5.0), ("volume", -1), ("volume", float("nan")), ("close", float("inf"))])
    b[c] = b[c].astype(float); b.loc[i, c] = v; return b, i
'''
few = partial(law, n=30)  # a check of a whole table of bars takes a while
table("S7-BAR", 1, "marketdata", "marketdata", BAR, [
    few("data", "Good bars all pass, and nothing in them is changed", "b = bars(g); k, r = chk(b); return [k[c].tolist() for c in BAR_COLS[:8]] == [b[c].tolist() for c in BAR_COLS[:8]] and r == []"),
    few("data", "One wrong bar is dropped and no other", "b, i = spoil(g, bars(g)); k, r = chk(b); return [list(k.date), len([x for x in r if x.severity == 'reject'])] == [[d for n, d in enumerate(b.date) if n != i], 1]"),
    few("data", "Every row is either kept or refused, never both and never lost", "b = pd.concat([spoil(g, bars(g, t=t))[0] for t in 'ABC'], ignore_index=True); k, r = chk(b); return len(k) + sum(x.severity == 'reject' for x in r) == len(b)"),
    few("architect", "Checking the kept bars again keeps them all", "b = pd.concat([spoil(g, bars(g, t=t))[0] for t in 'ABC'], ignore_index=True); k, _ = chk(b); k2, r2 = chk(k); return k2.equals(k) and not [x for x in r2 if x.severity == 'reject']"),
    few("architect", "The order of the bars changes neither what is kept nor what is said", "b = pd.concat([spoil(g, bars(g, t=t))[0] for t in 'ABC'], ignore_index=True); w = b.sample(frac=1, random_state=g.randint(0, 99)); (k, r), (k2, r2) = chk(b), chk(w); s = lambda f: f.sort_values(['symbol', 'date']).reset_index(drop=True); return s(k).equals(s(k2)) and told(r) == told(r2)"),
    few("architect", "A stock is judged alike alone or among others", "x, y = spoil(g, bars(g, t='AAA'))[0], spoil(g, bars(g, t='BBB'))[0]; r = told(chk(x)[1]) + told(chk(y)[1]); return told(chk(pd.concat([x, y], ignore_index=True))[1]) == sorted(r)"),
    few("market", "A split without an action is warned of on its day, and with one it is not", "d, k = g.randint(1, 29), g.choice([2, 5, 10]); b = cut(bars(g), d, k); return [told(chk(b)[1]), told(chk(b, a=[act(d, size=k)])[1])], [[('AAA', D(d), 'JUMP', 'warn')], []]"),
    few("data", "Given in two lots, the bars get the warnings they get in one", "d = g.randint(1, 29); b = cut(bars(g), d, 2); m = g.randint(1, 29); a, z = b[:m], b[m:].reset_index(drop=True); return told(chk(a)[1]) + told(chk(z, a.tail(1))[1]), told(chk(b)[1])"),
    few("market", "A large dividend excuses the fall it explains, not one beyond it", "b = bars(g, step=0.001); d = g.randint(1, 29); p = b.close[d - 1]; m = np.arange(30) >= d; w, v = b.copy(), b.copy()\nfor f, x in ((w, 0.5), (v, 0.3)):\n    for c in ('open', 'high', 'low', 'close'): f.loc[m, c] *= x\nq = [act(d, 'dividend', p / 2)]; return [len(chk(w, a=q)[1]), len(chk(v, a=q)[1])], [0, 1]"),
    few("data", "A previous close of zero or less is emptied, the bar kept", "b = bars(g); i = g.randrange(30); b.loc[i, 'prev_close'] = g.choice([0.0, -4.0]); k, r = chk(b); return len(k) == 30 and np.isnan(k.prev_close[i]) and k.prev_close.notna().sum() == 29 and not r"),
    few("data", "A day with too few stocks is refused, and one more stock makes it pass", "b = pd.concat([bars(g, 1, t) for t in 'ABC']); return [len(check_day(b, Q)), len(check_day(b[:2], Q))], [0, 1]"),
    few("data", "The share of bad rows that rolls a day back is a limit, not a guess", "n = g.randint(1, 400); k = g.randint(0, n); return too_many_rejects(k, n, Q) == (k / n > 0.1)"),
])
