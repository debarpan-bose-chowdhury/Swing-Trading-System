"""Two programs at the same moment, outside the portfolio's record: the lock file of three layers, the market data store and the risk
manager's record. Every one is a real process that holds, waits, races or is killed."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law

PROGRAMS = HOLD + '''
import json, os, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = os.getcwd(); _T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True); T = Path(_T.name)
def folder(): return Path(tempfile.mkdtemp(dir=T))
class Program:
    """A process that runs code with a job (a dict); say() is its next line, go() lets it on, kill() stops it where it is."""
    def __init__(self, code, **job):
        head = "import json, os, sys, time\\nfrom pathlib import Path\\nsys.path[:0] = json.loads(sys.argv[1]); job = json.loads(sys.argv[2])\\ndef say(*x): print(*x, flush=True)\\ndef hold(x): say(x); sys.stdin.readline()\\nsay(os.getpid())\\n"
        self.p = subprocess.Popen([sys.executable, "-c", head + code, json.dumps([p or ROOT for p in sys.path]), json.dumps(job, default=str)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.pid = self.say()  # its own: on Windows the process started here is the launcher of the environment's Python
    def say(self):
        line = self.p.stdout.readline().strip()
        if not line: raise RuntimeError(f"the program ended: {self.p.stderr.read()[-400:]}")
        return line
    def go(self): self.p.stdin.write("\\n"); self.p.stdin.flush(); return self
    def kill(self): self.p.kill(); self.p.communicate(); return self  # its output ends with the program, a moment after the launcher
    def end(self): out, err = self.p.communicate(timeout=120); return out.strip().splitlines()
'''
LOCK = PROGRAMS + '''
from {module} import exclusive_lock
TAKE = """
from {module} import exclusive_lock
if job.get('start'): hold('ready')
t = time.monotonic()
try:
    with exclusive_lock(Path(job['path']), wait=job.get('wait', 0)): hold('held')
    say('left')
except Exception as e: say(type(e).__name__, round(time.monotonic() - t, 2), e)
"""
COUNT = """
from {module} import exclusive_lock
n = Path(job['path'] + '.count'); inside = Path(job['path'] + '.inside')
for _ in range(job['times']):
    with exclusive_lock(Path(job['path']), wait=90):
        inside.touch(exist_ok=False); x = int(n.read_text()); time.sleep(0.003); n.write_text(str(x + 1)); inside.unlink()
say('done')
"""
def taker(path, **k): return Program(TAKE, path=path, **k)
def held(path, **k): p = taker(path, **k); assert p.say() == "held"; return p
def dead(path): held(path).kill(); assert path.exists(); return path
'''
LAYERS = {"app.fileio": ("app", "The engine"), "marketdata.storage.lock": ("marketdata", "Market data"), "portfolio.files": ("portfolio", "The portfolio")}
first = 32
for module, (project, name) in LAYERS.items():
    table("S10-TWO", first, project, project, LOCK.replace("{module}", module), [
        law("chaos", f"{name}'s lock: a second program is refused at once, the holder is named and keeps it", "p = folder() / 'w.lock'; a = held(p); b = taker(p).say(); ok = b.startswith('Busy') and float(b.split()[1]) < 1 and a.pid in b and p.exists(); a.go(); return ok and a.say() == 'left'", n=1),
        law("chaos", f"{name}'s lock: the next program takes over from a killed one", "p = dead(folder() / 'w.lock'); a = held(p); pid = p.read_text(); a.go(); return a.pid in pid and a.say() == 'left' and not p.exists()", n=1),
        law("chaos", f"{name}'s lock: a program that waits gets it as soon as it is free", "p = folder() / 'w.lock'; a = held(p); b = taker(p, wait=60); time.sleep(1.5); a.go(); a.say(); t = time.time(); return b.say() == 'held' and time.time() - t < 10 and bool(b.go())", n=1),
        law("chaos", f"{name}'s lock: a program whose patience ends is refused, and the holder keeps it", "p = folder() / 'w.lock'; a = held(p); b = taker(p, wait=1).say(); return b.startswith('Busy') and 0.9 <= float(b.split()[1]) < 10 and a.pid in p.read_text() and bool(a.go())", n=1),
        law("chaos", f"{name}'s lock: five programs that count together lose no count and are never inside at once", "p = folder() / 'w.lock'; Path(f'{p}.count').write_text('0'); q = [Program(COUNT, path=p, times=15) for _ in range(5)]; said = [x.end() for x in q]; return (said, int(Path(f'{p}.count').read_text())), ([['done']] * 5, 75)", n=1),
        law("chaos", f"{name}'s lock: of six programs that find a dead one's lock, one takes it", "p = dead(folder() / 'w.lock'); q = [taker(p, start=True) for _ in range(6)]; [x.say() for x in q]; [x.go() for x in q]; said = [x.say() for x in q]; [x.go() for x, s in zip(q, said) if s == 'held']; return [s.split()[0] for s in said].count('held') == 1 and all(s == 'held' or s.startswith('Busy') for s in said) or said", n=3),
        law("chaos", f"{name}'s lock: a program that holds it already is refused without the wait", "p = folder() / 'w.lock'; t = time.time()\nwith exclusive_lock(p):\n    try:\n        with exclusive_lock(p, wait=30): return 'taken twice'\n    except Exception as e: return type(e).__name__ == 'Busy' and time.time() - t < 5 and p.exists()", n=1),
        law("chaos", f"{name}'s lock: after two kills and a normal run the folder holds nothing", "d = folder(); p = d / 'w.lock'; dead(p); dead(p); a = held(p); a.go(); a.say(); return [x.name for x in d.iterdir()], []", n=1),
    ])
    first += 8

STORE = PROGRAMS + '''
import pandas as pd
from marketdata.core.models import Instrument
from marketdata.storage.duckdb_store import Store
WRITE = """
import pandas as pd
from marketdata.storage.duckdb_store import Store
try:
    s = Store.open(Path(job['home']), read_only=False, wait_seconds=job.get('wait', 60))
    if job.get('run'): s.start_run(job['run'])
    with s.hold():
        for i, (day, close) in enumerate(job['days']):
            with s.write(day, 9) as w:
                w.upsert_bars(pd.DataFrame([dict(symbol='AAA', date=day, open=close, high=close, low=close, close=close, prev_close=close, volume=1, value=close, open_interest=None)]), 't'); w.set_mark('m', day)
                if job.get('inside') == i: hold('inside')
            if job.get('between') == i: hold('between')
    say('done')
except Exception as e: say(type(e).__name__, e)
"""
READ = """
from marketdata.storage.duckdb_store import Store
say('start')
try:
    with Store.open(Path(job['home']), wait_seconds=job.get('wait', 60)) as s:
        b = s.bars(None, None, None); say(json.dumps([[str(d)[:10] for d in b.date], s.mark('m')]))
        if job.get('hold'): hold('reading')
except Exception as e: say(type(e).__name__, e)
"""
D1, D2, D3 = "2026-09-23", "2026-09-24", "2026-09-25"
def store():
    """A store with one stock and its bar of D1."""
    h = folder() / "md"
    with Store.open(h, read_only=False) as s:
        with s.write(None, 1) as w: w.upsert_instruments([Instrument("AAA", "equity", listed="2010-01-04")])
    return h if writer(h, [[D1, 10.0]]).end() == ["done"] else None
def writer(h, days, **k): return Program(WRITE, home=h, days=days, **k)
def reader(h, **k): r = Program(READ, home=h, **k); assert r.say() == "start"; return r
def now(h):
    with Store.open(h) as s: return [[str(d)[:10] for d in s.bars(None, None, None).date], s.mark("m")]
ONE, TWO = [[D1], D1], [[D1, D2], D2]
'''
table("S10-TWO", 56, "marketdata", "marketdata", STORE, [
    law("architect", "A reader that comes during a write waits and then sees the whole write", "h = store(); w = writer(h, [[D2, 11.0]], inside=0); w.say(); r = reader(h); time.sleep(1); w.go(); return json.loads(r.say()), TWO", n=1),
    law("architect", "A reader whose patience ends during a write is told so, and the write lands", "h = store(); w = writer(h, [[D2, 11.0]], inside=0); w.say(); said = reader(h, wait=1).say(); w.go(); w.end(); return said.startswith('Busy') and now(h) == TWO or said", n=1),
    law("architect", "A write that comes while a reader is open waits for it and then lands", "h = store(); r = reader(h, hold=1); seen = json.loads(r.say()); r.say(); w = writer(h, [[D2, 11.0]]); time.sleep(1.5); r.go(); return (seen, w.end(), now(h)), (ONE, ['done'], TWO)", n=1),
    law("architect", "A write whose patience ends while a reader is open changes nothing and leaves no lock", "h = store(); r = reader(h, hold=1); r.say(); r.say(); said = writer(h, [[D2, 11.0]], wait=1).end(); r.go(); r.end(); return said[0].startswith('Busy') and now(h) == ONE and not (h / 'writer.lock').exists() or said", n=1),
    law("architect", "A program killed inside a write leaves the store as before, and the next one carries on", "h = store(); w = writer(h, [[D2, 11.0]], inside=0); w.say(); w.kill(); a = now(h); return (a, writer(h, [[D2, 11.0]]).end(), now(h)), (ONE, ['done'], TWO)", n=1),
    law("architect", "A program killed inside its second write keeps the first and none of the second", "h = store(); w = writer(h, [[D2, 11.0], [D3, 12.0]], inside=1); w.say(); w.kill(); return now(h), TWO", n=1),
    law("architect", "Between two writes of one run another writer is refused and the run is named", "h = store(); w = writer(h, [[D2, 11.0], [D3, 12.0]], between=0); w.say(); said = writer(h, [[D3, 99.0]]).end()[0]; w.go(); ok = said.startswith('Busy') and w.pid in said; return ok and w.end() == ['done'] or said", n=1),
    law("architect", "Between two writes of one run a reader sees the first, whole, and nothing of the second", "h = store(); w = writer(h, [[D2, 11.0], [D3, 12.0]], between=0); w.say(); seen = json.loads(reader(h).say()); w.go(); w.end(); return (seen, now(h)), (TWO, [[D1, D2, D3], D3])", n=1),
    law("architect", "Four readers at once give one answer", "h = store(); q = [reader(h) for _ in range(4)]; return [json.loads(x.say()) for x in q], [ONE] * 4", n=1),
    law("architect", "A run killed while marked as running is closed as failed by the next run", "h = store(); w = writer(h, [[D2, 11.0]], run=5, inside=0); w.say(); w.kill(); writer(h, [[D2, 11.0]], run=6).end()\nwith Store.open(h) as s: r = s.runs().set_index('run_id'); return r.status[5], 'failed'", n=1),
])

RISK = PROGRAMS + '''
import copy
from datetime import datetime
from risk.store.sqlite import RiskStore
from tests.risk.factory import EXAMPLE
def account(heat): return json.dumps(EXAMPLE | {"heatCapPct": heat})
VALUES = {"values/live_rules.json": "{}", "values/simple.json": "{}"}
WRITE = """
from datetime import datetime
from risk.store.sqlite import RiskStore
with RiskStore.open(Path(job['home']), readonly=False) as s:
    if job.get('stop'):
        seen = []
        def step(sql):
            seen.append(sql)
            if sql.startswith('COMMIT') and any(x.startswith('INSERT INTO accepted') for x in seen): hold('inside')
        s._con.set_trace_callback(step)
    if job.get('start'): hold('ready')
    try:
        if 'heat' in job: say('accepted', s.accept(job['heat'], job['values'], datetime(2026, 12, 22, 9), expected_version=job['was']).version_no)
        for d in job.get('days', []): s.record_review('live', d, job.get('run', 'r'), json.dumps(dict(day=d)))
        if 'days' in job: say('done')
    except Exception as e: say(type(e).__name__, e)
"""
def risk_home():
    h = folder() / "risk"; h.mkdir()
    with RiskStore.open(h, readonly=False) as s: s.accept(account(0.12), VALUES, datetime(2026, 12, 22, 8), expected_version=None)
    return h
def accepts(h, heat, was=1, **k): return Program(WRITE, home=h, heat=account(heat), values=VALUES, was=was, **k)
def state(h):
    with RiskStore.open(h) as s: a = s.accepted(); return a.version_no, json.loads(a.account_text)["heatCapPct"], s.verify(), s._con.execute("SELECT count(*) FROM reviews").fetchone()[0]
DATES = [f"2026-{m:02d}-{d:02d}" for m in range(1, 5) for d in (5, 6, 7)]
'''
table("S10-TWO", 66, "risk", "risk", RISK, [
    law("architect", "Two acceptances shown against the same version: one is recorded, the other refused, and the record verifies", "h = risk_home(); q = [accepts(h, x, start=1) for x in (0.10, 0.08)]; [x.say() for x in q]; [x.go() for x in q]; said = [x.say() for x in q]; won = [i for i, s in enumerate(said) if s == 'accepted 2']; return len(won) == 1 and said[1 - won[0]].startswith('Refused') and state(h) == (2, (0.10, 0.08)[won[0]], [], 0) or said", n=3),
    law("architect", "Four programs that record reviews at once lose none, and the record verifies", "h = risk_home(); q = [Program(WRITE, home=h, days=DATES, run=f'r{i}', start=1) for i in range(4)]; [x.say() for x in q]; [x.go() for x in q]; return ([x.end() for x in q], state(h)), ([['done']] * 4, (1, 0.12, [], 48))", n=1),
    law("architect", "A program killed just before an acceptance commits leaves the old one, and the next acceptance works", "h = risk_home(); p = accepts(h, 0.10, stop=1); p.say(); p.kill(); a = state(h); return (a, accepts(h, 0.08).end(), state(h)), ((1, 0.12, [], 0), ['accepted 2'], (2, 0.08, [], 0))", n=1),
    law("architect", "Two programs that record the same review at once: it is recorded once", "h = risk_home(); q = [Program(WRITE, home=h, days=DATES[:3], start=1) for _ in range(2)]; [x.say() for x in q]; [x.go() for x in q]; return ([x.end() for x in q], state(h)), ([['done']] * 2, (1, 0.12, [], 3))", n=2),
    law("architect", "A backup taken while another program writes is whole", "h = risk_home(); p = Program(WRITE, home=h, days=DATES, start=1); p.say(); p.go()\nwith RiskStore.open(h, readonly=False) as s: b = [s.backup(f'2026-12-{d}') for d in (20, 21, 22)]\np.end(); out = []\nfor x in b:\n    k = folder(); (k / h.joinpath('risk.sqlite').name).write_bytes(x.read_bytes())\n    with RiskStore.open(k) as s: out.append(s.verify())\nreturn out, [[], [], []]", n=1),
])
