"""The tuner at its edges: tries that tie, caps and limits met exactly, the last day before the holdout, a space used up to its last point,
neighbours exactly at the tolerance, and a whole study on a made-up evaluator next to a plain second count."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import law
from tests.campaign.suite_007.settings import SPACE

STUDY = SPACE + '''
import hashlib, itertools, json, math, tempfile, threading
from datetime import date, timedelta
from fractions import Fraction as Fr
from pathlib import Path
from types import SimpleNamespace as NS
import pandas as pd
from hpo.core.objectives import DEFAULT_CAPS, GOALS, score
from hpo.core.ports import TrialResult
from hpo.core import runner as U, sampler as A, study as Y
from hpo.core.store import TrialStore
from hpo.core.tries import TryLedger
_T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True); _N = itertools.count()
def X(v): return Fr(str(v))
CASH = {"exposure.investedShare": 0.8, "exposure.longestCashSessions": 5}
class Eval:
    """Scores a point with f and writes down what it ran; the returns end on the last day asked for, or later."""
    def __init__(self, f, more=None, late=0): self.f, self.more, self.late, self.ran, self.spans = f, more or (lambda p: {}), late, [], set()
    def evaluate(self, p, start, end):
        self.ran.append(dict(p)); self.spans.add((start, end)); last = date.fromisoformat(end) + timedelta(days=self.late)
        r = pd.Series([0.001, 0.002, -0.001], index=[(last - timedelta(days=i)).isoformat() for i in (2, 1, 0)])
        return TrialResult(r, {"postTax.cagr": self.f(p), **CASH, **self.more(p)}, 3, repr(sorted(p.items())), 20)
class Judge:
    """Passes every best try and keeps what it was asked."""
    def judge(self, **k): self.asked = k; return NS(checks={}, passed=True, failed=lambda: [])
def study(f, items=None, bounds=(), tries=9, sampler="grid", locked="2024-12-11", start="2015-01-01", more=None, late=0, seed=1, box=None, caps=None, goal="postTax.cagr", fixed=None, folder=None, ledger=None):
    items = items or [dict(name="a", kind="int", low=1, high=3), dict(name="b", kind="int", low=1, high=3)]
    e, j = Eval(f, more, late), Judge(); home = folder or Path(_T.name) / str(next(_N)); led = ledger or TryLedger(home.with_suffix(".json"))
    s = Y.StudySpec("s", "mom", (), box or {i["name"]: {} for i in items}, goal, caps or DEFAULT_CAPS, sampler, tries, seed, 1)
    o = U.run_study(s, tunable=NS(space=lambda n: (items, list(bounds)), defaults=lambda n, v: fixed or {}), guard=NS(first_locked_day=lambda: locked, openings=lambda n: 0), make_evaluator=lambda: e, overfitting=j, start=start, folder=home, ledger=led)
    return NS(o=o, e=e, j=j, folder=home, ledger=led, records=TrialStore(home).records())
LINE = [dict(name="a", kind="int", low=0, high=4)]
def caps(**k): return Y._caps({"caps": {"exposure." + n: v for n, v in k.items()}})
'''
few = lambda *a, n=3, **k: law(*a, n=n, **k)
once = lambda *a, **k: law(*a, n=1, **k)
rows = [
    # ties and the best try
    few("architect", "Of tries that tie the one run first is the best", "m = g.choice([1, 2]); s = study(lambda p: 0.1 * (p['a'] % (m + 1))); r = [x for x in s.records if not x['plateau']]; v = max(x['value'] for x in r); return s.o.best['number'], min(x['number'] for x in r if x['value'] == v)"),
    few("architect", "When all tries tie, the first one is the best, and its neighbours are on the plateau", "s = study(lambda p: 0.1, seed=g.randint(0, 99)); return [s.o.best['number'], set(s.j.asked['neighbour_values'])], [0, {0.1}]"),
    few("economist", "The best of a study is the best of a plain list of all points", "w = {(a, b): round(g.uniform(-1, 1), 3) for a in (1, 2, 3) for b in (1, 2, 3)}; s = study(lambda p: w[p['a'], p['b']]); return s.o.best['value'], max(w.values())"),
    few("economist", "For a goal to make small, the best is the smallest", "w = {(a, b): g.randint(1, 99) / 1000 for a in (1, 2, 3) for b in (1, 2, 3)}; s = study(lambda p: 0.1, goal='postTax.ulcerIndex', more=lambda p: {'postTax.ulcerIndex': w[p['a'], p['b']]}); return GOALS['postTax.ulcerIndex'].shown(s.o.best['value']), min(w.values())"),
    few("architect", "The same study run again from its folder runs nothing and finds the same best", "f = lambda p: p['a'] * 0.1 - p['b'] * 0.01; s = study(f); t = study(f, folder=s.folder, ledger=s.ledger); return [t.e.ran, t.o.best['number'], t.o.lifetime], [[], s.o.best['number'], s.o.lifetime]"),
    # caps
    once("economist", "A try that invests exactly a fifth and waits in cash exactly 252 sessions may win", "s = study(lambda p: p['a'], LINE, tries=5, more=lambda p: {'exposure.investedShare': 0.2, 'exposure.longestCashSessions': 252}); return s.o.best['value'], 4"),
    once("economist", "A try a hair below a fifth, or one session longer in cash, is out", "f = lambda **m: [score(GOALS['postTax.cagr'], {'postTax.cagr': 1.0, **CASH, **{'exposure.' + k: v for k, v in m.items()}}, DEFAULT_CAPS)[1]]; return f(investedShare=0.2 - 1e-9) + f(longestCashSessions=253) + f(), [False, False, True]"),
    once("security", "A study may repeat the default caps exactly and tighten them, never loosen them by a hair", "no = lambda **k: refused(caps, kind=Y.StudyError, **k); return [no(investedShare={'min': 0.2}), no(longestCashSessions={'max': 252}), no(investedShare={'min': 0.2 - 1e-9}), no(longestCashSessions={'max': 252.5}), no(investedShare={'min': 0.3})], [False, False, True, True, False]"),
    once("security", "A cap on the other side keeps the default one", "return caps(investedShare={'max': 0.9})['exposure.investedShare'], {'min': 0.2, 'max': 0.9}"),
    once("support", "A cap of one exact value is allowed, one the wrong way round is not", "return [caps(investedShare={'min': 0.5, 'max': 0.5})['exposure.investedShare'], refused(caps, investedShare={'max': 0.1}, kind=Y.StudyError)], [{'min': 0.5, 'max': 0.5}, True]"),
    few("economist", "The best try is the best of those within the caps, found by a plain filter", "w = {(a, b): (round(g.uniform(0, 1), 3), g.choice([0.19, 0.2, 0.21])) for a in (1, 2, 3) for b in (1, 2, 3)}; ok = [v for v, c in w.values() if c >= 0.2]; s = study(lambda p: w[p['a'], p['b']][0], more=lambda p: {'exposure.investedShare': w[p['a'], p['b']][1]}); return s.o.best is None if len(ok) < 2 else s.o.best['value'] == max(ok)"),
    once("architect", "Two tries within the caps are enough to judge, one is not", "f = lambda k: study(lambda p: 0.1 * p['a'], LINE, tries=5, more=lambda p: {'exposure.investedShare': 0.5 if p['a'] < k else 0.1}).o.exit_code; return [f(2), f(1)], [0, 3]"),
    # the holdout
    few("security", "Every run ends the day before the holdout, whatever day that is", "d = date(2024, 1, 1) + timedelta(days=g.randint(0, 900)); s = study(lambda p: 0.1, LINE, tries=2, locked=d.isoformat()); return s.e.spans, {('2015-01-01', (d - timedelta(days=1)).isoformat())}"),
    once("security", "Returns that end on the holdout's first day are thrown away, a day earlier they count", "f = lambda k: [x['status'] for x in study(lambda p: 0.1, LINE, tries=3, late=k).records if not x['plateau']]; return [f(0), f(1)], [['ok'] * 3, ['failed'] * 3]"),
    once("security", "A run that reached the holdout leaves no figures behind", "r = study(lambda p: 0.1, LINE, tries=2, late=1).records[0]; return [r['value'], bool(r.get('metrics')), 'holdout' in r['error'].lower()], [None, False, True]"),
    once("security", "A start on the last day before the holdout is taken, one on its first day is not", "return [U.in_sample_end('2024-12-10', '2024-12-11'), refused(U.in_sample_end, '2024-12-11', '2024-12-11', kind=Y.StudyError)], ['2024-12-10', True]"),
    # the space
    few("architect", "A study that asks for more tries than there are points runs each point once and says so", "n = g.randint(1, 6); s = study(lambda p: 0.1 * p['a'], [dict(name='a', kind='int', low=0, high=n)], tries=n + 1 + g.randint(1, 5), sampler=g.choice(['grid', 'random'])); return [len(s.e.ran), len({repr(x) for x in s.e.ran}), 'ran out' in s.o.message], [n + 1, n + 1, True]"),
    once("architect", "A study of exactly as many tries as points ran out of nothing", "s = study(lambda p: 0.1 * p['a'], LINE, tries=5); return [len(s.e.ran), 'ran out' in s.o.message], [5, False]"),
    few("architect", "The neighbours judged are those of the best try, each within the strategy's limits", "w = {a: round(g.uniform(0, 1), 3) for a in range(5)}; s = study(lambda p: w[p['a']], LINE, tries=5); a = s.o.best['params']['a']; return sorted(s.j.asked['neighbour_values']), sorted(w[x] for x in (a - 1, a + 1) if x in w)"),
    once("architect", "A best try at the edge of the study's box is judged with the neighbour outside the box", "s = study(lambda p: 0.1 * p['a'], LINE, tries=3, box={'a': {'low': 0, 'high': 2}}); return [s.o.best['params'], sorted(round(v, 9) for v in s.j.asked['neighbour_values'])], [{'a': 2}, [0.1, 0.3]]"),
    once("architect", "A neighbour that breaks a cap counts as the worst, not as missing", "s = study(lambda p: 0.1 * p['a'], LINE, tries=5, more=lambda p: {'exposure.investedShare': 0.1 if p['a'] == 4 else 0.5}); return sorted(s.j.asked['neighbour_values']), [-math.inf, 0.2]"),
    few("architect", "Every point of a bounded grid is run, and no other: counted in exact fractions", "lo, st, n = g.randint(0, 9) / 10, g.choice([0.1, 0.05, 0.3]), g.randint(2, 5); hi = float(X(lo) + n * X(st)); top = float(2 * X(lo) + g.randint(0, 2 * n) * X(st)); it = [dict(name=k, kind='float', low=lo, high=hi, step=st) for k in 'ab']; want = {(float(X(lo) + i * X(st)), float(X(lo) + j * X(st))) for i in range(n + 1) for j in range(n + 1) if 2 * X(lo) + (i + j) * X(st) <= X(top)}; s = space_from_plain(it, [dict(terms=dict(a=1, b=1), high=top)]); p = A.OptunaSampler(s, 'grid', 1).ask(99); return {(x['a'], x['b']) for x in p} == want and len(p) == len(want)", n=30),
    few("data", "The steps of a setting never drift from the plain multiples", "st = g.choice([0.1, 0.01, 0.05, 0.025, 0.3]); lo = g.randint(-5, 50) / 10; n = g.randint(1, 60); p = FloatParam('a', lo, float(X(lo) + n * X(st)), st); return [x['a'] for x in sorted(A.OptunaSampler(SearchSpace((p,), ()), 'grid', 1).ask(99), key=lambda x: x['a'])], [float(X(lo) + i * X(st)) for i in range(n + 1)], 0", n=30),
    once("architect", "A bound that only one point meets leaves that point", "s = space_from_plain([dict(name=k, kind='float', low=0.1, high=0.5, step=0.1) for k in 'abc'], [dict(terms=dict(a=1, b=1, c=1), high=0.3)]); return A.OptunaSampler(s, 'grid', 3).ask(9), [dict(a=0.1, b=0.1, c=0.1)]"),
    once("architect", "A setting with one value only is run at it", "s = study(lambda p: p['b'], [dict(name='a', kind='int', low=2, high=2), dict(name='b', kind='int', low=1, high=3)], tries=3); return {p['a'] for p in s.e.ran}, {2}"),
    once("architect", "A bound with a setting that is held still is met exactly at the limit", "it = [dict(name='fast', kind='int', low=10, high=60, step=10), dict(name='slow', kind='int', low=50, high=200, step=10)]; s = study(lambda p: p['fast'], it, [dict(terms=dict(slow=1, fast=-1), low=10)], tries=9, box={'fast': {}}, fixed={'slow': 50}); return sorted(p['fast'] for p in s.e.ran), [10, 20, 30, 40]"),
    # the count of tries
    few("economist", "The lifetime count is every different run, those beside the best one too", "s = study(lambda p: 0.1 * p['a'], tries=g.randint(3, 9), sampler='random', seed=g.randint(0, 99)); return [s.ledger.count('mom'), s.j.asked['n']], [len({repr(sorted(p.items())) for p in s.e.ran})] * 2"),
    few("economist", "A second study of the same strategy adds only what is new", "f = lambda p: 0.1 * p['a']; s = study(f, tries=5, seed=1); t = study(f, tries=5, seed=2, ledger=s.ledger); return s.ledger.count('mom'), len({repr(sorted(p.items())) for p in s.e.ran + t.e.ran})"),
    once("economist", "A run thrown away for reaching the holdout is no try of the strategy", "return study(lambda p: 0.1, LINE, tries=3, late=1).ledger.count('mom'), 0"),
    once("economist", "A try that breaks a cap is still a try", "return study(lambda p: 0.1, LINE, tries=5, more=lambda p: {'exposure.investedShare': 0.0}).ledger.count('mom'), 5"),
    once("support", "The most tries and workers allowed are allowed, one more is not", "i = lambda k, v, m: refused(Y._int, {k: v}, k, None, 1, m, kind=Y.StudyError); return [i('tries', 200, Y.MAX_TRIES), i('tries', 201, Y.MAX_TRIES), i('workers', 32, Y.MAX_WORKERS), i('workers', 33, Y.MAX_WORKERS), i('tries', 0, Y.MAX_TRIES)], [False, True, False, True, True]"),
    once("chaos", "A try without an end, or one of infinite gain, never wins", "s = study(lambda p: math.inf if p['a'] == 4 else 0.1 * p['a'], LINE, tries=5); return s.o.best['params'], {'a': 3}"),
]
table("S8-HPO", 1, "hpo", "hpo", STUDY, rows)
