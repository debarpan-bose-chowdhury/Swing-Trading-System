"""A strategy's settings, the space they are tuned in, the file of tries and the checks against overfitting, as rules for any input."""
# ruff: noqa: E501 - a row is one rule and its example

from functools import partial

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law

PARAMS = HOLD + '''
import copy, json, pickle
from strategy_sdk.core.errors import SettingsInvalid
from strategy_sdk.core.params import Param, Settings
def no(f, *a, **k): return refused(f, *a, kind=SettingsInvalid, **k)
def whole(g):
    lo, st = g.randint(-50, 50), g.randint(1, 9); hi = lo + st * g.randint(0, 20)
    return Param.int(lo, hi, default=lo + st * g.randint(0, (hi - lo) // st), step=st)
def real(g):
    lo, st = g.randint(-50, 50) / 10, g.choice([0.1, 0.05, 0.25, 0.3, 1.0]); n = g.randint(0, 20)
    return Param.float(lo, round(lo + st * n, 9), default=round(lo + st * g.randint(0, n), 9), step=st)
def pick(g):
    o = g.sample(["weekly", "monthly", 1, 2, 0.5, True, "x"], g.randint(1, 7)); return Param.choice(o, default=g.choice(o))
def any_(g): return g.choice([whole, real, pick, lambda g: Param.bool(default=g.random() < 0.5)])(g)
def declared(g): return {n: any_(g) for n in "abcde"[:g.randint(1, 5)]}
def given(g, d): return {n: g.choice(p.grid()) for n, p in d.items() if g.random() < 0.6}
'''
table("S7-SET", 1, "strategy_sdk", "strategy_sdk", PARAMS, [
    law("architect", "Every value a setting offers is one it takes, unchanged", "p = any_(g); return [p.check('a', v) for v in p.grid()], list(p.grid())"),
    law("architect", "The default is one of the values offered", "p = any_(g); return any(near(p.default, v) for v in p.grid())"),
    law("architect", "The values offered run from the lowest to the highest in equal steps", "p = g.choice([whole, real])(g); v = p.grid(); return near(v[0], p.low) and near(v[-1], p.high) and all(near(b - a, p.step) for a, b in zip(v, v[1:]))"),
    law("data", "A value between two steps is refused", "p = g.choice([whole, real])(g); return no(p.check, 'a', p.low + p.step * (g.randint(0, 3) + g.uniform(0.01, 0.99)))"),
    law("security", "A value outside the limits is refused", "p = g.choice([whole, real])(g); return no(p.check, 'a', p.high + p.step * g.randint(1, 9)) and no(p.check, 'a', p.low - p.step * g.randint(1, 9))"),
    law("chaos", "True, text, nothing and not-a-number are no numbers", "p = g.choice([whole, real])(g); return all(no(p.check, 'a', v) for v in (True, '1', None, float('nan'), float('inf'), [1]))"),
    law("data", "A whole number in a file is taken by a setting with decimals and kept as one", "lo = g.randint(-9, 9); v = Param.float(lo, lo + 9, default=lo, step=1.0).check('a', lo + 3); return type(v) is float and v == lo + 3"),
    law("data", "A checked value checks to itself: the stored settings never drift", "p = real(g); v = g.choice(p.grid()); v = p.check('a', min(max(v + g.uniform(-1, 1) * 1e-11, p.low), p.high)); return p.check('a', v) == v and v in p.grid()"),
    law("data", "A rounding hair is forgiven at the limits as it is between them: 3 x 0.1 is 0.3", "n = g.randint(1, 30); p = Param.float(0.0, round(n * 0.1, 9), default=0.0, step=0.1); return p.check('a', n * 0.1), round(n * 0.1, 9)", "low"),
    law("data", "1, 1.0 and True are three different choices", "o = [1, 1.0, True]; d = g.choice(o); p = Param.choice([d], default=d); return [not no(p.check, 'a', x) for x in o], [type(x) is type(d) for x in o]"),
    law("architect", "A default outside its own limits or off its own steps cannot be declared", "lo, st = g.randint(-9, 9), g.randint(2, 9); return no(Param.int, lo, lo + st * 5, default=lo + st * 6, step=st) and no(Param.int, lo, lo + st * 5, default=lo + 1, step=st)"),
    law("architect", "Settings are the given values, and the defaults for the rest", "d = declared(g); v = given(g, d); return Settings.build(d, v, 'x').as_dict(), {n: v.get(n, p.default) for n, p in d.items()}"),
    law("architect", "Built again from what it holds, it is the same", "d = declared(g); s = Settings.build(d, given(g, d), 'x').as_dict(); return Settings.build(d, s, 'x').as_dict() == s"),
    law("data", "Written to a file and read back, it builds the same settings", "d = declared(g); s = Settings.build(d, given(g, d), 'x').as_dict(); return Settings.build(d, json.loads(json.dumps(s)), 'x').as_dict() == s"),
    law("architect", "Sent to another process or copied, it is the same", "d = declared(g); s = Settings.build(d, given(g, d), 'x'); return dict(pickle.loads(pickle.dumps(s))) == dict(copy.deepcopy(s)) == dict(s)"),
    law("support", "Every unknown name is told at once", "d = declared(g); w = g.sample(['zz', 'yy', 'xx', 'A'], g.randint(1, 4))\ntry: Settings.build(d, dict.fromkeys(w, 1), 'x')\nexcept SettingsInvalid as e: return all(x in str(e).split('(declared')[0] for x in w)"),
    law("security", "Settings cannot be changed once built, nor through the dict they came from", "d = declared(g); v = given(g, d); s = Settings.build(d, v, 'x'); a = s.as_dict(); v['a'] = 'changed'; s.as_dict()['a'] = 'changed'; return refused(setattr, s, 'a', 1, kind=AttributeError) and refused(delattr, s, 'a', kind=AttributeError) and s.as_dict() == a"),
])

SPACE = HOLD + '''
from hpo.core.space import Choice, FloatParam, IntParam, LinearConstraint, SearchSpace, SpaceError, space_from_plain
def no(f, *a, **k): return refused(f, *a, kind=SpaceError, **k)
def num(g, name):
    if g.random() < 0.5:
        lo, st = g.randint(-20, 20), g.randint(1, 5); return IntParam(name, lo, lo + st * g.randint(1, 8), st)
    lo, st = g.randint(-20, 20) / 10, g.choice([0.1, 0.05, 0.25]); return FloatParam(name, lo, round(lo + st * g.randint(1, 8), 9), st)
def values(p): return list(p.choices) if isinstance(p, Choice) else [round(p.low + i * p.step, 9) if isinstance(p, FloatParam) else p.low + i * p.step for i in range(round((p.high - p.low) / p.step) + 1)]
def at(g, s): return {p.name: g.choice(values(p)) for p in s.params}
def space(g):
    """Two or three numbers and a choice, with a bound across the numbers that some point meets."""
    ps = [num(g, n) for n in "abc"[:g.randint(2, 3)]] + [Choice("k", ("x", "y", "z"))]
    c = {p.name: g.choice([-1, 1, 2]) for p in ps[:-1]}; v = {p.name: g.choice(values(p)) for p in ps}
    t = sum(k * v[n] for n, k in c.items()); w = g.uniform(0, 3)
    return SearchSpace(tuple(ps), (LinearConstraint(c, t - w, t + w),)), v
def plain(s):
    it = [{"name": p.name, "kind": "choice", "choices": list(p.choices)} if isinstance(p, Choice) else {"name": p.name, "kind": "int" if isinstance(p, IntParam) else "float", "low": p.low, "high": p.high, "step": p.step} for p in s.params]
    return it, [{"terms": dict(c.terms), "low": c.low, "high": c.high} for c in s.constraints]
'''
table("S7-SPC", 1, "hpo", "hpo", SPACE, [
    law("architect", "A neighbour is in the space and one step away in one setting", "s, v = space(g)\nfor n in s.neighbours(v):\n    d = [k for k in v if n[k] != v[k]]\n    if not s.contains(n) or len(d) != 1: return False\n    p = next(p for p in s.params if p.name == d[0]); x = values(p); i, j = (min(range(len(x)), key=lambda q: abs(x[q] - y) if not isinstance(p, Choice) else x[q] != y) for y in (n[d[0]], v[d[0]]))\n    if abs(i - j) != 1: return False\nreturn True"),
    law("architect", "If one point is the other's neighbour, the other is its own", "s, v = space(g); return all(any(near(m, v) for m in s.neighbours(n)) for n in s.neighbours(v))"),
    law("architect", "No neighbour is told twice and none is the point itself", "s, v = space(g); n = [repr(x) for x in s.neighbours(v)]; return len(n) == len(set(n)) and repr(v) not in n"),
    law("architect", "All neighbours inside the limits and the bounds are found", "s, v = space(g); n = 0\nfor p in s.params:\n    x = values(p); i = next(q for q, y in enumerate(x) if near(y, v[p.name]))\n    n += sum(0 <= j < len(x) and s.contains({**v, p.name: x[j]}) for j in (i - 1, i + 1))\nreturn len(s.neighbours(v)), n"),
    law("security", "A narrowed space never lets in a point the whole one refuses", "s, v = space(g); p = s.params[0]; x = values(p); i = g.randrange(len(x)); j = g.randrange(i, len(x)); t = s.narrow({p.name: {'low': x[i], 'high': x[j]}}); return all(s.contains(q) for q in (at(g, s) for _ in range(30)) if t.contains(q))"),
    law("architect", "A narrowed space keeps every point of the whole one within its limits", "s, v = space(g); p = s.params[0]; x = values(p); i = g.randrange(len(x)); j = g.randrange(i, len(x)); t = s.narrow({p.name: {'low': x[i], 'high': x[j]}}); return all(t.contains(q) == (s.contains(q) and x[i] - 1e-9 <= q[p.name] <= x[j] + 1e-9) for q in (at(g, s) for _ in range(30)))"),
    law("security", "No setting can be widened by narrowing it", "s, v = space(g); p = s.params[0]; return no(s.narrow, {p.name: {'high': p.high + p.step}}) and no(s.narrow, {p.name: {'low': p.low - p.step}})"),
    law("architect", "Narrowing by nothing changes nothing, and twice is once", "s, v = space(g); p = s.params[0]; o = {p.name: {'low': v[p.name]}}; return s.narrow({}) == s and s.narrow(o).narrow(o) == s.narrow(o)"),
    law("architect", "Tuning some settings with the rest held still is the whole space at those values", "s, v = space(g); k = g.sample(s.names(), g.randint(1, len(s.names()))); t = s.subset(k, v)\nif not set(k) & set('abc'): return True\nreturn all(t.contains({n: q[n] for n in k}) == s.contains({**v, **{n: q[n] for n in k}}) for q in (at(g, s) for _ in range(30)))"),
    law("architect", "The order of the settings tuned is the order asked for, and every one is there", "s, v = space(g); k = s.names(); g.shuffle(k); return s.subset(k).names() == k"),
    law("support", "A bound on a setting that is held still needs its value", "s, v = space(g); return no(s.subset, ['a']) and no(s.subset, ['a'], {'b': 'text', 'c': 1})"),
    law("architect", "A space told as plain data is the same space", "s, v = space(g); return space_from_plain(*plain(s)) == s"),
    law("architect", "A point with a setting missing or one too many is in no space", "s, v = space(g); w = dict(v); del w[g.choice(list(w))]; return s.contains(v) and not s.contains(w) and not s.contains({**v, 'more': 1})"),
    law("economist", "A bound times a positive number is the same bound", "s, v = space(g); c = s.constraints[0]; k = g.choice([0.5, 2, 10]); d = LinearConstraint({n: x * k for n, x in c.terms.items()}, c.low * k, c.high * k); return all(c.holds(q) == d.holds(q) for q in (at(g, s) for _ in range(30)))"),
    law("architect", "Without steps a neighbour stays within the limits and is never the point", "lo = g.uniform(-9, 9); hi = lo + g.uniform(0.001, 9); p = FloatParam('a', lo, hi); v = g.choice([lo, hi, g.uniform(lo, hi)]); n = p.neighbours(v); return 1 <= len(n) <= 2 and all(lo <= x <= hi and x != v for x in n)"),
    law("support", "A point outside the space has no neighbours: it is refused", "s, v = space(g); return no(s.neighbours, {**v, 'a': s.params[0].high + 100}) and no(s.neighbours, {**v, 'k': 'w'})"),
])

TRIES = HOLD + '''
import json, tempfile
from pathlib import Path
from hpo.core.tries import TryLedger, read_counts
def fresh(): return Path(tempfile.mkdtemp()) / "tries.json"
def keys(g, n=8): return {f"k{g.randint(0, 20)}" for _ in range(g.randint(0, n))}
'''
some = partial(law, n=25)  # each example writes files
table("S7-TRY", 1, "hpo", "hpo", TRIES, [
    some("data", "The count is the number of different tries, however they came in", "l = TryLedger(fresh()); a = [keys(g) for _ in range(5)]\nfor k in a: l.add('s', k)\nreturn l.count('s') == len(set().union(*a)) and l.keys('s') == set().union(*a)"),
    some("architect", "The file is the same whatever order the tries came in", "a = [keys(g) | {'x'} for _ in range(4)]; p, q = fresh(), fresh()\nfor k in a: TryLedger(p).add('s', k)\nfor k in reversed(a): TryLedger(q).add('s', k)\nreturn p.read_bytes() == q.read_bytes()"),
    some("data", "Adding what is there writes nothing", "p = fresh(); l = TryLedger(p); k = keys(g) | {'x'}; l.add('s', k); m = p.stat().st_mtime_ns; l.add('s', k); return p.stat().st_mtime_ns == m"),
    some("data", "One strategy's tries never change another's count", "l = TryLedger(fresh()); a, b = keys(g), keys(g); l.add('s', a); l.add('t', b); return [l.count('s'), l.count('t')], [len(a), len(b)]"),
    some("architect", "Two studies that share the file lose none of each other's tries", "p = fresh(); l, m = TryLedger(p), TryLedger(p); a = [keys(g) for _ in range(6)]\nfor i, k in enumerate(a): (l, m)[i % 2].add('s', k)\nreturn l.count('s') == m.count('s') == len(set().union(*a))"),
    some("security", "A file that lost a try is refused by whoever saw it", "p = fresh(); l = TryLedger(p); k = keys(g) | {'x', 'y'}; l.add('s', k); d = json.loads(p.read_text()); d['strategies']['s'].remove(g.choice(sorted(k))); p.write_text(json.dumps(d)); return refused(l.add, 's', ['new'], kind=RuntimeError) and refused(l.count, 's', kind=RuntimeError)"),
    some("architect", "A count without the lock is the count with it, and leaves no file behind", "p = fresh(); l = TryLedger(p)\nfor s in 'ab': l.add(s, keys(g) | {'x'})\nn = sorted(x.name for x in p.parent.iterdir()); return read_counts(p) == {s: l.count(s) for s in 'ab'} and sorted(x.name for x in p.parent.iterdir()) == n"),
    some("chaos", "A file cut short anywhere is refused and left as it is", "p = fresh(); l = TryLedger(p); l.add('s', keys(g) | {'x'}); b = p.read_bytes().rstrip(); c = b[:g.randint(0, len(b) - 1)]; p.write_bytes(c); return refused(TryLedger(p).add, 's', ['n']) and p.read_bytes() == c"),
    some("support", "A try without a name, or one text in place of a list, is refused and not counted", "l = TryLedger(fresh()); l.add('s', ['x']); return refused(l.add, 's', g.choice(['abc', [''], [1], [None]])) and refused(l.add, g.choice(['', ' s', 's ', None]), ['x']) and l.count('s') == 1"),
])

FIT = HOLD + '''
import numpy as np
import pandas as pd
from evaluator.core.overfitting import deflated_sharpe, pbo, plateau, retention, sharpe
def rets(g, n, mean=0.0005, sd=0.01): return pd.Series(np.random.default_rng(g.randint(0, 10**9)).normal(mean, sd, n))
def tries(g, k=None, n=160): return pd.DataFrame({i: rets(g, n, g.uniform(-0.001, 0.002)) for i in range(k or g.randint(2, 8))})
'''
fit = partial(law, n=40)
table("S7-FIT", 1, "evaluator", "evaluator", FIT, [
    fit("economist", "The chance of overfitting is between nought and one", "return 0 <= pbo(tries(g), 8) <= 1"),
    fit("architect", "The order of the tries does not change it", "m = tries(g); k = list(m.columns); g.shuffle(k); return pbo(m, 8), pbo(m[k], 8)"),
    fit("economist", "Returns all times a number give the same chance", "m = tries(g); return pbo(m, 8), pbo(m * 4, 8)"),
    fit("economist", "A try that is best every day is never overfit", "m = tries(g); m['best'] = m.max(axis=1) + 0.02; return pbo(m, 8), 0.0"),
    fit("data", "Days at the start that do not fill a block are left out, never the last ones", "m = tries(g, n=160); k = g.randint(1, 7); x = pd.concat([tries(g, m.shape[1], k), m], ignore_index=True); return pbo(x, 8), pbo(m, 8)"),
    fit("data", "A day on which one try has no return counts for none", "m = tries(g, n=168); i = g.sample(range(168), 8); x = m.copy()\nfor j in i: x.iloc[j, g.randrange(m.shape[1])] = np.nan\nreturn pbo(x, 8), pbo(m.drop(index=i), 8)"),
    fit("support", "Too few tries, days or blocks is refused, not a made-up chance", "m = tries(g); return refused(pbo, m[[0]], 8) and refused(pbo, m[:15], 8) and refused(pbo, m, g.choice([0, 1, 3, 7]))"),
    fit("economist", "More tries never make the best one look better", "x = rets(g, 300, 0.001); s = [g.uniform(-0.1, 0.2) for _ in range(6)]; n = g.randint(1, 500); return deflated_sharpe(x, s, n + g.randint(1, 500)) <= deflated_sharpe(x, s, n) + 1e-12"),
    fit("economist", "Returns all times a number give the same chance of a true gain", "x = rets(g, 300, 0.001); s = [g.uniform(-0.1, 0.2) for _ in range(6)]; return deflated_sharpe(x, s, 20), deflated_sharpe(x * 4, s, 20)"),
    fit("economist", "More widely spread tries never make the best one look better", "x = rets(g, 300, 0.001); s = [g.uniform(-0.05, 0.05) for _ in range(6)]; return deflated_sharpe(x, [v * 2 for v in s], 50) <= deflated_sharpe(x, s, 50) + 1e-12"),
    fit("economist", "One try is measured against nought: a gain is above a half, a loss below", "x = rets(g, 300, g.choice([-0.002, 0.002])); return (deflated_sharpe(x, [0.1], 1) > 0.5) == (x.mean() > 0)"),
    fit("architect", "The order of the days does not change a Sharpe ratio", "x = rets(g, 100); return [sharpe(x), deflated_sharpe(x, [0.1, 0.2], 9)], [sharpe(x[::-1]), deflated_sharpe(x[::-1], [0.1, 0.2], 9)]"),
    fit("data", "Days without a return are left out of every figure", "x = rets(g, 300); y = x.copy(); i = g.sample(range(300), 20); y.iloc[i] = np.nan; z = x.drop(index=i); return deflated_sharpe(y, [0.1, 0.2], 9), deflated_sharpe(z, [0.1, 0.2], 9)"),
    fit("economist", "The same gain every day keeps all of it out of sample", "x = pd.Series([g.uniform(0.0001, 0.002)] * g.randint(1550, 2600)); return retention(x, g.choice([0, 5, 20])), 1.0"),
    fit("market", "The days in the gap between training and test count in neither", "n, p = 252 * 6 + 30, g.randint(1, 30); x = rets(g, n, 0.001); y = x.copy(); y.iloc[252 * 5:252 * 5 + p] = 0.5; return retention(x, p), retention(y, p)"),
    fit("support", "Less than six years, or a loss in training, is refused", "return refused(retention, rets(g, g.randint(1, 252 * 6 - 1), 0.001), 0) and refused(retention, pd.Series([-0.001] * 1600), 0)"),
    fit("architect", "The share of good neighbours is a share, whatever their order, and grows with the tolerance", "v = [g.choice([g.uniform(0, 1), None, float('nan'), float('-inf')]) for _ in range(g.randint(1, 12))]; t = g.random(); w = v[:]; g.shuffle(w); a = plateau(1.0, v, t); return a == plateau(1.0, w, t) and 0 <= a <= plateau(1.0, v, t + 0.1) <= 1"),
    fit("architect", "Neighbours as good as the best are all good, and ones without a figure never are", "b = g.uniform(-5, 5); n = g.randint(1, 9); return [plateau(b, [b] * n, 0.0), plateau(b, [b] * n + [None, float('nan')] * n, 0.0)], [1.0, 1 / 3]"),
])
