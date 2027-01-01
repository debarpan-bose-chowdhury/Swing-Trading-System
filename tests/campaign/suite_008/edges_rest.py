"""News, health and the Engine at their edges: the first and last day an article counts, voices that tie, free space exactly at its
limit, the minute a day's window closes, and files exactly as old as they may be."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law
from tests.campaign.suite_007.reports import CONTRACT, PRESS


def once(*a, **k):
    return law(*a, n=1, **k)


NEWS = PRESS + '''
from news.core.judge import names_company, reads_as, search_name
from news.core.models import CONFIRMED, Verdict
def said(c, *lines, day=0): return judge(c, [Item(on(c, day), t, f"P{i}") for i, t in enumerate(lines)])
Z = "Zen Technologies "
def reads(text, k): return reads_as(Item("2026-01-05", text, "P"), Claim("ZENTEC", "Zen Technologies Limited", "2026-01-05", k))
'''
table("S8-NWS", 1, "news", "news", NEWS, [
    law("data", "An article counts from seven days before the move to four days after, both days in", "c = claim(g); return [said(c, split(c), day=n).kind for n in (-8, -7, 4, 5)], [None, 'split', 'split', None]", n=40),
    once("market", "Two voices confirm, one does not: the limit itself confirms", "c = claim(g); return [said(c, split(c)).confirmed, said(c, split(c), split(c)).confirmed, Verdict('split', CONFIRMED).confirmed, Verdict('split', CONFIRMED - 1e-9).confirmed], [False, True, True, False]"),
    once("market", "One paper for a crash and one for a demerger: the demerger, as it changes the share", "c = claim(g, 2.0); return [said(c, *x).kind for x in ((Z + 'shares crash', Z + 'demerger'), (Z + 'demerger', Z + 'shares crash'))], ['demerger'] * 2"),
    once("market", "Two for a crash and one for a demerger: the crash, as nothing confirms the demerger", "c = claim(g, 2.0); return said(c, Z + 'shares crash', Z + 'shares plunge', Z + 'demerger').kind, 'crash'"),
    once("market", "Two for a demerger beat five for a crash", "c = claim(g, 2.0); return said(c, *[Z + 'shares crash'] * 5, *[Z + 'demerger'] * 2).kind, 'demerger'"),
    law("market", "A bonus and a split with as many voices: the same one, whoever spoke first", "c = claim(g, 2.0); p = [Z + 'bonus issue 1:1', Z + 'stock split 1:2'] * g.randint(1, 3); g.shuffle(p); return said(c, *p).kind, 'bonus'", n=40),
    law("market", "A ratio within fifteen percent of the move explains it, one further off does not", "n = g.randint(2, 20); return [reads(Z + f'stock split 1:{n}', n / (1 + x)) for x in (0.149, -0.149, 0.151, -0.151)], ['split', 'split', None, None]", n=60),
    once("market", "A consolidation of ten into one explains a price ten times as high", "return [reads(Z + 'share consolidation 10:1', 0.1), reads(Z + 'share consolidation 10:1', 10.0), reads(Z + 'share consolidation 10:1', 0.5)], ['split', 'split', None]"),
    law("market", "A face value cut from a to b makes a / b shares", "b = g.choice([1, 2, 5]); a = b * g.choice([2, 5, 10]); return [ratio_in(f'split from Rs {a} to Rs {b}', 'split'), ratio_in(f'sub-division from Re {a}/- to Re {b}/- each', 'split')], [a / b] * 2", n=40),
    once("market", "A move down asks for a crash, a move up for a rally, and no move at all for a rally", "return [reads(Z + 'shares crash', 1.0001), reads(Z + 'shares crash', 0.9999), reads(Z + 'shares surge', 0.9999), reads(Z + 'shares surge', 1.0)], ['crash', None, 'rally', 'rally']", severity="low"),
    once("data", "A ratio with a nought in it is no ratio", "return [ratio_in(t, k) for t, k in (('bonus 0:1', 'bonus'), ('split 1:0', 'split'), ('split from Rs 10 to Rs 0', 'split'))], [None] * 3"),
    once("market", "A company of one word, or known by its symbol alone, is found", "n = lambda t, s, c: names_company(t, Claim(s, c, '2026-01-05', 2.0)); return [n('Zomato shares crash', 'ETERNAL', 'Zomato Limited'), n('ETERNAL falls', 'ETERNAL', None), n('Zomatoes get dearer', 'ETERNAL', 'Zomato Limited')], [True, True, False]"),
    once("data", "A move over the turn of the year reads the news of both years", "c = Claim('ZENTEC', 'Zen Technologies Limited', '2027-01-01', 5.0); return [[x.isoformat() for x in window(c)], judge(c, [Item(d, split(c), d) for d in ('2026-12-25', '2027-01-05')]).confirmed], [['2026-12-25', '2027-01-05'], True]"),
])

HEALTH = CONTRACT + '''
from health.core.model import MAX_BYTES, MAX_CHECKS, MAX_DETAIL
def one(i=0, s=Status.OK, d="", tier="ready", **data): return Check(f"c{i}", tier, s, d, data)
def lay(*c, mode="beast", paths=()): return LayerReport("risk", mode, c, paths)
def disk(free, a=20, b=5): return machine_checks(["C:/A"], NS(volume=lambda p: NS(key="C", name="C", free_bytes=free)), DiskLimits(a, b))[0].status
def system(*s): return SystemReport("beast", tuple(lay(one(s=x)) for x in s), ())
'''
table("S8-HEA", 1, "health", "health", HEALTH, [
    once("support", "Free space of exactly a limit is not below it, a byte less is", "return [disk(n).value for n in (20 * GIB, 20 * GIB - 1, 5 * GIB, 5 * GIB - 1)], ['ok', 'degraded', 'degraded', 'failed']"),
    once("architect", "A detail of exactly the longest length is taken, one letter more is refused", "return [bad(lay(one(d='a' * n))) for n in (MAX_DETAIL, MAX_DETAIL + 1)], [False, True]"),
    once("architect", "Exactly the most checks are taken, one more is refused", "return [bad(lay(*map(one, range(n)))) for n in (MAX_CHECKS, MAX_CHECKS + 1)], [False, True]"),
    once("security", "A report of exactly the longest length is read, one letter more is not", "t = text(lay(one())); f = lambda n: refused(parse, t + ' ' * (n - len(t)), 'risk', 'beast', False, kind=Malformed); return [f(MAX_BYTES), f(MAX_BYTES + 1)], [False, True]"),
    once("support", "Could not tell is worse than a warning and better than a failure", "s = Status; return [worst([s.DEGRADED, s.UNKNOWN]).value, worst([s.UNKNOWN, s.FAILED]).value, worst([]).value], ['unknown', 'failed', 'ok']"),
    once("support", "The exit code of a warning is 0, of could not tell 3, of a failure 1", "s = Status; return [system(*x).exit_code for x in ((s.OK,), (s.DEGRADED, s.OK), (s.UNKNOWN, s.DEGRADED), (s.UNKNOWN, s.FAILED))], [0, 0, 3, 1]"),
    once("architect", "Without the real machine a report names no folder and no stored data", "f = lambda r: refused(parse, text(r), 'risk', 'ci', False, kind=Malformed); return [f(lay(one(), mode='ci')), f(lay(one(), mode='ci', paths=('C:/A',))), f(lay(one(tier='fresh'), mode='ci')), f(lay(one(tier='intact'), mode='ci'))], [False, True, True, True]"),
    once("architect", "A dry run needs its own check and only it has one", "f = lambda r, d: refused(parse, text(r), 'risk', 'beast', d, kind=Malformed); w = one(1, tier='works'); return [f(lay(one(), w), True), f(lay(one()), True), f(lay(one(), w), False)], [False, True, True]"),
    once("support", "A layer that could not be asked is unknown, one that printed nothing has failed", "a = answer('', 0); return [read_answer(SPEC, Answer(error='no environment'), 'beast', False).status.value, read_answer(SPEC, a, 'beast', False).status.value], ['unknown', 'failed']"),
    once("data", "Two folders of one drive are one check, a folder that is not there is none", "v = {'C:/A': 'C', 'C:/B': 'C', 'E:/X': None}; r = machine_checks(list(v), NS(volume=lambda p: v[p] and NS(key=v[p], name=v[p], free_bytes=30 * GIB)), DiskLimits(20, 5)); return [len(r), 'C:/A, C:/B' in r[0].detail], [1, True]"),
])

ENGINE = HOLD + '''
import json, tempfile
from datetime import date, datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
from app import health as H
from app.adapters import schedule as SC
from app.core import window as W
from app.services import common as C, evaluate as V, run as R, shadow as SH
from marketdata.api import Calendar
_T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
def day(g): return date(2026, 1, 1) + timedelta(days=g.randint(0, 700))
def exp(stage, t, ok=lambda d: True): return H._expected_day(stage, t.replace(tzinfo=H.IST), ok)
def box(): return Path(tempfile.mkdtemp(dir=_T.name))
def sig(d, **k): return dict(asOf=d, executionDate=d, actions=[dict(ticker="A", side="BUY", qty=5, bucket="MidCap")]) | k
def put(root, d, text=None): (root / "signals").mkdir(exist_ok=True); (root / "signals" / f"signals_{d}.json").write_text(text if text is not None else json.dumps(sig(d)))
def iso(d, n=0): return (d + timedelta(days=n)).isoformat()
'''
table("S8-ENG", 1, "the Engine", "app", ENGINE, [
    law("support", "The last try of a day is the one in the last hour, and the minute before it is not", "d = day(g); e = W.retry_end(d, '08:00'); f = lambda m: W.final_attempt('08:00', e - timedelta(minutes=m), d); return [f(61), f(60), f(0)], [False, True, True]", n=60),
    law("support", "Of the scheduler's hourly tries of a day, only the last is the last try", "d = day(g)\nwhile d.weekday() > 4: d += timedelta(days=1)\nt = next(t for t in SC.TASKS if t.stage == 'run'); x = next(x for x in t.triggers if d.strftime('%A') in x.days); s = datetime.combine(d, time.fromisoformat(x.at), W.IST); n = int(H._duration(x.duration).total_seconds() // 3600); return [W.final_attempt('08:00', s + timedelta(hours=i), d) for i in range(n + 1)], [False] * n + [True]", n=60),
    law("support", "The run's window in the health check closes when the run's own last hour ends", "d = day(g); return H._window_closes('run', d) == (None if d.weekday() > 4 else W.retry_end(d, '08:00').replace(tzinfo=None))", n=80),
    law("support", "A stage is due from the minute its window closes: a plain second search", "s = g.choice(['run', 'evaluate', 'surveillance']); now = datetime.combine(day(g), time(g.randint(0, 23), g.choice([0, 15, 59]))); ok = lambda d: int(d[-2:]) % 7 != 0; w = [iso(now.date(), -n) for n in range(12) if ok(iso(now.date(), -n)) and (c := H._window_closes(s, now.date() - timedelta(days=n))) and c <= now]; return exp(s, now, ok), w[0]", n=80),
    once("support", "The lists of a day are due at 22:15 that evening, not a minute before", "return [exp('surveillance', datetime(2026, 12, 23, 22, m)) for m in (14, 15)], ['2026-12-22', '2026-12-23']"),
    law("market", "The week's last session is the one whose next session is in another week, over new year too", "c = Calendar({iso(day(g)): 'holiday' for _ in range(40)}); d = day(g)\nwhile not c.is_trading_day(d): d += timedelta(days=1)\nrest = [d + timedelta(days=i) for i in range(1, 7 - d.weekday())]; return V.week_ends(c, d), not any(c.is_trading_day(x) for x in rest)", n=80),
    once("market", "A strategy may start on the run day itself, not the day after", "f = lambda s: refused(R.check_since, [NS(ref=NS(since=s, strategy='m'), where='live')], '2026-12-23'); return [f('2026-12-23'), f('2026-12-24'), f(None)], [False, True, False]"),
    once("market", "A start on the day of the last change is too old and the run day is used, a day later it is used", "c = dict(strategy='m', version='1', since='2026-12-10'); f = lambda s: R.go_live_day(c, 'm', '2', s, '2026-12-23')[0]; return [f('2026-12-10'), f('2026-12-11'), f(None)], ['2026-12-23', '2026-12-11', '2026-12-23']"),
    once("market", "The same strategy and version goes live once", "return R.go_live_day(dict(strategy='m', version='1', since='2026-12-10'), 'm', '1', '2026-12-20', '2026-12-23'), (None, None)"),
    law("data", "An order file that does not read stops the day while its orders may still fill, on the last day of their life too", "n, d = g.randint(1, 9), day(g); r = []\nfor k in (n, n + 1, 0):\n    b = box(); put(b, iso(d, -k), ''); r.append(refused(SH.pending, b, iso(d), n))\nreturn r, [True, False, False]", n=15),
    once("data", "Half a share stops the day, five shares written 5.0 do not", "r = []\nfor q in (5, 5.0, 5.5, True, '5'):\n    b = box(); put(b, '2026-12-22', json.dumps(sig('2026-12-22', actions=[dict(ticker='A', side='BUY', qty=q, bucket='MidCap')]))); r.append(refused(SH.pending, b, '2026-12-23', 7))\nreturn r, [False, False, True, True, True]"),
    law("data", "Signal files are kept for exactly their weeks, backups for exactly thirty days", "d, w = day(g), g.randint(1, 60); b = box(); [put(b, iso(d, -7 * w - k)) for k in (0, 1)]; [(b / 'backup' / iso(d, -k)).mkdir(parents=True) for k in (30, 31)]; R.housekeeping(dict(paths=dict(risk=str(b)), signals=dict(retentionWeeks=w)), iso(d), d, b); return [sorted(p.stem[8:] for p in (b / 'signals').iterdir()), sorted(p.name for p in (b / 'backup').iterdir())], [[iso(d, -7 * w)], [iso(d, -30)]]", n=10),
    once("support", "The last minute of a day is a time, the minute after it is not", "return [C._clock(t) for t in ('00:00', '23:59', '24:00', '8:00', '08:60', '08:00 ')], [True, True, False, False, False, False]"),
    law("market", "The drawdown of a holding is from its highest close since it was bought, that day in and the day before out", "import pandas as pd\nd = [iso(date(2026, 3, 1), i) for i in range(12)]; c = [float(g.randint(50, 150)) for _ in d]; k = g.randint(1, 11); df = pd.DataFrame(dict(Date=d, Close=c)); x = V.positions_rows(d[-1], [dict(ticker='A', qty=3, trackStart=d[k], avgCostInr=77.0)], None, lambda s, t, a, b: df)[0]; before = c[-2] if k < 11 else 77.0; return [x['drawdown'], x['day_return'], x['day_pl']], [round(c[-1] / max(c[k:]) - 1, 6), round(c[-1] / before - 1, 6), 3 * (c[-1] - before)]", n=40),
    once("data", "A holding without a price on the day has no row, rather than an old one", "import pandas as pd\ndf = pd.DataFrame(dict(Date=['2026-03-02', '2026-03-03'], Close=[1.0, 2.0])); return V.positions_rows('2026-03-04', [dict(ticker='A', qty=3, trackStart='2026-03-02', avgCostInr=1.0)], None, lambda *a: df), []"),
    once("data", "A number exactly at its limit is taken, and true is no number", "return [C._num(0), C._num(-1e-12), C._num(1, 0, 1), C._num(1.0000001, 0, 1), C._num(True), C._int(1, 1), C._int(0, 1), C._int(1.0, 1)], [True, False, True, False, False, True, False, False]"),
    once("data", "A portfolio sync exactly as old as it may be lets the day run, one trading day older does not", "from unittest.mock import patch\nc = Calendar({'2026-12-25': 'holiday'}); cfg = dict(gate=dict(index='N', maxLedgerLagTradingDays=1)); md = None\ndef f(good, status='ok'):\n    with patch.object(R.market, 'missing', lambda *a: []), patch.object(R, 'index_close', lambda *a: 1.0), patch.object(R.record, 'sync_status', lambda live: (status, good)): return refused(R.check_gate, cfg, md, c, '2026-12-28', None, 1, kind=R.Gate)\nreturn [f('2026-12-28'), f('2026-12-24'), f('2026-12-23'), f('2026-12-28', 'failed')], [False, False, True, True]"),
    once("data", "A year whose holidays are not known stops the day, whatever its data says", "f = lambda y: refused(R.check_gate, dict(gate={}), None, Calendar({'2026-12-25': 'holiday'}), y, None, None, kind=ValueError); return f('2027-01-04'), True"),
    once("market", "Lists of the day itself allow buys, those of the day before do not", "import pandas as pd\nfrom unittest.mock import patch\nfrom app.services import surveillance as U\nt = pd.DataFrame([dict(date='2026-12-22', list='GSM', symbol='A', value='1')]); md = NS(as_of=lambda d: NS(status=lambda: NS(gaps=()), surveillance=lambda: t))\nwith patch.object(U, 'surveillance_lists', lambda r, d: {'asOf': d}): x = [U.load(md, {}, None, d) for d in ('2026-12-22', '2026-12-23')]\nreturn [[y['status'], y['entries'], y['exits'] is None] for y in x], [['ok', True, False], ['stale', False, True]]"),
])
