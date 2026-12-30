"""HPO's core, asked part by part: the search space, the goals and caps, the samplers and the file of tries."""
# ruff: noqa: E501 - a row is one question and its answer

from tests.campaign.suite_002.ask import Raises, Row, table

SPACE = '''
from hpo.core.space import Choice, FloatParam, IntParam, LinearConstraint, SearchSpace, SpaceError, space_from_plain
def ok(f):
    try: f(); return "ok"
    except SpaceError: return "no"
def both(low=None, high=10.0, a=1, b=1): return LinearConstraint({"a": a, "b": b}, low, high)
AB = SearchSpace((IntParam("a", 0, 10), IntParam("b", 0, 10)), (both(),))
'''
S_ROWS = [
    Row("architect", "A whole-number setting takes only its own steps", "p = IntParam('a', 5, 9, 2); r = [v for v in range(3, 12) if p.contains(v)]", [5, 7, 9], "high"),
    Row("architect", "A highest value that is not on the steps is refused", "r = [ok(lambda: IntParam('a', 5, 10, 2)), ok(lambda: FloatParam('a', 0.0, 1.0, 0.3)), ok(lambda: IntParam('a', 5, 9, 2))]", ["no", "no", "ok"]),
    Row("data", "True and 5.0 are no whole numbers", "p = IntParam('a', 0, 9); r = [p.contains(True), p.contains(5.0), p.contains(5)]", [False, False, True]),
    Row("architect", "At a limit only the step inside is a neighbour", "p = IntParam('a', 1, 10); r = [p.neighbours(10), p.neighbours(1), p.neighbours(5)]", [[9], [2], [6, 4]], "high"),
    Row("data", "0.1 + 0.2 is on a grid of tenths and its neighbours are clean", "p = FloatParam('a', 0.1, 0.9, 0.1); r = [p.contains(0.1 + 0.2), p.contains(0.35), [str(v) for v in p.neighbours(0.7)]]", [True, False, ["0.8", "0.6"]], "high"),
    Row("chaos", "Not-a-number and infinity are in no range", "p = FloatParam('a', 0.0, 1.0); r = [p.contains(float('nan')), p.contains(float('inf')), p.contains(None), p.contains('0.5')]", [False] * 4),
    Row("architect", "Without a step a neighbour is a tenth of the range away and stops at the limit", "p = FloatParam('a', 0.0, 1.0); r = [p.neighbours(0.5), p.neighbours(0.95), p.neighbours(1.0)]", [[0.6, 0.4], [1.0, 0.85], [0.9]]),
    Row("architect", "A log scale from 0, or one with steps, is refused", "r = [ok(lambda: FloatParam('a', 0.0, 1.0, log=True)), ok(lambda: FloatParam('a', 0.1, 1.0, 0.1, True)), ok(lambda: FloatParam('a', 0.1, 1.0, log=True))]", ["no", "no", "ok"]),
    Row("architect", "A choice's neighbours are the ones beside it", "p = Choice('a', ('weekly', 'monthly', 'quarterly')); r = [p.neighbours(x) for x in p.choices]", [["monthly"], ["quarterly", "weekly"], ["monthly"]]),
    Row("support", "A choice with nothing to choose, or a value twice, is refused", "r = [ok(lambda: Choice('a', ())), ok(lambda: Choice('a', ('x', 'x')))]", ["no", "no"]),
    Row("data", "A sum exactly at its bound holds, rounding or not", "c = LinearConstraint({'x': 1, 'y': 1}, None, 0.3); r = [c.holds({'x': 0.1, 'y': 0.2}), c.holds({'x': 0.1, 'y': 0.21})]", [True, False], "high"),
    Row("market", "The slow average must be ten days longer than the fast one", "c = LinearConstraint({'slow': 1, 'fast': -1}, 10, None); r = [c.holds({'slow': s, 'fast': 50}) for s in (59, 60, 200)]", [False, True, True], "high"),
    Row("support", "A bound the wrong way round, or none at all, is refused", "r = [ok(lambda: both(5, 4)), ok(lambda: both(None, None)), ok(lambda: LinearConstraint({}, 0, 1))]", ["no"] * 3),
    Row("chaos", "A bound that is not a number is refused: it would never bind", "r = [ok(lambda: both(float('nan'), None)), ok(lambda: both(None, float('nan')))]", ["no", "no"], "low"),
    Row("support", "A constraint on a setting that does not exist, or on a choice, is refused", "r = [ok(lambda: SearchSpace((IntParam('a', 0, 9),), (both(),))), ok(lambda: SearchSpace((IntParam('a', 0, 9), Choice('b', (1, 2))), (both(),)))]", ["no", "no"]),
    Row("architect", "A point needs every setting and no other", "r = [AB.contains(p) for p in ({'a': 1, 'b': 1}, {'a': 1}, {'a': 1, 'b': 1, 'c': 1}, {'a': 6, 'b': 5})]", [True, False, False, False]),
    Row("security", "A study may narrow a strategy's limits, never widen them", "def n(**k): return ok(lambda: AB.narrow({'a': k}))\nr = [n(low=2, high=8), n(high=11), n(low=-1), n(low=5, high=4), n(step=2), ok(lambda: AB.narrow({'z': {'low': 1}}))]", ["ok", "no", "no", "no", "no", "no"], "high"),
    Row("architect", "A narrowed space keeps its constraints", "s = AB.narrow({'a': {'low': 4}}); r = [s.contains({'a': 4, 'b': 6}), s.contains({'a': 4, 'b': 7}), s.contains({'a': 3, 'b': 1})]", [True, False, False], "high"),
    Row("architect", "Tuning one of two bound settings keeps the bound with the other's value", "s = AB.subset(['a'], {'b': 4}); r = [s.contains({'a': 6}), s.contains({'a': 7})]", [True, False], "high"),
    Row("support", "Tuning one of two bound settings without the other's value is refused", "r = AB.subset(['a'])", Raises("b", "SpaceError")),
    Row("architect", "Neighbours that break a constraint are left out", "r = AB.neighbours({'a': 5, 'b': 5})", [{"a": 4, "b": 5}, {"a": 5, "b": 4}], "high"),
    Row("support", "A strategy's plain settings: an unknown kind, a stray key and a missing limit are refused", "def p(**k): return ok(lambda: space_from_plain([{'name': 'a'} | k], []))\nr = [p(kind='int', low=1, high=3, step=None), p(kind='integer', low=1, high=3), p(kind='int', low=1, high=3, log=True), p(kind='float', low=1), p(kind='choice')]", ["ok", "no", "no", "no", "no"]),
]

GOAL = '''
import math
from hpo.core.objectives import DEFAULT_CAPS, GOALS, score
CAGR, ULCER = GOALS["postTax.cagr"], GOALS["postTax.ulcerIndex"]
def s(goal, caps={}, **m): return list(score(goal, {k.replace("_", "."): v for k, v in m.items()}, caps))
IN = dict(exposure_investedShare=0.8, exposure_longestCashSessions=10)
'''
G_ROWS = [
    Row("economist", "A lower ulcer index scores higher", "a, b = s(ULCER, postTax_ulcerIndex=0.05)[0], s(ULCER, postTax_ulcerIndex=0.10)[0]; r = [a > b, ULCER.shown(a)]", [True, 0.05], "high"),
    Row("economist", "A shallower drawdown scores higher", "G = GOALS['postTax.maxDrawdown']; r = s(G, postTax_maxDrawdown=-0.2)[0] > s(G, postTax_maxDrawdown=-0.35)[0]", True, "high"),
    Row("support", "An ulcer index of 0 is shown as 0, not as -0", "r = str(ULCER.shown(s(ULCER, postTax_ulcerIndex=0.0)[0]))", "0.0", "low"),
    Row("data", "A run without the goal's figure, or with none, is the worst and not allowed", "r = [s(CAGR), s(CAGR, postTax_cagr=None), s(CAGR, postTax_cagr=float('nan'))]", [["-inf", False]] * 3, "high"),
    Row("architect", "A cap's own value is still allowed", "c = {'postTax.maxDrawdown': {'min': -0.3}}; r = [s(CAGR, c, postTax_cagr=0.2, postTax_maxDrawdown=d)[1] for d in (-0.29, -0.3, -0.31)]", [True, True, False], "high"),
    Row("data", "A cap on a figure the run lacks is not met", "r = s(CAGR, {'postTax.maxDrawdown': {'min': -0.3}}, postTax_cagr=0.2)", ["-inf", False], "high"),
    Row("economist", "A run that sat in cash for over a year does not win", "r = [s(CAGR, DEFAULT_CAPS, postTax_cagr=0.2, **(IN | x))[1] for x in ({}, {'exposure_longestCashSessions': 252}, {'exposure_longestCashSessions': 253}, {'exposure_investedShare': 0.19})]", [True, True, False, False], "high"),
]

SAMPLE = '''
import math
from hpo.core.sampler import SAMPLERS, OptunaSampler, make_sampler
from hpo.core.space import Choice, FloatParam, IntParam, LinearConstraint, SearchSpace, SpaceError
SMALL = SearchSpace((IntParam("a", 1, 4), IntParam("b", 1, 3)), ())
WIDE = SearchSpace((IntParam("a", 1, 100), FloatParam("b", 0.0, 1.0, 0.01), Choice("c", ("x", "y"))), ())
def least(n): return SearchSpace(SMALL.params, (LinearConstraint({"a": 1, "b": 1}, n, None),))
def key(p): return tuple(p.values())
'''
A_ROWS = [
    Row("architect", "Every sampler finds all twelve points once and then stops", "r = {k: [len(p), len({key(x) for x in p})] for k in SAMPLERS for p in [OptunaSampler(SMALL, k, 1).ask(20)]}", {k: [12, 12] for k in ("tpe", "random", "grid", "cmaes")}, "high"),
    Row("architect", "A resumed study asks only what is left, failed tries counted", "h = [(p, None if i % 3 == 0 else i / 10) for i, p in enumerate(OptunaSampler(SMALL, 'grid', 1).ask(7))]\nr = {}\nfor k in SAMPLERS:\n    p = make_sampler(SMALL, k, 5, h, 2).ask(20); r[k] = [len(p), len({key(x) for x in p} & {key(x) for x, _ in h})]", {k: [5, 0] for k in ("tpe", "random", "grid", "cmaes")}, "high"),
    Row("architect", "A used-up space gives no point, not an error", "h = [(p, 0.1) for p in OptunaSampler(SMALL, 'grid', 1).ask(12)]; r = [make_sampler(SMALL, k, 5, h, 2).ask(3) for k in SAMPLERS]", [[], [], [], []]),
    Row("architect", "The same seed, history and batch ask the same points", "h = [(p, i / 10) for i, p in enumerate(OptunaSampler(WIDE, 'random', 9).ask(12))]\nr = [make_sampler(WIDE, k, 7, h, 3).ask(4) == make_sampler(WIDE, k, 7, h, 3).ask(4) for k in SAMPLERS]", [True] * 4, "high"),
    Row("architect", "The next batch asks other points", "r = make_sampler(WIDE, 'random', 7, [], 1).ask(4) != make_sampler(WIDE, 'random', 7, [], 2).ask(4)", True),
    Row("architect", "Every asked point meets the constraint", "S = least(6); r = {k: sorted(key(x) for x in OptunaSampler(S, k, 1).ask(20)) for k in SAMPLERS}", {k: [[3, 3], [4, 2], [4, 3]] for k in ("tpe", "random", "grid", "cmaes")}, "high"),
    Row("chaos", "A constraint no point can meet is refused by every sampler", "r = []\nfor k in SAMPLERS:\n    try: OptunaSampler(least(8), k, 1).ask(1); r.append('asked')\n    except SpaceError: r.append('refused')", ["refused"] * 4),
    Row("support", "The grid needs a step on every setting and at most 100,000 points", "r = []\nfor p in (FloatParam('a', 0.0, 1.0), IntParam('a', 1, 100_001), IntParam('a', 1, 100_000)):\n    try: OptunaSampler(SearchSpace((p,), ()), 'grid', 1); r.append('ok')\n    except SpaceError: r.append('no')", ["no", "no", "ok"]),
    Row("data", "Tenths come back as 0.6, never as 0.6000000000000001", "p = OptunaSampler(SearchSpace((FloatParam('a', 0.0, 1.0, 0.1),), ()), 'grid', 1).ask(20); r = sorted(str(x['a']) for x in p)", ["0.0", "0.1", "0.2", "0.3", "0.4", "0.5", "0.6", "0.7", "0.8", "0.9", "1.0"]),
    Row("data", "A try stored as 0.30000000000000004 is the point 0.3", "p = OptunaSampler(SearchSpace((FloatParam('a', 0.0, 0.4, 0.1),), ()), 'grid', 1, [({'a': 0.1 + 0.2}, 1.0)]).ask(9); r = sorted(x['a'] for x in p)", [0.0, 0.1, 0.2, 0.4], "high"),
    Row("support", "A stored try outside a space narrowed since is refused, not dropped", "r = make_sampler(SMALL, 'tpe', 1, [({'a': 9, 'b': 1}, 0.1)], 1)", Raises("narrowed", "SpaceError")),
    Row("chaos", "Tries that broke a cap or failed do not stop the next batch", "h = [(p, v) for p, v in zip(OptunaSampler(WIDE, 'random', 9).ask(12), [None, -math.inf, float('nan')] * 4)]; r = [len(make_sampler(WIDE, k, 7, h, 3).ask(3)) for k in SAMPLERS]", [3] * 4),
    Row("data", "A setting without steps stays inside its limits, on a log scale too", "S = SearchSpace((FloatParam('a', 0.001, 0.1, log=True), FloatParam('b', -1.0, 1.0)), ()); r = [all(S.contains(p) for p in OptunaSampler(S, k, 3).ask(15)) for k in ('tpe', 'random', 'cmaes')]", [True] * 3),
]

TRIES = '''
import tempfile
from pathlib import Path
import pandas as pd
from hpo.core.ports import TrialResult
from hpo.core.store import TrialStore
_T = tempfile.TemporaryDirectory(); HOME = Path(_T.name) / "study"; S = TrialStore(HOME); LOG = HOME / "trials.jsonl"
def res(days=("2020-01-01", "2020-01-02"), values=(0.01, 0.02), **m): return TrialResult(pd.Series(values, index=list(days)), m or {"postTax.cagr": 0.1}, 5, "key", 250)
def ask(*n, batch=1): S.asked_batch([(i, {"a": i}) for i in n], batch=batch, want=len(n))
def done(n, status="ok", value=0.1, result=None, error=None): S.finished(n, status, value, result if result or status != "ok" else res(), error)
def seen(): return [[x["number"], x["status"]] for x in S.records()]
'''
T_ROWS = [
    Row("architect", "A try is asked, then finished, as one record", "ask(1, 2); done(1); x = S.records()[0]; r = [seen(), x['value'], x['params'], x['trades'], x['batch']]", [[[1, "ok"], [2, "asked"]], 0.1, {"a": 1}, 5, 1], "high"),
    Row("chaos", "A last line cut short by a crash is passed over, and gone after the next write", "ask(1); LOG.write_bytes(LOG.read_bytes() + b'{\"event\": \"fin'); a = seen(); done(1); r = [a, seen(), len(LOG.read_text().splitlines())]", [[[1, "asked"]], [[1, "ok"]], 2], "high"),
    Row("chaos", "A whole last line that only lost its line end is kept", "ask(1); LOG.write_bytes(LOG.read_bytes().rstrip(b'\\n')); done(1); r = [seen(), len(LOG.read_text().splitlines())]", [[[1, "ok"]], 2]),
    Row("chaos", "A spoiled line in the middle is refused by its number", "ask(1); ask(2); t = LOG.read_text().splitlines(); LOG.write_text('\\n'.join([t[0][:20], t[1], ''])); r = seen()", Raises("line 1"), "high"),
    Row("architect", "A try cut off by a crash may be asked again, a finished one may not", "ask(1, 2); done(1); ask(2, batch=2); a = seen()\ntry:\n    ask(1, batch=3); b = 'asked'\nexcept ValueError:\n    b = 'refused'\nr = [a, b]", [[[1, "ok"], [2, "asked"]], "refused"], "high"),
    Row("architect", "A batch with one number twice writes nothing", "try:\n    ask(3, 4, 3)\nexcept ValueError as e:\n    r = [str(e), LOG.exists()]", ["asked twice in one batch: 3", False]),
    Row("data", "A figure that is no number is stored as none", "ask(1); done(1, value=float('inf'), result=res(**{'postTax.calmar': float('nan')})); x = S.records()[0]; r = [x['value'], x['metrics']]", [None, {"postTax.calmar": None}]),
    Row("support", "An ok try without its result, or an unknown ending, is refused", "r = []\nfor a in (('ok', 0.1, None, None), ('fine', 0.1, res(), None)):\n    try: S.finished(1, *a); r.append('kept')\n    except ValueError: r.append('refused')", ["refused", "refused"]),
    Row("data", "Returns of several tries meet on the days all of them have", "S.finished(1, 'ok', 0.1, res(('2020-01-01', '2020-01-02', '2020-01-03'), (1.0, 2.0, 3.0)), None); S.finished(2, 'ok', 0.1, res(('2020-01-02', '2020-01-03', '2020-01-06'), (4.0, 5.0, 6.0)), None)\nm = S.returns_matrix([2, 1]); r = [list(m.columns), list(m.index), m.values.tolist()]", [[2, 1], ["2020-01-02", "2020-01-03"], [[4.0, 2.0], [5.0, 3.0]]], "high"),
    Row("support", "The conditions are none before a run, then what was saved; NaN is refused", "a = S.conditions(); S.set_conditions({'end': '2024-12-10'}); b = S.conditions()\ntry:\n    S.set_conditions({'x': float('nan')}); c = 'kept'\nexcept ValueError:\n    c = 'refused'\nr = [a, b, c, S.conditions()]", [None, {"end": "2024-12-10"}, "refused", {"end": "2024-12-10"}]),
]

table("S5-SPC", 1, "hpo", "hpo", SPACE, S_ROWS)
table("S5-GOL", 1, "hpo", "hpo", GOAL, G_ROWS)
table("S5-SMP", 1, "hpo", "hpo", SAMPLE, A_ROWS)
table("S5-TRL", 1, "hpo", "hpo", TRIES, T_ROWS)
