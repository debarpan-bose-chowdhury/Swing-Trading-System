"""What the tuning tells a person: the study's report and page, the scores, and the ledger of all tries."""
# ruff: noqa: E501 - a row is one question and its answer

from tests.campaign.suite_002.ask import Raises, Row, table

TUNE = '''
import json, math, re, tempfile, threading
from pathlib import Path
from types import SimpleNamespace as NS
import numpy as np
from hpo.core import report as P
from hpo.core.objectives import DEFAULT_CAPS, GOALS, score
from hpo.core.runner import Outcome
from hpo.core.store import Busy
from hpo.core.study import StudySpec, load_study
from hpo.core.tries import TryLedger, read_counts
_T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
D = Path(_T.name).resolve()
def spec(goal="postTax.cagr", params=("a", "b"), **k): return StudySpec(**(dict(name="s1", strategy="mom", overlays=(), params={p: {} for p in params}, goal=goal, caps={}, sampler="tpe", tries=5, seed=1, workers=1) | k))
def rec(n, v=None, status="ok", plateau=False, a=1.0, b=2, **k): return dict(number=n, batch=0, plateau=plateau, status=status, value=v, params={"a": a, "b": b}, metrics={}, trades=3, error=None) | k
def check(ok, order=0, value=0.1, label="PBO", reason=None): return dict(value=value, limit=0.2, rule="at most", label=label, passed=ok, reason=reason)
class Gate:
    def __init__(self, **checks): self.checks, self.passed = checks, all(c["passed"] for c in checks.values())
    def failed(self): return [k for k, c in self.checks.items() if not c["passed"]]
def made(records, best=None, gate=None, code=0, message="done", used=False, defaults={"a": 1.0, "b": 3}, life=7, cmd="run --open-holdout", s=None, **k):
    out = Outcome(best, gate, sum(not r["plateau"] and r["status"] != "asked" for r in records), life, code, message, used)
    return P.build(s or spec(), records, out, defaults, life, cmd, **k)
def html(*a, **k): return P.html_page(made(*a, **k))
'''
T_ROWS = [
    Row("support", "The best so far follows the valid tries only", "m = made([rec(0, 0.1), rec(1, None, 'failed'), rec(2, 0.3), rec(3, 0.2), rec(4, 0.9, 'infeasible')]); r = [x['bestSoFar'] for x in m['progress']]", [0.1, 0.1, 0.3, 0.3, 0.3], "high"),
    Row("economist", "A goal to make small is shown in its own units and its best is the smallest", "m = made([rec(0, -5.0), rec(1, -3.0), rec(2, -4.0)], best=rec(1, -3.0), s=spec('postTax.ulcerIndex')); r = [m['summary']['bestValue'], m['summary']['direction'], [x['bestSoFar'] for x in m['progress']]]", [3.0, "min", [5.0, 3.0, 3.0]], "high"),
    Row("support", "Runs around the best try are in the table, not in the progress", "m = made([rec(0, 0.1), rec(1, 0.5, plateau=True)]); r = [len(m['progress']), len(m['trials']), m['warnings']['plateauRuns'], m['scatter']['a']]", [1, 2, 1, [[1.0, 0.1]]]),
    Row("security", "Only a passed study shows how to open the holdout", "b = rec(0, 0.1); r = [made([b], b, g)['holdoutCommand'] for g in (Gate(pbo=check(True)), Gate(pbo=check(False)), None)]", ["run --open-holdout", None, None], "high"),
    Row("security", "Tries counted in another ledger show no way to the holdout, even passed, and say why", "b = rec(0, 0.1); m = made([b], b, Gate(pbo=check(True)), ledger='C:/tmp/x.json'); r = [m['holdoutCommand'], 'no candidate' in m['summary']['ledgerWarning']]", [None, True], "high"),
    Row("economist", "The summary always names the lifetime tries beside the best", "b = rec(0, 0.1); m = made([b], b, Gate(pbo=check(True)), life=1234, openings=2); r = ['1234 lifetime tries for mom' in m['summary']['line'], 'holdout opened 2 times' in m['summary']['line'], '1 try in this study' in m['summary']['line']]", [True, True, True], "high"),
    Row("support", "A failed gate names the checks that failed", "b = rec(0, 0.1); m = made([b], b, Gate(pbo=check(False), dsr=check(False, label='deflated Sharpe'), keep=check(True, label='retention')), code=3); r = m['summary']['verdict']", {"status": "gate not met", "text": "gate not met: PBO and deflated Sharpe failed", "usedUp": False}, "high"),
    Row("support", "A stopped study and one where nothing qualified are told apart", "r = [made([], code=c, message='why')['summary']['verdict']['status'] for c in (1, 3)]", ["stopped", "no setting qualified"]),
    Row("support", "A search space that ran out is said", "b = rec(0, 0.1); r = made([b], b, Gate(pbo=check(True)), used=True)['summary']['verdict']['text']", "all four checks passed (the search space ran out first)"),
    Row("support", "A setting is moved only when it differs: 3 and 3.0 are the same, and so is a rounding's last digit", "b = rec(0, 0.1, a=0.1 + 0.2, b=3.0); m = made([b], b, defaults={'a': 0.3, 'b': 3}); r = [x['moved'] for x in m['best']]", [False, False]),
    Row("support", "Failed, broken-cap and unfinished tries are counted in words", "m = made([rec(0, 0.1), rec(1, None, 'failed'), rec(2, None, 'infeasible'), rec(3, None, 'infeasible'), rec(4, None, 'asked')])['warnings']; r = [m['failed'], m['infeasible'], m['infeasibleShare'], m['unfinished'], '2 of 4 tries (50%)' in m['messages'][1]]", [1, 2, 0.5, 1, True]),
    Row("data", "Numbers that are no numbers become empty, and the file reads back the same", "b = rec(0, 0.1, metrics={'x': float('nan'), 'y': np.float64('inf'), 'z': np.int64(3), 'w': np.bool_(True)}); m = made([b], b); p = P.write_json(m, D / 'r.json'); r = [m['trials'][0]['metrics'], json.loads(p.read_text()) == m]", [{"x": None, "y": None, "z": 3, "w": True}, True], "high"),
    Row("architect", "The page made from the saved file is the page made at first", "b = rec(0, 0.1); m = made([b, rec(1, 0.2, a=2.0)], b, Gate(z=check(True), a=check(False)), s=spec(params=('b', 'a'))); p = P.write_json(m, D / 'r.json'); r = P.html_page(json.loads(p.read_text())) == P.html_page(m)", True, "high"),
    Row("security", "An error text can't put a script or a link in the page", "h = html([rec(0, None, 'failed', error='<script>x</script> see https://evil.example/a?b=1')]); r = ['<script' in h, 'evil.example' in h, '(address left out)' in h]", [False, False, True], "high"),
    Row("security", "Nor can a setting's name or value", "h = html([rec(0, 0.1, params={'<b>x': '<img src=x>'})], s=spec(params=('<b>x',))); r = ['<b>x' in h, '<img' in h]", [False, False], "high"),
    Row("performance", "An error of twenty thousand letters does not hold the page up", "import time; b = rec(0, None, 'failed', error='a' * 20_000); t = time.process_time(); html([b]); r = time.process_time() - t < 1", True),
    Row("chaos", "A study without any try makes a page", "h = html([]); r = ['No try yet' in h, 'No feasible search try' in h, h.endswith('</html>\\n')]", [True, True, True], "high"),
    Row("chaos", "One try, or tries that are all alike, draw a chart without dividing by zero", "r = [html([rec(0, v)], rec(0, v)).count('nan') for v in (0.0, 0.1, -2.0)]", [0, 0, 0]),
    Row("support", "Settings that are words are drawn by name", "h = html([rec(0, 0.1, a='weekly'), rec(1, 0.2, a='monthly')]); r = ['>weekly</text>' in h, '>monthly</text>' in h]", [True, True]),
    Row("support", "A setting that is on, off or a number in different tries is drawn", "h = html([rec(0, 0.1, a=True), rec(1, 0.2, a=None), rec(2, 0.3, a=5)]); r = h.count('<circle') >= 3", True),
    Row("data", "Something the report can't hold is refused by its kind", "made([rec(0, 0.1, metrics={'x': {1, 2}})]); r = 1", Raises("set", "TypeError")),
]

SCORE = [
    Row("economist", "A goal without a value, or one that is no number, never wins", "g = GOALS['postTax.cagr']; r = [score(g, m, {}) for m in ({}, {'postTax.cagr': None}, {'postTax.cagr': float('nan')})]", [["-inf", False]] * 3, "high"),
    Row("economist", "Limits count both ends in", "g = GOALS['postTax.cagr']; c = {'exposure.investedShare': {'min': 0.2, 'max': 0.9}}; r = [score(g, {'postTax.cagr': 0.1, 'exposure.investedShare': x}, c)[1] for x in (0.19, 0.2, 0.9, 0.91)]", [False, True, True, False], "high"),
    Row("economist", "A run whose limit can't be checked is not valid", "g = GOALS['postTax.cagr']; r = score(g, {'postTax.cagr': 0.5}, DEFAULT_CAPS)[1]", False, "high"),
    Row("economist", "A goal to make small scores its negative, and zero is shown as zero", "g = GOALS['postTax.ulcerIndex']; s = score(g, {'postTax.ulcerIndex': 4.0}, {})[0]; r = [s, g.shown(s), math.copysign(1, g.shown(0.0))]", [-4.0, 4.0, 1.0]),
    Row("economist", "Every goal's smallest step that counts is above zero", "r = all(g.tolerance > 0 for g in GOALS.values())", True, "low"),
]

LEDGER = [
    Row("economist", "A try counts once, however often it is made", "q = TryLedger(D / 't.json'); r = [q.add('mom', ['a', 'b']), q.add('mom', ['b', 'c']), q.add('low', ['a']), q.count('mom')]", [2, 3, 1, 3], "high"),
    Row("economist", "Another ledger object sees the count, a new strategy has none", "TryLedger(D / 't.json').add('mom', ['a']); q = TryLedger(D / 't.json'); r = [q.count('mom'), q.count('new'), read_counts(D / 't.json')]", [1, 0, {"mom": 1}]),
    Row("security", "Tries taken out of the file during a run are noticed", "q = TryLedger(D / 't.json'); q.add('mom', ['a', 'b']); (D / 't.json').write_text(json.dumps({'strategies': {'mom': ['a']}})); q.count('mom'); r = 1", Raises("shrank", "RuntimeError"), "high"),
    Row("security", "A ledger deleted during a run is noticed", "q = TryLedger(D / 't.json'); q.add('mom', ['a']); (D / 't.json').unlink(); q.add('mom', ['b']); r = 1", Raises("shrank", "RuntimeError"), "high"),
    Row("chaos", "A ledger cut short is refused, not begun anew", "p = D / 't.json'; TryLedger(p).add('mom', ['a', 'b']); t = p.read_text()[:-9]; p.write_text(t)\ntry: TryLedger(p).add('mom', ['c']); a = 'taken'\nexcept ValueError: a = 'refused'\nr = [a, p.read_text() == t]", ["refused", True], "high"),
    Row("data", "A strategy named twice in the file is refused", "(D / 't.json').write_text('{\"strategies\": {\"m\": [\"a\"], \"m\": []}}'); read_counts(D / 't.json'); r = 1", Raises("twice"), "high"),
    Row("data", "One text in place of a list of tries is refused, and so is an empty name", "q = TryLedger(D / 't.json')\ndef no(*a):\n    try: q.add(*a); return False\n    except ValueError: return True\nr = [no('mom', 'abc'), no('mom', ['']), no('', ['a']), no(' mom', ['a']), (D / 't.json').exists()]", [True, True, True, True, False]),
    Row("chaos", "Four processes that add at once lose no try", "import os, subprocess, sys; p = D / 't.json'; c = f'import sys; sys.path.insert(0, {os.getcwd()!r}); from pathlib import Path; from hpo.core.tries import TryLedger; [TryLedger(Path({str(p)!r}), wait=60).add(\\'mom\\', [sys.argv[1] + str(n)]) for n in range(10)]'; ps = [subprocess.Popen([sys.executable, '-c', c, x]) for x in 'abcd']; codes = [q.wait() for q in ps]; r = [codes, TryLedger(p).count('mom')]", [[0, 0, 0, 0], 40], "high"),
    Row("chaos", "A dry look at the counts makes no file and no lock", "r = [read_counts(D / 'no.json'), list(D.iterdir())]", [{}, []]),
    Row("support", "A strategy with a name outside English is kept as it is", "p = D / 't.json'; TryLedger(p).add('größe', ['a']); r = [read_counts(p), p.read_bytes().isascii()]", [{"größe": 1}, True], "low"),
]

STUDY = TUNE + '''
import os
os.chdir(D)
def load(**k):
    (D / "s.json").write_text(json.dumps({"name": "s1", "strategy": "mom", "params": {"a": {}}, "tries": 5} | k)); return load_study("s.json")
def why(**k):
    try: load(**k); return "ok"
    except ValueError as e: return str(e).split(":")[0]
'''
S_ROWS = [
    Row("support", "A study names what is wrong by its field", "r = [why(tries=0), why(tries=2.5), why(tries=True), why(params={}), why(goal='profit'), why(sampler='luck'), why(name='S 1'), why(workers=0), why(seed=-1), why(overlays='x.json')]", ["tries", "tries", "tries", "params", "goal", "sampler", "name", "workers", "seed", "overlays"], "high"),
    Row("economist", "A study can tighten the least share invested, not loosen it", "r = [load(caps={'exposure.investedShare': {'min': 0.5}}).caps['exposure.investedShare'], why(caps={'exposure.investedShare': {'min': 0.1}}), why(caps={'exposure.longestCashSessions': {'max': 300}})]", [{"min": 0.5}, "caps.exposure.investedShare", "caps.exposure.longestCashSessions"], "high"),
    Row("economist", "Limits a study does not name are still there", "r = load(caps={'postTax.maxDrawdown': {'min': -0.3}}).caps", {"exposure.investedShare": {"min": 0.2}, "exposure.longestCashSessions": {"max": 252}, "postTax.maxDrawdown": {"min": -0.3}}, "high"),
    Row("data", "A least above the most, or a limit that is no number, is refused", "r = [why(caps={'postTax.cagr': {'min': 0.3, 'max': 0.1}}), why(caps={'postTax.cagr': {'min': 'x'}}), why(caps={'postTax.cagr': {}}), why(caps={'luck': {'min': 1}})]", ["caps.postTax.cagr", "caps.postTax.cagr", "caps.postTax.cagr", "caps"]),
    Row("data", "A key nobody knows is refused by name", "load(trys=9); r = 1", Raises("trys")),
    Row("security", "A study outside the working folder is refused", "load_study('../s.json'); r = 1", Raises("inside the working directory"), "high"),
    Row("data", "Two settings tied together must be two, and different", "r = [why(params={'a': {'settings': ['x']}}), why(params={'a': {'settings': ['x', 'x']}}), why(params={'a': {'settings': ['x', 'y']}}), why(params={'a': {'step': 1}})]", ["params.a.settings", "params.a.settings", "ok", "params.a"]),
    Row("chaos", "A study cut short, empty, or a list is refused in one line", "def no(t):\n    (D / 's.json').write_text(t)\n    try: load_study('s.json'); return 'ok'\n    except ValueError as e: return 'refused' if '\\n' not in str(e) and 's.json' in str(e) else str(e)\nr = [no(t) for t in ('', '{\"name\":', '[]', '[' * 100000)]", ["refused"] * 4, "high"),
]

table("S6-TUN", 1, "the tuning's report", "hpo", TUNE, T_ROWS)
table("S6-SCO", 1, "the tuning's scores", "hpo", TUNE, SCORE)
table("S6-TRY", 1, "the ledger of all tries", "hpo", TUNE, LEDGER)
table("S6-STU", 1, "a study's file", "hpo", STUDY, S_ROWS)
