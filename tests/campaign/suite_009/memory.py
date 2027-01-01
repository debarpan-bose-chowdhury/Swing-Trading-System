"""A strategy's memory from day to day: what it stores tonight is what it starts with tomorrow, through reruns, missed days, crashes,
new versions and changed settings; and a strategy run over many sessions never acts on anything its memory should not hold."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_006.session import DAYPART
from tests.campaign.suite_007.law import HOLD, law

MIND = DAYPART + HOLD + '''
import tempfile
from pathlib import Path
from strategy_sdk.core.errors import StateInvalid
from strategy_sdk.core.state import StrategyState
from strategy_sdk.runner import SessionRunner
from strategy_sdk.store import StateStore
DIRS = []
def home(): DIRS.append(tempfile.TemporaryDirectory(ignore_cleanup_errors=True)); return Path(DIRS[-1].name)
def no(f, *a, **k): return refused(f, *a, kind=Exception, **k)
def wdays(n, start=DAY):
    d, out = date.fromisoformat(start), []
    while len(out) < n: out.append(d.isoformat()) if d.weekday() < 5 else None; d += timedelta(days=1)
    return out
def value(g, deep=3):
    """Any plain value a strategy may remember."""
    k = g.randint(0, 7 if deep else 4)
    if k == 0: return None
    if k == 1: return g.random() < 0.5
    if k == 2: return g.choice([0, -1, 2**70, g.randint(-10**9, 10**9)])
    if k == 3: return g.choice([0.1, -0.0, 1e-300, 1.7e308, g.uniform(-1e6, 1e6)])
    if k == 4: return g.choice(["", "TCS", "M&M", "\\u0928\\u093f\\u092b\\u094d\\u091f\\u0940", "a\\nb\\t\\"c\\"\\\\", "\\U0001f600", "2026-02-02"])
    if k == 5: return [value(g, deep - 1) for _ in range(g.randint(0, 3))]
    return {g.choice("abcdef") * g.randint(1, 3): value(g, deep - 1) for _ in range(g.randint(0, 3))}
def mind(g): return {f"k{i}": value(g) for i in range(g.randint(0, 5))}
def stops(g): return {t: round(g.uniform(1, 500), 2) for t in g.sample(["AAA", "BBB", "CCC", "M&M"], g.randint(0, 3))}
WHO = ("live", "mom", "mom.a", "1.0")
def load(s, day, who=WHO): x = s.load(*who, day); return x.state, x.stops, x.note
def live(s, day, change, who=WHO):
    """One day's run as the daily service does it: load, change, save."""
    st, sp, note = load(s, day, who); m, p = change(json.loads(json.dumps(st)), dict(sp)); s.save(*who, day, st, m, sp, p); return m, p
def add(m, p): return m | {"n": m.get("n", 0) + 1}, p | {"AAA": p.get("AAA", 0.0) + 1}
def text(s, who="live"): return s.path(who).read_text(encoding="utf-8")
'''
rows = [
    law("architect", "What the strategy remembers tonight is exactly what it starts with the next day, whatever it holds", "s = StateStore(home()); m, p = mind(g), stops(g); s.save(*WHO, '2026-02-02', {}, m, {}, p); return load(s, '2026-02-03'), (m, p, '')", n=60),
    law("architect", "Twenty days in a row, each builds on the day before", "s = StateStore(home()); [live(s, d, add) for d in wdays(20)]; return load(s, '2026-03-30')[:2], ({'n': 20}, {'AAA': 20.0})", n=2),
    law("support", "Any day run again any number of times, at once, counts once", "s = StateStore(home()); ds = wdays(12); [live(s, d, add) for d in ds for _ in range(g.randint(1, 4))]; return load(s, '2026-03-30')[:2], ({'n': 12}, {'AAA': 12.0})", n=8),
    law("support", "A day run again starts from the memory of its first run, not from its result", "s = StateStore(home()); a, b = mind(g), mind(g); s.save(*WHO, '2026-02-02', {}, a, {}, {'AAA': 1.0}); s.save(*WHO, '2026-02-03', a, b, {'AAA': 1.0}, {'BBB': 2.0}); return load(s, '2026-02-03'), (a, {'AAA': 1.0}, '')", n=40),
    law("support", "A rerun that decides otherwise replaces the first answer, and the next day starts from the second", "s = StateStore(home()); live(s, '2026-02-02', add); live(s, '2026-02-03', add); live(s, '2026-02-03', lambda m, p: (m | {'again': True}, {})); return load(s, '2026-02-04'), ({'n': 1, 'again': True}, {}, '')", n=1),
    law("support", "Missed days leave no gap: the next run starts from the last saved day", "s = StateStore(home()); ds = wdays(60); run = sorted(g.sample(ds, 15)); [live(s, d, add) for d in run]; return load(s, '2026-06-01')[0], {'n': 15}", n=6),
    law("security", "An earlier day is refused, so no run starts from a memory of the future", "s = StateStore(home()); ds = wdays(30); i = g.randint(1, 29); live(s, ds[i], add); t = text(s); return no(s.load, *WHO, ds[g.randint(0, i - 1)]) and text(s) == t", n=20),
    law("architect", "The same day saved twice with the same answer is the same file, byte for byte", "s = StateStore(home()); m, p = mind(g), stops(g); f = lambda: s.save(*WHO, '2026-02-02', {}, m, {}, p).read_bytes(); return f() == f()", n=30),
    law("data", "The order in which things were remembered does not change the file", "s = StateStore(home()); m = mind(g); k = list(m); g.shuffle(k); a = s.save(*WHO, '2026-02-02', {}, m, {}, {}).read_bytes(); return s.save(*WHO, '2026-02-02', {}, {x: m[x] for x in k}, {}, {}).read_bytes() == a", n=30),
    law("architect", "A new version keeps the memory and says whose it was, once", "s = StateStore(home()); live(s, '2026-02-02', add); new = WHO[:3] + ('1.1',); a = load(s, '2026-02-03', new); live(s, '2026-02-03', add, new); return a, ({'n': 1}, {'AAA': 1.0}, 'STATE_CARRIED:1.0') if load(s, '2026-02-04', new)[2] == '' else 'says it again'", n=1),
    law("architect", "Other settings start with an empty memory and say so, once", "s = StateStore(home()); live(s, '2026-02-02', add); new = ('live', 'mom', 'mom.b', '1.0'); a = load(s, '2026-02-03', new); live(s, '2026-02-03', add, new); return (a, load(s, '2026-02-04', new)), (({}, {}, 'STATE_RESET:mom.a'), ({'n': 1}, {'AAA': 1.0}, ''))", n=1),
    law("architect", "Another strategy under the same entry name does not read the old one's memory", "s = StateStore(home()); live(s, '2026-02-02', add); return load(s, '2026-02-03', ('live', 'rev', 'mom.a', '1.0')), ({}, {}, 'STATE_RESET:mom.a')", n=1),
    law("market", "Back to the first settings after a day of others: the memory starts again, it is not the old one", "s = StateStore(home()); live(s, '2026-02-02', add); live(s, '2026-02-03', add, ('live', 'mom', 'mom.b', '1.0')); return load(s, '2026-02-04'), ({}, {}, 'STATE_RESET:mom.b')", n=1),
    law("architect", "The live part, the shadow and every paper entry keep their own memories", "s = StateStore(home()); who = ['live', 'shadow', 'paper.a', 'paper-b']; n = dict.fromkeys(who, 0)\nfor d in wdays(15):\n    for w in who:\n        if g.random() < 0.6: live(s, d, add, (w, *WHO[1:])); n[w] += 1\nreturn [load(s, '2026-06-01', (w, *WHO[1:]))[0].get('n', 0) for w in who], list(n.values())", n=4),
    law("security", "Names that would leave the folder are refused on save and on load", "s = StateStore(home()); x = g.choice(['../x', 'a/b', 'a\\\\b', '', '.x', 'C:x', 'x' * 101, 'a b', '\\u0905']); return no(s.load, x, *WHO[1:], DAY) and no(s.save, x, *WHO[1:], DAY, {}, {}, {}, {}) and not list(s.folder.glob('**/*'))", n=12),
    law("security", "Two names that differ only in capitals do not share a file", "s = StateStore(home()); live(s, DAY, add); return no(s.load, 'LIVE', *WHO[1:], NEXT) and no(s.save, 'Live', *WHO[1:], NEXT, {}, {}, {}, {}) and load(s, NEXT)[0] == {'n': 1}", n=1),
    law("chaos", "A file cut anywhere is refused and left as it is", "s = StateStore(home()); s.save(*WHO, DAY, {}, mind(g) | {'n': 1}, {}, stops(g)); f = s.path('live'); b = f.read_bytes(); c = b[:g.randint(0, len(b) - 1)]; f.write_bytes(c); return no(s.load, *WHO, NEXT) and f.read_bytes() == c", n=40),
    law("chaos", "A file with any one of its keys gone, or one too many, is refused", "s = StateStore(home()); live(s, DAY, add); f = s.path('live'); d = json.loads(text(s)); k = g.choice([*d, 'extra'])\nif k in d: del d[k]\nelse: d[k] = 1\nf.write_text(json.dumps(d), encoding='utf-8'); return no(s.load, *WHO, NEXT)", n=30),
    law("chaos", "A file with a value of the wrong kind is refused", "s = StateStore(home()); live(s, DAY, add); f = s.path('live'); d = json.loads(text(s)); k, v = g.choice([('schema', True), ('schema', 2), ('schema', '1'), ('day', '2026-2-2'), ('day', 20260202), ('before', []), ('after', None), ('stops', {'AAA': 0}), ('stops', {'AAA': True}), ('stops', {'AAA': 'x'}), ('stopsBefore', []), ('version', 1), ('strategy', None), ('label', 3)]); d[k] = v; f.write_text(json.dumps(d), encoding='utf-8'); return no(s.load, *WHO, NEXT)", n=50),
    law("security", "A file of one part renamed to another's is refused", "s = StateStore(home()); live(s, DAY, add); s.path('live').rename(s.folder / 'shadow.json'); return no(s.load, 'shadow', *WHO[1:], NEXT)", n=1),
    law("chaos", "A save that is refused leaves last night's memory as it was", "s = StateStore(home()); live(s, DAY, add); t = text(s); bad = g.choice([({}, {'x': float('nan')}, {}, {}), ({}, {'x': {1, 2}}, {}, {}), ({}, {1: 2}, {}, {}), ({}, {}, {}, {'AAA': -1.0}), ({}, {}, {}, {'AAA': float('inf')}), ({'x': b'1'}, {}, {}, {}), ({}, {'x': {2: 1}}, {}, {}), ({}, {'x': '\\ud800'}, {}, {})]); return no(s.save, *WHO, NEXT, *bad) and text(s) == t and load(s, NEXT)[0] == {'n': 1}", n=40),
    law("chaos", "A disk that fails while saving leaves last night's memory, and no half file counts", "import os\ns = StateStore(home()); live(s, DAY, add); real = os.replace\ndef broken(*a, **k): raise OSError('disk')\nos.replace = broken\ntry: bad = no(s.save, *WHO, NEXT, {}, {'n': 9}, {}, {})\nfinally: os.replace = real\nlive(s, NEXT, add); return (bad, load(s, '2026-02-04')[0]), (True, {'n': 2})", n=1),
    law("data", "Saved text in any script comes back letter for letter", "s = StateStore(home()); t = ''.join(chr(g.choice([g.randint(1, 127), g.randint(0x900, 0x97f), g.randint(0x10000, 0x1f9ff)])) for _ in range(30)); s.save(*WHO, DAY, {}, {t: [t]}, {}, {}); return load(s, NEXT)[0] == {t: [t]}", n=40),
    law("data", "A number comes back to its last digit", "s = StateStore(home()); v = [g.uniform(-1, 1) * 10.0 ** g.randint(-300, 300) for _ in range(20)] + [g.randint(-10**30, 10**30)]; s.save(*WHO, DAY, {}, {'v': v}, {}, {}); return load(s, NEXT)[0]['v'] == v", n=40),
    law("architect", "What is handed back can be changed without touching what is stored", "s = StateStore(home()); live(s, DAY, lambda m, p: ({'a': [1]}, {})); x = s.load(*WHO, NEXT); x.state['a'].append(2); return load(s, NEXT)[0], {'a': [1]}", n=1),
    law("architect", "A memory's own copy does not move with it", "m = StrategyState(mind(g) | {'a': [1, {'b': 2}]}); c = m.snapshot(); m['a'][1]['b'] = 3; m['z'] = 1; return c['a'], [1, {'b': 2}]", n=10),
    law("data", "Written and read as text, a memory is the same", "m = mind(g); return dict(StrategyState.from_json(StrategyState(m).to_json())), m"),
    law("architect", "What was put in is copied: changing the original later changes no memory", "x = [1, [2]]; m = StrategyState(); m['a'] = x; x[1].append(3); return m['a'], [1, [2]]", n=1),
]
table("S9-MEM", 1, "strategies", "strategy_sdk", MIND, rows)

RUNS = MIND + '''
PX = {}
class Prices(Mkt):
    """The same three stocks with a price for each day."""
    def __init__(self, day): self.last, self.first = day, None
    def panel(self, field, tickers, start, end): return pd.DataFrame({t: [PX[self.last].get(t)] for t in tickers}, index=[self.last], dtype=float)
def prices(g, ds):
    p = {"AAA": 100.0, "BBB": 50.0, "CCC": 200.0}; PX.clear()
    for d in ds: PX[d] = dict(p); p = {t: round(v * (1 + g.uniform(-0.08, 0.08)), 2) for t, v in p.items()}
class Trail_(S):
    """Holds one or two stocks, each with a stop that only rises, and stays out of a stopped stock for five sessions."""
    name = "cool"
    def schedule(self, ctx): return RunPlan(True, True, (date.fromisoformat(ctx.day) + timedelta(days=1 if date.fromisoformat(ctx.day).weekday() < 4 else 3)).isoformat())
    def universe(self, ctx):
        n = ctx.state["n"] = ctx.state.get("n", 0) + 1; out = ctx.state.setdefault("out", {})
        for t in [t for t, k in out.items() if k <= n]: del out[t]
        m = {t: "All" for t in PX[ctx.day] if t not in out}; return Universe(m, empty_reason="" if m else "all cooling")
    def score(self, ctx, universe): return pd.Series({t: PX[ctx.day][t] for t in universe.members}, dtype=float)
    def rank(self, ctx, scores, universe): return Ranked([RankRow(t, "All", float(scores[t]), i, "new") for i, t in enumerate(sorted(scores.index, key=lambda t: (-scores[t], t)), 1)])
    def exits(self, ctx):
        top, px, ex, st = ctx.state.setdefault("top", {}), PX[ctx.day], {}, {}
        for h in ctx.holdings:
            old = top.get(h.ticker, 0.0); stop = round(top.setdefault(h.ticker, px[h.ticker]) * 0.9, 2)
            if old and px[h.ticker] <= stop: ex[h.ticker] = Exit("STOP"); ctx.state["out"][h.ticker] = ctx.state["n"] + 5
            top[h.ticker] = max(top[h.ticker], px[h.ticker]); st[h.ticker] = round(top[h.ticker] * 0.9, 2)
        for t in [t for t in top if t not in {h.ticker for h in ctx.holdings} or t in ex]: del top[t]
        return ExitPlan(ex, {t: s for t, s in st.items() if t not in ex})
    def weights(self, ctx, ranked, exits):
        t = [r.ticker for r in ranked.rows[:2] if r.ticker not in exits.sells] if ranked else []
        gone = [Target(h.ticker, "All", shares=0) for h in ctx.holdings if h.ticker not in t and h.ticker not in exits.sells]
        return Targets(tuple([Target(x, "All", weight=0.4, stop=exits.stops.get(x, round(PX[ctx.day][x] * 0.9, 2)), priority=i) for i, x in enumerate(t)] + gone), cash_reason="cooling")
def session(r, day, held, cash):
    nav = cash + sum(q * PX[day][t] for t, q in held.items())
    hs = [NS(ticker=t, qty=q, avg_cost=1.0, opened=DAY, close=PX[day][t], value=q * PX[day][t]) for t, q in sorted(held.items())]
    return r.context(day, Cal(), Prices(day), hs, cash, nav)
def fill(d, day, held, cash):
    for o in d.orders:
        held[o.ticker] = held.get(o.ticker, 0) + (o.qty if o.side == "BUY" else -o.qty); cash += o.qty * PX[day][o.ticker] * (-1 if o.side == "BUY" else 1)
    return {t: q for t, q in held.items() if q}, cash
def trade(g, n=40, keep=None, broken=()):
    """n sessions; keep(runner, day) may swap the runner between days; on a broken day the session is failed once and run again."""
    ds = wdays(n); prices(g, ds); r, held, cash, out = SessionRunner(Trail_(), "t"), {}, 100000.0, []
    for d in ds:
        if d in broken:
            real = r.strategy.weights; r.strategy.weights = boom(ValueError("no"))
            try: r.session(session(r, d, held, cash))
            except StrategyCheckFailed: pass
            finally: r.strategy.weights = real
        x = r.session(session(r, d, held, cash)); out.append((d, dict(held), orders(x), dict(x.stops), r.state.snapshot())); held, cash = fill(x, d, held, cash)
        if keep: r = keep(r, d)
    return out
def same(g, **k): s = g.randint(0, 10**9); import random; return trade(random.Random(s), **k), trade(random.Random(s))
'''
r_rows = [
    law("architect", "A strategy whose memory is saved and read back every night trades as one that never stopped", "h = StateStore(home()); last = [{}]\ndef keep(r, d):\n    m = r.state.snapshot(); h.save('t', 'cool', 'cool.a', '1', d, last[0], m, {}, {}); last[0] = m; nx = (date.fromisoformat(d) + timedelta(days=1)).isoformat(); return SessionRunner(Trail_(), 't', state=h.load('t', 'cool', 'cool.a', '1', nx).state)\nreturn same(g, n=40, keep=keep)", n=6),
    law("architect", "A strategy started anew with its memory each day trades as one that never stopped", "return same(g, n=40, keep=lambda r, d: SessionRunner(Trail_(), 't', state=json.loads(json.dumps(r.state.snapshot()))))", n=10),
    law("chaos", "Days that failed halfway and were run again change nothing that follows", "ds = wdays(40); return same(g, n=40, broken=g.sample(ds, 12))", n=10),
    law("economist", "The same prices give the same trades, every time", "return same(g, n=40)", n=10),
    law("market", "A stopped stock stays out for its five sessions, counted over weekends and reruns", "x = trade(g, 60, broken=wdays(60)[::7]); last = {}\nfor i, (d, held, o, st, m) in enumerate(x):\n    for t, side, q in o:\n        if side == 'BUY' and t not in held and i - last.get(t, -99) < 5: return False\n    for t, side, q in o:\n        if side == 'SELL' and m['out'].get(t) == m['n'] + 5: last[t] = i\nreturn True", n=10),
    law("market", "A trailing stop never falls while the stock is held", "x = trade(g, 60); ok = True\nfor a, b in zip(x, x[1:]):\n    ok = ok and all(b[3][t] >= a[3][t] for t in b[3] if t in a[3] and t in a[1] and t in b[1] and not any(o[0] == t and o[1] == 'SELL' and o[2] == a[1][t] for o in a[2]))\nreturn ok", n=10),
    law("market", "Every stock held after a day has a stop that day", "ok = True\nfor d, held, o, st, m in trade(g, 60):\n    after = dict(held)\n    for t, side, q in o: after[t] = after.get(t, 0) + (q if side == 'BUY' else -q)\n    ok = ok and {t for t, q in after.items() if q} <= set(st)\nreturn ok", n=10),
    law("architect", "Memory holds nothing of stocks long gone", "return all(set(m['top']) <= set(held) for d, held, o, st, m in trade(g, 60))", n=10),
    law("architect", "Asking only for the plan touches no memory, on any day", "ds = wdays(20); prices(g, ds); r = SessionRunner(type('P', (Trail_,), dict(schedule=lambda self, ctx: (ctx.state.__setitem__('asked', 1), Trail_.schedule(self, ctx))[1]))(), 't')\nfor d in ds: r.plan(session(r, d, {}, 1e5))\nreturn dict(r.state), {}", n=3),
    law("architect", "Two portfolios of one strategy do not share a memory", "ds = wdays(10); prices(g, ds); s = Trail_(); a, b = SessionRunner(s, 'a'), SessionRunner(s, 'b')\nfor d in ds: a.session(session(a, d, {}, 1e5))\nreturn a.state['n'] == 10 and dict(b.state) == {}", n=3),
    law("security", "A section that puts something unstorable deep in the memory fails that day and loses nothing of the day before", "ds = wdays(2); prices(g, ds); r = SessionRunner(Trail_(), 't'); r.session(session(r, ds[0], {}, 1e5)); m = r.state.snapshot(); r.strategy.exits = lambda ctx: (ctx.state.setdefault('out', {}).__setitem__('x', g.choice([{1}, float('nan'), object(), b'x'])), ExitPlan())[1]; return no(r.session, session(r, ds[1], {}, 1e5)) and r.state.snapshot() == m", n=12),
    law("data", "A day whose data is late leaves the memory for the next day untouched", "ds = wdays(2); prices(g, ds); r = SessionRunner(Trail_(), 't'); r.session(session(r, ds[0], {}, 1e5)); m = r.state.snapshot(); return no(r.session, session(r, ds[1], {}, 1e5), 'late') and r.state.snapshot() == m", n=3),
]
table("S9-RUN", 1, "strategies", "strategy_sdk", RUNS, r_rows)
