"""What each layer keeps on disk: the strategy's memory, the lifetime tries, the portfolio's events and record, the accepted risk rules."""
# ruff: noqa: E501 - a row is one question and its answer

from tests.campaign.suite_002.ask import Raises, Row, table

HOMES = '''
import os, sqlite3, tempfile
from pathlib import Path
_ROOT = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
_MADE = []
def home():
    """A new empty folder, gone when the case ends."""
    _MADE.append(1); p = Path(_ROOT.name).resolve() / f"home{len(_MADE)}"; p.mkdir(); return p
def refused(f):
    """The name of the error f raises, or 'answered'."""
    try: f()
    except Exception as e: return type(e).__name__
    return "answered"
'''

MEMORY = HOMES + '''
from strategy_sdk.store import StateStore
def keep(store, portfolio="live", day="2026-12-28", before=None, after=None, old=None, new=None, label="mom.weekly", version="1.0.0"):
    return store.save(portfolio, "mom", label, version, day, {"n": 1} if before is None else before, {"n": 2} if after is None else after,
                      {"AAA": 90.0} if old is None else old, {"AAA": 95.0} if new is None else new)
def kept(**ch): s = StateStore(home()); keep(s, **ch); return s
def start(store, day="2026-12-29", portfolio="live", strategy="mom", label="mom.weekly", version="1.0.0"):
    s = store.load(portfolio, strategy, label, version, day); return [s.state, s.stops, s.note]
def edited(**ch):
    """A store whose file was changed by hand."""
    s = kept(); p = s.path("live"); p.write_text(json.dumps(json.loads(p.read_text(encoding="utf-8")) | ch), encoding="utf-8"); return s
'''
M_ROWS = [
    Row("support", "The first run of a portfolio starts empty and says so", "r = start(StateStore(home()))", [{}, {}, "STATE_NEW"]),
    Row("market", "The next day starts from the memory and the stops of the last one", "r = start(kept())", [{"n": 2}, {"AAA": 95}, ""], "high"),
    Row("support", "A rerun of the same day starts where the first run started", "r = start(kept(), day='2026-12-28')", [{"n": 1}, {"AAA": 90}, ""], "high"),
    Row("architect", "A new version of the strategy keeps its memory and says which version left it", "r = start(kept(), version='1.0.1')", [{"n": 2}, {"AAA": 95}, "STATE_CARRIED:1.0.0"]),
    Row("market", "Another strategy never starts with this one's stops", "r = start(kept(), strategy='other', label='other.weekly')", [{}, {}, "STATE_RESET:mom.weekly"], "high"),
    Row("chaos", "An empty memory file is refused", "s = kept(); s.path('live').write_text(''); r = start(s)", Raises("cannot be read", "StateInvalid"), "high"),
    Row("chaos", "A file of zero bytes from a power cut is refused", "s = kept(); s.path('live').write_bytes(bytes(400)); r = start(s)", Raises("cannot be read", "StateInvalid"), "high"),
    Row("security", "A file nested a hundred thousand deep is refused, not a crash", "s = kept(); s.path('live').write_text('[' * 100_000); r = start(s)", Raises("cannot be read", "StateInvalid")),
    Row("chaos", "A file with a part missing is refused", "s = kept(); p = s.path('live'); d = json.loads(p.read_text()); del d['stops']; p.write_text(json.dumps(d)); r = start(s)", Raises("not a saved strategy memory", "StateInvalid")),
    Row("chaos", "A stop of zero in the file is refused", "r = start(edited(stops={'AAA': 0}))", Raises("price above 0", "StateInvalid"), "high"),
    Row("chaos", "A stop written as text in the file is refused", "r = start(edited(stops={'AAA': '95'}))", Raises("price above 0", "StateInvalid"), "high"),
    Row("support", "The file of another portfolio, copied over this one, is refused", "s = kept(portfolio='shadow'); s.path('live').write_bytes(s.path('shadow').read_bytes()); r = start(s)", Raises("holds portfolio 'shadow'", "StateInvalid"), "high"),
    Row("security", "A portfolio's name cannot lead out of the memory's folder", "s = StateStore(home()); r = [refused(lambda n=n: s.path(n)) for n in ('../live', 'a/b', 'a\\\\b', '', '.live', 'C:live', None)]", ["StateInvalid"] * 7, "high"),
    Row("data", "Two portfolios whose names differ only in case do not overwrite each other", "s = kept(); refused(lambda: keep(s, portfolio='Live')); r = start(s)", [{"n": 2}, {"AAA": 95}, ""]),
    Row("data", "Memory is not saved under a day that does not exist", "r = str(keep(StateStore(home()), day='2026-02-30'))", Raises("day", "StateInvalid")),
    Row("data", "Memory is not read for a day that is no ISO date", "r = start(kept(), day='29-12-2026')", Raises("29-12-2026", "StateInvalid")),
    Row("support", "Text in Hindi and a rupee sign come back as they were", "r = start(kept(after={'नोट': '₹100'}))[0]", {"नोट": "₹100"}),
    Row("chaos", "A save that is refused leaves the last good memory", "s = kept(); e = refused(lambda: keep(s, day='2026-12-29', after={'n': float('inf')})); r = [e, start(s)]", ["StateInvalid", [{"n": 2}, {"AAA": 95}, ""]], "high"),
    Row("market", "A stop below zero is never saved", "r = str(keep(StateStore(home()), new={'AAA': -1.0}))", Raises("price above 0", "StateInvalid"), "high"),
    Row("support", "A save leaves one file and nothing beside it", "s = kept(); keep(s, day='2026-12-29'); r = sorted(p.name for p in s.folder.iterdir())", ["live.json"]),
    Row("data", "A tuple in the memory comes back as the list a rerun would see", "r = start(kept(after={'last': (1, 2)}))[0]", {"last": [1, 2]}),
    Row("architect", "What a strategy does to the memory it was given does not reach the file", "s = kept(after={'days': [1]}); s.load('live', 'mom', 'mom.weekly', '1.0.0', '2026-12-29').state['days'].append(2); r = start(s)[0]", {"days": [1]}),
]

LEDGER = HOMES + '''
from hpo.core.store import exclusive_lock
from hpo.core.tries import TryLedger, read_counts
def ledger(text=None, wait=0.0):
    p = home() / "tries.json"
    if text is not None: p.write_text(text if isinstance(text, str) else json.dumps(text), encoding="utf-8")
    return TryLedger(p, wait)
def names(**by): return {"strategies": by}
'''
L_ROWS = [
    Row("support", "No ledger yet counts nothing and a look writes nothing", "l = ledger(); r = [read_counts(l.path), l.path.exists(), len(list(l.path.parent.iterdir()))]", [{}, False, 0]),
    Row("economist", "The same try run twice is one try", "l = ledger(); r = [l.add('mom', ['a', 'b', 'a']), l.add('mom', ['b']), l.count('mom')]", [2, 2, 2], "high"),
    Row("economist", "Each strategy's tries are counted apart", "l = ledger(); l.add('mom', ['a', 'b']); l.add('pair', ['a']); r = read_counts(l.path)", {"mom": 2, "pair": 1}, "high"),
    Row("chaos", "One text in place of a list of tries is refused", "r = ledger().add('mom', 'abc')", Raises("one string")),
    Row("chaos", "A batch with one empty try records none of them", "l = ledger(); e = refused(lambda: l.add('mom', ['a', ''])); r = [e, l.count('mom')]", ["ValueError", 0]),
    Row("data", "A name with a space around it is refused, not a second strategy", "r = [refused(lambda n=n: ledger().add(n, ['a'])) for n in (' mom', 'mom ', '', '  ', None, 5)]", ["ValueError"] * 6),
    Row("chaos", "A ledger cut in half is refused, never counted as fewer tries", "r = ledger('{\"strategies\": {\"mom\": [\"a\", \"b').count('mom')", Raises("not JSON"), "high"),
    Row("chaos", "An empty ledger file is refused, never counted as no tries", "r = read_counts(ledger('').path)", Raises("not JSON"), "high"),
    Row("data", "A strategy named twice in the file is refused", "r = ledger('{\"strategies\": {\"mom\": [\"a\"], \"mom\": [\"b\"]}}').count('mom')", Raises("twice"), "high"),
    Row("data", "Anything beside the strategies in the file is refused", "r = ledger({**names(mom=['a']), 'note': 'x'}).count('mom')", Raises("nothing else")),
    Row("data", "A number in place of a strategy's list is refused", "r = ledger(names(mom=5)).count('mom')", Raises("list")),
    Row("data", "A try that is not text is refused", "r = ledger(names(mom=['a', 7])).count('mom')", Raises("list of non-empty strings")),
    Row("data", "A try listed twice in the file counts once", "r = read_counts(ledger(names(mom=['a', 'a', 'b'])).path)", {"mom": 2}),
    Row("security", "A ledger that lost a try during a study stops the study", "l = ledger(); l.add('mom', ['a', 'b']); l.path.write_text(json.dumps(names(mom=['a']))); r = l.add('mom', ['c'])", Raises("shrank", "RuntimeError"), "high"),
    Row("security", "A ledger deleted during a study stops the study", "l = ledger(); l.add('mom', ['a']); l.path.unlink(); r = l.count('mom')", Raises("shrank", "RuntimeError"), "high"),
    Row("chaos", "A ledger in use is 'busy', and nothing is added", "l = ledger()\nwith exclusive_lock(l.path.with_name('tries.json.lock')): e = refused(lambda: l.add('mom', ['a']))\nr = [e, l.count('mom')]", ["Busy", 0]),
    Row("support", "A lock left by a process that is gone is taken over", "l = ledger(); l.path.with_name('tries.json.lock').write_text('4194301'); r = l.add('mom', ['a'])", 1),
    Row("support", "A ledger saved by Notepad still reads", "l = ledger(); l.path.write_text(json.dumps(names(mom=['a'])), encoding='utf-8-sig'); r = l.count('mom')", 1),
]

EVENTS = '''
from portfolio.core.events import Event, canonical, validate
def ev(kind, part="strategy", day="2026-12-29", key="k", source="MANUAL", **p): return Event("live", part, day, kind, key, p, source)
def trade(kind="Buy", ticker="AAA", qty=10, price=100.0, charges=1.0, cash=None, **k):
    return ev(kind, ticker=ticker, qty=qty, price=price, charges=charges, cashDelta=(-1001.0 if kind == "Buy" else 999.0) if cash is None else cash, **k)
def intent(**ch): return ev("Intent", **{"ticker": "AAA", "side": "BUY", "qty": 1, "executionDate": "2026-12-30", "expires": "2027-01-05", **ch})
'''
E_ROWS = [
    Row("data", "Half a share is refused", "r = validate(trade(qty=10.5))", Raises("qty"), "high"),
    Row("data", "True is no quantity", "r = validate(trade(qty=True))", Raises("qty")),
    Row("data", "Charges below zero are refused", "r = validate(trade(charges=-1.0))", Raises("charges"), "high"),
    Row("economist", "A buy that brings cash in is refused", "r = validate(trade(cash=1000.0))", Raises("cashDelta"), "high"),
    Row("market", "A share sold for nothing is refused", "r = validate(trade('Sell', price=0.0))", Raises("price"), "high"),
    Row("market", "An option that expires worthless is allowed", "r = validate(trade('Sell', ticker='NFO:NIFTY30DEC2623000CE', price=0.0, part='own'))", None),
    Row("data", "A name with a space after it is not a second holding", "r = validate(trade(ticker='AAA '))", Raises("ticker")),
    Row("market", "A split of one to one is refused", "r = validate(ev('Split', ticker='AAA', ratio=1))", Raises("ratio")),
    Row("market", "A bonus that would leave fewer shares is refused", "r = validate(ev('Bonus', ticker='AAA', ratio=0.5))", Raises("ratio"), "high"),
    Row("market", "A demerger that leaves the whole price with the old share is refused", "r = validate(ev('Demerger', ticker='AAA', ratio=1.0, valuePerShare=5.0))", Raises("ratio")),
    Row("economist", "Money paid in belongs to the strategy, never to the own part", "r = validate(ev('CashFlow', part='own', type='DEPOSIT', amount=100.0))", Raises("part")),
    Row("economist", "A dividend is not booked as money paid in", "r = validate(ev('CashFlow', type='DIVIDEND', amount=100.0))", Raises("DIVIDEND"), "high"),
    Row("economist", "A withdrawal below zero is refused: it would add cash", "r = validate(ev('CashFlow', type='WITHDRAWAL', amount=-5000.0))", Raises("amount"), "high"),
    Row("chaos", "Money without end is refused", "r = validate(ev('CashFlow', type='DEPOSIT', amount=float('inf')))", Raises("amount"), "high"),
    Row("support", "A move to the part the shares are in already is refused", "r = validate(ev('Move', ticker='AAA', qty=1, to='strategy', closeValue=100.0))", Raises("other part")),
    Row("market", "A write-off of more than the whole value is refused", "r = validate(ev('WriteOff', ticker='AAA', lastClose=10.0, haircut=1.5))", Raises("haircut")),
    Row("support", "A correction that corrects nothing is refused", "r = validate(ev('Correct', target='k'))", Raises("new price")),
    Row("support", "A correction to a day that does not exist is refused", "r = validate(ev('Correct', target='k', day='2026-02-30'))", Raises("ISO date")),
    Row("market", "An order that expires before it may execute is refused", "r = validate(intent(expires='2026-12-29'))", Raises("expires")),
    Row("data", "An event of a kind nobody knows is refused", "r = validate(ev('Gift', ticker='AAA'))", Raises("kind")),
    Row("data", "A day without dashes is refused", "r = validate(trade(day='20261229'))", Raises("ISO date")),
    Row("data", "A key of spaces is refused", "r = validate(trade(key='  '))", Raises("key")),
    Row("market", "A day's value with a close of zero is refused", "r = validate(ev('Valued', closes={'AAA': 0.0}, positionsValue=0.0, nav=1.0, flow=0.0, twrIndex=100.0))", Raises("closes"), "high"),
    Row("support", "A reversal that names nothing is refused", "r = validate(ev('Reverse', keys=[]))", Raises("keys")),
    Row("architect", "The same fact always gives the same text to hash", "r = canonical(ev('Split', ticker='AAA', ratio=2)) == canonical(ev('Split', ratio=2.0, ticker='AAA'))", True, "high"),
    Row("security", "A recorded event cannot be changed in place", "e = trade(); e.payload['qty'] = 99; r = e.get('qty')", Raises("", "TypeError"), "high"),
]

RECORD = HOMES + EVENTS + '''
from portfolio.api import RunRecord, open_portfolio
from portfolio.store.sqlite import SqliteStore
def run(n=1): return RunRecord(f"r{n}", "test", "2026-12-29T16:30:00", "2026-12-29T16:31:00", "ok", {})
CASH = ev("CashFlow", day="2026-12-28", key="OPEN", type="OPENING", amount=100_000.0)
def record(h=None, *events, n=1):
    """The home of a record with the opening cash and events in it."""
    h = h or home()
    with open_portfolio("live", h, readonly=False) as p: p.record([CASH, *events], run(n))
    return h
def add(h, *events, n=2):
    with open_portfolio("live", h, readonly=False) as p: return len(p.record(list(events), run(n)))
def now(h, upto=None):
    with open_portfolio("live", h) as p: b = p.book(upto); return [b.cash, {t: q.qty for t, q in b.positions().items()}]
def count(h):
    with open_portfolio("live", h) as p: return [len(p.events()), len(p.runs())]
def sql(h, text):
    con = sqlite3.connect(h / "portfolio.sqlite")
    for (n,) in con.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall(): con.execute(f"DROP TRIGGER {n}")
    con.execute(text); con.commit(); con.close()
def verdict(h):
    with SqliteStore.open(h, readonly=True) as s: v = s.verify(); return [v.ok, v.reason or ""]
'''
R_ROWS = [
    Row("support", "A fill sent twice is booked once", "h = record(None, trade()); r = [add(h, trade()), now(h)]", [0, [98_999, {"AAA": 10}]], "high"),
    Row("data", "Within one batch a fill with the same key is booked once", "h = record(None, trade(), trade()); r = [count(h)[0], now(h)]", [2, [98_999, {"AAA": 10}]], "high"),
    Row("chaos", "One wrong event in a batch records none of it", "h = record(); e = refused(lambda: add(h, trade(key='a'), trade(key='b', qty=0))); r = [e, count(h)]", ["ValueError", [1, 1]], "high"),
    Row("support", "A run's id is used once", "h = record(); e = refused(lambda: add(h, trade(), n=1)); r = [e, count(h)]", ["ValueError", [1, 1]]),
    Row("security", "A record opened to read cannot be written", "h = record()\nwith open_portfolio('live', h) as p: r = p.record([trade()], run(2))", Raises("read-only", "PermissionError"), "high"),
    Row("architect", "An event of another portfolio is refused", "h = record()\nwith open_portfolio('shadow', h, readonly=False) as p: r = p.record([trade()], run(2))", Raises("shadow")),
    Row("architect", "Two portfolios in one record do not see each other", "h = record(None, trade())\nwith open_portfolio('shadow', h) as p: r = [p.book().cash, len(p.events())]", [0, 0], "high"),
    Row("market", "The book of an earlier day does not know the later fill", "h = record(None, trade(), trade(key='z', day='2026-12-30')); r = [now(h, '2026-12-29')[1], now(h)[1]]", [{"AAA": 10}, {"AAA": 20}], "high"),
    Row("security", "A quantity changed in the file is found", "h = record(None, trade()); sql(h, \"UPDATE events SET payload = replace(payload, '\\\"qty\\\":10', '\\\"qty\\\":90') WHERE key='k'\"); v = verdict(h); r = [v[0], 'changed after it was written' in v[1]]", [False, True], "high"),
    Row("security", "After a change in the file nothing more is written", "h = record(None, trade()); sql(h, \"UPDATE events SET day = '2026-12-27' WHERE key='k'\"); r = add(h, trade(key='z'))", Raises("verify", "Refused"), "high"),
    Row("security", "A last row deleted from the file is found", "h = record(None, trade()); sql(h, \"DELETE FROM events WHERE key='k'\"); v = verdict(h); r = [v[0], 'deleted' in v[1] or 'gone' in v[1]]", [False, True], "high"),
    Row("chaos", "An emptied record beside its backups is never started afresh", "h = record()\nwith SqliteStore.open(h) as s: s.backup(h / 'backups' / 'portfolio_2026-12-28.sqlite')\n[f.unlink() for f in h.glob('portfolio.sqlite*')]; r = record(h)", Raises("backups"), "high"),
    Row("support", "A backup put back in place is the same record", "h, g = record(None, trade()), home()\nwith SqliteStore.open(h) as s: s.backup(g / 'portfolio.sqlite')\nr = [verdict(g), now(g) == now(h)]", [[True, ""], True], "high"),
    Row("security", "A record in a OneDrive folder is refused", "r = str(record(home() / 'OneDrive - Office' / 'p'))", Raises("OneDrive"), "high"),
    Row("support", "Reading a record that is not there makes no file", "h = home(); e = refused(lambda: now(h)); r = [e, list(h.iterdir())]", ["ValueError", []]),
    Row("data", "A record of a newer schema is not read as if it were today's", "h = record(); sql(h, \"UPDATE meta SET value='99' WHERE name='schema'\"); r = now(h)", Raises("99")),
    Row("market", "Going live twice with the same strategy is one entry", "h = record()\nwith open_portfolio('live', h, readonly=False) as p: r = [p.go_live('mom', '1.0', '2026-12-29', run(2)), p.go_live('mom', '1.0', '2026-12-30', run(3)), p.live_strategy()]", [True, False, {"strategy": "mom", "version": "1.0", "since": "2026-12-29"}]),
]

RISK = HOMES + '''
from datetime import datetime
from risk.store.sqlite import RiskStore
DEFAULT = json.loads((Path(sys.path[0]) / "backtest" / "config" / "accounts" / "default.json").read_text(encoding="utf-8"))
ACCOUNT = json.dumps(DEFAULT)
VALUES = {n: json.dumps({"strategy": "momentum_rotation", "params": {}}) for n in ("values/regime_weekly.json", "values/vol_adjusted_monthly.json")}
AT = datetime(2026, 12, 29, 10, 0)
def other(**ch): return json.dumps(DEFAULT | ch)
def store(accept=True):
    s = RiskStore.open(home(), readonly=False)
    if accept: s.accept(ACCOUNT, VALUES, AT, expected_version=None)
    return s
def version(s): v = s.accepted(); return v and v.version_no
def sql(s, text):
    for (n,) in s._con.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall(): s._con.execute(f"DROP TRIGGER {n}")
    s._con.execute(text)
'''
K_ROWS = [
    Row("support", "A new home has nothing accepted", "s = store(False); r = [version(s), s.verify()]", [None, []]),
    Row("support", "The same rules accepted again make no new version", "s = store(); s.accept(ACCOUNT, VALUES, AT, expected_version=1); r = version(s)", 1),
    Row("architect", "A change made since the owner looked is not overwritten", "s = store(); s.accept(other(maxOrdersPerDay=5), VALUES, AT, expected_version=1); r = s.accept(other(maxOrdersPerDay=9), VALUES, AT, expected_version=1)", Raises("since", "Refused"), "high"),
    Row("security", "Rules whose settings file is missing are not accepted", "s = store(False); e = refused(lambda: s.accept(ACCOUNT, dict(list(VALUES.items())[:1]), AT, expected_version=None)); r = [e, version(s)]", ["Refused", None], "high"),
    Row("security", "A settings file the rules do not name is not accepted", "r = str(store(False).accept(ACCOUNT, VALUES | {'values/x.json': '{}'}, AT, expected_version=None))", Raises("values/x.json", "Refused")),
    Row("chaos", "Rules cut in half are not accepted, the last ones stay", "s = store(); e = refused(lambda: s.accept(ACCOUNT[:200], VALUES, AT, expected_version=1)); r = [e, version(s)]", ["AccountError", 1], "high"),
    Row("security", "A fingerprint that is no sha256 is refused", "r = str(store(False).accept(ACCOUNT, VALUES | {'code:momentum_rotation': 'abc'}, AT, expected_version=None))", Raises("sha256", "Refused")),
    Row("security", "A limit loosened in the file is found", "s = store(); sql(s, \"UPDATE accepted SET account_text = replace(account_text, '0.12', '0.92')\"); r = ['edited by hand' in ' '.join(s.verify()), refused(lambda: s.record_review('live', '2026-12-29', 'r1', '{}'))]", [True, "Refused"], "high"),
    Row("security", "The database itself refuses to change what was accepted", "s = store(); s._con.execute(\"UPDATE accepted SET account_text = 'x'\"); r = 'changed'", Raises("", "Error"), "high"),
    Row("support", "The same review twice is one, another one for that run is refused", "s = store(); a = lambda x: s.record_review('live', '2026-12-29', 'r1', x); a('{\"n\": 1}'); a('{\"n\": 1}'); r = [refused(lambda: a('{\"n\": 2}')), s._con.execute('SELECT count(*) FROM reviews').fetchone()[0]]", ["Refused", 1], "high"),
    Row("data", "A review that is a list, or cut in half, is refused", "s = store(); r = [refused(lambda x=x: s.record_review('live', '2026-12-29', 'r1', x)) for x in ('[]', '{\"n\": ')]", ["ValueError"] * 2),
    Row("data", "A review with NaN in it is refused: it is not JSON", "r = store().record_review('live', '2026-12-29', 'r1', '{\"nav\": NaN}')", Raises("JSON")),
    Row("chaos", "A file that is no database is refused by name", "h = home(); (h / 'risk.sqlite').write_bytes(b'not a database' * 100); r = str(RiskStore.open(h))", Raises("risk.sqlite", "Refused"), "high"),
    Row("support", "Old copies go after thirty days, the newest always stays", "s = store(); [s.backup(d) for d in ('2026-10-01', '2026-11-28', '2026-11-29', '2026-12-29')]; r = sorted(p.name for p in (s.path.parent / 'backups').iterdir())", ["risk_2026-11-29.sqlite", "risk_2026-12-29.sqlite"]),
    Row("support", "A copy of the rules opens and verifies", "s = store(); b = s.backup('2026-12-29'); h = home(); (h / 'risk.sqlite').write_bytes(b.read_bytes()); c = RiskStore.open(h); r = [version(c), c.verify()]; c.close()", [1, []], "high"),
]

LIST = HOMES + '''
from types import SimpleNamespace
from strategy_sdk.core.universes import from_file
WARNED = []
def read(text, day="2026-12-29", mode="live", known=("AAA", "BBB", "M&M"), encoding="utf-8"):
    p = home() / "list.csv"; p.write_bytes(text.encode(encoding))
    return from_file(SimpleNamespace(day=day, mode=mode, warn=WARNED.append, unknown=lambda s: sorted(set(s) - set(known))), p)
def members(*a, **k): return dict(read(*a, **k).members)
'''
U_ROWS = [
    Row("market", "A stock is in the list on its first and its last day, not before or after", "t = 'symbol,from,to\\nAAA,2026-02-01,2026-03-31\\n'; r = [sorted(members(t, d)) for d in ('2026-01-31', '2026-02-01', '2026-03-31', '2026-04-01')]", [[], ["AAA"], ["AAA"], []], "high"),
    Row("market", "A stock that moved to another group is in one group on each day", "t = 'symbol,group,from,to\\nAAA,Small,,2026-03-31\\nAAA,Large,2026-04-01,\\n'; r = [members(t, d) for d in ('2026-03-31', '2026-04-01')]", [{"AAA": "Small"}, {"AAA": "Large"}], "high"),
    Row("data", "Two stays of one stock that overlap are refused", "r = members('symbol,from,to\\nAAA,2026-01-01,2026-03-31\\nAAA,2026-03-31,\\n')", Raises("overlapping", "UniverseFileInvalid"), "high"),
    Row("market", "A stock the store does not know stops the list by name", "r = members('symbol\\nAAA\\nZZZ\\n')", Raises("ZZZ", "UniverseFileInvalid"), "high"),
    Row("economist", "A list without dates warns a backtest that it looks back with today's names", "read('symbol\\nAAA\\n', mode='backtest'); r = [len(WARNED), 'SURVIVORSHIP_RISK' in WARNED[0]]", [1, True], "high"),
    Row("support", "A list saved by Excel with a mark, empty lines and a last comma still reads", "r = members('symbol,group,\\r\\naaa , Large ,\\r\\n,,\\r\\n\\r\\nM&M,Large,\\r\\n', encoding='utf-8-sig')", {"AAA": "Large", "M&M": "Large"}),
    Row("data", "A day written the Indian way is refused with its line", "r = members('symbol,from\\nAAA,01-02-2026\\n')", Raises("line 2", "UniverseFileInvalid"), "high"),
    Row("data", "A stay that ends before it starts is refused with its line", "r = members('symbol,from,to\\nAAA,2026-03-01,2026-02-01\\n')", Raises("line 2", "UniverseFileInvalid")),
    Row("chaos", "A list with a heading and nothing under it is refused, not 'no stock today'", "r = members('symbol,group\\n')", Raises("no rows", "UniverseFileInvalid"), "high"),
    Row("chaos", "An empty list file is refused", "r = members('')", Raises("no symbol column", "UniverseFileInvalid")),
    Row("data", "A row with more cells than headings is refused", "r = members('symbol,group\\nAAA,Large,2026-01-01\\n')", Raises("more cells", "UniverseFileInvalid")),
    Row("security", "A name with a formula or a path in it is refused", "r = [refused(lambda s=s: members('symbol\\n' + s + '\\n')) for s in ('=1+1', '../AAA', '@AAA')]", ["UniverseFileInvalid"] * 3),
]

table("S4-MEM", 1, "strategy memory", "strategy_sdk", MEMORY, M_ROWS)
table("S4-TRY", 1, "lifetime tries", "hpo", LEDGER, L_ROWS)
table("S4-EVT", 1, "portfolio events", "portfolio", EVENTS, E_ROWS)
table("S4-REC", 1, "portfolio record", "portfolio", RECORD, R_ROWS)
table("S4-RSK", 1, "accepted risk rules", "risk", RISK, K_ROWS)
table("S4-LFL", 1, "a strategy's own list", "strategy_sdk", LIST, U_ROWS)
