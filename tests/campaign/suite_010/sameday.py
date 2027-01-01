"""Two facts about one stock on one day in the market data: two company actions, an action and a new name, an action and a day without a
trade or with a corrected price, one of them told late or taken back. The prices must be those worked out by hand from both."""
# ruff: noqa: E501 - a row is one rule

from itertools import combinations

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import law
from tests.campaign.suite_009.known import GROW

SAME = GROW + '''
import copy
END = "2027-01-01"
def size(g, k): return g.uniform(0.5, 30) if k == "dividend" else g.choice([1.5, 2, 5])
def two(g, a, b, apart=0, late=None, gaps=0.05):
    """A store with two actions of one stock, b `apart` sessions after a (late: the sessions after which a and b are heard of)."""
    w = W(g, n=0, gaps=gaps); i = g.randint(3, 20); la, lb = late or (0, 0)
    w.acts = [(act("AAA", DAYS[i], a, size(g, a)), DAYS[i + la]), (act("AAA", DAYS[i + apart], b, size(g, b)), DAYS[i + apart + lb])]; w.i = i; return w
def twin(w): x = copy.copy(w); x.home = w.home.with_name(w.home.name + "b" + str(next(COUNT))); return x
def both(w, day=None): return [look(w, day, m) for m in ("splits", "total")], [hand(w, day or END, m) for m in ("splits", "total")]
def traded(w):
    with w.md() as m: v = m.bars("AAA", adjust="splits").volume.tolist()
    k = [i for i in range(30) if ("AAA", i) not in w.gone]
    def grow(i):
        return float(np.prod([a.ratio for a, _ in w.acts if a.kind in ("split", "bonus") and any(DAYS[j] >= a.ex_date for j in k if j > i) and a.ex_date > DAYS[i]] or [1]))
    return v, [w.v["AAA"][i] * grow(i) for i in k]
def renamed(w, k, acts_to="NEW"):
    """The stock takes a new name on session k, and everything from then on comes under it."""
    n = lambda f: f.assign(symbol=f.symbol.replace("AAA", "NEW"))
    w.write(lambda q: (w.listed(q), q.upsert_bars(w.frame(0, k)), w.hear(q, [x for x in w.acts if x[0].ex_date < DAYS[k]])))
    w.write(lambda q: (q.add_links(pd.DataFrame([dict(old="AAA", new="NEW", date=DAYS[k])]), "nse"), q.upsert_instruments([Instrument("NEW", "equity", series="EQ", listed="2010-01-04")]), q.upsert_bars(n(w.frame(k, 30))),
                       [q.upsert_actions([act(acts_to, a.ex_date, a.kind, a.ratio or a.amount)], s) for a, s in w.acts if a.ex_date >= DAYS[k]]))
    with w.md() as m: return [rows(m.panel("close", ["NEW"], adjust=x))["NEW"] for x in ("splits", "total")], [hand(w, END, x)["AAA"] for x in ("splits", "total")]
'''
KINDS = {"split": "a split", "bonus": "a bonus issue", "demerger": "a demerger", "dividend": "a dividend"}
rows = []
for a, b in combinations(KINDS, 2):
    pair = f"{KINDS[a].capitalize()} and {KINDS[b]} on one day"
    rows += [
        law("market", f"{pair}: the prices are adjusted by both, each once", f"w = two(g, {a!r}, {b!r}).fill(30, END); return both(w)", n=4),
        law("data", f"{pair}: the shares traded are those of the new count, and only that", f"return traded(two(g, {a!r}, {b!r}).fill(30, END))", n=4),
        law("architect", f"{pair}, told in either order or together: the same answers", f"w = two(g, {a!r}, {b!r}).fill(30, END); x = twin(w); x.acts = w.acts[::-1]; x.fill(30, END); y = twin(w); y.write(lambda q: (y.listed(q), y.hear(q, y.acts), q.upsert_bars(y.frame()))); return [asks(x), asks(y)], [asks(w)] * 2", n=2),
        law("market", f"{pair}, the second heard of days later: each day knew what it had been told", f"w = two(g, {a!r}, {b!r}, late=(0, g.randint(1, 6))).fill(30, END); d = [DAYS[w.i + k] for k in (0, 1, 7)]; return [both(w, x)[0] for x in d], [both(w, x)[1] for x in d]", n=3),
        law("support", f"{pair}, one taken back: the other stays whole", f"w = two(g, {a!r}, {b!r}).fill(30, END); k = g.randint(0, 1); z = w.acts.pop(k)[0]; w.write(lambda q: q.drop_actions([(q.ids(['AAA'], [z.ex_date])[0], z.ex_date, z.kind)])); return both(w)", n=4),
        law("market", f"{KINDS[a].capitalize()} and {KINDS[b]} the session after: each moves only the days before its own", f"w = two(g, {a!r}, {b!r}, apart=1, gaps=0).fill(30, END); return both(w)", n=4),
        law("market", f"{pair}, with no trade in the stock that day: the next trade carries both", f"w = two(g, {a!r}, {b!r}, gaps=0); w.gone = {{('AAA', w.i)}}; w.fill(30, END); return both(w)", n=4),
    ]
for a, what in KINDS.items():
    rows += [
        law("market", f"{what.capitalize()} on the day of a new name: one history, adjusted once", f"w = two(g, {a!r}, 'dividend', apart=4, gaps=0); return renamed(w, w.i)", n=3),
        law("data", f"{what.capitalize()} on the day of a new name, told under the old name: the same", f"w = two(g, {a!r}, 'dividend', apart=4, gaps=0); return renamed(w, w.i, 'AAA')", n=3),
        law("data", f"{what.capitalize()} on a day whose price is corrected later: both hold", f"w = two(g, {a!r}, 'dividend', apart=4, gaps=0).fill(30, END); i = w.i - g.randint(0, 1); w.c['AAA'][i] = round(g.uniform(100, 900), 2); w.write(lambda q: q.upsert_bars(w.frame(i, i + 1, ['AAA']))); return both(w)", n=3),
        law("data", f"{what.capitalize()} told again with another size on a later night: the newest size holds once", f"w = two(g, {a!r}, 'dividend', apart=4, gaps=0).fill(30, END); z = w.acts[0][0]; n = act('AAA', z.ex_date, {a!r}, (z.ratio or z.amount) * 2); w.write(lambda q: q.upsert_actions([n], END)); w.acts[0] = (n, w.acts[0][1]); return both(w)", n=3),
        law("chaos", f"{what.capitalize()} in a night that fails: neither the action nor the day's prices stay", f"w = two(g, {a!r}, 'dividend', apart=1, gaps=0); z, w.acts = w.acts, []; w.fill(w.i); old = asks(w)\ndef f(q): q.upsert_bars(w.frame(w.i, w.i + 1)); w.hear(q, z); raise RuntimeError('cut')\nbad = refused(w.write, f, kind=RuntimeError); return bad and near(asks(w), old)", n=3),
        law("market", f"{what.capitalize()} in two stocks on one day: neither touches the other", f"w = two(g, {a!r}, 'dividend', gaps=0); w.acts = [(act(t, DAYS[w.i], {a!r}, size(g, {a!r})), DAYS[w.i]) for t in ('AAA', 'BBB')]; w.fill(30, END); return both(w)", n=3),
    ]
rows += [
    law("market", "Three actions on one day: the prices are adjusted by all three", "w = two(g, 'split', 'bonus', gaps=0); w.acts.append((act('AAA', DAYS[w.i], 'dividend', 5.0), DAYS[w.i])); w.fill(30, END); return both(w)", n=4),
    law("market", "All four actions on one day", "w = two(g, 'split', 'bonus', gaps=0); w.acts += [(act('AAA', DAYS[w.i], 'dividend', 5.0), DAYS[w.i]), (act('AAA', DAYS[w.i], 'demerger', 1.5), DAYS[w.i])]; w.fill(30, END); return both(w)", n=4),
    law("market", "Two actions on the first day of a stock's prices change nothing", "w = two(g, 'split', 'dividend', gaps=0); w.acts = [(act('AAA', DAYS[0], k, 2), DAYS[0]) for k in ('split', 'dividend')]; w.fill(30, END); return [look(w)['AAA'], look(w, None, 'total')['AAA']], [[[d, c] for d, c in zip(DAYS, w.c['AAA'])]] * 2", n=3),
    law("market", "Two actions on the newest day adjust every day before it", "w = two(g, 'split', 'dividend', gaps=0); w.acts = [(act('AAA', DAYS[29], 'split', 2), DAYS[29]), (act('AAA', DAYS[29], 'dividend', 5.0), DAYS[29])]; w.fill(30, END); return both(w)", n=3),
    law("market", "Two stocks that take new names on one day keep their own histories", "w = W(g, n=0, gaps=0); k = g.randint(5, 25); n = {'AAA': 'NEA', 'BBB': 'NEB'}; w.write(lambda q: (w.listed(q), q.upsert_bars(w.frame(0, k)))); w.write(lambda q: (q.add_links(pd.DataFrame([dict(old=a, new=b, date=DAYS[k]) for a, b in n.items()]), 'nse'), q.upsert_instruments([Instrument(b, 'equity', series='EQ', listed='2010-01-04') for b in n.values()]), q.upsert_bars(w.frame(k, 30).replace({'symbol': n}))))\nwith w.md() as m: p = rows(m.panel('close', ['NEA', 'NEB'], adjust='raw')); return [[x for _, x in p[b]] for b in ('NEA', 'NEB')], [w.c['AAA'], w.c['BBB']]", n=3),
    law("market", "A surveillance listing and new sizes on one day are both of that day", "w = W(g, n=0).fill(30); i = g.randint(3, 28); w.write(lambda q: (q.upsert_surveillance(pd.DataFrame([dict(symbol='AAA', date=DAYS[i], list='GSM', stage='1')]), 'nse'), q.upsert_caps(pd.DataFrame([dict(symbol=t, date=DAYS[i], market_cap=c) for t, c in zip(NAMES, (5e12, 1.5e12, 3e11))]), 'nse')))\nwith w.md() as m: f = lambda d: (m.as_of(DAYS[d]).surveillance().symbol.tolist(), sorted(x for v in m.as_of(DAYS[d]).universe('live').values() for x in v)); return [f(i - 1), f(i)], [([], []), (['AAA'], NAMES)]", n=3),
    law("market", "One stock on two surveillance lists on one day is on both", "w = W(g, n=0).fill(30); w.write(lambda q: q.upsert_surveillance(pd.DataFrame([dict(symbol='AAA', date=DAYS[9], list=x, stage='1') for x in ('GSM', 'ASM')]), 'nse'))\nwith w.md() as m: return sorted(m.as_of(DAYS[9]).surveillance()['list']), ['ASM', 'GSM']", n=1),
]
table("S10-MKT", 1, "marketdata", "marketdata", SAME, rows)
