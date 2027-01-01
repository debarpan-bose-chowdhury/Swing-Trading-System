"""One run at a time: the lock of market data, the portfolio and the tuning, each layer's own copy asked the same questions."""
# ruff: noqa: E501 - a row is one question and its answer

from tests.campaign.suite_002.ask import Raises, Row, table

COMMON = '''
import os, subprocess, sys, tempfile, threading, time
from pathlib import Path
_T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
D = Path(_T.name).resolve()
L, G = D / ".lock", D / ".lock.takeover"
ME = str(os.getpid())
def take(p=L, **k):
    """'held' when the lock can be taken, else the refusal in short."""
    try:
        with exclusive_lock(p, **k): return "held" if Path(p).read_text() == ME else "not mine"
    except Busy as e: return "guard" if "taken over" in str(e) else "no id" if "no process id" in str(e) else "busy"
def old(p, days=400): t = time.time() - days * 86400; os.utime(p, (t, t))
def dead():
    p = subprocess.Popen([sys.executable, "-c", "pass"]); p.wait(); return str(p.pid)
class other:
    """A process that is alive while the block runs."""
    def __enter__(self): self.p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]); return str(self.p.pid)
    def __exit__(self, *a): self.p.kill(); self.p.wait()
'''
ROWS = [
    Row("chaos", "Bytes that are no text, from before the PC started: taken over, not a crash", "L.write_bytes(bytes([255, 254, 0, 200] * 8)); old(L); r = take()", "held", "high"),
    Row("chaos", "Bytes that are no text, written today: refused with what to do, not a crash", "L.write_bytes(bytes([255, 254, 0, 200] * 8)); r = take()", "no id", "high"),
    Row("chaos", "A take-over file of bytes that are no text, from before the PC started, blocks nobody", "L.write_text(dead()); G.write_bytes(bytes([255, 200] * 8)); old(G); r = [take(), G.exists()]", ["held", False], "high"),
    Row("data", "Digits of another script, a sign or a number too long are no process id", "def f(t): L.write_text(t, encoding='utf-8'); return take()\nr = [f(t) for t in ('\\u0661\\u0662', '-5', '12345678901', '4294967296', '1 2', '0x10')]", ["no id"] * 6),
    Row("chaos", "A dead run's lock is taken over, a living run's is not", "L.write_text(dead()); a = take()\nwith other() as p: L.write_text(p); b = take()\nr = [a, b]", ["held", "busy"], "high"),
    Row("chaos", "A lock holding this process's number that this process did not take is an old one", "L.write_text(ME); r = take()", "held"),
    Row("chaos", "A take-over a living process is doing is left to it", "L.write_text(dead())\nwith other() as p: G.write_text(p); r = take()", "guard", "high"),
    Row("chaos", "A take-over cut short by a crash is cleared", "L.write_text(dead()); G.write_text(dead()); r = [take(), sorted(x.name for x in D.iterdir())]", ["held", []], "high"),
    Row("architect", "The same lock asked for inside itself is refused at once, however long the wait", "t = time.monotonic()\nwith exclusive_lock(L): a = take(wait=30)\nr = [a, time.monotonic() - t < 5, take()]", ["busy", True, "held"], "high"),
    Row("architect", "The same file under another spelling is the same lock", "with exclusive_lock(L): r = [take(D / 'x' / '..' / '.lock'), take(Path(str(L).upper()))]", ["busy", "busy"], "high"),
    Row("architect", "Two locks beside each other do not disturb each other", "with exclusive_lock(L): r = [take(D / 'b.lock'), L.exists()]", ["held", True]),
    Row("chaos", "A lock another run has replaced stays that run's when this one ends", "with other() as p:\n    with exclusive_lock(L): L.unlink(); L.write_text(p)\n    r = L.read_text() == p", True, "high"),
    Row("chaos", "A lock somebody deleted by hand does not make the end of the run fail", "with exclusive_lock(L): L.unlink()\nr = [L.exists(), take()]", [False, "held"]),
    Row("support", "Leftovers of dead runs go, those of a living run and strangers' files stay", "with other() as p:\n    d = dead(); mine = [f'..lock.{d}.1.tmp', f'..lock.takeover.{d}.1.tmp']; keep = [f'..lock.{p}.1.tmp', '..lock.notes.tmp']\n    for n in mine + keep: (D / n).write_text('x')\n    take(); r = [[(D / n).exists() for n in mine], [(D / n).exists() for n in keep]]", [[False, False], [True, True]]),
    Row("chaos", "A folder where the lock should be is refused, and stays", "L.mkdir(); r = [take(), L.is_dir()]", ["busy", True]),
    Row("chaos", "Eight threads after one dead lock: never two at once, and each works or is refused", "L.write_text(dead()); n, top, out = [0], [0], []\ndef f():\n    try:\n        with exclusive_lock(L, wait=20): n[0] += 1; top[0] = max(top[0], n[0]); time.sleep(0.02); n[0] -= 1; out.append(1)\n    except Busy: out.append(0)\nts = [threading.Thread(target=f) for _ in range(8)]; [t.start() for t in ts]; [t.join() for t in ts]; r = [top[0], len(out), sum(out) >= 1]", [1, 8, True], "high"),
]
OWN = '''
from marketdata.storage.lock import WriterLock
W = D / "writer.lock"
def lock(hours=2.0): return WriterLock(D, hours)
'''
W_ROWS = [
    Row("architect", "The writer's lock is held inside the block only", "k = lock(); a = k.held()\nwith k: b = k.held()\nr = [a, b, k.held(), W.exists()]", [False, True, False, False]),
    Row("chaos", "A lock removed during a long run is noticed before the next write", "with lock() as k: W.unlink(); k.refresh()\nr = 1", Raises("no longer", "Busy"), "high"),
    Row("chaos", "A lock another run took meanwhile is noticed, and left to it", "k = lock(); k.__enter__(); W.write_text('999999')\ntry: k.refresh(); a = 'fine'\nexcept Busy: a = 'busy'\nk.__exit__(); r = [a, W.read_text()]", ["busy", "999999"], "high"),
    Row("support", "Each write sets the lock's age back to now", "with lock() as k: old(W); k.refresh(); r = time.time() - W.stat().st_mtime < 60", True),
    Row("chaos", "A clock set back does not date the lock before it was taken", "with lock() as k: t = time.time() + 7200; os.utime(W, (t, t)); k.refresh(); r = abs(W.stat().st_mtime - t) < 2", True),
    Row("support", "A lock held longer than expected says for how many hours", "with other() as p: W.write_text(p); t = time.time() + 1; os.utime(W, (t, t)); import marketdata.storage.lock as m; m._reused = lambda *a: False; t -= 5 * 3600; os.utime(W, (t, t)); lock().__enter__()\nr = 1", Raises("for 5.0 hours", "Busy")),
    Row("chaos", "Leaving a lock that was never got removes nobody's lock", "W.write_text(ME); lock().__exit__(); r = W.exists()", True),
]
AP_ROWS = ROWS[:3]

table("S6-LMD", 1, "market data's lock", "marketdata", COMMON + "from marketdata.errors import Busy\nfrom marketdata.storage.lock import exclusive_lock\n", ROWS)
table("S6-LPF", 1, "the portfolio's lock", "portfolio", COMMON + "from portfolio.errors import Busy\nfrom portfolio.files import exclusive_lock\n", ROWS)
table("S6-LHP", 1, "the tuning's lock", "hpo", COMMON + "from hpo.core.store import Busy, exclusive_lock\n", ROWS)
table("S6-LAP", 1, "the Engine's lock and odd bytes", "app", COMMON + "from app.cli import Busy\nfrom app.fileio import exclusive_lock\n", AP_ROWS)
table("S6-LWR", 1, "the writer's lock in a long run", "marketdata", COMMON + "from marketdata.errors import Busy\n" + OWN, W_ROWS)
