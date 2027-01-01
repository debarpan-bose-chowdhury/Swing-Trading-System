"""Two programs at the same moment, as real processes: a reader while another writes, two writers, and a writer killed at every single
statement of its night. A reader sees a whole night or none of it, no night is lost or written twice, and the next run carries on."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import law
from tests.campaign.suite_009.record import RECORD

TOGETHER = RECORD + '''
import os, subprocess, threading, time
FOLDER = str(home()); ROOT = os.getcwd()
CHILD = """
import json, sys
from pathlib import Path
sys.path[:0] = json.loads(sys.argv[1]); job = json.loads(Path(sys.argv[2]).read_text(encoding='utf-8'))
from portfolio.api import RunRecord, open_portfolio
from portfolio.core.events import Event
h, stop = Path(job['home']), job['stop']
def hold(what): print(what, flush=True); sys.stdin.readline()
def rr(n): return RunRecord(f'r{n}', 'test', f'2026-01-01T{n // 60:02d}:{n % 60:02d}:00', f'2026-01-01T{n // 60:02d}:{n % 60:02d}:30', 'ok', {})
for n, night in job['nights']:
    with open_portfolio('t', h, readonly=False) as p:
        store = p._store if hasattr(p, '_store') else next(v for v in vars(p).values() if hasattr(v, '_con')); count = [0]; wrote = [False]
        def step(sql):
            count[0] += 1; wrote[0] = wrote[0] or sql.startswith('INSERT INTO events')
            if count[0] == stop or (stop == -1 and wrote[0] and sql.startswith('COMMIT')): hold(sql.split()[0])
        store._con.set_trace_callback(step)
        p.record([Event(*e) for e in night], rr(n)); store._con.set_trace_callback(None)
print('done', count[0], flush=True)
"""
class Writer:
    """Another process that writes nights (number, events); with stop it halts just before that statement until let go or killed."""
    def __init__(self, h, nights, stop=0):
        f = Path(tempfile.mkdtemp(dir=_T.name)) / "job.json"
        f.write_text(json.dumps(dict(home=str(h), stop=stop, nights=[[n, [[e.portfolio, e.part, e.day, e.kind, e.key, dict(e.payload), e.source, e.run_id] for e in es]] for n, es in nights])), encoding="utf-8")
        self.p = subprocess.Popen([sys.executable, "-c", CHILD, json.dumps([p or ROOT for p in sys.path]), str(f)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    def said(self): return self.p.stdout.readline().split()
    def go(self): self.p.stdin.write("\\n"); self.p.stdin.flush()
    def end(self): out, err = self.p.communicate(timeout=60); return self.p.returncode, err.strip().splitlines()[-1:]
    def kill(self): self.p.kill(); self.p.communicate()
MORE = [ev('CashFlow', D(310), 'extra', source='MANUAL', type='DEPOSIT', amount=5.0)]
def two_nights(g):
    """A record with its first nights, the night to come, and the books before and after it."""
    ns = cut(g, tale(g)); k = g.randint(1, len(ns) - 1) if len(ns) > 1 else 0; h = home(); write(h, ns[:k] or ns[:1]); k = max(k, 1)
    new = ns[k] if k < len(ns) else [ev("Dividend", D(300), "late", source="STORE_ACTION", ticker="AAA", perShare=1.0)]
    return h, k, new, straight(sum(ns[:k], [])), straight([*sum(ns[:k], []), *new])
def halted(g, part):
    """A writer halted at a share (0 to 1) of its statements, the first BEGIN included; at 1 just before the night's COMMIT."""
    h, k, new, a, b = two_nights(g)
    if part == 1: w = Writer(h, [(50, new)], -1); assert w.said() == ["COMMIT"]; return h, k, new, a, b, w
    x = Path(shutil.copytree(h, home() / "x")); w = Writer(x, [(50, new)]); n = int(w.said()[1]); w.end()
    w = Writer(h, [(50, new)], max(1, round(part * n))); w.said(); return h, k, new, a, b, w
'''
at = {"at its very start": 0.0, "a quarter through": 0.25, "halfway": 0.5, "three quarters through": 0.75, "just before it commits": 1}
rows = []
for when, part in at.items():
    rows += [
        law("chaos", f"A writer killed {when}: the record is that of the night before, whole", f"h, k, new, a, b, w = halted(g, {part}); w.kill(); return (now(h), fine(h)), (a, True)", n=1),
        law("chaos", f"After a writer killed {when}, the same night runs and nothing is lost or doubled", f"h, k, new, a, b, w = halted(g, {part}); w.kill(); m = put(h, new, 60); return (now(h), fine(h), m), (b, True, len(new))", n=1),
        law("architect", f"A reader beside a writer that is {when} sees the night before, and after it the new one", f"h, k, new, a, b, w = halted(g, {part}); x = now(h); w.go(); r = w.end(); return (x, now(h), r[0]), (a, b, 0)", n=1),
        law("architect", f"A reader left open from before sees the new night once it is written, never half of it (writer {when})", f"h, k, new, a, b, w = halted(g, {part})\nwith open_portfolio('t', h) as p: x = snap(p.book()); w.go(); r = w.end(); y = snap(p.book())\nreturn (x, y, r[0]), (a, b, 0)", n=1),
        law("support", f"A copy of the record made beside a writer that is {when} is whole", f"h, k, new, a, b, w = halted(g, {part}); d = home() / 'portfolio.sqlite'\nwith SqliteStore.open(h, readonly=True) as s: s.backup(d)\nw.go(); w.end(); return (now(d.parent), fine(d.parent)), (a, True)", n=1),
    ]
rows += [
    law("architect", "Two writers of different nights at once: each is in or refused as busy, and a second try brings in the rest", "h, k, new, a, b = two_nights(g); x, y = Writer(h, [(50, new)]), Writer(h, [(51, MORE)]); r = [x.end(), y.end()]; fair = all(c == 0 or 'busy' in str(e).lower() for c, e in r) and any(c == 0 for c, _ in r); put(h, new, 60); put(h, MORE, 61); return (fair, now(h)['cash'], now(h)['pieces'], fine(h)), (True, round(b['cash'] + 5.0, 2), b['pieces'], True)", n=2),
    law("architect", "Two writers of the same night at once: it is in once", "h, k, new, a, b = two_nights(g); x, y = Writer(h, [(50, new)]), Writer(h, [(51, new)]); r = [x.end(), y.end()]; return (all(c == 0 or 'busy' in str(e).lower() for c, e in r), now(h), fine(h)), (True, b, True)", n=2),
    law("support", "A second writer beside one halfway is refused as busy, names the process, and writes once it is gone", "h, k, new, a, b, w = halted(g, 0.5)\ntry: put(h, MORE, 70); said = 'let in'\nexcept Exception as e: said = f'{type(e).__name__} {str(w.p.pid) in str(e) or \"process\" in str(e)}'\nw.go(); w.end(); m = put(h, MORE, 71); return (said, m, now(h)['cash'], fine(h)), ('Busy True', 1, round(b['cash'] + 5.0, 2), True)", n=1),
    law("chaos", "A writer killed while a reader has the record open: the reader goes on, and the next night is written", "h, k, new, a, b, w = halted(g, 0.5)\nwith open_portfolio('t', h) as p: x = snap(p.book()); w.kill(); y = snap(p.book()); put(h, new, 60); z = snap(p.book())\nreturn (x, y, z), (a, a, b)", n=1),
    law("chaos", "Killed again and again, each time a little later, the night is in once at the end", "h, k, new, a, b = two_nights(g)\nfor stop in (1, 2, 4, 6):\n    w = Writer(h, [(50, new)], stop); w.said(); w.kill()\n    if now(h) not in (a, b): return False\nput(h, new, 60); return (now(h), fine(h)), (b, True)", n=1),
    law("support", "Four readers at once give one answer while nights are written", "h, k, new, a, b, w = halted(g, 0.5); out = []; ts = [threading.Thread(target=lambda: out.append(now(h))) for _ in range(4)]; [t.start() for t in ts]; [t.join() for t in ts]; w.go(); w.end(); return out, [a] * 4", n=1),
]
table("S10-TWO", 1, "portfolio", "portfolio", TOGETHER, rows)
