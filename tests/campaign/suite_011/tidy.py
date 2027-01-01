"""The clean-ups: what each one keeps and what it removes, to the day, over year ends and long pauses, and that nothing else is touched."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law

once = lambda *a, **k: law(*a, n=1, **k)
many = lambda *a, n=25, **k: law(*a, n=n, **k)
DAYS = HOLD + '''
import json, os, shutil, tempfile
from datetime import date, timedelta
from pathlib import Path
_T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
def room(): return Path(tempfile.mkdtemp(dir=_T.name)).resolve()
def ago(t, n): return (t - timedelta(days=n)).isoformat()
def any_day(g): return date(2026, 1, 1) + timedelta(days=g.randint(0, 1500))
def names(d): return sorted(p.name for p in d.iterdir()) if d.exists() else []
def some(g, n=12, far=400): return sorted({g.choice([0, 1, g.randint(0, far)]) for _ in range(n)})
'''
SYNC = DAYS + '''
from portfolio.services.sync import housekeeping
def clean(h, today, snaps=90, backups=30): housekeeping(h, today, {"snapshotRetentionDays": snaps, "backupRetentionDays": backups})
def lay(h, sub, name, days):
    (h / sub).mkdir(exist_ok=True)
    for d in days: (h / sub / name.format(d)).write_text(d)
def home(t, back=(), **kinds):
    h = room(); (h / "snapshots").mkdir(); (h / "backups").mkdir(); lay(h, "backups", "portfolio_{}.sqlite", [ago(t, n) for n in back])
    for k, v in kinds.items(): lay(h, "snapshots", k + "_{}.json", [ago(t, n) for n in v])
    return h
def left(t, ages, limit): return sorted(ago(t, n) for n in ages if n <= limit or n == min(ages))
def dates(d, head): return sorted(x.split("_")[1].split(".")[0] for x in names(d) if x.startswith(head))
'''
rows = [
    many("support", "Backups of the record: those of the last 30 days and the newest stay, every older one goes, on any day", "t = any_day(g); a = some(g); h = home(t, a); clean(h, t); return dates(h / 'backups', 'portfolio'), left(t, a, 30)"),
    many("support", "Backups of the record: any retention setting is kept to the day", "t = any_day(g); a = some(g); k = g.randint(1, 200); h = home(t, a); clean(h, t, backups=k); return dates(h / 'backups', 'portfolio'), left(t, a, k)"),
    many("support", "Cleaning twice on a day removes nothing more", "t = any_day(g); a = some(g); h = home(t, a, holdings=a); clean(h, t); x = names(h / 'backups') + names(h / 'snapshots'); clean(h, t); return names(h / 'backups') + names(h / 'snapshots'), x"),
    many("support", "Cleaned every evening for a season there are never more than 31 backups, and last night's is always there", "t = date(2026, 11, 1); h = home(t); ok = []\nfor i in range(120):\n    d = t + timedelta(days=i); lay(h, 'backups', 'portfolio_{}.sqlite', [d.isoformat()]); clean(h, d); n = dates(h / 'backups', 'portfolio'); ok.append(len(n) == min(i + 1, 31) and n[-1] == d.isoformat())\nreturn all(ok)", n=1),
    once("support", "After a pause of a year the one old backup stays until a new one is there", "t = date(2027, 6, 1); h = home(t, [365, 366]); clean(h, t); a = dates(h / 'backups', 'portfolio'); lay(h, 'backups', 'portfolio_{}.sqlite', ['2027-06-01']); clean(h, t); return (a, dates(h / 'backups', 'portfolio')), (['2026-06-01'], ['2027-06-01'])"),
    many("security", "The owner's other files beside the backups are never touched", "t = any_day(g); h = home(t, [0, 99]); [(h / 'backups' / n).write_text('x') for n in ('mine.sqlite', 'notes.txt', 'old_2020-01-01.sqlite')]; (h / 'inputs').mkdir(); (h / 'inputs' / 'cash_flows.csv').write_text('x'); clean(h, t); return names(h / 'backups'), sorted([f'portfolio_{t}.sqlite', 'mine.sqlite', 'notes.txt', 'old_2020-01-01.sqlite'])", n=5),
    once("support", "With no folder of replies or backups yet, cleaning does nothing and does not fail", "h = room(); clean(h, date(2026, 12, 31)); return names(h), []"),
    many("support", "A backup dated after today, from a clock set back, stays, and so does today's", "t = any_day(g); h = home(t, [-3, 0, 31]); clean(h, t); return dates(h / 'backups', 'portfolio'), [ago(t, 0), ago(t, -3)]", n=5),
]
for kind in ("tradebook", "positions", "holdings"):
    rows += [
        many("support", f"Raw {kind} replies: those of the last 90 days and the newest stay, every older one goes", f"t = any_day(g); a = some(g); h = home(t, **{{{kind!r}: a}}); clean(h, t); return dates(h / 'snapshots', {kind!r}), left(t, a, 90)"),
        many("support", f"Each kind of reply keeps its own newest: old {kind} replies stay when the others are new", f"t = any_day(g); h = home(t, **{{k: ([200, 300] if k == {kind!r} else [0, 300]) for k in ('tradebook', 'positions', 'holdings')}}); clean(h, t); return [dates(h / 'snapshots', k) for k in ('tradebook', 'positions', 'holdings')], [[ago(t, 200 if k == {kind!r} else 0)] for k in ('tradebook', 'positions', 'holdings')]", n=5),
    ]
table("S11-TDY", 1, "portfolio", "portfolio", SYNC, rows)

RISKS = DAYS + '''
from datetime import datetime
from risk.store.sqlite import RiskStore
from tests.risk.factory import EXAMPLE
VALUES = {"values/live_rules.json": "{}", "values/simple.json": "{}"}
def store():
    h = room() / "risk"; h.mkdir(); s = RiskStore.open(h, readonly=False); s.accept(json.dumps(EXAMPLE), VALUES, datetime(2026, 12, 22, 8), expected_version=None); return h, s
def lay(h, t, ages): (h / "backups").mkdir(exist_ok=True); [(h / "backups" / f"risk_{ago(t, n)}.sqlite").write_bytes(b"old") for n in ages if n]
def dates(h): return [x[5:15] for x in names(h / "backups") if x.startswith("risk_")]
'''
table("S11-TDY", 15, "risk", "risk", RISKS, [
    many("support", "Backups of the risk record: the last 30 days' stay, every older one goes when today's is made, on any day", "t = any_day(g); a = some(g); h, s = store(); lay(h, t, a); s.backup(t.isoformat()); s.close(); return dates(h), sorted({ago(t, n) for n in a if n <= 30} | {t.isoformat()})"),
    many("support", "A second backup of a day replaces the first and removes nothing more", "t = any_day(g); a = some(g); h, s = store(); lay(h, t, a); s.backup(t.isoformat()); x = dates(h); s.backup(t.isoformat()); s.close(); return dates(h), x", n=8),
    many("security", "The owner's other files beside the risk backups are never touched", "t = any_day(g); h, s = store(); lay(h, t, [99]); [(h / 'backups' / n).write_text('x') for n in ('mine.sqlite', 'notes.txt')]; s.backup(t.isoformat()); s.close(); return names(h / 'backups'), sorted(['mine.sqlite', 'notes.txt', f'risk_{t}.sqlite'])", n=5),
    once("support", "Backed up on every weekday over New Year, the last 30 days are there and nothing older", "h, s = store(); t = date(2026, 11, 2)\nfor i in range(90):\n    d = t + timedelta(days=i)\n    if d.weekday() < 5: s.backup(d.isoformat()); last = d\ns.close(); return dates(h), [(last - timedelta(days=n)).isoformat() for n in range(30, -1, -1) if (last - timedelta(days=n)).weekday() < 5]"),
    once("support", "After a pause of a year the old backup goes only when the new one is whole", "h, s = store(); s.backup('2026-01-05'); a = dates(h); s.backup('2027-01-05'); s.close(); return (a, dates(h), (h / 'backups' / 'risk_2027-01-05.sqlite').stat().st_size > 0), (['2026-01-05'], ['2027-01-05'], True)"),
    many("support", "A backup dated after today, from a clock set back, stays", "t = any_day(g); h, s = store(); lay(h, t, [-3]); s.backup(t.isoformat()); s.close(); return dates(h), [ago(t, 0), ago(t, -3)]", n=5),
    once("security", "The risk record itself and the account's files are never cleaned away", "h, s = store(); (h / 'account.json').write_text('{}'); (h / 'values').mkdir(); (h / 'values' / 'a.json').write_text('{}'); lay(h, date(2026, 12, 1), [50]); s.backup('2026-12-01'); s.close(); return [(h / x).exists() for x in ('risk.sqlite', 'account.json', 'values/a.json')], [True] * 3"),
])

ENGINE = DAYS + '''
from app.services import run as R
def world(g, t):
    b, h = room(), room(); (h / "_state").mkdir(); (h / "_state" / "live.json").write_text(t.isoformat()); return b, h
def clean(b, h, t, asof=None, weeks=8): R.housekeeping({"paths": {"risk": str(b)}, "signals": {"retentionWeeks": weeks}}, (asof or t).isoformat(), t, h)
def lay(d, name, days): d.mkdir(parents=True, exist_ok=True); [(d / name.format(x)).write_text(x) for x in days]
def dates(d, head): return sorted(x.split("_")[1].split(".")[0] for x in names(d) if x.startswith(head))
'''
PLACES = {"signals": ("signals_{}.json", "live signal files"), "shadow/signals": ("signals_{}.json", "the shadow's signal files"), "paper/mom.a/signals": ("signals_{}.json", "a paper strategy's signal files"),
          "reports": ("report_{}.html", "report pages")}
rows = []
for place, (file, name) in PLACES.items():
    head = file.split("_")[0]
    rows += [
        many("support", f"The Engine keeps {name} for their weeks, to the day, and removes every older one", f"t = any_day(g); w = g.randint(1, 30); a = some(g); b, h = world(g, t); lay(b / {place!r}, {file!r}, [ago(t, n) for n in a]); clean(b, h, t, weeks=w); return dates(b / {place!r}, {head!r}), sorted(ago(t, n) for n in a if n <= 7 * w)"),
        many("support", f"The weeks of {name} are counted from the session, not from the day the run happened", f"t = any_day(g); b, h = world(g, t); lay(b / {place!r}, {file!r}, [ago(t, 56), ago(t, 57), ago(t, 60)]); clean(b, h, t, t - timedelta(days=1)); return dates(b / {place!r}, {head!r}), sorted([ago(t, 56), ago(t, 57)])", n=6),
    ]
rows += [
    many("support", "The marks of finished days go with their signal files", "t = any_day(g); a = some(g); b, h = world(g, t)\nfor x in ('signals', 'finished'): lay(b / 'signals', x + '_{}.json', [ago(t, n) for n in a])\nclean(b, h, t); return dates(b / 'signals', 'finished'), dates(b / 'signals', 'signals')"),
    many("support", "The Engine's evening copies: those of the last 30 days stay, every older folder goes whole", "t = any_day(g); a = [n for n in some(g) if n]; b, h = world(g, t); [lay(b / 'backup' / ago(t, n) / 'nav', 'nav.csv', ['x']) for n in a]; clean(b, h, t); return names(b / 'backup'), sorted({ago(t, n) for n in a if n <= 30} | {t.isoformat()})"),
    many("support", "Tonight's copy holds tonight's figures and the strategy's memory", "t = any_day(g); b, h = world(g, t); lay(b / 'nav', 'nav.csv', ['one']); lay(b / 'shadow', 's.csv', ['two']); lay(b / 'paper' / 'm', 'p.csv', ['three']); clean(b, h, t); d = b / 'backup' / t.isoformat(); return [(d / x).read_text() for x in ('nav/nav.csv', 'shadow/s.csv', 'paper/m/p.csv', 'strategy_state/live.json')], ['one', 'two', 'three', t.isoformat()]", n=5),
    once("support", "A second run of an evening brings its copy up to date", "t = date(2026, 12, 31); b, h = world(g, t); lay(b / 'nav', 'nav.csv', ['one']); clean(b, h, t); lay(b / 'nav', 'nav.csv', ['two']); clean(b, h, t); return (b / 'backup' / '2026-12-31' / 'nav' / 'nav.csv').read_text(), 'two'"),
    many("security", "Files without a date in their name, and other folders, are never touched", "t = any_day(g); b, h = world(g, t); lay(b / 'signals', '{}', ['readme.txt', 'signals_latest.json']); lay(b / 'state', '{}', ['ladder_state.json']); lay(b / 'logs', 'run_{}.log', ['2001-01-01']); clean(b, h, t); return [names(b / 'signals'), names(b / 'state'), names(b / 'logs')], [['readme.txt', 'signals_latest.json'], ['ladder_state.json'], ['run_2001-01-01.log']]", n=5),
    once("support", "On the first evening, with no folder yet, cleaning does not fail", "t = date(2026, 12, 31); b, h = room(), room(); clean(b, h, t); return names(b), []"),
    once("chaos", "A report held open by another program does not stop the evening's clean-up silently: it is an error the run names", "t = date(2026, 12, 31); b, h = world(g, t); lay(b / 'reports', 'report_{}.html', ['2020-01-01']); f = open(b / 'reports' / 'report_2020-01-01.html')\ntry: clean(b, h, t); return not (b / 'reports' / 'report_2020-01-01.html').exists()\nexcept OSError: return True\nfinally: f.close()"),
    many("support", "Cleaned every evening for a season over New Year, each kind has exactly its days", "t = date(2026, 11, 1); b, h = world(g, t)\nfor i in range(100): d = t + timedelta(days=i); lay(b / 'signals', 'signals_{}.json', [d.isoformat()]); lay(b / 'reports', 'report_{}.html', [d.isoformat()]); clean(b, h, d, weeks=4)\nreturn [len(names(b / x)) for x in ('signals', 'reports', 'backup')], [29, 29, 31]", n=1),
    once("security", "The strategy's own folder and its memory stay after a clean-up years later", "t = date(2030, 1, 1); b, h = world(g, t); lay(h / 'mom', '{}', ['strategy.py']); clean(b, h, t); return names(h), ['_state', 'mom']"),
]
table("S11-TDY", 22, "app", "app", ENGINE, rows)
