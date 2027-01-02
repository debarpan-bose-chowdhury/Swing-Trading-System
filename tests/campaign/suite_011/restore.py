"""Putting files back from a backup: the portfolio's record through the real daily sync, and the risk manager's record."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law
from tests.campaign.suite_009.days import WORLD
from tests.campaign.suite_009.record import RECORD
from tests.campaign.suite_010.locks import RISK as RISK_RECORD

BACK = WORLD + '''
import shutil
from contextlib import closing
import sqlite3
FILE = "portfolio.sqlite"
_trade = World.trade
def real_trade(w, t, side, qty, mine=True):
    """Nobody sells what the broker does not hold, whatever a restored record says."""
    qty = qty if side == "BUY" else min(qty, w.qty[t])
    if qty: _trade(w, t, side, qty, mine)
World.trade = real_trade
def kept(w): return sorted((w.env.home / "backups").glob("portfolio_*.sqlite"))
def lose(w, how):
    """The record is lost or damaged while nothing runs."""
    w.env.store.close(); f = w.env.home / FILE
    for x in ("-wal", "-shm"): (w.env.home / (FILE + x)).unlink(missing_ok=True)
    if how == "gone": f.unlink()
    elif how == "empty": f.write_bytes(b"")
    elif how == "cut": f.write_bytes(f.read_bytes()[: f.stat().st_size // 2])
    elif how == "noise": b = bytearray(f.read_bytes()); b[:] = bytes(w.g.randrange(256) for _ in range(len(b))); f.write_bytes(bytes(b))
    elif how == "typed":
        with closing(sqlite3.connect(f)) as c:
            for (n,) in c.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall(): c.execute(f"DROP TRIGGER {n}")
            c.execute("UPDATE events SET payload = replace(payload, 'AAA', 'ZZZ') WHERE seq = 1"); c.commit()
def put_back(w, nights): shutil.copyfile(kept(w)[-1 - nights], w.env.home / FILE); w.env.store = SqliteStore.open(w.env.home); w.fast()
def story(g, story, how="gone", nights=0, before=5, after=3):
    """Days of trading with the real backups, the loss one evening, the file of `nights` nights ago put back, and some more days."""
    w = World(g); light(False); os.fsync = lambda *a: None; sm.exports.refresh = lambda *a, **k: None
    try:
        w.trade("AAA", "BUY", 100); w.trade("BBB", "BUY", 200); w.sync(); w.night()
        for i in range(before): story(w, i); w.night()
        w.was = [snap(w), len(w.events())]; lose(w, how); put_back(w, nights); w.back = [snap(w), len(w.events())]
        for i in range(after): plain(w, i); w.night()
        w.rest(); return w
    finally: light()
def snap(w): return json.loads(json.dumps(w.book().snapshot()))
def told(w): return [f.split(":")[0].split()[0] for r in w.reports for f in r.lines if f.startswith(("MISSED", "UNSEEDED"))]
def ok(w): return all(r.status() == "ok" for r in w.reports[-4:]) and w.env.store.verify().ok
def after(g, look, *a, **k):
    w = story(g, *a, **k)
    try: return look(w)
    finally: w.close()
def opens(g, how, backups=True):
    """What opening the lost record says."""
    w = World(g); light(False)
    try:
        w.trade("AAA", "BUY", 100); w.sync(); lose(w, how)
        if not backups: shutil.rmtree(w.env.home / "backups")
        try:
            w.env.store = SqliteStore.open(w.env.home); v = w.env.store.verify(); return "ok" if v.ok else str(v)
        except Exception as e: return f"{type(e).__name__}: {e}"
    finally:
        light()
        try: w.close()
        except Exception: pass
'''
LOST = {"gone": "is gone", "empty": "is empty", "cut": "is cut in half", "noise": "holds noise", "typed": "was changed by hand"}
few = lambda *a, n=2, **k: law(*a, n=n, **k)
rows = []
for how, name in LOST.items():
    rows += [
        few("support", f"The record {name}: it is never taken for a new one", f"said = opens(g, {how!r}); return said != 'ok'", n=1) if how != "gone" else
        few("support", "The record is gone while backups are there: a new empty one is not started in its place", "said = opens(g, 'gone'); return ['backups' in said, said], [True, said]", n=1),
        few("chaos", f"The record {name} and last night's backup is put back: nothing was lost", f"return after(g, lambda w: (w.back, w.was), plain, {how!r})"),
        few("chaos", f"The record {name} and last night's backup is put back: the days after end at the broker's shares", f"return after(g, lambda w: (shares(w), ok(w)) == ((w.qty, w.qty), True) or (shares(w), ok(w), w.reports[-1].lines), plain, {how!r})"),
    ]
WEEKS = {"plain": "buys and sells", "mixed": "trades of both parts", "twice": "two syncs a day", "reopened": "a restart every night", "torn": "syncs that stop half way", "no_trades": "days without a trade book"}
for kind, name in WEEKS.items():
    for nights in (1, 3):
        rows.append(few("chaos", f"After {name}, the backup of {nights} night{'s' * (nights > 1)} earlier is put back: the record comes to the broker's shares again", f"return after(g, lambda w: (shares(w), ok(w)) == ((w.qty, w.qty), True) or (shares(w), ok(w), w.reports[-1].lines), {kind}, nights={nights})"))
ACTIONS = {"Split": "one('Split', ratio=two)", "Bonus": "one('Bonus', ratio=up)", "Dividend": "one('Dividend', perShare=2.0)", "late Bonus": "one('Bonus', ratio=up, told=lag)"}
for kind, code in ACTIONS.items():
    for nights in (1, 3):
        rows.append(few("market", f"A {kind} in the days a backup of {nights} night{'s' * (nights > 1)} earlier does not hold: the record comes to the broker's shares again", f"return after(g, lambda w: (shares(w), ok(w)) == ((w.qty, w.qty), True) or (shares(w), ok(w), w.reports[-1].lines), {code}, nights={nights}, before=4)"))
table("S11-RST", 1, "portfolio", "portfolio", BACK, rows)

FILES = RECORD + '''
import io, os
from contextlib import redirect_stderr, redirect_stdout
from portfolio import cli
def nights(g, n=10, least=4):
    """A life of at least `least` nights, in a home with the backup of every night."""
    while True:
        ns = cut(g, tale(g, n))
        if len(ns) >= least: break
    h = home(); (h / "backups").mkdir(); books = []
    for i, p in enumerate(ns):
        put(h, p, i); books.append(now(h))
        with SqliteStore.open(h) as s: s.backup(copy_of(h, i))
    return h, ns, books
def copy_of(h, i): return h / "backups" / f"portfolio_2026-09-{i + 1:02d}.sqlite"
def killed(h, parts, first=50):
    """What a power cut leaves: the files as they are while a program is still writing."""
    k = home()
    with open_portfolio("t", h, readonly=False) as p:
        for i, x in enumerate(parts): p.record(x, rr(first + i))
        for f in h.glob("portfolio.sqlite*"):
            if not f.name.endswith("-shm"): shutil.copyfile(f, k / f.name)
    shutil.copytree(h / "backups", k / "backups"); return k
def aside(h): [f.replace(f.with_name("old" + f.name)) for f in h.glob("portfolio.sqlite-*")]
def back(h, i): aside(h); shutil.copyfile(copy_of(h, i), h / "portfolio.sqlite"); return h
def spoil(h, how, g):
    f = h / "portfolio.sqlite"; b = f.read_bytes() if f.exists() else b""
    if how == "gone": f.unlink()
    else: f.write_bytes({"empty": b"", "cut": b[:len(b) // 2], "noise": bytes(g.randrange(256) for _ in range(len(b))), "text": b"a page of text"}[how])
def told(h, *words):
    """(exit code, what was said) of one command on a home."""
    o, e = io.StringIO(), io.StringIO()
    with redirect_stdout(o), redirect_stderr(e): code = cli.main(list(words), env={"PORTFOLIO_HOME": str(h), "MARKETDATA_HOME": str(h / "none")})
    return code, o.getvalue() + e.getvalue()
'''
HOWS = {"gone": "is gone", "empty": "is empty", "cut": "is cut in half", "noise": "holds noise", "text": "holds a page of text"}
rows = [
    few("chaos", "A program killed after its writes: every written night is there at the next start", "h, ns, b = nights(g); k = home(); write(k, ns[:2]); (k / 'backups').mkdir(); k = killed(k, ns[2:]); return [now(k), fine(k)], [b[-1], True]"),
    few("chaos", "After a kill, the guide's steps give exactly the backup's record", "h, ns, b = nights(g); i = g.randrange(len(ns) - 1); k = home(); write(k, ns[:-1]); shutil.copytree(h / 'backups', k / 'backups'); k = back(killed(k, ns[-1:]), i); return [now(k), fine(k)], [b[i], True]"),
    few("support", "Every night's backup is that night's record", "h, ns, b = nights(g); return [now(back(h, i)) for i in range(len(ns))], b"),
    few("support", "Every night's backup verifies by itself in another folder", "h, ns, b = nights(g); out = []\nfor i in range(len(ns)):\n    k = home(); shutil.copyfile(copy_of(h, i), k / 'portfolio.sqlite'); out.append([now(k), fine(k)])\nreturn out, [[x, True] for x in b]"),
    few("support", "A backup put back and the lost nights written again is the whole record", "h, ns, b = nights(g); i = g.randrange(len(ns) - 1); back(h, i); write(h, ns[i + 1:], 60); return [now(h), fine(h)], [b[-1], True]"),
    few("support", "A backup put back and every night sent again adds only what was lost", "h, ns, b = nights(g); i = g.randrange(len(ns) - 1); back(h, i); k = write(h, ns, 60); return [k[:i + 1], now(h), fine(h)], [[0] * (i + 1), b[-1], True]"),
    few("support", "Backups put back three times in a row, each older, leave nothing of the newer ones", "h, ns, b = nights(g); back(h, 2); back(h, 1); back(h, 0); return [now(h), fine(h)], [b[0], True]"),
    few("support", "Going back and then forward again to a newer backup gives the newer record", "h, ns, b = nights(g); back(h, 0); back(h, len(ns) - 1); return [now(h), fine(h)], [b[-1], True]"),
    few("architect", "Reading a backup in place leaves its file as it was", "h, ns, b = nights(g); k = home(); f = k / 'portfolio.sqlite'; shutil.copyfile(copy_of(h, 1), f); x = f.read_bytes(); now(k); fine(k); return f.read_bytes() == x"),
    few("chaos", "A backup that stopped half way leaves the night before's good copy, and the next one works", "h, ns, b = nights(g); x = copy_of(h, 1).read_bytes()\nwith SqliteStore.open(h) as s:\n    real = os.replace\n    def stop(*a): raise OSError('disk full')\n    os.replace = stop\n    try: no(s.backup, copy_of(h, 1))\n    finally: os.replace = real\n    same = copy_of(h, 1).read_bytes() == x; s.backup(copy_of(h, 1))\nreturn [same, now(back(h, 1))], [True, b[-1]]"),
    few("support", "A restored record takes a day it never had, and its own backup holds it", "h, ns, b = nights(g); back(h, 1); put(h, ns[2], 70)\nwith SqliteStore.open(h) as s: s.backup(h / 'backups' / 'portfolio_2026-10-01.sqlite')\nk = home(); shutil.copyfile(h / 'backups' / 'portfolio_2026-10-01.sqlite', k / 'portfolio.sqlite'); return now(k), b[2]"),
    few("security", "A restored record still refuses a changed or a deleted row", "h, ns, b = nights(g); back(h, 1)\nwith closing(sqlite3.connect(h / 'portfolio.sqlite')) as c: return no(c.execute, \"UPDATE events SET day = '2020-01-01'\") and no(c.execute, 'DELETE FROM events')"),
]
for how, name in HOWS.items():
    rows += [
        few("support", f"The record {name}: a write is refused and nothing new is started over the backups", f"h, ns, b = nights(g); spoil(h, {how!r}, g); return no(put, h, ns[0], 80) and no(put, h, ns[0], 81) and no(now, h)", n=2),
        few("support", f"The record {name}: `verify` ends with 1, names the file and where the backups are", f"h, ns, b = nights(g); spoil(h, {how!r}, g); c, t = told(h, 'verify'); return (c == 1 and 'portfolio.sqlite' in t and 'backups' in t and 'Traceback' not in t, t), (True, t)", n=1),
        few("support", f"The record {name}: `status` names the file, without a traceback", f"h, ns, b = nights(g); spoil(h, {how!r}, g); c, t = told(h, 'status'); return (c == {0 if how == 'gone' else 1} and 'portfolio.sqlite' in t and 'Traceback' not in t) or (c, t)", n=1),
        few("chaos", f"The record {name}: the newest backup put back is the whole record again", f"h, ns, b = nights(g); spoil(h, {how!r}, g); back(h, len(ns) - 1); return [now(h), fine(h), told(h, 'verify')[0]], [b[-1], True, 0]", n=2),
    ]
table("S11-RST", 36, "portfolio", "portfolio", FILES, rows)

RISKS = RISK_RECORD + '''
import io, shutil, sqlite3
from contextlib import closing, redirect_stderr, redirect_stdout
from risk import cli
def day(i): return f"2026-12-{i + 1:02d}"
def kept(n=4, pad=0):
    """A record of n evenings, each with a review and its backup."""
    h = risk_home(); states = []
    for i in range(n): review(h, day(i), pad); states.append(state(h))
    return h, states
def review(h, d, pad=0, copy=True):
    with RiskStore.open(h, readonly=False) as s: s.record_review("live", d, "r", json.dumps({"day": d, "pad": "x" * pad})); copy and s.backup(d)
def back(h, i): shutil.copyfile(h / "backups" / f"risk_{day(i)}.sqlite", h / "risk.sqlite"); return h
def spoil(h, how):
    f = h / "risk.sqlite"; b = f.read_bytes()
    if how == "gone": f.unlink()
    elif how == "typed":
        with closing(sqlite3.connect(f)) as c:
            for (n,) in c.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall(): c.execute(f"DROP TRIGGER {n}")
            c.execute("UPDATE reviews SET review_json = '{}' WHERE seq = 2"); c.commit()
    else: f.write_bytes({"empty": b"", "cut": b[:len(b) // 2], "noise": os.urandom(len(b))}[how])
def told(h, *words):
    o, e = io.StringIO(), io.StringIO()
    with redirect_stdout(o), redirect_stderr(e): code = cli.main(list(words), env={"RISK_HOME": str(h), "STRATEGY_HOME": str(h / "none")})
    return code, o.getvalue() + e.getvalue()
def no(f, *a, **k):
    try: f(*a, **k)
    except Exception: return True
    return False
def whole(h):
    with closing(sqlite3.connect(h / "risk.sqlite")) as c: return c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
MID = """
import sqlite3
from risk.store.sqlite import RiskStore
s = RiskStore.open(Path(job['home']), readonly=False); s._con.execute('PRAGMA cache_size=1')  # a large write reaches the file before its commit
s._con.set_trace_callback(lambda q: q.startswith('COMMIT') and hold('inside'))
s.record_review('live', '2026-12-28', 'z', json.dumps(dict(pad='y' * 200000)))
"""
def killed(h): p = Program(MID, home=h); p.say(); p.kill(); return (h / "risk.sqlite-journal").exists()
'''
DAMAGE = {"gone": "is gone", "empty": "is empty", "cut": "is cut in half", "noise": "holds noise", "typed": "was changed by hand"}
once = lambda *a, **k: law(*a, n=1, **k)
rows = [
    once("support", "Every evening's backup of the risk record is that evening's record", "h, s = kept(); return [state(back(h, i)) for i in range(4)], s"),
    once("support", "A risk backup put back takes the lost reviews again and verifies", "h, s = kept(); back(h, 1); review(h, day(2)); review(h, day(3)); return state(h), s[3]"),
    once("support", "A risk backup put back takes a new acceptance as its next version", "h, s = kept(); back(h, 1); return (accepts(h, 0.08).end(), state(h)[:3]), (['accepted 2'], (2, 0.08, []))"),
    once("support", "An acceptance made after the backup is gone with it: the older version is in force and `verify` does not say ok", "h, s = kept(); accepts(h, 0.08).end(); back(h, 3); c, t = told(h, 'verify'); return state(h)[:2] == (1, 0.12) and c == 1 and 'accept' in t"),
    once("chaos", "A program killed in the middle of a large write: the next start has the record of before", "h, s = kept(pad=3000); j = killed(h); return (j, state(h), whole(h)), (True, s[3], True)"),
    once("chaos", "A write was killed and the newest backup is put back as the hint says: the file is whole and is the backup", "h, s = kept(pad=3000); [review(h, f'2027-01-{d:02d}', 3000, False) for d in range(1, 29)]; j = killed(h); j and (h / 'risk.sqlite-journal').replace(h / 'old-journal'); back(h, 3); x = state(h); return (j, x, whole(h)), (True, s[3], True)", severity="medium"),
    once("chaos", "A write was killed and the backup is put back: the next review is recorded and the file is still whole", "h, s = kept(pad=3000); killed(h); state(h); back(h, 3); review(h, '2027-01-04'); x = state(h); return (x[2], x[3], whole(h)), ([], 5, True)"),
    once("support", "Two backups on one day: the later one is the one kept", "h, s = kept(2); review(h, day(5), copy=False)\nwith RiskStore.open(h, readonly=False) as x: x.backup(day(1))\nback(h, 1); return state(h)[3], 3"),
]
for how, name in DAMAGE.items():
    rows += [
        once("support", f"The risk record {name}: no run takes an account from it", f"h, s = kept(); spoil(h, {how!r})\ndef read():\n    with RiskStore.open(h) as x:\n        bad, last = x.verified_accepted()\n        if bad or last is None: raise ValueError(bad)\nreturn no(read)"),
        once("support", f"The risk record {name}: `verify` ends with 1, without a traceback, and names the newest backup", f"h, s = kept(); spoil(h, {how!r}); c, t = told(h, 'verify'); return (c == 1 and f'risk_{{day(3)}}.sqlite' in t and 'Traceback' not in t) or (c, t)", severity="medium"),
        once("chaos", f"The risk record {name}: the newest backup put back is the record again", f"h, s = kept(); spoil(h, {how!r}); return state(back(h, 3)), s[3]"),
    ]
table("S11-RST", 68, "risk", "risk", RISKS, rows)

MEMORY = HOLD + '''
import json, shutil, tempfile
from pathlib import Path
from strategy_sdk.store import StateStore
_T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
def day(i): return f"2026-12-{i + 1:02d}"
def step(m, i): return {"n": m.get("n", 0) + 1, "seen": [*m.get("seen", []), i][-3:]}
def run(s, i, name="live", label="mom.a", version="1.0.0"):
    """One evening: load, the strategy's own step, save. Returns (what it started from, the note)."""
    x = s.load(name, "mom", label, version, day(i)); a = step(x.state, i); s.save(name, "mom", label, version, day(i), x.state, a, x.stops, {"AAA": 100.0 + i}); return x.state, x.note
def kept(n=5):
    """A memory of n evenings with its copy of every evening, as the Engine's backup makes them."""
    h = Path(tempfile.mkdtemp(dir=_T.name)); s = StateStore(h); out = []
    for i in range(n): run(s, i); shutil.copytree(s.folder, h / "backup" / day(i)); out.append(json.loads(s.path("live").read_text()))
    return h, s, out
def back(h, s, i): shutil.copytree(h / "backup" / day(i), s.folder, dirs_exist_ok=True); return s
def refused(f, *a):
    try: f(*a)
    except Exception as e: return type(e).__name__ == "StateInvalid" and str(e)
    return False
'''
rows = [
    once("support", "Every evening's copy of the strategy's memory is that evening's", "h, s, k = kept(); return [json.loads(back(h, s, i).path('live').read_text()) for i in range(5)], k"),
    once("support", "Last night's memory put back: tonight starts from it, with no note", "h, s, k = kept(); back(h, s, 3); x = s.load('live', 'mom', 'mom.a', '1.0.0', day(4)); return (x.state, x.stops, x.note), (k[3]['after'], k[3]['stops'], '')"),
    once("support", "Last night's memory put back and tonight run again gives tonight's memory", "h, s, k = kept(); back(h, s, 3); run(s, 4); return json.loads(s.path('live').read_text()), k[4]"),
    once("support", "A memory two nights old put back: the nights after it run one by one give the same memory", "h, s, k = kept(); back(h, s, 1); [run(s, i) for i in (2, 3, 4)]; return json.loads(s.path('live').read_text()), k[4]"),
    once("support", "Tonight's own memory put back: a rerun of tonight starts from before tonight", "h, s, k = kept(); back(h, s, 4); x = run(s, 4); return (x, json.loads(s.path('live').read_text())), ((k[3]['after'], ''), k[4])"),
    once("support", "A memory made after the day to run is refused and named, and stays as it is", "h, s, k = kept(); b = s.path('live').read_bytes(); x = refused(run, s, 2); return 'live.json' in x and day(4) in x and s.path('live').read_bytes() == b"),
    once("support", "The memory file is gone: the run says it starts new", "h, s, k = kept(); s.path('live').unlink(); return run(s, 5), ({}, 'STATE_NEW')"),
    once("support", "The whole memory folder is gone: the run says it starts new and makes it again", "h, s, k = kept(); shutil.rmtree(s.folder); return (run(s, 5), s.path('live').exists()), (({}, 'STATE_NEW'), True)"),
    once("architect", "A memory put back from before a change of settings file is not read as the new one's", "h, s, k = kept(); back(h, s, 2); return run(s, 5, label='mom.b'), ({}, 'STATE_RESET:mom.a')"),
    once("architect", "A memory put back from an older version of the strategy is carried, and says so", "h, s, k = kept(); back(h, s, 2); return run(s, 5, version='1.1.0'), (k[2]['after'], 'STATE_CARRIED:1.0.0')"),
    once("architect", "One portfolio's memory put back leaves another's alone", "h, s, k = kept(); run(s, 4, 'paper'); b = s.path('paper').read_bytes(); back(h, s, 2); return s.path('paper').read_bytes() == b"),
    once("security", "A memory put back under another portfolio's name is refused and named", "h, s, k = kept(); shutil.copyfile(s.path('live'), s.folder / 'paper.json'); x = refused(run, s, 5, 'paper'); return 'paper.json' in x and 'live' in x"),
] + [once("chaos", f"A memory file that {name} is refused and named, and last night's copy puts it right", f"h, s, k = kept(); f = s.path('live'); f.write_bytes({code}); x = refused(run, s, 5); back(h, s, 4); return 'live.json' in x and run(s, 5)[0] == k[4]['after']") for name, code in {
    "is empty": "b''", "is cut in half": "f.read_bytes()[:len(f.read_bytes()) // 2]", "holds noise": "bytes(range(256))", "lacks a part": "json.dumps({a: b for a, b in k[4].items() if a != 'stops'}).encode()", "is of a later schema": "json.dumps(k[4] | {'schema': 2}).encode()"}.items()]
table("S11-RST", 91, "strategy_sdk", "strategy_sdk", MEMORY, rows)
