"""A full disk, at every place a layer writes: the file that was there stays whole, nothing half written counts, the trouble is said, and
the next try with room does the rest. SQLite's own limit on a file's pages gives its real "database or disk is full"."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law
from tests.campaign.suite_009.days import WORLD
from tests.campaign.suite_010.chain import PRELUDE as DAY
from tests.campaign.suite_010.locks import RISK

once = lambda *a, **k: law(*a, n=1, **k)
few = lambda *a, n=2, **k: law(*a, n=n, **k)

FILES = HOLD + '''
import builtins, errno, os, tempfile
from pathlib import Path
import {module} as F
_T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
def room(): return Path(tempfile.mkdtemp(dir=_T.name))
def no_space(*a, **k): raise OSError(errno.ENOSPC, "No space left on device")
class Full:
    """The disk is full from one step of the write on: opening the new file, writing it, flushing it, or putting it in place."""
    def __init__(self, step): self.step = step
    def __enter__(self):
        self.was = (builtins.open, os.fsync, os.replace)
        if self.step == "fsync": os.fsync = no_space
        if self.step == "replace": os.replace = no_space
        if self.step in ("open", "write"):
            def opened(p, mode="r", *a, **k):
                if "w" not in mode: return self.was[0](p, mode, *a, **k)
                if self.step == "open": no_space()
                f = self.was[0](p, mode, *a, **k); real = f.write
                class Half:
                    def write(s, d): real(d[:len(d) // 2]); f.flush(); no_space()
                    def __enter__(s): return s
                    def __exit__(s, *e): f.close()
                    def __getattr__(s, n): return getattr(f, n)
                return Half()
            builtins.open = opened
    def __exit__(self, *e): builtins.open, os.fsync, os.replace = self.was
def attempt(step, f, *a):
    with Full(step):
        try: f(*a); return "written"
        except OSError as e: return e.errno
'''
MODULES = {"app.fileio": ("app", "The Engine"), "marketdata.files": ("marketdata", "Market data"), "portfolio.files": ("portfolio", "The portfolio"), "strategy_sdk.files": ("strategy_sdk", "The strategy's memory")}
STEPS = {"open": "before the first byte", "write": "half way through", "fsync": "at the flush", "replace": "when the new file takes the old one's place"}
first = 1
for module, (project, name) in MODULES.items():
    rows = []
    for step, when in STEPS.items():
        rows += [
            once("chaos", f"{name}: the disk fills {when}: the old file is as it was, no other file is left, and the error says so", f"d = room(); p = d / 'a.json'; F.write_text_atomic(p, 'old'); e = attempt({step!r}, F.write_text_atomic, p, 'new' * 50); return (e, p.read_text(), [x.name for x in d.iterdir()]), (errno.ENOSPC, 'old', ['a.json'])"),
            once("chaos", f"{name}: the disk fills {when} of a file's first write: there is no file, and the next write with room makes it", f"d = room(); p = d / 'sub' / 'a.json'; e = attempt({step!r}, F.write_text_atomic, p, 'new'); a = p.exists(); F.write_text_atomic(p, 'new'); return (e, a, p.read_text(), [x.name for x in p.parent.iterdir()]), (errno.ENOSPC, False, 'new', ['a.json'])"),
        ]
    table("S11-FUL", first, project, project, FILES.replace("{module}", module), rows)
    first += len(rows)

NIGHT = WORLD + '''
import sqlite3, errno
import portfolio.store.sqlite as P
def no_space(*a, **k): raise OSError(errno.ENOSPC, "No space left on device")
class Full:
    """No room for one of the sync's writes."""
    def __init__(s, w, what): s.w, s.what = w, what
    def __enter__(s):
        s.was = (sm.write_text_atomic, sm.exports.refresh, P.sqlite3.connect); con = s.w.env.store._con
        if s.what == "reply": sm.write_text_atomic = no_space
        if s.what == "record": con.execute(f"PRAGMA max_page_count={con.execute('PRAGMA page_count').fetchone()[0]}")
        if s.what == "copies": sm.exports.refresh = no_space
        if s.what == "backup":
            def small(*a, **k):
                c = s.was[2](*a, **k); c.execute("PRAGMA max_page_count=2"); return c
            P.sqlite3.connect = small
    def __exit__(s, *e):
        sm.write_text_atomic, sm.exports.refresh, P.sqlite3.connect = s.was; s.w.env.store._con.execute("PRAGMA max_page_count=1073741823")
def evening(g, what, again):
    """Days of trading; on one evening there is no room for `what`; with room again the same evening (or only the next day) it goes on."""
    w = World(g); light(False); os.fsync = lambda *a: None; w.said = []
    try:
        w.trade("AAA", "BUY", 100); w.trade("BBB", "BUY", 200); w.sync(); w.night(); plain(w, 0); w.night(); w.some()
        w.trade("CCC", "BUY", 20000, False)
        for i in range(40): w.trade("CCC", "BUY", 5, False)
        with Full(w, what):
            try: w.sync(); w.said = [w.reports[-1].status(), " ".join(w.reports[-1].lines) + str(w.reports[-1].error)]
            except Exception as e: w.said = ["raised", f"{type(e).__name__}: {e}"]
        w.sound = w.env.store.verify().ok; w.left = sorted(p.name for p in w.env.home.rglob("*.tmp*"))
        if again: w.sync()
        w.night(); plain(w, 1); w.night(); w.rest(); return w
    finally: light()
def after(g, look, *a):
    w = evening(g, *a)
    try: return look(w)
    finally: w.close()
'''
WRITES = {"reply": "the broker's raw reply", "record": "the record", "copies": "the spreadsheet copies", "backup": "the record's backup"}
rows = []
for what, name in WRITES.items():
    rows += [
        few("chaos", f"No room for {name}: the record is whole and no half file is left", f"return after(g, lambda w: ((w.sound, w.left), (True, [])), {what!r}, True)"),
        few("chaos", f"No room for {name}, then room the same evening: the record ends at the broker's shares and verifies", f"return after(g, lambda w: ((shares(w), w.env.store.verify().ok), ((w.qty, w.qty), True)), {what!r}, True)"),
        few("chaos", f"No room for {name}, room only the next day: the record ends at the broker's shares and verifies", f"return after(g, lambda w: ((shares(w), w.env.store.verify().ok), ((w.qty, w.qty), True)), {what!r}, False)"),
        few("support", f"No room for {name}: the evening does not pass as if nothing had happened", f"return after(g, lambda w: (w.said[0] != 'ok' or 'failed' in w.said[1] or 'not written' in w.said[1].lower(), w.said, True) == (True, w.said, True), {what!r}, True)"),
    ]
rows += [
    few("support", "No room for the record's backup: the day's sync still counts as done, with a line in the mail, as documented", "return after(g, lambda w: ((w.said[0], 'Backup or purge failed' in w.said[1]), ('ok', True)), 'backup', True)", severity="medium"),
    few("support", "No room for the spreadsheet copies: the record has the day, and the mail names the copies", "return after(g, lambda w: ((w.said[0], 'Exports not written' in w.said[1]), ('partial', True)), 'copies', True)"),
]
table("S11-FUL", 33, "portfolio", "portfolio", NIGHT, rows)

RECORD = RISK + '''
import sqlite3
import risk.store.sqlite as R
def size(s): return s._con.execute("PRAGMA page_count").fetchone()[0]
def tight(h, do):
    """One write into a record that may not grow."""
    with RiskStore.open(h, readonly=False) as s:
        s._con.execute(f"PRAGMA max_page_count={size(s)}")
        try: do(s); return "written"
        except Exception as e: return str(e)
def review(s, d="2026-12-23", n=200000): s.record_review("live", d, "r", json.dumps({"pad": "x" * n}))
def accept(s): s.accept(account(0.08), {**VALUES, "values/simple.json": json.dumps({"pad": "x" * 200000})}, datetime(2026, 12, 23, 9), expected_version=1)
def small_backup(h, d):
    with RiskStore.open(h, readonly=False) as s:
        real = R.sqlite3.connect
        def small(*a, **k): c = real(*a, **k); c.execute("PRAGMA max_page_count=2"); return c
        R.sqlite3.connect = small
        try: s.backup(d); return "written"
        except Exception as e: return str(e)
        finally: R.sqlite3.connect = real
'''
table("S11-FUL", 51, "risk", "risk", RECORD, [
    once("chaos", "No room for a review: it is refused, and the risk record verifies without it", "h = risk_home(); a = state(h); t = tight(h, review); return (t, state(h)), (t if 'full' in t else 'full', a)"),
    once("chaos", "No room for a review, then room: the same review is recorded once", "h = risk_home(); tight(h, review)\nwith RiskStore.open(h, readonly=False) as s: review(s); review(s)\nreturn state(h), (1, 0.12, [], 1)"),
    once("chaos", "No room for an acceptance: the old account stays in force and the record verifies", "h = risk_home(); a = state(h); t = tight(h, accept); return (t, state(h)), (t if 'full' in t else 'full', a)"),
    once("chaos", "No room for an acceptance, then room: it is the next version, with no number skipped", "h = risk_home(); tight(h, accept)\nwith RiskStore.open(h, readonly=False) as s: accept(s)\nreturn state(h), (2, 0.08, [], 0)"),
    once("chaos", "No room for the risk record's backup: the day before's backup is whole and the record verifies", "h = risk_home()\nwith RiskStore.open(h, readonly=False) as s: b = s.backup('2026-12-22')\nx = b.read_bytes(); t = small_backup(h, '2026-12-23'); return (t != 'written', b.read_bytes() == x, state(h)[2]), (True, True, [])"),
    once("chaos", "No room for a second backup of one day: the first one of that day is still whole", "h = risk_home()\nwith RiskStore.open(h, readonly=False) as s: b = s.backup('2026-12-23'); review(s)\nt = small_backup(h, '2026-12-23'); k = folder() / 'risk'; k.mkdir(); (k / 'risk.sqlite').write_bytes(b.read_bytes()); return (t != 'written', state(k)), (True, (1, 0.12, [], 0))"),
    once("chaos", "A backup that had no room is no backup: it is not taken for the newest good copy", "h = risk_home()\nwith RiskStore.open(h, readonly=False) as s: s.backup('2026-12-22')\nsmall_backup(h, '2026-12-23'); b = sorted((h / 'backups').glob('risk_*.sqlite'))[-1]; k = folder() / 'risk'; k.mkdir(); (k / 'risk.sqlite').write_bytes(b.read_bytes()); return state(k), (1, 0.12, [], 0)", severity="medium"),
    once("chaos", "Four evenings without room, then room: every review since is recorded and the record verifies", "h = risk_home(); [tight(h, lambda s, d=d: review(s, d)) for d in DATES[:4]]; Program(WRITE, home=h, days=DATES[:6]).end(); return state(h), (1, 0.12, [], 6)"),
])

ENGINE = HOLD + DAY + '''
import errno, shutil
from pathlib import Path
from app.services import run as R
from app import fileio
def no_space(*a, **k): raise OSError(errno.ENOSPC, "No space left on device")
def evening(what):
    """Friday's run without room for `what`, then the run again with room. (the first report, its mail, the signals after each, the world's facts)"""
    w, held, cash, flow = day(())
    try:
        was = {"json": R.write_json, "state": R.sdk.StateStore.save, "tree": shutil.copytree, "page": R.daily_report.write}; n = [0]
        def third(path, obj, *a, **k): return no_space() if what in Path(path).name else was["json"](path, obj, *a, **k)
        if what in ("signals_", "finished_"): R.write_json = third
        if what == "memory": R.sdk.StateStore.save = no_space
        if what == "backup": shutil.copytree = no_space
        if what == "page": R.daily_report.write = no_space
        try:
            try: one = w.run_risk(); said = (one.status(), one.digest(NOW)[1] + str(one.error))
            except Exception as e: said = ("raised", f"{type(e).__name__}: {e}")
        finally: R.write_json, R.sdk.StateStore.save, shutil.copytree, R.daily_report.write = was["json"], was["state"], was["tree"], was["page"]
        a = facts(w); w.run_risk(); return said, a, facts(w)
    finally: w.doCleanups()
def facts(w):
    s = w.signals(); return dict(orders=sorted((x["ticker"], x["side"], x["qty"]) for x in s["actions"]) if s else None, intents=sorted((e.payload["ticker"], e.payload["side"], e.payload["qty"]) for e in w.intents()), navs=len(w.nav_rows()), memory=w.memory() is not None, done=(w.risk / "signals" / f"finished_{FRIDAY}.json").exists(), page=(w.risk / "reports" / f"report_{FRIDAY}.html").exists())
def good():
    w, held, cash, flow = day(())
    try: w.run_risk(); return facts(w)
    finally: w.doCleanups()
'''
SPOTS = {"signals_": "the signal file", "memory": "the strategy's memory", "backup": "the evening's copies", "page": "the report page", "finished_": "the mark that the day is done"}
rows = []
for what, name in SPOTS.items():
    rows += [
        once("chaos", f"The Engine has no room for {name}; the run again with room ends as an evening without trouble", f"return evening({what!r})[2], good()"),
        once("support", f"The Engine has no room for {name}: the mail says so, or the run does not end well", f"(s, t), a, b = evening({what!r}); return s != 'ok' or 'failed' in t.lower() or 'not written' in t.lower()"),
        once("chaos", f"The Engine has no room for {name}: no order is in the record twice, before or after", f"x, a, b = evening({what!r}); return [len(set(v['intents'])) == len(v['intents']) for v in (a, b)], [True, True]"),
    ]
rows += [once("market", f"The Engine has no room for {name}: the orders are written all the same", f"(s, t), a, b = evening({what!r}); return (a['orders'], a['intents']), (b['orders'], b['intents'])") for what, name in SPOTS.items() if what in ("backup", "page", "finished_")]
table("S11-FUL", 61, "app", "app", ENGINE, rows)
