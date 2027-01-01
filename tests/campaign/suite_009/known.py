"""The market data store as it grows: prices come day by day, splits and dividends are heard of early, on time or weeks late, companies
change their names. What a past day could know must never change, and any way of filling the store must give the same store."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law

GROW = HOLD + '''
import itertools, tempfile
from datetime import date, timedelta
from pathlib import Path
import numpy as np
import pandas as pd
from marketdata.api import MarketData
from marketdata.config import load_config
from marketdata.core.models import Action, Instrument
from marketdata.read.view import LATER_ATTRS
from marketdata.storage.duckdb_store import Store
_T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
CFG, COUNT = load_config(env={}), itertools.count(1)
DAYS = [d.date().isoformat() for d in pd.bdate_range("2026-01-05", periods=30)]
NAMES = ["AAA", "BBB", "CCC"]
def off(d, n): return (date.fromisoformat(d) + timedelta(days=n)).isoformat()
def act(t, d, kind, size): return Action(t, d, kind, None if kind == "dividend" else float(size), float(size) if kind == "dividend" else None, "nse")
class W:
    """A made-up market: closes of three stocks over thirty sessions and the company actions, each with the day it was heard of."""
    def __init__(self, g, kinds=("split", "bonus", "demerger", "dividend"), n=4, hear=(-10, 20), gaps=0.05):
        self.c = {t: [round(g.uniform(100, 900), 2) for _ in DAYS] for t in NAMES}
        self.v = {t: [g.randint(100, 9999) for _ in DAYS] for t in NAMES}
        self.gone = {(t, i) for t in NAMES for i in range(1, 29) if g.random() < gaps}
        self.acts, seen = [], set()
        for _ in range(n):
            t, i, k = g.choice(NAMES), g.randint(1, 28), g.choice(kinds)
            if (t, i) not in seen: seen.add((t, i)); self.acts.append((act(t, DAYS[i], k, g.uniform(0.5, 30) if k == "dividend" else g.choice([1.5, 2, 5])), off(DAYS[i], g.randint(*hear))))
        self.home = Path(_T.name).resolve() / f"s{next(COUNT)}"; self.run = itertools.count(1)
    def write(self, f):
        with Store.open(self.home, read_only=False) as s:
            with s.write(None, next(self.run)) as w: return f(w)
    def frame(self, lo=0, hi=30, names=NAMES):
        r = [(t, DAYS[i], self.c[t][i], self.v[t][i]) for t in names for i in range(lo, hi) if (t, i) not in self.gone]
        x = pd.DataFrame(r, columns=["symbol", "date", "close", "volume"]); c = x.close
        return x.assign(open=c, high=c, low=c, prev_close=c, value=c * x.volume, open_interest=None, source="nse")
    def listed(self, w): w.upsert_instruments([Instrument(t, "equity", series="EQ", listed="2010-01-04") for t in NAMES])
    def hear(self, w, acts):
        for a, seen in acts: w.upsert_actions([a], seen)
    def fill(self, at=30, known=None):
        """The store as it stands after session number `at`: its bars and the actions heard by then (known: that day instead)."""
        d = known or DAYS[at - 1]; self.write(lambda w: (self.listed(w), w.upsert_bars(self.frame(0, at)), self.hear(w, [x for x in self.acts if x[1] <= d]))); return self
    def rest(self, at): self.write(lambda w: (w.upsert_bars(self.frame(at, 30)), self.hear(w, [x for x in self.acts if x[1] > DAYS[at - 1]]))); return self
    def md(self): return MarketData.open(self.home, CFG, env={})
    def price(self, t, i, day, mode="splits"):
        """The adjusted close worked out by hand: each action of the time, known on `day`, after session i and on or before a later bar."""
        if (t, i) in self.gone: return None
        p, have = self.c[t][i], [k for k in range(30) if (t, k) not in self.gone and DAYS[k] <= day]
        for a, seen in self.acts:
            at = next((k for k in have if DAYS[k] >= a.ex_date), None)
            if a.symbol != t or seen > day or a.ex_date > day or at is None or at <= i: continue
            if a.kind != "dividend": p /= a.ratio
            elif mode == "total": b = self.c[t][max(k for k in have if k < at)]; p *= 1 - a.amount / b
        return p
def look(w, day=None, mode="splits", **k):
    with w.md() as m: v = m.as_of(day) if day else m; return rows(v.panel("close", NAMES, adjust=mode, **k))
def rows(p): return {t: [[d, x] for d, x in zip(p.index, p[t]) if x == x] for t in p.columns}
def hand(w, day, mode="splits"): return {t: [[DAYS[i], w.price(t, i, day, mode)] for i in range(30) if DAYS[i] <= day and (t, i) not in w.gone] for t in NAMES}
def whole(v):
    """Everything a view answers, but what of an instrument a past view hides on purpose once the store knows more."""
    f = lambda x: x.astype(object).where(x.notna(), None).values.tolist()
    return [f(v.bars(None, adjust=m)) for m in ("raw", "splits", "total")] + [f(v.panel(c, None)) for c in ("volume", "value")] + [f(v.actions()), f(v.actions(basis="splits")), f(v.frame_compat("AAA")), f(v.instruments().drop(columns=[*LATER_ATTRS])), f(v.surveillance()), v.universe("live"), v.date]
def asks(w, day=None):
    with w.md() as m: return whole(m.as_of(day) if day else m)
'''
A = 'i = g.randint(5, 29)'
rows = [
    law("market", "Any past day sees the prices adjusted by hand with what was known that day", f"w = W(g).fill(30, '2027-01-01'); {A}; return look(w, DAYS[i]), hand(w, DAYS[i])", n=3),
    law("market", "With dividends too", f"w = W(g).fill(30, '2027-01-01'); {A}; return look(w, DAYS[i], 'total'), hand(w, DAYS[i], 'total')", n=3),
    law("market", "The newest view has every action by now", "w = W(g).fill(30, '2027-01-01'); return look(w, None, 'total'), hand(w, '2027-01-01', 'total')", n=3),
    law("security", "What a day knew does not change when later prices and late news are stored: every answer stays", f"w = W(g); {A}; w.fill(i); a = asks(w, DAYS[i - 1]); w.rest(i); return asks(w, DAYS[i - 1]), a", n=3),
    law("architect", "The store as it stood on a day, read whole, is the later store seen from that day", f"w = W(g); {A}; w.fill(i); a = look(w, None, 'total'); w.rest(i); return look(w, DAYS[i - 1], 'total'), a", n=3),
    law("architect", "Filled day by day or at once: the same answers", "w, k = W(g), None; import copy; x = copy.copy(w); x.home = w.home.with_name(w.home.name + 'b'); w.fill(30, '2027-01-01'); x.write(x.listed)\nfor i in range(0, 30, 3): x.write(lambda q: x.upsert(q, i) if 0 else q.upsert_bars(x.frame(i, i + 3)))\nx.write(lambda q: x.hear(q, x.acts)); return asks(x), asks(w)", n=3),
    law("architect", "The order in which the news came in does not matter, only its dates", "import copy; w = W(g, n=6).fill(30, '2027-01-01'); x = copy.copy(w); x.home = w.home.with_name(w.home.name + 'b'); x.acts = g.sample(w.acts, len(w.acts)); x.write(lambda q: (x.listed(q), x.hear(q, x.acts), q.upsert_bars(x.frame()))); return asks(x), asks(w)", n=3),
    law("data", "The same days stored a second time change no answer", "w = W(g).fill(30, '2027-01-01'); a = asks(w); w.fill(30, '2027-01-01'); return asks(w), a", n=3),
    law("market", "Late news moves the past only from the day it was heard", "w = W(g, n=0, gaps=0); w.acts = [(act('AAA', DAYS[10], 'split', 2), DAYS[20])]; w.fill(30, '2027-01-01'); f = lambda i: look(w, DAYS[i])['AAA'][0][1]; c = w.c['AAA'][0]; return [f(9), f(10), f(19), f(20), f(29)], [c, c, c, c / 2, c / 2]", n=3),
    law("market", "News heard ahead of its day moves nothing until that day", "w = W(g, n=0, gaps=0); w.acts = [(act('AAA', DAYS[20], 'bonus', 2), DAYS[5])]; w.fill(30, '2027-01-01'); f = lambda i: look(w, DAYS[i])['AAA'][0][1]; c = w.c['AAA'][0]; return [f(5), f(19), f(20)], [c, c, c / 2]", n=3),
    law("market", "News with its day still to come is not listed on the days before", "w = W(g, n=0); w.acts = [(act('AAA', DAYS[20], 'dividend', 3), DAYS[5])]; w.fill(30, '2027-01-01')\nwith w.md() as m: return [len(m.as_of(DAYS[i]).actions()) for i in (4, 5, 19, 20)], [0, 0, 0, 1]", n=2),
    law("economist", "The return between two days is the same from every later day that knew the news", "w = W(g, hear=(-10, 0)).fill(30, '2027-01-01'); t = g.choice(NAMES); a, b = sorted(g.sample([i for i in range(20) if (t, i) not in w.gone], 2)); f = lambda day: (lambda r: dict(map(tuple, r[t])))(look(w, day, 'total')); x = [f(DAYS[k]) for k in (b, 25, 29)]; return [y[DAYS[b]] / y[DAYS[a]] for y in x], [x[0][DAYS[b]] / x[0][DAYS[a]]] * 3", n=3),
    law("economist", "A split changes no return: split days show the price's own move", "w = W(g, kinds=('split', 'bonus'), n=3, hear=(-5, 0), gaps=0).fill(30, '2027-01-01'); t = g.choice(NAMES); k = {a.ex_date: a.ratio for a, _ in w.acts if a.symbol == t}; p = [x for _, x in look(w)[t]]; c = w.c[t]; return [p[i] / p[i - 1] for i in range(1, 30)], [c[i] * k.get(DAYS[i], 1) / c[i - 1] for i in range(1, 30)]", n=3),
    law("economist", "A dividend put back once on its day: the return with it is the one a holder had", "w = W(g, kinds=('dividend',), n=3, hear=(-5, 0), gaps=0).fill(30, '2027-01-01'); t = g.choice(NAMES); k = {a.ex_date: a.amount for a, _ in w.acts if a.symbol == t}; p = [x for _, x in look(w, None, 'total')[t]]; c = w.c[t]; return [p[i] / p[i - 1] for i in range(1, 30)], [c[i] / (c[i - 1] - k.get(DAYS[i], 0)) for i in range(1, 30)]", n=3),
    law("data", "A price asked with a day's knowledge is the one that day's view gives", f"w = W(g).fill(30, '2027-01-01'); {A}; mode = g.choice(['splits', 'total'])\nwith w.md() as m: a = rows(m.panel('close', NAMES, end=DAYS[i], adjust=mode, adjusted_as_of=DAYS[i])); return a, look(w, DAYS[i], mode)", n=3),
    law("data", "A view of a view is the view of the earlier day, and never looks ahead again", "w = W(g).fill(30, '2027-01-01'); i, j = sorted(g.sample(range(5, 30), 2))\nwith w.md() as m: v = m.as_of(DAYS[j]); return refused(m.as_of(DAYS[i]).as_of, DAYS[j]) and near(whole(v.as_of(DAYS[i])), whole(m.as_of(DAYS[i])))", n=3),
    law("data", "Volume times price is the same money before and after adjustment", "w = W(g, kinds=('split', 'bonus')).fill(30, '2027-01-01')\nwith w.md() as m: b = m.bars(None); return (b.close * b.volume).tolist(), b.value.tolist()", n=3),
    law("data", "The table of a field and the list of bars say the same, in every mode", f"w = W(g).fill(30, '2027-01-01'); {A}; mode = g.choice(['raw', 'splits', 'total']); c = g.choice(['open', 'close', 'volume', 'value'])\nwith w.md() as m: v = m.as_of(DAYS[i]); b = v.bars(None, adjust=mode); return rows(v.panel(c, NAMES, adjust=mode)), {{t: [[d, x] for s, d, x in zip(b.symbol, b.date, b[c]) if s == t] for t in NAMES}}", n=3),
    law("data", "A span asked alone is that part of the whole", "w = W(g).fill(30, '2027-01-01'); a, b = sorted(g.sample(DAYS, 2)); mode = g.choice(['splits', 'total'])\nwith w.md() as m: return rows(m.panel('close', NAMES, a, b, mode)), {t: [x for x in r if a <= x[0] <= b] for t, r in look(w, None, mode).items()}", n=3),
    law("data", "One stock asked alone is its part of all", "w = W(g).fill(30, '2027-01-01'); t = g.choice(NAMES)\nwith w.md() as m: a, b = m.bars(t, adjust='total'), m.bars(None, adjust='total'); return a.values.tolist(), b[b.symbol == t].values.tolist()", n=3),
    law("architect", "A reader left open sees what is written after it opened", "w = W(g).fill(20, '2027-01-01')\nwith w.md() as m:\n    a = m.date; rows(m.panel('close', NAMES)); w.rest(20); return [a, m.date, rows(m.panel('close', NAMES, adjust='total'))], [DAYS[19], DAYS[29], hand(w, '2027-01-01', 'total')]", n=3),
    law("architect", "A late split reaches a reader that had already asked for the prices", "w = W(g, n=0).fill(30)\nwith w.md() as m: a = m.panel('close', ['BBB']).iloc[0, 0]; w.write(lambda q: q.upsert_actions([act('BBB', DAYS[29], 'split', 5)], DAYS[29])); return m.panel('close', ['BBB']).iloc[0, 0], a / 5", n=3),
    law("support", "An action taken back leaves the prices as if it had never been told", "w = W(g, n=3).fill(30, '2027-01-01'); a = asks(w); ids = {}\ndef f(q): q.upsert_actions([act('AAA', '2026-01-29', 'split', 5)], '2026-01-29') if not any(x[0].symbol == 'AAA' and x[0].ex_date == '2026-01-29' for x in w.acts) else None\nif any(x[0].symbol == 'AAA' and x[0].ex_date == '2026-01-29' for x in w.acts): return True\nw.write(f); b = asks(w); w.write(lambda q: q.drop_actions([(q.ids(['AAA'], ['2026-01-29'])[0], '2026-01-29', 'split')])); return asks(w) == a and b != a", n=3),
    law("data", "A price corrected later is the corrected one, in every view that has the day", "w = W(g, n=0, gaps=0).fill(30); i = g.randint(0, 20); w.c['AAA'][i] = 123.45; w.write(lambda q: q.upsert_bars(w.frame(i, i + 1, ['AAA']))); return [look(w, d)['AAA'][i][1] for d in (DAYS[i], DAYS[25], None)], [123.45] * 3", n=3),
    law("chaos", "A night that fails halfway leaves the store of the night before, and the next night fills it", "w = W(g).fill(20); a = asks(w)\ndef f(q): q.upsert_bars(w.frame(20, 25)); w.hear(q, w.acts); raise RuntimeError('cut')\nbad = refused(w.write, f, kind=RuntimeError); b = asks(w); w.rest(20); return bad and near(a, b) and near(look(w, None, 'total'), hand(w, '2027-01-01', 'total'))", n=3),
    # names
    law("market", "A renamed company keeps one unbroken history, adjusted across the change", "w = W(g, n=3, gaps=0); k = g.randint(5, 25); w.write(lambda q: (w.listed(q), q.upsert_bars(w.frame(0, k)), w.hear(q, [x for x in w.acts if x[0].ex_date < DAYS[k]]))); n = lambda f: f.assign(symbol=f.symbol.replace('AAA', 'NEW'))\nw.write(lambda q: (q.add_links(pd.DataFrame([dict(old='AAA', new='NEW', date=DAYS[k])]), 'nse'), q.upsert_instruments([Instrument('NEW', 'equity', series='EQ', listed='2010-01-04')]), q.upsert_bars(n(w.frame(k, 30))), [q.upsert_actions([act(a.symbol.replace('AAA', 'NEW'), a.ex_date, a.kind, a.ratio or a.amount)], s) for a, s in w.acts if a.ex_date >= DAYS[k]]))\nwith w.md() as m: return rows(m.panel('close', ['NEW'], adjust='total'))['NEW'], hand(w, '2027-01-01', 'total')['AAA']", n=3),
    law("market", "Before the change the day's view has the old name, after it the new one, and the old leads to it", "w = W(g, n=0, gaps=0); k = g.randint(5, 25); w.write(lambda q: (w.listed(q), q.upsert_bars(w.frame(0, k)))); w.write(lambda q: (q.add_links(pd.DataFrame([dict(old='AAA', new='NEW', date=DAYS[k])]), 'nse'), q.upsert_instruments([Instrument('NEW', 'equity', series='EQ', listed='2010-01-04')]), q.upsert_bars(w.frame(k, 30).replace({'symbol': {'AAA': 'NEW'}}))))\nwith w.md() as m: f = lambda i, s: m.as_of(DAYS[i]).bars(s).symbol.unique().tolist(); return [f(k - 1, 'AAA'), f(k - 1, 'NEW'), f(k, 'NEW'), f(k, 'AAA')], [['AAA'], [], ['NEW'], ['NEW']]", n=3),
    law("security", "A later rename shows in no earlier view", "w = W(g, gaps=0); w.fill(20); a = asks(w, DAYS[10]); w.write(lambda q: (q.add_links(pd.DataFrame([dict(old='AAA', new='NEW', date=DAYS[20])]), 'nse'), q.upsert_instruments([Instrument('NEW', 'equity', series='EQ', listed='2010-01-04')]), q.upsert_bars(w.frame(20, 30).replace({'symbol': {'AAA': 'NEW'}})))); return asks(w, DAYS[10]), a", n=3),
    # the lists of a day
    law("market", "A day's groups come from the newest sizes of that day or before", "w = W(g, n=0).fill(30); big = {d: g.sample(NAMES, 3) for d in (DAYS[3], DAYS[12], DAYS[21])}; w.write(lambda q: [q.upsert_caps(pd.DataFrame([dict(symbol=t, date=d, market_cap=c) for t, c in zip(o, (5e12, 1.5e12, 3e11))]), 'nse') for d, o in big.items()])\nwith w.md() as m:\n    f = lambda i: [x for v in m.as_of(DAYS[i]).universe('live').values() for x in v]; return [f(2), f(3), f(11), f(12), f(29)], [[], *[big[DAYS[k]] for k in (3, 3, 12, 21)]]", n=3),
    law("market", "A day's surveillance is the newest list of that day or before, whole", "w = W(g, n=0).fill(30); on = {i: g.sample(NAMES, g.randint(1, 3)) for i in (3, 12, 21)}; w.write(lambda q: [q.upsert_surveillance(pd.DataFrame([dict(symbol=t, date=DAYS[i], list='GSM', stage='1') for t in s]), 'nse') for i, s in on.items()])\nwith w.md() as m: f = lambda i: m.as_of(DAYS[i]).surveillance().symbol.tolist(); return [f(2), f(3), f(11), f(12), f(29)], [[], *[sorted(on[k]) for k in (3, 3, 12, 21)]]", n=3),
    law("market", "A list stored again for a day replaces that day's and no other day's", "w = W(g, n=0).fill(30); s = lambda i, *t: w.write(lambda q: q.upsert_surveillance(pd.DataFrame([dict(symbol=x, date=DAYS[i], list='GSM', stage='1') for x in t]), 'nse')); s(5, 'AAA', 'BBB'); s(9, 'AAA'); s(5, 'CCC')\nwith w.md() as m: return [m.as_of(DAYS[i]).surveillance().symbol.tolist() for i in (5, 9)], [['CCC'], ['AAA']]", n=1),
    law("market", "A stock is on the list of stocks from its first price, and its last price is that of the day", "w = W(g, n=0, gaps=0); k = g.randint(2, 20); w.write(lambda q: q.upsert_instruments([Instrument(t, 'equity', series='EQ') for t in NAMES])); w.write(lambda q: (q.upsert_bars(w.frame(0, 30, ['AAA', 'BBB'])), q.upsert_bars(w.frame(k, 30, ['CCC']))))\nwith w.md() as m: f = lambda i: m.as_of(DAYS[i]).instruments()[['symbol', 'last_bar']].values.tolist(); return [f(k - 1), f(k)], [[['AAA', DAYS[k - 1]], ['BBB', DAYS[k - 1]]], [['AAA', DAYS[k]], ['BBB', DAYS[k]], ['CCC', DAYS[k]]]]", n=3),
    law("data", "The list of stocks of a day does not show what was learned of them later", "w = W(g, n=0).fill(10); w.rest(10); w.write(lambda q: q.upsert_instruments([Instrument('AAA', 'equity', series='BE', listed='2010-01-04', isin='INE009A01013', name='Later Ltd')]))\nwith w.md() as m: r = lambda v: v.instruments().set_index('symbol').loc['AAA', ['isin', 'name']].tolist(); return [r(m.as_of(DAYS[5])), r(m)], [[None, None], ['INE009A01013', 'Later Ltd']]", n=1),
    law("market", "The point-in-time groups of a day do not change with the days after it", "rules = dict(sizes={'Big': 1, 'Small': 1}, rankWindow=5, rankMinObs=3); w = W(g, n=0); i = g.randint(12, 28); w.fill(i)\nwith w.md() as m: a = m.as_of(DAYS[i - 1]).universe('pit', rules)\nw.rest(i)\nwith w.md() as m: v = m.as_of(DAYS[i - 1]).universe('pit', rules); return [v, {k: sorted(x) for k, x in m.membership(rules).at(DAYS[i - 1]).items()}], [a, a]", n=3),
    law("economist", "An index with dividends is cut at the day too", "w = W(g, n=0).fill(30); v = [g.uniform(1, 9) for _ in DAYS]; w.write(lambda q: q.upsert_tri(pd.DataFrame(dict(index='N50', date=DAYS, value=v)).rename(columns={'index': 'index'}), 'csv')); i = g.randint(0, 29)\nwith w.md() as m: return m.as_of(DAYS[i]).tri('N50').value.tolist(), v[:i + 1]", n=3),
    law("data", "A dividend shown on the newest shares is the declared one over every later split", "w = W(g, n=7, kinds=('split', 'bonus', 'dividend'), hear=(-3, 3), gaps=0).fill(30, '2027-01-01')\nwith w.md() as m: x = m.actions(basis='splits'); got = {(r.symbol, r.ex_date): r.amount for r in x.itertuples() if r.kind == 'dividend'}\nexp = {}\nfor a, _ in w.acts:\n    if a.kind == 'dividend': exp[a.symbol, a.ex_date] = a.amount / float(np.prod([b.ratio for b, _ in w.acts if b.symbol == a.symbol and b.kind != 'dividend' and b.ex_date > a.ex_date] or [1]))\nreturn {str(k): v for k, v in got.items()}, {str(k): v for k, v in exp.items()}", n=3),
]
table("S9-KNW", 1, "marketdata", "marketdata", GROW, rows)
