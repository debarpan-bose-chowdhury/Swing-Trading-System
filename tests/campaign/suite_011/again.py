"""After something was put back, the days go on: the record twice in a month, the owner's files, the Engine's evening and the market data store."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law
from tests.campaign.suite_009.known import GROW
from tests.campaign.suite_010.chain import PRELUDE as DAY
from tests.campaign.suite_011.restore import BACK, FILES, MEMORY, RISKS

once = lambda *a, **k: law(*a, n=1, **k)
few = lambda *a, n=2, **k: law(*a, n=n, **k)

MONTH = BACK + '''
def month(g, story, plan, look, days=8, between=False, off=()):
    """Days of trading with the real backups; plan: day -> (how the record is lost, which night's backup is put back), after that day's sync
    (between: then the same day is synced once more). off: days on which the computer stays off."""
    w = World(g); light(False); os.fsync = lambda *a: None; sm.exports.refresh = lambda *a, **k: None
    try:
        w.trade("AAA", "BUY", 100); w.trade("BBB", "BUY", 200); w.sync(); w.night()
        for i in range(days):
            w.some() if i in off else story(w, i)
            if i in plan: lose(w, plan[i][0]); put_back(w, plan[i][1]); between and w.sync()
            w.night()
        w.rest(); return look(w)
    finally: light(); w.close()
def level(w): return ((shares(w), ok(w)) == ((w.qty, w.qty), True)) or (shares(w), ok(w), w.reports[-1].lines)
def alone(w): return sound(w) is True and one_life(w)[0] == one_life(w)[1]
def own_files(w, name, *lines):
    d = w.env.home / "inputs"; d.mkdir(exist_ok=True); head = {"moves.csv": "date,ticker,qty,to", "corrections.csv": "trade_id,exit_price,exit_date"}[name]
    (d / name).write_text("\\n".join([head, *lines]) + "\\n", encoding="utf-8")
def unread(r): return [x for x in r.lines if x.startswith("INPUT NOT READ")]
def world(g):
    w = World(g); light(False); os.fsync = lambda *a: None; sm.exports.refresh = lambda *a, **k: None
    w.trade("AAA", "BUY", 100); w.trade("BBB", "BUY", 200, False); w.sync(); w.night(); w.sync(); w.night(); return w
def done(w): light(); w.close()
def engine(w):
    """The Engine's evening after the sync and its backup: the day's value (an order comes with World.order)."""
    w.env.store.append([Event("live", "strategy", w.day, "Valued", f"VAL-{w.day}", dict(closes={}, positionsValue=0.0, nav=1.0, flow=0.0, twrIndex=1.0, cash=1.0, benchClose=1.0, activeRegime="BULL", rung=0), "SIMULATED")], RunRecord(f"engine-{w.day}", "risk", w.day, w.day, "ok", {"day": w.day}))
def evening_lost(w, *order):
    """Two evenings of the Engine, the second one's orders and value lost with the record, which comes back from that day's sync."""
    w.sync(); engine(w); w.night(); w.sync(); w.order(*order); engine(w); lose(w, 'gone'); put_back(w, 0); w.night()
'''
DAYS = {"plain": "buys and sells", "mixed": "trades of both parts", "twice": "two syncs a day", "reopened": "a restart every night"}
rows = []
for kind, name in DAYS.items():
    rows += [
        few("chaos", f"Lost twice in two weeks of {name}, last night's backup each time: the record comes to the broker's shares", f"return month(g, {kind}, {{2: ('gone', 0), 6: ('cut', 0)}}, level)"),
        few("chaos", f"Lost twice in two weeks of {name}, an older backup each time: the record comes to the broker's shares", f"return month(g, {kind}, {{3: ('noise', 1), 6: ('gone', 2)}}, level)"),
        few("architect", f"Lost twice in two weeks of {name}: every share bought is still one life, and a replay agrees", f"return month(g, {kind}, {{2: ('gone', 1), 5: ('empty', 1)}}, alone)"),
        few("chaos", f"Lost after the sync in {name}, yesterday's backup put back and the day synced again: the broker's shares the same evening", f"return month(g, {kind}, {{4: ('gone', 1)}}, level, between=True)"),
        few("support", f"{name.capitalize()}, two days with the computer off and then the record lost: the broker's shares in the end", f"return month(g, {kind}, {{6: ('gone', 1)}}, level, off=(3, 4))"),
        few("support", f"{name.capitalize()}, the record lost and then two days with the computer off: the broker's shares in the end", f"return month(g, {kind}, {{3: ('gone', 1)}}, level, off=(4, 5))"),
    ]
rows += [
    few("support", "Put back every evening for two weeks: nothing is booked twice and nothing is missing", "return month(g, plain, {i: ('gone', 0) for i in range(8)}, level)"),
    few("market", "Yesterday's backup put back and the day synced again: that day's fills are fills again, not guesses", "w = world(g); w.trade('CCC', 'BUY', 40, False); w.sync(); lose(w, 'gone'); put_back(w, 1); w.sync()\ntry: return [(e.source, e.get('qty'), e.get('price')) for e in w.events('Buy') if e.get('ticker') == 'CCC'][0][0], 'FILL'\nfinally: done(w)"),
    few("market", "A sale lost with the record is an ESTIMATED one the mail asks the owner to correct", "w = world(g); w.trade('AAA', 'SELL', 40); w.sync(); w.night(); lose(w, 'gone'); put_back(w, 1); w.sync()\ntry: return [any('MISSED_SELL AAA' in x for x in w.reports[-1].lines), any('awaiting your correction' in x for x in w.reports[-1].lines), w.held()['AAA']], [True, True, 60]\nfinally: done(w)"),
    few("market", "A purchase lost with the record is a MISSED_BUY line with the broker's own cost", "w = world(g); w.trade('CCC', 'BUY', 40); p = w.px['CCC']; w.sync(); w.night(); lose(w, 'gone'); put_back(w, 1); w.sync()\ntry: return [any('MISSED_BUY CCC' in x for x in w.reports[-1].lines), round([e for e in w.events('Buy') if e.get('ticker') == 'CCC'][-1].get('price'), 2)], [True, p]\nfinally: done(w)"),
    few("market", "The evening's buy order lost with the record: a line of the mail says so and names the next day's purchase", "w = world(g); evening_lost(w, 'CCC', 'BUY', 20); w.trade('CCC', 'BUY', 20, False); w.sync()\ntry: return [x.split(':')[0].split()[0] for x in w.reports[-1].lines if 'CCC' in x and 'moves.csv' in x], ['NO_ENGINE_RUN']\nfinally: done(w)"),
    few("market", "The evening's sell order lost with the record: the next day's sale leaves the strategy's part and is named", "w = world(g); lose(w, 'gone'); put_back(w, 0); w.trade('AAA', 'SELL', 60, False); w.sync()\ntry: return [w.parts('AAA', 'strategy'), any('SELL_WITHOUT_SIGNAL' in x for x in w.reports[-1].lines)], [40, True]\nfinally: done(w)"),
    few("support", "An idle day after the record was put back books nothing", "w = world(g); lose(w, 'gone'); put_back(w, 0); n = len(w.events()); w.sync(); w.night(); w.sync()\ntry: return len(w.events()), n\nfinally: done(w)"),
    few("architect", "Every backup of a story opens and verifies by itself", "def look(w):\n    out = []\n    for f in kept(w):\n        h = Path(tempfile.mkdtemp(dir=w.tmp.name)); shutil.copyfile(f, h / FILE)\n        with SqliteStore.open(h, readonly=True) as s: out.append(bool(s.verify().ok))\n    return len(out) >= 8 and all(out)\nreturn month(g, mixed, {3: ('gone', 1)}, look)"),
    # the owner's files
    few("support", "A move booked before the loss is read from moves.csv again, once", "w = world(g); own_files(w, 'moves.csv', f'{w.day},BBB,50,strategy'); w.sync(); w.night(); lose(w, 'gone'); put_back(w, 1); w.sync(); w.night(); w.sync()\ntry: return [w.parts('BBB', 'strategy'), w.parts('BBB', 'own'), len(w.events('Move')), unread(w.reports[-1])], [50, 150, 1, []]\nfinally: done(w)"),
    few("support", "A move the backup already holds is not read a second time", "w = world(g); own_files(w, 'moves.csv', f'{w.day},BBB,50,strategy'); w.sync(); lose(w, 'gone'); put_back(w, 0); w.night(); w.sync()\ntry: return [w.parts('BBB', 'strategy'), len(w.events('Move'))], [50, 1]\nfinally: done(w)"),
    few("support", "Money paid in and lost with the record comes back from cash_flows.csv, once", "w = world(g); f = Path(w.env.cfg['cashFlowsFile']); f.write_text(f.read_text(encoding='utf-8') + f'{w.day},DEPOSIT,5000,more\\n', encoding='utf-8'); w.sync(); c = w.book().cash; w.night(); lose(w, 'gone'); put_back(w, 1); w.sync(); w.night(); w.sync()\ntry: return [w.book().cash, len([e for e in w.events('CashFlow') if e.get('type') == 'DEPOSIT'])], [c, 1]\nfinally: done(w)"),
    few("support", "Money taken out and lost with the record comes back from cash_flows.csv, once", "w = world(g); f = Path(w.env.cfg['cashFlowsFile']); f.write_text(f.read_text(encoding='utf-8') + f'{w.day},WITHDRAWAL,5000,less\\n', encoding='utf-8'); w.sync(); c = w.book().cash; w.night(); lose(w, 'gone'); put_back(w, 1); w.sync(); w.night(); w.sync()\ntry: return [w.book().cash, len([e for e in w.events('CashFlow') if e.get('type') == 'WITHDRAWAL'])], [c, 1]\nfinally: done(w)"),
    few("support", "A dividend lost with the record is paid again, once", "w = world(g); w.action('Dividend', 'AAA', told=0, perShare=2.0); w.sync(); c = w.book().cash; w.night(); lose(w, 'gone'); put_back(w, 1); w.sync(); w.night(); w.sync()\ntry: return [w.book().cash, len(w.events('Dividend'))], [c, 1]\nfinally: done(w)"),
    few("support", "A correction whose sale the backup holds is read again and gives the same cash", "w = world(g); w.trade('AAA', 'SELL', 40); w.night(); w.sync(); k = [e.key for e in w.events('Sell')][-1]; w.night(); own_files(w, 'corrections.csv', f'{k},111,{w.day}'); w.sync(); c = w.book().cash; w.night(); lose(w, 'gone'); put_back(w, 1); w.sync()\ntry: return [w.book().cash, unread(w.reports[-1])], [c, []]\nfinally: done(w)"),
    few("support", "A correction of a sale the record lost too: its row is named, or the sale is corrected", "w = world(g); w.trade('AAA', 'SELL', 40); w.night(); w.sync(); k = [e.key for e in w.events('Sell')][-1]; w.night(); own_files(w, 'corrections.csv', f'{k},111,{w.day}'); w.sync(); w.night(); lose(w, 'gone'); put_back(w, 2); w.sync()\ntry: return bool(unread(w.reports[-1])) or k in w.book().corrected\nfinally: done(w)"),
    few("support", "While an old correction row names a sale the record no longer has, the day's trades and shares are still recorded", "w = world(g); own_files(w, 'corrections.csv', f'EST-GONE,111,{w.day}'); w.trade('CCC', 'BUY', 20); w.sync(); w.night(); w.trade('CCC', 'BUY', 20); w.sync()\ntry: return [w.held(), len(unread(w.reports[-1]))], [w.qty, 1]\nfinally: done(w)"),
]
table("S11-AGN", 1, "portfolio", "portfolio", MONTH, rows)
N = len(rows)

EVENING = HOLD + DAY + '''
import shutil
from pathlib import Path
def facts(w):
    s = w.signals(); return dict(orders=sorted((x["ticker"], x["side"], x["qty"]) for x in s["actions"]) if s else None, intents=sorted((e.payload["ticker"], e.payload["side"], e.payload["qty"]) for e in w.intents()), navs=len(w.nav_rows()), memory=w.memory() is not None, done=(w.risk / "signals" / f"finished_{FRIDAY}.json").exists(), page=(w.risk / "reports" / f"report_{FRIDAY}.html").exists())
def record_files(w): return [f for f in w.home.glob("portfolio.sqlite*")]
def evening(change, force=False):
    """Friday's run, then something is lost or put back (change(w, kept copies)), then the run again: (facts before, after, the second report)."""
    w, held, cash, flow = day(())
    try:
        w.strategy_home(); old = w.root / "old"; old.mkdir()
        for f in record_files(w): shutil.copyfile(f, old / f.name)
        shutil.copytree(w.risk_home, old / "riskhome"); w.run_risk(); a = facts(w)
        change(w, old); rep = w.run_risk(force=force); return a, facts(w), (rep.status(), rep.digest(NOW)[1] + str(rep.error))
    finally: w.doCleanups()
def put_back_record(w, old):
    for f in record_files(w): f.unlink()
    for f in old.glob("portfolio.sqlite*"): shutil.copyfile(f, w.home / f.name)
def put_back_risk(w, old):
    for f in w.risk_home.glob("risk.sqlite*"): f.unlink()
    for f in (old / "riskhome").glob("risk.sqlite*"): shutil.copyfile(f, w.risk_home / f.name)
def gone(*paths):
    def change(w, old):
        for p in paths:
            for f in sorted(w.root.glob(p)): shutil.rmtree(f) if f.is_dir() else f.unlink()
    return change
'''
LOSS = {"gone('data/risk/signals/signals_*.json')": "the signal file is lost", "gone('data/risk/signals/finished_*.json')": "the mark of the finished day is lost",
        "gone('data/risk/signals')": "the folder of signal files is lost", "gone('strategies/_state')": "the strategies' memory is lost",
        "gone('data/risk/shadow')": "the shadow's folder is lost", "gone('data/risk')": "the Engine's whole folder is lost",
        "put_back_record": "the portfolio record is put back from before the run", "put_back_risk": "the risk record is put back from before the run"}
rows = []
for code, name in LOSS.items():
    rows += [
        once("chaos", f"After Friday's run {name}; run again: no order is in the record twice and the day has one value", f"a, b, r = evening({code}); return [b['intents'], b['navs']], [a['intents'], 1]"),
        once("support", f"After Friday's run {name}; run again: the orders are those of the first run, or the run says why not", f"a, b, (s, t) = evening({code}); return b['orders'] == a['orders'] or s != 'ok' or (b, s, t[:600])"),
    ]
rows += [
    once("market", "The portfolio record put back from before the run and the run forced: the orders are in the record again, once", "a, b, r = evening(put_back_record, force=True); return b['intents'], a['intents']"),
    once("chaos", "The risk record put back from before the run and the run forced: the orders are in the record once", "a, b, r = evening(put_back_risk, force=True); return b['intents'], a['intents']"),
    once("chaos", "Nothing is lost and the run comes again: nothing changes", "a, b, r = evening(lambda w, old: None); return b, a"),
    once("support", "The reports are lost; run again with --force: the page is there again and the orders are the same", "a, b, r = evening(gone('data/risk/reports'), force=True); return [b['page'], b['orders'], b['intents']], [True, a['orders'], a['intents']]"),
]
table("S11-AGN", N + 1, "app", "app", EVENING, rows)
N += len(rows)

STORE = GROW + '''
import shutil
from contextlib import closing
def file(w): return next(f for f in w.home.rglob("*.duckdb"))
def copy_(w): f = file(w); shutil.copyfile(f, f.with_name("kept")); return f.with_name("kept")
def put_back(w, kept): f = file(w); [x.unlink() for x in f.parent.glob(f.name + ".wal")]; shutil.copyfile(kept, f)
def days(w, lo, hi): return w.write(lambda q: (q.upsert_bars(w.frame(lo, hi)), w.hear(q, [x for x in w.acts if DAYS[lo - 1] < x[1] <= DAYS[hi - 1] or hi == 30 and x[1] > DAYS[lo - 1]])))
def lived(g, at, **k):
    """A store of `at` days, its copy, and the store after all thirty."""
    w = W(g, **k).fill(at); kept = copy_(w); days(w, at, 30); return w, kept
'''
rows = []
VIEW = {"raw": "as printed", "splits": "adjusted for splits", "total": "with dividends"}
for mode, name in VIEW.items():
    rows += [
        few("data", f"An old store put back answers prices {name} as on that day", f"at = g.randint(5, 25); w = W(g).fill(at); a = look(w, None, {mode!r}); kept = copy_(w); days(w, at, 30); put_back(w, kept); return look(w, None, {mode!r}), a", n=3),
        few("data", f"An old store put back and the lost days stored again at once: prices {name} are the whole store's", f"at = g.randint(5, 25); w, kept = lived(g, at); a = look(w, None, {mode!r}); put_back(w, kept); days(w, at, 30); return look(w, None, {mode!r}), a", n=3),
        few("data", f"An old store put back and the lost days stored again one by one: prices {name} are the whole store's", f"at = g.randint(20, 27); w, kept = lived(g, at); a = look(w, None, {mode!r}); put_back(w, kept)\nfor i in range(at, 30): days(w, i, i + 1)\nreturn look(w, None, {mode!r}), a"),
        few("security", f"After an old store is put back and filled, a past day's prices {name} are what that day saw", f"at = g.randint(10, 25); w, kept = lived(g, at); i = g.randint(4, 29); a = look(w, DAYS[i], {mode!r}); put_back(w, kept); days(w, at, 30); return look(w, DAYS[i], {mode!r}), a", n=3),
    ]
rows += [
    few("architect", "Everything a store answers is the same after it was put back and filled", "at = g.randint(5, 25); w, kept = lived(g, at); a = asks(w); put_back(w, kept); days(w, at, 30); return asks(w), a", n=3),
    few("architect", "The days already in the store stored again over it change nothing", "at = g.randint(8, 25); w, kept = lived(g, at); a = asks(w); put_back(w, kept); days(w, at - 3, 30); return asks(w), a", n=3),
    few("chaos", "Put back twice, the second copy older: the store is whole again", "w = W(g).fill(8); one = copy_(w).replace(file(w).with_name('one')); days(w, 8, 20); two = copy_(w); days(w, 20, 30); a = asks(w); put_back(w, two); put_back(w, one); days(w, 8, 30); return asks(w), a"),
    few("chaos", "A write that failed after the store was put back leaves it as put back", "w, kept = lived(g, 15); put_back(w, kept); a = asks(w)\ndef f(q): q.upsert_bars(w.frame(15, 20)); raise RuntimeError('cut')\nreturn refused(w.write, f, kind=RuntimeError) and near(asks(w), a)"),
    few("data", "A put-back store knows its own last day", "at = g.randint(3, 29); w, kept = lived(g, at, gaps=0); put_back(w, kept)\nwith w.md() as m: return m.date, DAYS[at - 1]", n=3),
    few("support", "A lost store file is not taken for an empty store by a reader", "w = W(g).fill(10); file(w).unlink(); return refused(lambda: w.md().bars(None), kind=Exception)"),
    few("support", "A store file cut in half is refused by a reader, and its copy put back works", "w = W(g).fill(20); a = asks(w); kept = copy_(w); f = file(w); f.write_bytes(f.read_bytes()[: f.stat().st_size // 2]); bad = refused(lambda: asks(w), kind=Exception); put_back(w, kept); return bad and near(asks(w), a)"),
    few("support", "A store file of noise is refused by a reader, and its copy put back works", "w = W(g).fill(20); a = asks(w); kept = copy_(w); file(w).write_bytes(bytes(g.randrange(256) for _ in range(20000))); bad = refused(lambda: asks(w), kind=Exception); put_back(w, kept); return bad and near(asks(w), a)"),
    few("support", "A store file cut in half is never written over by the next write", "w = W(g).fill(20); f = file(w); f.write_bytes(f.read_bytes()[: f.stat().st_size // 2]); b = f.read_bytes(); return refused(days, w, 20, 30, kind=Exception) and f.read_bytes() == b"),
    few("data", "A correction of a price lost with the store and stored again is the corrected price", "w, kept = lived(g, 15, gaps=0, n=0); w.c['AAA'][20] = 123.45; put_back(w, kept); days(w, 15, 30); return look(w)['AAA'][20][1], 123.45"),
    few("data", "A late split lost with the store and heard again on its day gives the same past", "w = W(g, n=0, gaps=0); w.acts = [(act('AAA', DAYS[10], 'split', 2), DAYS[20])]; w.fill(15); kept = copy_(w); days(w, 15, 30); a = [look(w, DAYS[i]) for i in (9, 19, 20, 29)]; put_back(w, kept); days(w, 15, 30); return [look(w, DAYS[i]) for i in (9, 19, 20, 29)], a"),
    few("security", "A split heard only after the restore shows in no day before it was heard again", "w = W(g, n=0, gaps=0); w.acts = [(act('AAA', DAYS[10], 'split', 2), DAYS[12])]; w.fill(11); kept = copy_(w); days(w, 11, 30); put_back(w, kept); w.acts = [(w.acts[0][0], DAYS[25])]; days(w, 11, 30); return [look(w, DAYS[i])['AAA'][0][1] for i in (11, 24, 25)], [w.c['AAA'][0], w.c['AAA'][0], w.c['AAA'][0] / 2]"),
    few("architect", "A copy of the store opened in another folder gives the same answers", "w = W(g).fill(30, '2027-01-01'); a = asks(w); f = file(w); import copy; x = copy.copy(w); x.home = w.home.with_name(w.home.name + 'copy'); (x.home / f.relative_to(w.home)).parent.mkdir(parents=True); shutil.copyfile(f, x.home / f.relative_to(w.home)); return asks(x), a"),
    few("architect", "Reading a store does not change its file", "w = W(g).fill(30, '2027-01-01'); b = file(w).read_bytes(); asks(w); asks(w, DAYS[10]); return file(w).read_bytes() == b"),
    few("support", "The same day stored every evening for a week after a restore is stored once", "w, kept = lived(g, 20, gaps=0); put_back(w, kept); [days(w, 20, 21) for _ in range(7)]\nwith w.md() as m: return len(m.bars(None)), 63"),
]
table("S11-AGN", N + 1, "marketdata", "marketdata", STORE, rows)
N += len(rows)

rows = [
    few("market", "The Engine's forced run writes the lost order again: the next day's purchase is the strategy's", "w = world(g); lose(w, 'gone'); put_back(w, 0); w.trade('CCC', 'BUY', 20); w.sync()\ntry: return [w.parts('CCC', 'strategy'), w.parts('CCC', 'own')], [20, 0]\nfinally: done(w)"),
    few("support", "A purchase booked to the wrong part after a lost order is put right with one row of moves.csv", "w = world(g); w.trade('CCC', 'BUY', 20, False); w.sync(); w.night(); own_files(w, 'moves.csv', f'{w.reports and w.events(\"Buy\")[-1].day},CCC,20,strategy'); w.sync()\ntry: return [w.parts('CCC', 'strategy'), w.parts('CCC', 'own'), unread(w.reports[-1])], [20, 0, []]\nfinally: done(w)"),
    few("market", "The evening's sell order lost where the owner holds the stock too: a line of the mail says so and names the next day's sale", "w = world(g); w.trade('BBB', 'BUY', 40); evening_lost(w, 'BBB', 'SELL', 40); w.trade('BBB', 'SELL', 40, False); w.sync()\ntry: return [x.split(':')[0].split()[0] for x in w.reports[-1].lines if 'BBB' in x and 'moves.csv' in x], ['NO_ENGINE_RUN']\nfinally: done(w)"),
    few("market", "Cash after a lost record and its restore is the broker's again when the lost day is synced the same evening", "w = world(g); w.trade('AAA', 'SELL', 40); w.trade('CCC', 'BUY', 20, False); w.sync(); c = w.book().cash; lose(w, 'gone'); put_back(w, 1); w.sync()\ntry: return w.book().cash, c\nfinally: done(w)"),
    few("architect", "The strategy's cash and cost after stories with a loss stay numbers, and no part holds less than nothing", "def look(w): b = w.book(); return math.isfinite(b.cash) and all(p.qty > 0 for part in b.parts for p in b.positions(part).values())\nimport math; globals()['math'] = math; return month(g, mixed, {2: ('gone', 1), 5: ('gone', 2)}, look)"),
    few("support", "The mail of the sync after a restore is not a failure", "return month(g, plain, {4: ('gone', 2)}, lambda w: [r.status() for r in w.reports[-8:]].count('failed') == 0)"),
]
table("S11-AGN", N + 1, "portfolio", "portfolio", MONTH, rows)
N += len(rows)

OTHERS = FILES + '''
from dataclasses import replace
WHO = ("live", "shadow", "paper-a")
def three(g):
    """Three portfolios in one record: their nights, the book of each after each night, and a backup of every night."""
    lives = {n: [] for n in WHO}
    for n in WHO:
        while len(lives[n]) < 4: lives[n] = [[replace(e, portfolio=n) for e in p] for p in cut(g, tale(g, 10))]
    h = home(); (h / "backups").mkdir(); books = []
    for i in range(4):
        for k, n in enumerate(WHO): put(h, lives[n][i], 10 * i + k, n)
        books.append(all_now(h))
        with SqliteStore.open(h) as s: s.backup(copy_of(h, i))
    return h, lives, books
def all_now(h): return [now(h, None, n) for n in WHO]
'''
rows = [
    few("support", "A night's backup holds every portfolio of that night", "h, l, b = three(g); return [all_now(back(h, i)) for i in range(4)], b"),
    few("support", "A backup put back and the lost nights written again: every portfolio is whole", "h, l, b = three(g); back(h, 1); [put(h, l[n][i], 50 + 10 * i + k, n) for i in (2, 3) for k, n in enumerate(WHO)]; return [all_now(h), fine(h)], [b[3], True]"),
    few("architect", "The lost nights written again in another order of the portfolios give the same books", "h, l, b = three(g); back(h, 1); [put(h, l[n][i], 50 + 10 * i + k, n) for k, n in enumerate(reversed(WHO)) for i in (2, 3)]; return [all_now(h), fine(h)], [b[3], True]"),
    few("architect", "Only the live portfolio's lost nights written again: the others stay as in the backup", "h, l, b = three(g); back(h, 1); [put(h, l['live'][i], 50 + i, 'live') for i in (2, 3)]; x = all_now(h); return x, [b[3][0], b[1][1], b[1][2]]"),
    few("support", "Every night sent again after a restore adds nothing that is there", "h, l, b = three(g); back(h, 2); k = [put(h, l[n][i], 50 + 10 * i + j, n) for i in range(3) for j, n in enumerate(WHO)]; return [k, all_now(h)], [[0] * 9, b[2]]"),
    few("chaos", "A program killed while it wrote one portfolio: the others are untouched by the restore", "h, l, b = three(g); back(h, 2); [put(h, l['shadow'][3], 70, 'shadow')]; x = all_now(h); return x, [b[2][0], b[3][1], b[2][2]]"),
    few("security", "A restored record gives no portfolio another's money or shares: each is as in a record of its own", "h, l, b = three(g); back(h, 0); own = []\nfor n in WHO: k = home(); put(k, l[n][0], 1, n); own.append(now(k, None, n))\nreturn all_now(h), own"),
    few("support", "Restored three times to different nights, each portfolio follows each time", "h, l, b = three(g); out = []\nfor i in (0, 3, 1): out.append(all_now(back(h, i)))\nreturn out, [b[0], b[3], b[1]]"),
]
table("S11-AGN", N + 1, "portfolio", "portfolio", OTHERS, rows)
N += len(rows)

rows = [
    once("chaos", "The risk record lost twice in a week, last night's backup each time, each lost review written again: the whole record", "h, s = kept(6)\nfor i in (2, 4):\n    back(h, i - 1); [review(h, day(j)) for j in range(i, 6)]\nreturn state(h), s[5]"),
    once("chaos", "The risk record put back to each night in turn and filled again is the same every time", "h, s = kept(5); f = [(h / 'backups' / f'risk_{day(i)}.sqlite').read_bytes() for i in range(5)]; out = []\nfor i in range(4):\n    (h / 'risk.sqlite').write_bytes(f[i]); [review(h, day(j), copy=False) for j in range(i + 1, 5)]; out.append(state(h))\nreturn out, [s[4]] * 4"),
    once("support", "A risk backup put back says `verify` is fine", "h, s = kept(); back(h, 1); c, t = told(h, 'verify'); return 'Traceback' not in t and 'damaged' not in t and whole(h)"),
    once("security", "A restored risk record still refuses a changed or a deleted row", "h, s = kept(); back(h, 1)\nwith closing(sqlite3.connect(h / 'risk.sqlite')) as c: return no(c.execute, \"UPDATE reviews SET review_json = '{}'\") and no(c.execute, 'DELETE FROM reviews')"),
    once("support", "An acceptance, a loss, and the same acceptance again: the version number goes on by one and the limit is the new one", "h, s = kept(); accepts(h, 0.08).end(); back(h, 3); accepts(h, 0.08).end(); return state(h)[:2], (2, 0.08)"),
    once("support", "Two acceptances lost with the record: the limits in force are those of the backup until the owner accepts again", "h, s = kept(); accepts(h, 0.08).end(); accepts(h, 0.05).end(); back(h, 3); return state(h)[:2], (1, 0.12)"),
    once("architect", "Reading a risk backup in place leaves its file as it was", "h, s = kept(); f = h / 'backups' / f'risk_{day(1)}.sqlite'; b = f.read_bytes(); k = risk_home(); shutil.copyfile(f, k / 'risk.sqlite'); x = (k / 'risk.sqlite').read_bytes(); state(k); return (f.read_bytes() == b, (k / 'risk.sqlite').read_bytes() == x), (True, True)"),
    once("support", "A restored risk record makes its own next backup, and that holds the night", "h, s = kept(); back(h, 1); review(h, day(8)); x = state(h); return state(back(h, 8)), x"),
    once("chaos", "The folder of risk backups is lost: the next evening makes it again", "h, s = kept(); shutil.rmtree(h / 'backups'); review(h, day(5)); return [p.name for p in (h / 'backups').iterdir()], [f'risk_{day(5)}.sqlite']"),
    once("security", "The portfolio's record put in the risk record's place is refused, not read as an empty one", "h, s = kept()\nwith closing(sqlite3.connect(h / 'other')) as c: c.execute('CREATE TABLE events(seq INTEGER)'); c.commit()\n(h / 'other').replace(h / 'risk.sqlite')\ndef read():\n    with RiskStore.open(h) as x:\n        bad, last = x.verified_accepted()\n        if bad or last is None: raise ValueError(bad)\nreturn no(read)"),
]
table("S11-AGN", N + 1, "risk", "risk", RISKS, rows)
N += len(rows)

rows = [
    law("support", "A memory put back to any night and the nights after run again is the memory it was", "h, s, k = kept(7); i = g.randrange(6); back(h, s, i); [run(s, j) for j in range(i + 1, 7)]; return json.loads(s.path('live').read_text()), k[6]", n=5),
    law("support", "Put back twice to two nights, the second in force", "h, s, k = kept(7); i, j = g.sample(range(7), 2); back(h, s, i); back(h, s, j); return json.loads(s.path('live').read_text()), k[j]", n=5),
    law("support", "Tonight run three times after a restore is tonight once", "h, s, k = kept(6); i = g.randrange(5); back(h, s, i); [run(s, i + 1) for _ in range(3)]; return json.loads(s.path('live').read_text()), k[i + 1]", n=5),
    law("market", "The nights a computer was off are skipped: the memory goes on from the last one it has", "h, s, k = kept(4); i = g.randint(6, 20); return run(s, i), (k[3]['after'], '')", n=5),
    law("architect", "Two portfolios put back to different nights each go on from their own", "h, s, k = kept(3); [run(s, i, 'paper') for i in range(3)]; p = json.loads(s.path('paper').read_text()); back(h, s, g.randrange(2)); return [run(s, 3, 'paper')[0], json.loads(s.path('live').read_text())['after']['n'] < 3], [p['after'], True]", n=5),
    once("security", "Loading a memory does not change its file", "h, s, k = kept(); b = s.path('live').read_bytes(); s.load('live', 'mom', 'mom.a', '1.0.0', day(6)); return s.path('live').read_bytes() == b"),
    once("chaos", "A copy left half way by a full disk beside the memory is not read", "h, s, k = kept(); (s.folder / 'live.json.tmp').write_text('{'); (s.folder / 'live (copy).json').write_text('{'); return run(s, 5), (k[4]['after'], '')"),
    once("support", "A strategy's memory reset by a new settings file starts from nothing, and the old backup brings the old one back", "h, s, k = kept(); run(s, 5, label='mom.b'); back(h, s, 4); return run(s, 5), (k[4]['after'], '')"),
    once("support", "The stop prices come back with the memory", "h, s, k = kept(); s.path('live').unlink(); back(h, s, 2); return s.load('live', 'mom', 'mom.a', '1.0.0', day(3)).stops, k[2]['stops']"),
    once("architect", "A memory copied to another home goes on there", "h, s, k = kept(); n = Path(tempfile.mkdtemp(dir=_T.name)); t = StateStore(n); shutil.copytree(s.folder, t.folder, dirs_exist_ok=True); return run(t, 5), (k[4]['after'], '')"),
]
table("S11-AGN", N + 1, "strategy_sdk", "strategy_sdk", MEMORY, rows)
N += len(rows)

rows = [
    few("data", "A backup of the store from before a rename, put back and filled, has the one history again", "w = W(g, n=0, gaps=0); new = lambda f: f.assign(symbol=f.symbol.replace('AAA', 'NEW')); w.write(lambda q: (w.listed(q), q.upsert_bars(w.frame(0, 15)))); kept = copy_(w)\ndef change(): w.write(lambda q: (q.add_links(pd.DataFrame([dict(old='AAA', new='NEW', date=DAYS[15])]), 'nse'), q.upsert_instruments([Instrument('NEW', 'equity', series='EQ', listed='2010-01-04')]), q.upsert_bars(new(w.frame(15, 30)))))\ndef seen():\n    with w.md() as m: return rows(m.panel('close', ['NEW', 'BBB']))\nchange(); a = seen(); put_back(w, kept); change(); return seen(), a"),
    few("market", "The company sizes lost with the store and stored again give the same groups", "w = W(g, n=0).fill(15); kept = copy_(w); caps = lambda: w.write(lambda q: q.upsert_caps(pd.DataFrame([dict(symbol=t, date=DAYS[20], market_cap=c) for t, c in zip(NAMES, (5e12, 1.5e12, 3e11))]), 'nse')); days(w, 15, 30); caps()\ndef seen():\n    with w.md() as m: return m.universe('live')\na = seen(); put_back(w, kept); days(w, 15, 30); caps(); return seen(), a"),
    few("market", "The surveillance list lost with the store and stored again is the same on every day", "w = W(g, n=0, gaps=0).fill(15); kept = copy_(w); gsm = lambda: w.write(lambda q: q.upsert_surveillance(pd.DataFrame([dict(symbol='BBB', date=DAYS[20], list='GSM', stage='1')]), 'nse')); days(w, 15, 30); gsm()\ndef seen():\n    with w.md() as m: return [m.as_of(DAYS[i]).surveillance().symbol.tolist() for i in (19, 20, 29)]\na = seen(); put_back(w, kept); days(w, 15, 30); gsm(); return [seen(), a], [a, [[], ['BBB'], ['BBB']]]"),
    few("support", "A restored store without the lost list has the older one, not a mix", "w = W(g, n=0, gaps=0).fill(15); s = lambda i, *t: w.write(lambda q: q.upsert_surveillance(pd.DataFrame([dict(symbol=x, date=DAYS[i], list='GSM', stage='1') for x in t]), 'nse')); s(5, 'AAA'); kept = copy_(w); days(w, 15, 30); s(20, 'BBB', 'CCC'); put_back(w, kept); days(w, 15, 30)\nwith w.md() as m: return m.surveillance().symbol.tolist(), ['AAA']"),
]
rows += [few("data", f"A store put back {n} days back and filled in two parts answers as the whole", f"at = 30 - {n}; w, kept = lived(g, at); a = look(w, None, 'total'); put_back(w, kept); m = at + {n} // 2; days(w, at, m); days(w, m, 30); return look(w, None, 'total'), a") for n in (2, 4, 10, 20)]
table("S11-AGN", N + 1, "marketdata", "marketdata", STORE, rows)
