"""The Engine's own parts, asked one by one: its retry window, folder, lock, files, status, page, tasks, mail and the orders it follows."""
# ruff: noqa: E501 - a row is one question and its answer

from tests.campaign.suite_002.ask import Raises, Row, table

WINDOW = '''
from datetime import date, datetime, timedelta
from app.core.clock import IST, is_date
from app.core.window import final_attempt, retry_end
def end(day, until="08:00"): return retry_end(date.fromisoformat(day), until).isoformat()
def last(now, day, until="08:00"): return final_attempt(until, datetime.fromisoformat(now + "+05:30"), date.fromisoformat(day))
'''
W_ROWS = [
    Row("market", "A Wednesday session is retried until Thursday 08:00", "r = end('2026-12-30')", "2026-12-31T08:00:00+05:30"),
    Row("market", "A Friday session is retried until Monday 08:00", "r = end('2027-01-01')", "2027-01-04T08:00:00+05:30"),
    Row("market", "A Saturday budget session is retried until Monday 08:00 as well: Friday's task repeats until then", "r = end('2025-02-01')", "2025-02-03T08:00:00+05:30"),
    Row("market", "A Sunday budget session is retried until Monday 08:00", "r = end('2026-02-01')", "2026-02-02T08:00:00+05:30"),
    Row("chaos", "The window crosses a year's end", "r = end('2026-12-31')", "2027-01-01T08:00:00+05:30"),
    Row("chaos", "The window crosses 29 February", "r = [end('2028-02-28'), end('2028-02-29')]", ["2028-02-29T08:00:00+05:30", "2028-03-01T08:00:00+05:30"]),
    Row("support", "The last try starts at 07:00 sharp, not a minute earlier", "r = [last('2026-12-31T06:59:59', '2026-12-30'), last('2026-12-31T07:00:00', '2026-12-30')]", [False, True]),
    Row("support", "A try after the window has closed is still a last one", "r = last('2026-12-31T09:30:00', '2026-12-30')", True),
    Row("support", "The evening's first try is never the last one", "r = [last('2026-12-30T21:45:00', '2026-12-30'), last('2027-01-01T21:45:00', '2027-01-01')]", [False, False]),
    Row("market", "Saturday and Sunday mornings are not a Friday session's last try", "r = [last('2027-01-02T07:30:00', '2027-01-01'), last('2027-01-03T07:30:00', '2027-01-01'), last('2027-01-04T07:30:00', '2027-01-01')]", [False, False, True]),
    Row("architect", "A window that ends just after midnight begins its last hour the evening before", "r = [last('2026-12-30T23:29:00', '2026-12-30', '00:30'), last('2026-12-30T23:30:00', '2026-12-30', '00:30')]", [False, True]),
    Row("architect", "The scheduled tasks stop exactly when the window does", "from app.adapters.schedule import TASKS\nimport re\ndef stop(t):\n    h, m = re.fullmatch(r'PT(\\d+)H(?:(\\d+)M)?', t.duration).groups(); return (datetime.fromisoformat('2026-12-30T' + t.at) + timedelta(hours=int(h), minutes=int(m or 0))).strftime('%d %H:%M')\nr = [[stop(t) for t in k.triggers] for k in TASKS if k.stage != 'surveillance']", [["31 08:00", "02 08:00"], ["31 08:00", "02 08:00"]], "high"),
    Row("data", "Only a day with its dashes counts as a day", "r = [is_date('2026-12-30'), is_date('2026-02-30'), is_date('30-12-2026'), is_date(''), is_date(None)]", [True, False, False, False, False]),
    Row("data", "A day without dashes in a file's name is not taken for a day", "r = is_date('20261230')", False),
]

HOME = '''
import os
from pathlib import Path
from app.core.home import REPO, resolve_home
def home(text, **env): return str(resolve_home({"ENGINE_HOME": text} | env))
'''
H_ROWS = [
    Row("support", "A home that is not set is refused, naming the variable", "r = resolve_home({})", Raises("ENGINE_HOME is not set")),
    Row("support", "A home of spaces only is refused the same way", "r = home('   ')", Raises("ENGINE_HOME is not set")),
    Row("data", "A folder outside the repository and OneDrive is accepted as it is", "r = home('C:\\\\Engine')", "C:\\Engine"),
    Row("security", "The public repository can't be the home, nor a folder in it", "def no(p):\n    try: return home(str(p))\n    except ValueError as e: return 'public' in str(e)\nr = [no(REPO), no(REPO / 'app' / 'data')]", [True, True], "high"),
    Row("security", "The repository written with dots or in capitals is still refused", "def no(p):\n    try: return home(p)\n    except ValueError as e: return 'public' in str(e)\nr = [no(str(REPO.parent / 'x' / '..' / REPO.name)), no(str(REPO).upper())]", [True, True], "high"),
    Row("chaos", "A OneDrive folder is refused however it is written", "def no(p):\n    try: return home(p)\n    except ValueError as e: return 'OneDrive' in str(e)\nr = [no('C:\\\\Users\\\\me\\\\OneDrive\\\\Engine'), no('C:/Users/me/onedrive/Engine'), no('D:\\\\OneDrive - Contoso Ltd\\\\Engine')]", [True, True, True]),
    Row("chaos", "A folder under what a OneDrive variable names is refused whatever its name", "r = home('D:\\\\Synced\\\\Engine', OneDriveCommercial='D:\\\\Synced')", Raises("OneDrive")),
    Row("data", "A name that only begins with OneDrive is no OneDrive folder", "r = home('C:\\\\OneDriver\\\\Engine')", "C:\\OneDriver\\Engine", "low"),
    Row("support", "A relative home is refused", "r = home('Engine')", Raises("absolute")),
    Row("support", "A home with a drive but no root is refused", "r = home('C:Engine')", Raises("absolute")),
    Row("chaos", "An empty OneDrive variable blocks nothing", "r = home('C:\\\\Engine', OneDrive='', OneDriveConsumer=' ')", "C:\\Engine"),
    Row("security", "A path out of the working folder and the home is refused", "from app.files import safe_path\nos.environ['ENGINE_HOME'] = 'C:\\\\Engine'\nr = str(safe_path('../elsewhere/x.json'))", Raises("escapes"), "high"),
    Row("security", "A folder whose name only begins like the home is outside it", "from app.files import safe_path\nos.environ['ENGINE_HOME'] = 'C:\\\\Engine'\nr = str(safe_path('C:\\\\Engine2\\\\x.json'))", Raises("escapes"), "high"),
    Row("data", "A file in the home and one in the working folder are allowed", "from app.files import safe_path\nos.environ['ENGINE_HOME'] = 'C:\\\\Engine'\nr = [str(safe_path('C:\\\\Engine\\\\signals\\\\x.json')), safe_path('app/x.json') == Path.cwd().resolve() / 'app' / 'x.json']", ["C:\\Engine\\signals\\x.json", True]),
    Row("chaos", "A path on another drive is refused as outside, naming it", "from app.files import safe_path\nos.environ['ENGINE_HOME'] = 'C:\\\\Engine'\nr = str(safe_path('Z:\\\\x.json'))", Raises("escapes")),
]

TEMP = '''
import json, os, subprocess, sys, tempfile, time
from pathlib import Path
_T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
D = Path(_T.name).resolve()
def refused(f, *a, **k):
    """The error f raises as [name, text], or 'answered'."""
    try: f(*a, **k)
    except Exception as e: return [type(e).__name__, str(e).replace(str(D), "D")]
    return "answered"
def dead():
    """The id of a process that has ended."""
    p = subprocess.Popen([sys.executable, "-c", ""]); p.wait(); return p.pid
'''
LOCK = TEMP + '''
from contextlib import contextmanager
from app import fileio
from app.cli import Busy
L = D / ".lock"
def take(**k):
    """'held' when the lock can be taken, else the refusal's text."""
    try:
        with fileio.exclusive_lock(L, **k): return "held" if L.read_text() == str(os.getpid()) else "not mine"
    except Busy as e: return str(e).replace(str(L), "L")
@contextmanager
def other():
    """A process that is alive while the block runs."""
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try: yield p.pid
    finally: p.kill(); p.wait()
def old(p, days=400): t = time.time() - days * 86400; os.utime(p, (t, t))
'''
L_ROWS = [
    Row("architect", "A free lock is taken with this process's id and gone afterwards", "r = [take(), list(D.iterdir())]", ["held", []], "high"),
    Row("chaos", "A run that fails gives its lock back", "try:\n    with fileio.exclusive_lock(L): raise RuntimeError('x')\nexcept RuntimeError: pass\nr = [L.exists(), take()]", [False, "held"], "high"),
    Row("chaos", "A second taker in the same process is refused, and the first keeps its lock", "with fileio.exclusive_lock(L):\n    a = take().startswith('busy'); b = L.exists()\nr = [a, b, L.exists()]", [True, True, False], "high"),
    Row("chaos", "A lock a living process holds is refused, naming that process", "with other() as pid:\n    L.write_text(str(pid)); r = [take() == f'busy: L is held by process {pid}', L.read_text() == str(pid)]", [True, True], "high"),
    Row("chaos", "A lock whose process has ended is taken over", "L.write_text(str(dead())); r = [take(), L.exists()]", ["held", False], "high"),
    Row("chaos", "A living process's lock is not taken over however long it has been held", "with other() as pid:\n    L.write_text(str(pid)); fileio._started = lambda p: None; old(L); r = take(stale_after_hours=6).startswith('busy')", True, "high"),
    Row("support", "A lock held for longer than expected says so with its age", "with other() as pid:\n    L.write_text(str(pid)); fileio._started = lambda p: None; t = time.time() - 7.5 * 3600; os.utime(L, (t, t)); r = 'for 7.5 hours' in take(stale_after_hours=6)", True),
    Row("chaos", "A process that started after the lock was written did not write it: taken over", "with other() as pid:\n    L.write_text(str(pid)); old(L, 1); r = take()", "held", "high"),
    Row("chaos", "An empty lock written since the start of the PC is refused with what to do", "L.write_text(''); r = take()", "busy: L holds no process id; remove it if no run is going"),
    Row("chaos", "An empty lock from before the PC started is taken over", "L.write_text(''); old(L); r = take()", "held"),
    Row("data", "Text that is no process id is no process id", "out = []\nfor t in ('-5', '12.0', '0x10', '99999999999', 'pid 12'):\n    L.write_text(t); out.append('holds no process id' in take())\nr = out", [True] * 5),
    Row("data", "A process id with a line end is read", "L.write_text(f'{dead()}\\n'); r = take()", "held"),
    Row("chaos", "Process id 0 is nobody's: taken over", "L.write_text('0'); r = take()", "held"),
    Row("chaos", "A lock replaced by another run is not removed at the end", "with other() as pid:\n    with fileio.exclusive_lock(L): L.write_text(str(pid))\n    r = L.read_text() == str(pid)", True, "high"),
    Row("chaos", "A take-over that a crash cut short does not block the next run", "L.write_text(str(dead())); (D / '.lock.takeover').write_text(str(dead())); r = [take(), list(D.iterdir())]", ["held", []], "high"),
    Row("chaos", "A take-over another process is doing is left to it", "with other() as pid:\n    L.write_text(str(dead())); (D / '.lock.takeover').write_text(str(pid)); r = [f'taken over by process {pid}' in take(), (D / '.lock.takeover').exists()]", [True, True], "high"),
    Row("support", "Temporary files of ended runs are cleaned up, a living run's stays", "with other() as pid:\n    a, b = D / f'..lock.{dead()}.1.tmp', D / f'..lock.{pid}.1.tmp'; a.write_text('1'); b.write_text('1'); take(); r = [a.exists(), b.exists()]", [False, True]),
    Row("performance", "A wait for a lock that stays held ends in time", "with other() as pid:\n    L.write_text(str(pid)); t = time.monotonic(); a = take(wait=1.0).startswith('busy'); s = time.monotonic() - t; r = [a, 0.9 < s < 2.5]", [True, True]),
    Row("chaos", "A wait takes the lock once it is free", "import threading\nwith other() as pid:\n    L.write_text(str(pid)); threading.Timer(0.6, L.unlink).start(); r = take(wait=10)", "held", "high"),
    Row("chaos", "Of eight threads meeting one dead lock one works, and the others are refused at once", "import threading\nL.write_text(str(dead())); got = []\ndef work():\n    try:\n        with fileio.exclusive_lock(L, wait=30): time.sleep(0.5); got.append('held')\n    except Busy: got.append('busy')\nts = [threading.Thread(target=work) for _ in range(8)]\n[t.start() for t in ts]; [t.join() for t in ts]\nr = [sorted(got), L.exists()]", [["busy"] * 7 + ["held"], False], "high"),
    Row("chaos", "Of six processes started together exactly one holds the lock at a time", "code = f'''\nimport sys, time; sys.path.insert(0, {str(Path.cwd())!r})\nfrom pathlib import Path\nfrom app import fileio\nwith fileio.exclusive_lock(Path({str(L)!r}), wait=60):\n    m = Path({str(D / 'in')!r}); print('two' if m.exists() else 'one'); m.write_text('x'); time.sleep(0.1); m.unlink()\n'''\nps = [subprocess.Popen([sys.executable, '-c', code], stdout=subprocess.PIPE, text=True) for _ in range(6)]\nr = [[p.communicate()[0].strip() for p in ps], L.exists()]", [["one"] * 6, False], "high"),
    Row("architect", "The folder for the lock is made when it is missing", "L = D / 'new' / 'deep' / '.lock'; r = take()", "held", "low"),
]

FILES = TEMP + '''
from app import fileio
F = D / "x.json"
def read(data):
    F.write_bytes(data if isinstance(data, bytes) else data.encode()); return fileio.read_json(F)
'''
F_ROWS = [
    Row("chaos", "A write that fails leaves the old file and no temporary one", "F.write_text('old')\ndef no(a, b): raise OSError('disk full')\nfileio.replace = no; a = refused(fileio.write_text_atomic, F, 'new'); r = [a, F.read_text(), len(list(D.iterdir()))]", [["OSError", "disk full"], "old", 1], "high"),
    Row("chaos", "A file another program holds for a moment is still written", "import threading\nF.write_text('old'); f = open(F); threading.Timer(0.4, f.close).start(); fileio.write_text_atomic(F, 'new'); r = F.read_text()", "new", "high"),
    Row("support", "A file another program keeps open is refused, naming it, and stays as it was", "F.write_text('old'); f = open(F); a = refused(fileio.write_text_atomic, F, 'new'); f.close(); r = [a, F.read_text(), len(list(D.iterdir()))]", [["PermissionError", "D\\x.json is open in another program"], "old", 1], "high"),
    Row("data", "Line ends and letters outside English are written as given", "fileio.write_text_atomic(F, '₹1\\nM&M\\n'); r = F.read_bytes() == '₹1\\nM&M\\n'.encode()", True),
    Row("data", "A name given twice in one object is refused, naming it", "r = read('{\"a\": {\"qty\": 1, \"qty\": 2}}')", Raises("qty: named twice"), "high"),
    Row("support", "A file cut short names the file and the line", "r = read('{\"a\": 1,\\n \"b\": ')", Raises("line 2")),
    Row("support", "An empty file is refused as invalid", "r = read('')", Raises("invalid JSON")),
    Row("support", "A missing file is refused in one line that names it", "r = refused(fileio.read_json, F)", ["FileNotFoundError", "D\\x.json: no such file"]),
    Row("support", "A folder in place of a file is called a folder", "r = refused(fileio.read_json, D)", ["IsADirectoryError", "D: a folder, not a file"], "low"),
    Row("data", "A file Notepad saved with its hidden first mark is read", "r = read(b'\\xef\\xbb\\xbf{\"a\": 1}')", {"a": 1}),
    Row("data", "Text that is not UTF-8 is refused, not guessed", "r = read(b'{\"a\": \"\\xff\\xfe\\x80\"}')", Raises("not UTF-8")),
    Row("chaos", "A file nested a hundred thousand deep is refused, not a crash", "r = read('[' * 100000 + ']' * 100000)", Raises("too deeply")),
    Row("security", "A file outside the working folder and the repository is refused", "r = refused(fileio.read_json_inside, D / 'x.json', D / 'here', D / 'repo')[0]", "ValueError", "high"),
    Row("security", "Dots do not lead out of the working folder", "(D / 'here').mkdir(); F.write_text('{}'); r = refused(fileio.read_json_inside, D / 'here' / '..' / 'x.json', D / 'here', D / 'here')[0]", "ValueError", "high"),
    Row("security", "A folder whose name begins like the allowed one is outside it", "(D / 'here2').mkdir(); (D / 'here2' / 'x.json').write_text('{}'); r = refused(fileio.read_json_inside, D / 'here2' / 'x.json', D / 'here', D / 'here')[0]", "ValueError", "high"),
]

STATUS = TEMP + '''
from datetime import datetime
from app.core.clock import IST
from app.services.common import Report, write_status
os.environ["ENGINE_HOME"] = str(D)
CFG = {"paths": {"risk": str(D)}}
NOW = datetime(2026, 12, 30, 21, 46, 5, tzinfo=IST)
S = D / "risk_status.json"
def wrote(rep, before=None):
    """The status file after the report is written over the text before."""
    if before is not None: S.write_text(before if isinstance(before, str) else json.dumps(before))
    write_status(CFG, rep, NOW); return json.loads(S.read_text())
'''
S_ROWS = [
    Row("support", "A good run's status names its day and time", "r = wrote(Report('run', block={'asOf': '2026-12-30'}))", {"run": {"status": "ok", "runDate": "2026-12-30", "finishedAt": "2026-12-30T21:46:05+05:30", "asOf": "2026-12-30"}}),
    Row("support", "A failed run is failed even when part of it worked", "r = [Report('run', partial=True, error='x').status(), Report('run', partial=True).status(), Report('run').status()]", ["failed", "partial", "ok"]),
    Row("support", "A failed run keeps the last good day", "r = wrote(Report('run', error='x', keep=('lastGoodAsOf',)), {'run': {'lastGoodAsOf': '2026-12-29'}})['run']['lastGoodAsOf']", "2026-12-29", "high"),
    Row("support", "A new good day replaces the last one", "r = wrote(Report('run', block={'lastGoodAsOf': '2026-12-30'}, keep=('lastGoodAsOf',)), {'run': {'lastGoodAsOf': '2026-12-29'}})['run']['lastGoodAsOf']", "2026-12-30"),
    Row("architect", "One stage's status leaves the other stages' alone", "r = wrote(Report('run'), {'surveillance': {'asOf': 'x'}})['surveillance']", {"asOf": "x"}, "high"),
    Row("chaos", "A status file cut short is written new", "r = list(wrote(Report('run'), '{\"run\": {\"sta'))", ["run"], "high"),
    Row("chaos", "A status file that holds a list is written new, not a crash", "r = list(wrote(Report('run'), '[1, 2]'))", ["run"]),
    Row("chaos", "A status whose stage entry is empty is written new, not a crash", "r = wrote(Report('run', keep=('lastGoodAsOf',)), {'run': None})['run']['status']", "ok"),
    Row("security", "A line break in an error can't add a line to the digest", "r = Report('run', error='bad\\nFATAL: forged\\u2028more').digest(NOW)[1].splitlines()", ["Run date: 2026-12-30", "FATAL: bad FATAL: forged more"], "high"),
    Row("support", "The digest's subject says stage, result and day", "r = [Report('run').digest(NOW)[0], Report('evaluate', error='x').digest(NOW)[0]]", ["[Risk] run OK 2026-12-30", "[Risk] evaluate FAILED 2026-12-30"]),
    Row("support", "The digest keeps the lines in their order", "r = Report('run', lines=['one', 2, 'three']).digest(NOW)[1]", "Run date: 2026-12-30\none\n2\nthree", "low"),
]

PAGE = '''
import re
from app.adapters.page import _cell, render
def text(html): return re.sub(r"\\s+", " ", re.sub(r"<[^>]+>", " ", html))
def sig(**ch): return {"portfolio": "live", "status": "ok", "strategy": {"label": "mom.weekly", "version": "1.0.0", "settingsFile": "s.json"}, "plan": {"runs": True, "rebalance": False}, "executionDate": "2026-12-31"} | ch
def page(*sigs, **k): return render("2026-12-30", sigs, **k)
BAD = "<script>alert(1)</script>"
'''
P_ROWS = [
    Row("security", "A stock's name can't put a script in the page", "r = '<script' in page(sig(actions=[{'ticker': BAD, 'side': 'BUY'}], trail=[{'ticker': BAD}]))", False, "high"),
    Row("security", "Nor can a reason, a warning, a fact or a check", "r = '<script' in page(sig(warnings=[BAD], facts={BAD: BAD}, checks=[{'code': BAD, 'detail': BAD}], cashReason=BAD, plan={'reason': BAD}))", False, "high"),
    Row("security", "Nor can the strategy's name, version, file or status", "r = '<script' in page(sig(strategy={'label': BAD, 'version': BAD, 'settingsFile': BAD}, status=BAD, portfolio=BAD, executionDate=BAD, executionAt=BAD))", False, "high"),
    Row("security", "Nor can a verdict, a failed check or a step's name", "r = '<script' in page(sig(verdicts=[{'ticker': 'A', 'side': BAD, 'status': BAD, 'rule': BAD}], actions=[{'ticker': 'A'}], strategyCheck={'check': BAD, 'detail': BAD}, durations={BAD: 1.0}))", False, "high"),
    Row("security", "The page loads nothing from anywhere", "p = page(sig()); r = [w in p for w in ('http', 'src=', '<link', '<script')]", [False] * 4),
    Row("data", "M&M is written so that a browser shows M&M", "r = 'M&amp;M' in page(sig(actions=[{'ticker': 'M&M'}]))", True),
    Row("data", "Numbers are short and never cut to another number", "r = [_cell(x) for x in (100.0, 1234567.891, 0.5, 0.0, 10, 1e6)]", ["100", "1,234,567.891", "0.5", "0", "10", "1,000,000"]),
    Row("data", "Yes, no and nothing are words, not True and None", "r = [_cell(True), _cell(False), _cell(None)]", ["yes", "no", ""], "low"),
    Row("data", "A number that is missing shows as empty, not as nan", "r = _cell(float('nan'))", "", "low"),
    Row("data", "A very small loss does not show as minus zero", "r = _cell(-0.00001)", "0", "low"),
    Row("support", "A trimmed order shows both quantities and the rule that cut it", "r = 'BUY TRIMMED (MAX_WEIGHT) 100-&gt;60' in page(sig(actions=[{'ticker': 'A', 'side': 'BUY'}], verdicts=[{'ticker': 'A', 'side': 'BUY', 'status': 'TRIMMED', 'rule': 'MAX_WEIGHT', 'qtyIn': 100, 'qtyOut': 60}]))", True),
    Row("support", "An order approved whole shows no quantities twice", "r = '->' in text(page(sig(actions=[{'ticker': 'A'}], verdicts=[{'ticker': 'A', 'side': 'BUY', 'status': 'APPROVED', 'qtyIn': 5, 'qtyOut': 5}]))).replace('&gt;', '>')", False, "low"),
    Row("support", "A day without orders says so", "t = text(page(sig())); r = ['No orders.' in t, 'No stock was touched today.' in t]", [True, True], "low"),
    Row("support", "A day without any signal file says so", "r = 'No signal file was written for this day.' in page()", True),
    Row("support", "A run over its time budget is marked, one within it is not", "r = [('class=\"bad\">301.0s' in page(sig(), run_seconds=s, budget_seconds=300)) for s in (301, 300)]", [True, False]),
    Row("support", "Live comes first, then the shadow, as given", "t = text(page(sig(), sig(portfolio='shadow'))); r = t.index('live:') < t.index('shadow:')", True, "low"),
    Row("chaos", "A signal file whose parts are empty still makes a page", "r = 'Daily run' in page(dict.fromkeys(sig(actions=1, trail=1, checks=1, warnings=1, facts=1, nav=1, verdicts=1, durations=1)))", True),
]

TASK = '''
import xml.etree.ElementTree as ET
from pathlib import Path, PureWindowsPath
from subprocess import CompletedProcess
from app.adapters import schedule as sch
N = "{" + sch.NS + "}"
REPO_ = PureWindowsPath("C:/src/Swing-Trading-System")
SEEN = []
def runner(codes=()):
    codes = list(codes)
    def run(argv):
        SEEN.append([*argv, Path(argv[argv.index("/XML") + 1]).read_bytes() if "/XML" in argv else b""]); c = codes.pop(0) if codes else 0
        return CompletedProcess(argv, c, "", "Access is denied." if c else "")
    return run
def xml(i=1, repo=REPO_, **k): return ET.fromstring(sch.task_xml(sch.TASKS[i], sch.python_cmd(repo, on_windows=True), repo, **k).split("\\n", 1)[1])
def find(x, tag): return [e.text for e in x.iter(N + tag)]
'''
T_ROWS = [
    Row("support", "The three tasks are created under their names, in order", "c = sch.install(REPO_, runner(), on_windows=True); r = [c, [s[3] for s in SEEN]]", [0, ["Engine Surveillance", "Engine Run", "Engine Evaluate"]]),
    Row("support", "The first task Windows refuses stops the install with exit 1", "c = sch.install(REPO_, runner([0, 1]), on_windows=True); r = [c, len(SEEN)]", [1, 2]),
    Row("support", "No temporary file stays behind, refused or not", "sch.install(REPO_, runner([0, 1]), on_windows=True); r = [Path(s[5]).exists() for s in SEEN]", [False, False], "low"),
    Row("data", "The file is in the encoding its first line names, with its mark", "sch.install(REPO_, runner(), on_windows=True); b = SEEN[0][-1]; r = [b[:2] == b'\\xff\\xfe', b.decode('utf-16').startswith('<?xml version=\"1.0\" encoding=\"UTF-16\"?>')]", [True, True]),
    Row("market", "The run starts at 21:45 India time whatever zone the PC is set to", "r = find(xml(), 'StartBoundary')", ["2026-01-05T21:45:00+05:30"] * 2, "high"),
    Row("market", "Surveillance is after 20:00, when the session is final, and before the update at 20:30", "r = find(xml(0), 'StartBoundary')", ["2026-01-05T20:15:00+05:30"]),
    Row("market", "The run is on for all five weekdays, each once", "x = xml(); d = [e.tag.split('}')[1] for w in x.iter(N + 'DaysOfWeek') for e in w]; r = d", ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"], "high"),
    Row("chaos", "A repeat never starts a second run beside the first", "r = [find(xml(i), 'MultipleInstancesPolicy') for i in range(3)]", [["IgnoreNew"]] * 3, "high"),
    Row("support", "A PC that slept through the time starts the run when it wakes", "x = xml(); r = [find(x, 'StartWhenAvailable'), find(x, 'WakeToRun'), find(x, 'DisallowStartIfOnBatteries')]", [["true"], ["true"], ["false"]]),
    Row("security", "The task runs with ordinary rights and keeps no password", "x = xml(); r = [find(x, 'RunLevel'), find(x, 'LogonType')]", [["LeastPrivilege"], ["S4U"]], "high"),
    Row("architect", "It runs the Engine's own Python from the repository's folder", "x = xml(); r = [find(x, 'Command'), find(x, 'Arguments'), find(x, 'WorkingDirectory')]", [["C:\\src\\Swing-Trading-System\\app\\.venv\\Scripts\\python.exe"], ["-m app run"], ["C:\\src\\Swing-Trading-System"]], "high"),
    Row("data", "A folder with a space is quoted for the program and left plain as the folder", "x = xml(repo=PureWindowsPath('C:/My Repo')); r = [find(x, 'Command')[0][0], find(x, 'WorkingDirectory')]", ['"', ["C:\\My Repo"]]),
    Row("data", "A folder with & and < keeps the file readable", "r = find(xml(repo=PureWindowsPath('C:/R&D')), 'WorkingDirectory')", ["C:\\R&D"]),
    Row("support", "Removing goes on to the other tasks when one is not there", "c = sch.remove(runner([1]), on_windows=True); r = [c, len(SEEN)]", [1, 3]),
    Row("support", "Showing asks for all three and changes nothing", "c = sch.show(REPO_, runner(), on_windows=True); r = [c, [s[1] for s in SEEN]]", [0, ["/Query"] * 3]),
    Row("support", "Off Windows nothing is run and the answer is exit 1", "r = [f for f in (sch.install(REPO_, runner(), on_windows=False), sch.show(REPO_, runner(), on_windows=False), sch.remove(runner(), on_windows=False))] + [len(SEEN)]", [1, 1, 1, 0]),
]

MAIL = '''
import logging, os
from app.adapters import mailer
DID, LOGS = [], []
class Keep(logging.Handler):
    def emit(self, rec): LOGS.append(self.format(rec))
log = logging.getLogger("mail"); log.addHandler(Keep()); log.propagate = False; log.setLevel(logging.INFO)
class Smtp:
    fail = None
    def __init__(self, host, port, timeout=None): DID.append(["open", host, port, timeout is not None]); self.may("open")
    def may(self, step):
        if Smtp.fail == step: raise OSError(f"{step} refused")
    def __enter__(self): return self
    def __exit__(self, *a): DID.append(["close"])
    def starttls(self, context=None): DID.append(["tls", context.check_hostname, context.verify_mode.name]); self.may("tls")
    def login(self, u, p): DID.append(["login", u]); self.may("login")
    def send_message(self, m): DID.append(["send", m["To"], m["Subject"], m.get_content().strip()]); self.may("send")
mailer.smtplib.SMTP = Smtp
os.environ.pop("SMTP_USER", None); os.environ.pop("SMTP_PASSWORD", None)
def send(subject="s", body="b", **ch): return mailer.send({"mail": {"smtpHost": "smtp.example.com", "smtpPort": 587, "sender": "a@example.com", "recipients": ["b@example.com"]} | ch}, subject, body, log)
'''
M_ROWS = [
    Row("support", "Mail that is not set up is skipped without a connection", "r = [send(smtpHost='<set at deployment>'), send(sender='<set>'), send(recipients=['<set>']), send(recipients=[]), DID]", [False, False, False, False, []]),
    Row("support", "The digest that could not be sent is in the log", "send(recipients=[], body='FATAL: x'); r = 'FATAL: x' in LOGS[0]", True),
    Row("security", "The connection is encrypted, and the server's name checked, before anything is sent", "os.environ['SMTP_USER'] = 'u'; send(); r = [d[0] for d in DID] + DID[1][1:]", ["open", "tls", "login", "send", "close", True, "CERT_REQUIRED"], "high"),
    Row("security", "Without encryption nothing is sent and no name given", "os.environ['SMTP_USER'] = 'u'; Smtp.fail = 'tls'; r = [send(), [d[0] for d in DID]]", [False, ["open", "tls", "close"]], "high"),
    Row("security", "A refused log-on does not put the password in the log", "os.environ.update(SMTP_USER='someone', SMTP_PASSWORD='hunter2hunter2'); Smtp.fail = 'login'; send(); r = 'hunter2' in ' '.join(LOGS)", False, "high"),
    Row("chaos", "A mail server that does not answer never fails the run", "Smtp.fail = 'open'; r = send()", False, "high"),
    Row("performance", "The connection has a time limit", "send(); r = DID[0][3]", True),
    Row("support", "A placeholder among the recipients is left out, the others get it", "send(recipients=['<set>', 'b@example.com', 'c@example.com']); r = [d[1] for d in DID if d[0] == 'send']", ["b@example.com, c@example.com"]),
    Row("security", "A line break in the subject can't add a header", "r = [send(subject='x\\nBcc: z@example.com'), [d[0] for d in DID if d[0] == 'send']]", [False, []], "high"),
    Row("data", "Rupee signs and Indian names arrive as written", "send(body='₹1,00,000 नमस्ते'); r = DID[2][3]", "₹1,00,000 नमस्ते", "low"),
]

FOLLOW = TEMP + '''
from app.services.shadow import pending
(D / "signals").mkdir()
def put(day, text=None, asof=None, side="BUY", ticker="AAA", qty=10, name=None):
    doc = {"asOf": asof or day, "executionDate": "2026-12-30", "actions": [{"ticker": ticker, "side": side, "qty": qty, "bucket": "LargeCap"}]}
    (D / "signals" / (name or f"signals_{day}.json")).write_text(json.dumps(doc) if text is None else text)
def due(asof="2026-12-30", carry=7): return [[p.ticker, p.side, p.qty] for p in pending(D, asof, carry)]
'''
O_ROWS = [
    Row("market", "Orders come in the order of their days", "put('2026-12-29', ticker='B'); put('2026-12-28', ticker='A'); r = due()", [["A", "BUY", 10], ["B", "BUY", 10]]),
    Row("support", "A replaced signal file's orders are not followed", "put('2026-12-29'); put('2026-12-29', name='signals_2026-12-29_superseded_1.json', ticker='OLD'); r = due()", [["AAA", "BUY", 10]], "high"),
    Row("chaos", "A file of the last week that is cut short stops the run, naming it", "put('2026-12-29', text='{\"asOf\": '); r = due()", Raises("signals_2026-12-29.json"), "high"),
    Row("chaos", "An empty file of the last week stops the run too", "put('2026-12-29', text=''); r = due()", Raises("signals_2026-12-29.json"), "high"),
    Row("chaos", "A file cut short long ago stops nothing", "put('2026-12-22', text='{'); r = due()", []),
    Row("chaos", "Seven days ago still counts, eight does not", "put('2026-12-23', text='{'); a = refused(due)[0]; (D / 'signals' / 'signals_2026-12-23.json').unlink(); put('2026-12-22', text='{'); r = [a, due()]", ["ValueError", []]),
    Row("chaos", "Today's own unreadable file stops nothing: the run writes it anew", "put('2026-12-30', text='{'); r = due()", []),
    Row("chaos", "A readable file without its orders is refused by name, not a bare KeyError", "put('2026-12-29', text='{\"asOf\": \"2026-12-29\"}'); r = due()", Raises("signals_2026-12-29.json"), "high"),
    Row("chaos", "A file that holds a list is refused by name", "put('2026-12-29', text='[1]'); r = due()", Raises("signals_2026-12-29.json")),
    Row("data", "A quantity with a part of a share is refused, not cut", "put('2026-12-29', qty=10.9); r = due()", Raises("signals_2026-12-29.json")),
    Row("data", "A portfolio with no signal yet has nothing due", "r = due()", []),
]

RECORD = '''
from types import SimpleNamespace as NS
from datetime import date
from app.adapters import record as rec
from portfolio.api import Event
class Fake:
    """A portfolio record that keeps what is written."""
    def __init__(self, name="live", events=(), voided=()): self.name, self.ev, self._b = name, list(events), NS(voided=set(voided)); self.runs = []
    def events(self): return self.ev
    def book(self): return self._b
    def record_with(self, build, run): new = build(self); self.ev += new; self.runs.append(run); return new
NAV = {"positions_value": 90.0, "nav": 100.0, "flow": 0.0, "twr_index": 1.0, "cash": 10.0, "bench_close": 24000.0, "active_regime": "BULL"}
def act(t="AAA", side="BUY", qty=10): return {"ticker": t, "side": side, "qty": qty, "reason": "ENTRY"}
def sign(f, *acts, asof="2026-12-30", execution="2026-12-31", carry=7, closes=None, run="r1", **nav):
    return rec.record_signal(f, asof, {"actions": list(acts), "executionDate": execution}, NAV | nav, {"AAA": 100.0} if closes is None else closes, run, carry, "s", "f")
def kinds(events): return [e.kind for e in events]
'''
R_ROWS = [
    Row("market", "An order stays open for a week after its day, over the year's end", "r = sign(Fake(), act())[0].get('expires')", "2027-01-07", "high"),
    Row("architect", "A day writes its orders and then its value, all at once", "f = Fake(); r = [kinds(sign(f, act(), act('BBB', 'SELL'))), len(f.runs)]", [["Intent", "Intent", "Valued"], 1], "high"),
    Row("chaos", "The same day run again takes back the first orders and value before writing the new", "f = Fake(); sign(f, act()); new = sign(f, act('BBB'), run='r2'); r = [kinds(new), len(new[0].get('keys'))]", [["Reverse", "Intent", "Valued"], 2], "high"),
    Row("chaos", "What was taken back once is not taken back again", "f = Fake(); old = sign(f, act()); f._b.voided = {e.key for e in old}; r = kinds(sign(f, act(), run='r2'))", ["Intent", "Valued"], "high"),
    Row("chaos", "Another day's orders are left alone", "f = Fake(); sign(f, act(), asof='2026-12-29'); r = kinds(sign(f, act()))", ["Intent", "Valued"], "high"),
    Row("data", "One stock bought twice in a signal is refused, naming it", "r = sign(Fake(), act(), act())", Raises("AAA"), "high"),
    Row("market", "Selling and buying one stock on one day is two orders", "r = kinds(sign(Fake(), act(), act(side='SELL')))", ["Intent", "Intent", "Valued"]),
    Row("data", "Closes that are missing, zero or below are not stored as prices", "r = sign(Fake(), closes={'A': 5.0, 'B': 0.0, 'C': None, 'D': float('nan'), 'E': -1.0})[-1].get('closes'); r = dict(r)", {"A": 5.0}, "high"),
    Row("architect", "The live portfolio's orders are real, the shadow's are simulated", "r = [sign(Fake(n), act())[0].source for n in ('live', 'shadow')]", ["MANUAL", "SIMULATED"], "high"),
    Row("support", "A day without orders still keeps the day's value", "r = kinds(sign(Fake()))", ["Valued"]),
    Row("data", "The history of values comes oldest first, with cash worked out where an old row lacks it", "b = NS(valuations={'2026-12-30': {'nav': 110.0, 'positionsValue': 60.0, 'rung': 1}, '2026-12-29': {'nav': 100.0, 'positionsValue': 70.0, 'cash': 30.0}}); d = rec.nav_history(b); r = [d.date.tolist(), d.cash.tolist()]", [["2026-12-29", "2026-12-30"], [30.0, 50.0]]),
    Row("data", "A portfolio never valued has an empty history with its columns", "d = rec.nav_history(NS(valuations={})); r = [len(d), len(d.columns)]", [0, 9], "low"),
]

table("S5-WIN", 1, "the Engine's retry window", "app", WINDOW, W_ROWS)
table("S5-EHM", 1, "the Engine's folder", "app", HOME, H_ROWS)
table("S5-LCK", 1, "the Engine's run lock", "app", LOCK, L_ROWS)
table("S5-FIO", 1, "the Engine's files", "app", FILES, F_ROWS)
table("S5-STA", 1, "the Engine's status", "app", STATUS, S_ROWS)
table("S5-PAG", 1, "the daily page", "app", PAGE, P_ROWS)
table("S5-TSK", 1, "the Engine's tasks", "app", TASK, T_ROWS)
table("S5-EML", 1, "the digest mail", "app", MAIL, M_ROWS)
table("S5-FOL", 1, "orders the shadow follows", "app", FOLLOW, O_ROWS)
table("S5-DAY", 1, "the day's record", "app", RECORD, R_ROWS)
