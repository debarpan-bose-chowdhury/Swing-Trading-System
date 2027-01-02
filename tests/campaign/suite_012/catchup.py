"""The market data store after the computer was off: whatever evenings were missed, at whatever hour it wakes and however often the catch-up is
cut short, the store must end as if every evening's update had run, and name what can't be had any more."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law

DESK = HOLD + '''
import json, logging, os, tempfile
from datetime import date, timedelta
from pathlib import Path
import duckdb
from marketdata.config import load_config
from marketdata.errors import NotPublished, SourceError
from marketdata.read.status import build_status
from marketdata.services.update import run_update
from marketdata.storage.duckdb_store import Store
from tests.marketdata.fakes import BRIEF, FIRST, INDICES, Market, ist, seed, sources
logging.disable(logging.CRITICAL); os.fsync = lambda *a: None
_T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True); BASE = {}
def one_connection(path, read_only=False):
    """One open database for the whole story: opening the file forty times an update is most of its time."""
    if path not in BASE: BASE[path] = duckdb.connect(path)
    return BASE[path].cursor()
CFG = load_config(env={}); CFG["quality"]["minStocksPerDay"] = 10; CFG["sampleCheck"]["stocks"] = 3; CFG["indices"] = list(INDICES); CFG["historyStart"] = FIRST
class Desk:
    """A store left at the evening of `through`, and the sources as they are at any later moment."""
    def __init__(s, through, **k):
        s.m = Market(ist(through), stocks=12, **k); s.st = Store.open(Path(tempfile.mkdtemp(dir=_T.name)) / "home", read_only=False, connect=one_connection)
        seed(s.st, s.m, through); s.src = sources(s.m); s.through = through
    def up(s, day, hm="21:00", clock=None):
        """The update at that moment; clock: what the computer's own clock says instead."""
        s.m.now = ist(day, hm); return run_update(CFG, clock or s.m.now, s.src, s.st, env={}, sleep=lambda x: None)
    def days(s, upto): return s.m.calendar.sessions_between(s.through, upto)
    def down(s, method, day=None, exc=None):
        """No source answers this question (of this day)."""
        def fail(m, *a):
            if m == method and (day is None or a[0] == day): raise exc or SourceError("x", "HTTP 500", 500)
        for x in s.src.values(): x.fail = fail
    def cut(s, n):
        """The power goes at the n-th question to a source."""
        k = [0]
        def fail(m, *a):
            k[0] += 1
            if k[0] == n: raise KeyboardInterrupt()
        for x in s.src.values(): x.fail = fail
    def up_again(s):
        for x in s.src.values(): x.fail = None
    def asked(s): return sum(len(x.calls) for x in s.src.values())
    def status(s, day, hm="21:00"):
        b = s.st.bars(None, None, None); last = {n: str(b.date[b.symbol == n].max()) for n in INDICES}
        return build_status(s.st, CFG, s.m.calendar, ist(day, hm), None, last)
def seen(s):
    """All a reader gets from the store, but the lists only the day itself could give."""
    b = s.st.bars(None, None, None).drop(columns=["instrument_id", "source"]).sort_values(["symbol", "date"]); l = s.st.links()
    return [b.to_csv(index=False), sorted(map(str, [(a.symbol, a.ex_date, a.kind, a.ratio, a.amount) for a in s.st.actions(None, None, None)])), sorted(zip(l.old, l.new, l.date.astype(str))),
            s.st.tri("NIFTY 50", None, None)[["date", "value"]].to_csv(index=False), s.st.caps().drop(columns=["instrument_id", "source"], errors="ignore").sort_values("symbol").to_csv(index=False), sorted(s.st.surveillance().symbol)]
def gaps(s): i = s.st.issues(kinds=["gap"]); return sorted(d.split(":")[0] + " " + str(x) for d, x in zip(i.detail, i.date))
def lost(s, upto): return sorted(f"{k} {d}" for k in ("marketCaps", "surveillance") for d in s.days(upto)[:-1])
def same(a, b): return [i for i, (x, y) in enumerate(zip(seen(a), seen(b))) if x != y] or True
'''
once = lambda *a, **k: law(*a, n=1, **k)
few = lambda *a, n=2, **k: law(*a, n=n, **k)
SPANS = {  # what was missed: the last evening with an update, the evening of the next one
    "one evening": ("2026-12-10", "2026-12-14"),
    "a week": ("2026-12-07", "2026-12-14"),
    "the days around the holiday of 24 November": ("2026-11-20", "2026-11-26"),
    "the days around a Saturday session": ("2026-11-05", "2026-11-10"),
    "a split's ex-date": ("2026-07-30", "2026-08-05"),
    "a dividend's ex-date": ("2026-06-29", "2026-07-03"),
    "the day a stock changed its name": ("2026-08-27", "2026-09-03"),
    "three weeks": ("2026-09-10", "2026-10-01"),
    "six weeks with a dividend and a split in them": ("2026-06-26", "2026-08-06"),
    "a month with a split and a new name in it": ("2026-07-31", "2026-09-02"),
}
rows = []
for what, (a, b) in SPANS.items():
    step = 1 if what in list(SPANS)[:7] else 5
    often = "every evening" if step == 1 else "every fifth session"
    rows += [
        once("data", f"The computer was off over {what}: one catch-up gives the store that updates of {often} give", f"x, y = Desk({a!r}), Desk({a!r}); x.up({b!r}); d = y.days({b!r}); [y.up(v) for v in d if v == d[-1] or d.index(v) % {step} == 0]; return same(x, y)"),
        once("data", f"Off over {what}: the catch-up ends ok and names each missed session, once, in order", f"x = Desk({a!r}); r = x.up({b!r}); return [r.status, r.exit_code, r.sessions], ['ok', 0, x.days({b!r})]"),
        once("support", f"Off over {what}: the lists only the day itself had are named as gaps, day by day", f"x = Desk({a!r}); r = x.up({b!r}); return [gaps(x), sorted(r.gaps)], [lost(x, {b!r})] * 2"),
        once("support", f"Off over {what}: before the catch-up the store says which sessions it lacks, after it that it is whole", f"x = Desk({a!r}); p = x.status({b!r}); x.up({b!r}); q = x.status({b!r}); return [p.stale, p.ok, q.stale, q.behind], [x.days({b!r}), False, [], []]"),
        few("chaos", f"Off over {what}, and the catch-up is cut off at any question: the next one gives the same store", f"x, y = Desk({a!r}), Desk({a!r}); x.up({b!r}); y.cut(g.randint(1, 12))\ntry: y.up({b!r})\nexcept KeyboardInterrupt: pass\ny.up_again(); r = y.up({b!r}, '22:00'); return [r.status, same(x, y)], ['ok', True]"),
        few("chaos", f"Off over {what}, and the catch-up is cut off and made again: each lost list is named once", f"y = Desk({a!r}); y.cut(g.randint(1, 30))\ntry: y.up({b!r})\nexcept KeyboardInterrupt: pass\ny.up_again(); y.up({b!r}, '22:00'); return gaps(y), lost(y, {b!r})"),
        once("support", f"Off over {what}: after the catch-up a second update asks no source anything", f"x = Desk({a!r}); x.up({b!r}); n = x.asked(); r = x.up({b!r}, '22:30'); return [r.status, r.sessions, x.asked()], ['ok', [], n]"),
    ]
WAKE = {("2026-12-12", "11:00"): "2026-12-11", ("2026-12-13", "20:31"): "2026-12-11", ("2026-12-14", "00:05"): "2026-12-11", ("2026-12-14", "06:00"): "2026-12-11", ("2026-12-14", "09:20"): "2026-12-11",
        ("2026-12-14", "12:00"): "2026-12-11", ("2026-12-14", "15:31"): "2026-12-11", ("2026-12-14", "19:59"): "2026-12-11", ("2026-12-14", "20:00"): "2026-12-14", ("2026-12-14", "23:59"): "2026-12-14",
        ("2026-12-15", "00:30"): "2026-12-14", ("2026-11-24", "21:00"): "2026-11-23"}
for (day, hm), newest in WAKE.items():
    start = "2026-12-09" if day > "2026-12" else "2026-11-19"
    rows.append(once("market", f"The computer wakes on {day} at {hm} after days off: the store ends at {newest}, and no unfinished day is in it", f"x = Desk({start!r}); r = x.up({day!r}, {hm!r}); return [r.status, r.sessions[-1], x.st.last_session('bars'), x.st.last_session('caps')], ['ok'] + [{newest!r}] * 3"))
for at, place in ((0, "first"), (2, "middle"), (4, "last")):
    rows += [
        once("chaos", f"Of five missed days the {place} can't be had from any source this evening: no later day is stored before it, and the run does not say ok", f"x = Desk('2026-12-07'); d = x.days('2026-12-14'); x.down('bars', d[{at}]); r = x.up('2026-12-14'); have = [v for v in d if set(x.st.bars(None, v, v).symbol) - set(INDICES)]; return [r.status != 'ok', r.exit_code != 0, have == d[:len(have)], d[{at}] in have], [True, True, True, False]"),
        once("chaos", f"Of five missed days the {place} could not be had; an hour later it can: the store is whole", f"x, y = Desk('2026-12-07'), Desk('2026-12-07'); y.up('2026-12-14'); d = x.days('2026-12-14'); x.down('bars', d[{at}]); x.up('2026-12-14'); x.up_again(); r = x.up('2026-12-14', '22:00'); return [r.status, same(x, y)], ['ok', True]"),
    ]
for method, name in {"caps": "market caps", "lists": "surveillance lists", "tri": "total return index", "index_bars": "index prices", "actions": "splits and dividends", "holidays": "holiday list", "instruments": "list of stocks"}.items():
    rows += [
        once("chaos", f"No source gives the {name} on the evening after days off: the prices are stored all the same", f"x = Desk('2026-12-09'); x.down({method!r}); x.up('2026-12-14'); return x.st.last_session('bars') == '2026-12-14' or x.st.last_session('bars')"),
        once("support", f"No source gave the {name} that evening; the next evening's update makes the store whole", f"x, y = Desk('2026-12-08'), Desk('2026-12-08'); x.down({method!r}); x.up('2026-12-10'); x.up_again(); r = x.up('2026-12-14'); y.up('2026-12-10'); y.up('2026-12-14'); return [r.status, same(x, y)], ['ok', True]"),
    ]
rows += [
    once("chaos", "The clock was set back a week: the update changes nothing in the store", "x = Desk('2026-12-09'); x.up('2026-12-14'); a = seen(x); x.up('2026-12-08'); return seen(x), a"),
    once("chaos", "The clock was set back and then right again: the next evening goes on as ever", "x, y = Desk('2026-12-08'), Desk('2026-12-08'); [z.up('2026-12-10') for z in (x, y)]; x.up('2026-12-07'); x.up('2026-12-14'); y.up('2026-12-14'); return same(x, y)"),
    once("chaos", "The clock runs two days ahead: no day the exchange has not had is stored, and the run does not say ok", "x = Desk('2026-12-08'); r = x.up('2026-12-09', clock=ist('2026-12-11')); return [x.st.last_session('bars'), r.status == 'ok'], ['2026-12-09', False]"),
    once("chaos", "The clock ran two days ahead and is right again: the store is whole", "x, y = Desk('2026-12-08'), Desk('2026-12-08'); x.up('2026-12-09', clock=ist('2026-12-11')); x.up('2026-12-14'); y.up('2026-12-14'); return same(x, y)"),
    once("data", "A stock listed and delisted while the computer was off is in the store with all its days", "x = Desk('2026-12-01', brief=('2026-12-03', '2026-12-09')); x.up('2026-12-14'); b = x.st.bars(None, None, None); return sorted(b.date[b.symbol == BRIEF].astype(str)), x.m.calendar.sessions_between('2026-12-02', '2026-12-09')"),
    once("data", "A stock suspended while the computer was off keeps its old days and gets no invented ones", "x = Desk('2026-12-01', halted={'S05': '2026-12-04'}); x.up('2026-12-14'); b = x.st.bars(None, None, None); return b.date[b.symbol == 'S05'].astype(str).max(), '2026-12-03'"),
    once("support", "Off for days, the newest files are not out yet: the older days are stored and the run says it is behind", "x = Desk('2026-12-08'); x.m.now = ist('2026-12-11'); r = run_update(CFG, ist('2026-12-14'), x.src, x.st, env={}, sleep=lambda v: None); return [x.st.last_session('bars'), r.exit_code], ['2026-12-11', 3]"),
    once("support", "The newest files come out an hour later: the next update ends ok with them", "x, y = Desk('2026-12-08'), Desk('2026-12-08'); x.m.now = ist('2026-12-11'); run_update(CFG, ist('2026-12-14'), x.src, x.st, env={}, sleep=lambda v: None); r = x.up('2026-12-14', '22:00'); y.up('2026-12-14'); return [r.status, same(x, y)], ['ok', True]"),
]
table("S12-CAT", 1, "marketdata", "marketdata", DESK, rows)
