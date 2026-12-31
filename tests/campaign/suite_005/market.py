"""Market data's machinery: NSE's own old wordings, the rate limits, the failover between sources, the store's writes, the owner's entries, the logs."""
# ruff: noqa: E501 - a row is one question and its answer

from tests.campaign.suite_002.ask import Raises, Row, table

WORDS = '''
from collections import defaultdict
from marketdata.providers import nse_site as ns
def says(text, face=10.0):
    """kind -> the sum of its sizes, as NSE's text gives them."""
    out = defaultdict(float)
    for kind, size in ns.parse_subject(text, face): out[kind] = None if size is None else round(out[kind] + size, 4)
    return dict(out)
def paid(text, face=10.0): return says(text, face).get("dividend")
'''
# The first number in a title is how many NSE rows from 2007 to 2026 have the same words.
W_ROWS = [
    Row("market", "240 rows: Agm/Div-Rs.4.50 Per Share is a dividend (WALCHANNAG 2007)", "r = paid('Agm/Div-Rs.4.50 Per Share')", 4.5, "high"),
    Row("market", "184 rows: Agm/Div-Rs.6/- Per Share (RANBAXY 2008)", "r = paid('Agm/Div-Rs.6/- Per Share')", 6.0, "high"),
    Row("market", "128 rows: Agm/Div-Re.0.50 Per Share (STERLINBIO 2007)", "r = paid('Agm/Div-Re.0.50 Per Share')", 0.5, "high"),
    Row("market", "51 rows: Agm/Div-Rs.15/- Per Sh (ACC 2007)", "r = paid('Agm/Div-Rs.15/- Per Sh')", 15.0, "high"),
    Row("market", "48 rows: Int Div-Rs.3/- Per Share Purpose Revised (MASTEK 2007)", "r = paid('Int Div-Rs.3/- Per Share Purpose Revised')", 3.0, "high"),
    Row("market", "32 rows: words run together, Per Sharepurpose Revised (BLUESTARCO 2007)", "r = paid('Int Div-Rs.2.40 Per Sharepurpose Revised')", 2.4, "high"),
    Row("market", "13 rows: 2nd Int Div-Rs.4/- Per Shpurpose Revised (HCLTECH 2007) is 4, not 2", "r = paid('2nd Int Div-Rs.4/- Per Shpurpose Revised')", 4.0, "high"),
    Row("market", "17 rows: Rs.2.50/- with both a point and a dash (PSL 2007)", "r = paid('Int Div-Rs.2.50/- Per Sh Purpose Revised')", 2.5),
    Row("market", "11 rows: Agm/Div-Rs25 Per Share without a point (CRISIL 2008)", "r = paid('Agm/Div-Rs25 Per Share')", 25.0, "high"),
    Row("market", "10 rows: Agm/Fin Div-Rs.3/- Per Sh (HINDUNILVR 2007)", "r = paid('Agm/Fin Div-Rs.3/- Per Sh')", 3.0, "high"),
    Row("market", "7 rows: Agm/Div-Re0.80 Per Share (GEOMETRIC 2008)", "r = paid('Agm/Div-Re0.80 Per Share')", 0.8),
    Row("market", "5 rows: Div-Rs.12.50 Per Share on its own (GUJRATGAS 2007)", "r = paid('Div-Rs.12.50 Per Share')", 12.5, "high"),
    Row("market", "4 rows: Interim Div-Rs.0.80 Pr Shpurpose Revised (CGPOWER 2008)", "r = paid('Interim Div-Rs.0.80 Pr Shpurpose Revised')", 0.8),
    Row("market", "4 rows: 2nd Int Div-Rs.2/- Pr Shr (TCS 2009)", "r = paid('2nd Int Div-Rs.2/- Pr Shr')", 2.0, "high"),
    Row("market", "4 rows: Annual General Meeting/Dividend - 0.40 Per Share without Rs (SOUTHBANK 2017)", "r = paid('Annual General Meeting/Dividend - 0.40 Per Share')", 0.4, "high"),
    Row("market", "3 rows: Interim Dividend 3 Per Share without Rs (TCS 2013)", "r = paid('Interim Dividend 3 Per Share')", 3.0, "high"),
    Row("market", "3 rows: Interim Dividend - 14.50 Per Share (HINDPETRO 2018)", "r = paid('Interim Dividend - 14.50 Per Share')", 14.5, "high"),
    Row("market", "6 rows: Dividend - Rs12 Per Share without a space (CANBK 2023)", "r = paid('Dividend - Rs12 Per Share')", 12.0, "high"),
    Row("market", "3 rows: Annual General Meeting / Div Of Rs. 3/- Per Equity Share (MINDACORP 2012)", "r = paid('Annual General Meeting / Div Of Rs. 3/- Per Equity Share')", 3.0, "high"),
    Row("market", "3 rows: Annual General Meeting/Div.Rs.9/- Per Share (LAKSHMIMIL 2011)", "r = paid('Annual General Meeting/Div.Rs.9/- Per Share')", 9.0),
    Row("market", "2 rows: 145% and a special 400% of Rs 5 (INFY 2008) are Rs 27.25", "r = paid('Agm/Div-145%+Spl Div-400%', 5.0)", 27.25, "high"),
    Row("market", "2 rows: 2nd Int Div-100% of Rs 2 (HCL-INSYS 2007)", "r = paid('2nd Int Div-100% Purpose Revised', 2.0)", 2.0),
    Row("market", "2 rows: Div - Int 10% + Spl 10% of Rs 10 (GDL 2007) are Rs 2", "r = paid('Div - Int 10% + Spl 10% Purpose Revised')", 2.0),
    Row("market", "2 rows: Agm/Div Fin-20% + Spl-10% of Rs 10 (INDIANB 2007) are Rs 3", "r = paid('Agm/Div Fin-20% + Spl-10%')", 3.0),
    Row("market", "A bonus and a dividend in one line are both read (TCS 2009)", "r = says('Bonus 1:1/Div-Rs.5 Per Sh', 1.0)", {"bonus": 2.0, "dividend": 5.0}, "high"),
    Row("market", "The short form Bon-1:1 beside Div-20% (SUNTV 2007)", "r = says('Agm/Spl/Bon-1:1/Div-20%', 5.0)", {"bonus": 2.0, "dividend": 1.0}, "high"),
    Row("market", "Div-Rs.5.50 Pr Sh/Bon 5:1purpose Revised (JINDALSTEL 2009)", "r = says('Div-Rs.5.50 Pr Sh/Bon 5:1purpose Revised', 1.0)", {"bonus": 6.0, "dividend": 5.5}, "high"),
    Row("market", "Fv Spl-Rs10to2/Div-Rs2.50 is a split and a dividend (ALLCARGO 2009)", "r = says('Fv Spl-Rs10to2/Div-Rs2.50', 2.0)", {"split": 5.0, "dividend": 2.5}, "high"),
    Row("market", "Agm/Div-Rs.2/Fv Rs10tors5 is a split and a dividend (BHARTIARTL 2009)", "r = says('Agm/Div-Rs.2/Fv Rs10tors5', 5.0)", {"split": 2.0, "dividend": 2.0}, "high"),
    Row("market", "Fv Spl-Rs10tore1/Div-1.50 is a split and a dividend (KRBL 2010)", "r = says('Fv Spl-Rs10tore1/Div-1.50', 1.0)", {"split": 10.0, "dividend": 1.5}),
    Row("market", "A bonus and a split in one line, face value written twice (SHARONBIO 2014)", "r = says('Bonus 1:1 / Face Value Split From 10/- To Face Value 2/-', 2.0)", {"bonus": 2.0, "split": 5.0}, "high"),
    Row("market", "A dividend and a split joined with a plus (WELSPUNLIV 2016)", "r = says('Interim Div - Rs 6/- Per Share + Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share', 1.0)", {"split": 10.0, "dividend": 6.0}, "high"),
    Row("market", "Div-Rs.4.50/Schm Of Arrng is a demerger and a dividend (EMAMILTD 2009)", "r = says('Div-Rs.4.50/Schm Of Arrng', 1.0)", {"demerger": None, "dividend": 4.5}),
    Row("market", "A misprint, Specia Ldividend - Rs 850, is still the dividend (3MINDIA 2022)", "r = paid('Specia Ldividend - Rs 850 Per Share')", 850.0, "high"),
    Row("market", "Bonus 1 : 1250 with spaces is a very small bonus (GODREJIND 2015)", "r = says('Bonus 1 : 1250', 1.0)", {"bonus": 1.0008}),
    Row("market", "A capital reduction followed by a consolidation: the consolidation counts (MONNETISPA 2018)", "r = says('Capital Reduction Rs 10 To Rs 3.30 / Consolidation Rs 3.30 To Rs.10')", {"split": 0.33}),
    Row("market", "A dividend beside bonus debentures is a dividend only (COROMANDEL 2012)", "r = says('Annual General Meeting/Dividend Rs.3/- Per Share/Scheme Of Arrangement - Bonus Debentures 1:1 (Purpose Revised)', 1.0)", {"dividend": 3.0}, "high"),
    Row("market", "Bonus preference shares are no bonus shares (RADIOCITY 2023)", "r = says('Scheme Of Arrangement - Bonus Ncrps 1:10', 2.0)", {}, "high"),
    Row("market", "Sch Of Agmt- Bonus Deb1:1 hands out debentures: no bonus shares (ASTRAZEN 2008)", "r = says('Sch Of Agmt- Bonus Deb1:1', 2.0)", {}, "high"),
    Row("data", "A dividend without an amount gives nothing, not a guess (HDIL 2007, MSUMI 2022)", "r = [says('Interim Dividend'), says('Annual General Meeting/Dividend - Rs Per Share')]", [{}, {}]),
    Row("data", "The year, the date and the place in the row of dividends are no amounts", "r = [paid('3rd Interim Dividend 2026-27'), paid('Dividend For The Year 2007-08')]", [None, None], "high"),
    Row("data", "Meetings and book closures name no action", "r = [says(t) for t in ('Annual General Meeting', 'Agm', 'Extra Ordinary General Meeting', 'Agm Purpose Revised', 'Rights 1:5 @ Premium Rs 90/-')]", [{}] * 5, "high"),
]

LIMITS = '''
import random
from marketdata.core.models import SourceLimits
from marketdata.errors import NoData, NotPublished, Paused, RateLimited, SourceError
from marketdata.services.ratelimit import Breaker, TokenBucket, retry
T = [0.0]
def nap(s): T[0] += s
def bucket(rate=2.0, **k): return TokenBucket(SourceLimits(rate, **k), clock=lambda: T[0], sleep=nap)
def times(b, n, cost=1):
    out = []
    for _ in range(n): b.take(cost); out.append(round(T[0], 6))
    return out
def tries(*errors, **k):
    """[the answer or the error's name, how often it was asked, the pauses]"""
    left, n, naps = list(errors), [0], []
    def call():
        n[0] += 1
        if left: raise left.pop(0)
        return "data"
    try: a = retry(call, sleep=naps.append, **({"jitter": 0} | k))
    except Exception as e: a = type(e).__name__
    return [a, n[0], naps]
E = lambda k=SourceError: k("nse", "x")
'''
L_ROWS = [
    Row("architect", "Two calls a second are half a second apart, the first goes at once", "r = times(bucket(2.0), 4)", [0.0, 0.5, 1.0, 1.5]),
    Row("architect", "The longer of the two waits counts", "r = times(bucket(2.0, min_gap_seconds=3.0), 3)", [0.0, 3.0, 6.0]),
    Row("architect", "The wait runs from the end of a slow call", "b = bucket(1.0); b.take(); T[0] = 5.0; b.done(); r = times(b, 1)", [6.0], "high"),
    Row("architect", "A call that failed early does not shorten the wait", "b = bucket(1.0); b.take(); T[0] = 0.2; b.done(); r = times(b, 1)", [1.2]),
    Row("architect", "After the hour's budget is used the next call waits for the hour to pass", "r = times(bucket(10.0, hourly_budget=3), 4)", [0.0, 0.1, 0.2, 3600.0], "high"),
    Row("architect", "The budget frees one call at a time as each gets an hour old", "r = times(bucket(1.0, hourly_budget=2), 5)", [0.0, 1.0, 3600.0, 3601.0, 7200.0], "high"),
    Row("architect", "A call that costs three takes three from the budget", "r = times(bucket(1.0, hourly_budget=4), 2, cost=3)", [0.0, 3600.0], "high"),
    Row("chaos", "A call that costs more than the budget is refused, not waited for for ever", "bucket(1.0, hourly_budget=3).take(4); r = 1", Raises("never fit")),
    Row("chaos", "A cost below zero is refused: it would add to the budget", "bucket(1.0, hourly_budget=3).take(-1); r = 1", Raises("can't cost")),
    Row("data", "No calls a second, or a budget of none, is refused", "def no(**k):\n    try: SourceLimits(**({'calls_per_second': 1.0} | k)); return 'ok'\n    except ValueError: return 'no'\nr = [no(calls_per_second=0), no(hourly_budget=0), no(min_gap_seconds=-1), no(symbols_per_call=0)]", ["no"] * 4),
    Row("chaos", "Five refusals in a row stop a source, four do not", "b = Breaker(5); out = []\nfor _ in range(5): b.record(False, True); out.append(b.open)\nr = out", [False, False, False, False, True], "high"),
    Row("chaos", "A good answer between starts the count anew", "b = Breaker(3)\nfor ok in (0, 0, 1, 0, 0): b.record(bool(ok), not ok)\nr = b.open", False),
    Row("chaos", "Another kind of failure neither counts nor clears", "b = Breaker(3)\nfor limited in (1, 1, 0, 1): b.record(False, bool(limited))\nr = b.open", True),
    Row("chaos", "A stopped source stays stopped for the run", "b = Breaker(1); b.record(False, True); b.record(True); r = b.open", True, "high"),
    Row("chaos", "A failure that passes is asked again, two then four seconds later", "r = tries(E(), E())", ["data", 3, [2, 4]], "high"),
    Row("chaos", "Three failures are the end, with the last error and no pause after it", "r = tries(E(), E(), E(), E())", ["SourceError", 3, [2, 4]]),
    Row("architect", "A file that is not out yet is not asked for again at once", "r = [tries(E(k)) for k in (NotPublished, NoData, Paused)]", [["NotPublished", 1, []], ["NoData", 1, []], ["Paused", 1, []]], "high"),
    Row("architect", "A fault in the program is not taken for a source's failure", "r = tries(KeyError('x'))", ["KeyError", 1, []]),
    Row("architect", "The pauses differ by a quarter at most", "random.seed(1); p = [tries(E(), jitter=0.25)[2][0] for _ in range(200)]; r = [min(p) >= 1.5, max(p) <= 2.5, max(p) - min(p) > 0.5]", [True, True, True], "low"),
    Row("data", "No attempts at all is refused", "r = tries(attempts=0)[0]", "ValueError", "low"),
]

ROUTE = '''
import pandas as pd
from marketdata.core.models import BAR_COLS, SourceLimits
from marketdata.errors import NoData, NotPublished, Paused, SourceError
from marketdata.services.ratelimit import Breaker
from marketdata.services.routing import Router
DAY = "2026-12-30"
Q = {"minStocksPerDay": 2, "maxJumpWithoutAction": 0.4, "rejectShareRollback": 0.5}
class Src:
    """A bar source that serves `has` (symbol -> close, or a dict of columns to change), or raises `err`."""
    credentials = ()
    def __init__(self, has=(), err=None, whole=False, start="2007-09-17", size=1, day=DAY):
        self.has, self.err, self.whole_market, self.day, self.asked = dict.fromkeys(has, 100.0) if not isinstance(has, dict) else has, err, whole, day, []
        self.name, self.limits = "src", SourceLimits(1.0, history_start=start, symbols_per_call=size)
    def bars(self, day, symbols):
        self.asked.append(symbols)
        if self.err: raise self.err
        rows = []
        for s, c in self.has.items():
            if symbols is None or s in symbols or s == "EXTRA":
                ch = c if isinstance(c, dict) else {}; c = 100.0 if ch else c
                rows.append(dict(symbol=s, date=self.day, open=c, high=c, low=c, close=c, prev_close=c, volume=10, value=c * 10, open_interest=None) | ch)
        return pd.DataFrame(rows, columns=list(BAR_COLS))
    def history(self, symbol, start, end): return self.bars(end, [symbol])
def router(breakers=None, **src): return Router(src, {"dailyBars": list(src)}, quality=Q, breakers=breakers, sleep=lambda s: None)
def go(symbols, breakers=None, **src):
    """[symbol -> source used, the rules met]"""
    got = router(breakers, **src).fetch_day_bars(DAY, list(symbols)); return [dict(sorted(got.used.items())), sorted({x.rule for x in got.rejections})]
FAIL = SourceError("x", "down")
'''
R_ROWS = [
    Row("architect", "When the first source has all, the second is not asked", "b = Src('AB'); r = [go('AB', a=Src('AB'), b=b), b.asked]", [[{"A": "a", "B": "a"}, []], []], "high"),
    Row("architect", "Only the missing stock is asked of the second source", "b = Src('AB'); r = [go('AB', a=Src('A'), b=b), b.asked]", [[{"A": "a", "B": "b"}, []], [["B"]]], "high"),
    Row("data", "A stock whose price is impossible at the first source is taken from the second", "r = go('AB', a=Src({'A': 100.0, 'B': {'low': 200.0}}), b=Src('AB'))", [{"A": "a", "B": "b"}, ["OHLC"]], "high"),
    Row("data", "A stock nobody has is named, never made up", "r = go('AB', a=Src('A'), b=Src('A'))", [{"A": "a"}, ["missing_all_sources"]], "high"),
    Row("chaos", "A file no source has out yet is said to be not out, not missing", "r = go('AB', a=Src(err=NotPublished('x', 'y')), b=Src(err=NotPublished('x', 'y')))", Raises("not published", "NotPublished"), "high"),
    Row("chaos", "One source not out and one down is a failure, not 'not out yet'", "r = go('A', a=Src(err=NotPublished('x', 'y')), b=Src(err=FAIL))", [{}, ["missing_all_sources", "source_failed"]], "high"),
    Row("chaos", "A failed first source costs nothing but a warning", "r = go('AB', a=Src(err=FAIL), b=Src('AB'))", [{"A": "b", "B": "b"}, ["source_failed"]], "high"),
    Row("chaos", "A source with nothing for the day is told from one that is down", "r = go('A', a=Src(err=NoData('x', 'y')), b=Src('A'))", [{"A": "b"}, ["source_no_data"]]),
    Row("chaos", "A source that refused the log-on is not asked again in the run", "a = Src(err=Paused('x', 'y')); q = router(a=a, b=Src('AB')); q.fetch_day_bars(DAY, ['A', 'B']); q.fetch_day_bars(DAY, ['A']); r = len(a.asked)", 1, "high"),
    Row("chaos", "A source whose breaker is open is passed over", "k = Breaker(1); k.record(False, True); a = Src('A'); r = [go('A', {'a': k}, a=a, b=Src('A')), a.asked]", [[{"A": "b"}, []], []], "high"),
    Row("performance", "A source down for every stock is left after five stocks, not after two thousand", "a = Src(err=FAIL); r = [go([f'S{i}' for i in range(50)], a=a)[0], len(a.asked)]", [{}, 15], "high"),
    Row("market", "A source is not asked for a day before its history", "a = Src('A', start='2026-12-31'); r = [go('A', a=a, b=Src('A')), a.asked]", [[{"A": "b"}, []], []]),
    Row("data", "A stock nobody asked for is not taken from an answer", "r = go('A', a=Src({'A': 1.0, 'EXTRA': 2.0}))", [{"A": "a"}, []], "high"),
    Row("data", "Yesterday's bar in today's answer is not taken", "r = go('A', a=Src('A', day='2026-12-29'), b=Src('A'))", [{"A": "b"}, []], "high"),
    Row("data", "A whole file with too few stocks is not used at all", "r = go('AB', a=Src('A', whole=True), b=Src('AB'))", [{"A": "b", "B": "b"}, ["SHORT_DAY"]], "high"),
    Row("architect", "A whole file is asked once, a list of stocks in the size the source takes", "a, b = Src('XY', whole=True), Src('ABC', size=2); go('ABC', a=a, b=b); r = [a.asked, b.asked]", [[None], [["A", "B"], ["C"]]]),
    Row("architect", "A stock asked twice is asked once", "a = Src('A'); go('AA', a=a); r = a.asked", [["A"]], "low"),
    Row("support", "An order that names a source nobody knows is refused, naming it", "r = Router({'a': Src()}, {'dailyBars': ['a', 'nze']}, quality=Q)", Raises("nze")),
    Row("data", "The daily sample comes from the next source, never the one that served", "b = Src('A'); q = router(a=Src('A'), b=b); r = [q.sample(DAY, ['A'], {'A': 'a'}).source.tolist(), len(q.sample(DAY, ['A'], {'A': 'b'}))]", [["b"], 0]),
    Row("data", "An unknown kind of data is refused, naming the known ones", "r = router(a=Src()).fetch('dailyBar', 'A', DAY, DAY)", Raises("dailyBars"), "low"),
]

STORE = '''
import os, subprocess, sys, tempfile, time
from pathlib import Path
import pandas as pd
from marketdata.core.models import BAR_COLS, Action, Instrument
from marketdata.errors import Busy
from marketdata.storage.duckdb_store import Store
_T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
H = Path(_T.name).resolve() / "md"
st = Store.open(H, read_only=False)
def eq(s, **k): return Instrument(**({"symbol": s, "kind": "equity", "series": "EQ", "listed": "2010-01-04"} | k))
def bar(s="AAA", day="2026-12-30", c=100.0, **k): return pd.DataFrame([dict(symbol=s, date=day, open=c, high=c, low=c, close=c, prev_close=c, volume=10, value=c * 10, open_interest=None, source="nse") | k])
def seed(*names, run=1, **k):
    with st.write(None, run) as w: return w.upsert_instruments([eq(n, **k) for n in names or ("AAA",)])
def put(f, day="2026-12-30", run=2):
    with st.write(day, run) as w: return f(w)
def bars(**k): return st.bars(None, None, None, **k)[["symbol", "date", "close"]].values.tolist()
def fails(f, *a, **k):
    try: f(*a, **k)
    except Exception as e: return type(e).__name__
    return "answered"
def child(code):
    """Another process of this Python with the store's names at hand."""
    head = f"import sys, time, os; sys.path.insert(0, {str(Path.cwd())!r}); from pathlib import Path; from marketdata.storage.duckdb_store import Store; from marketdata.core.models import Instrument; H = Path({str(H)!r})\\n"
    return subprocess.Popen([sys.executable, "-c", head + code], stdout=subprocess.PIPE, text=True)
WRITER = "st = Store.open(H, read_only=False)\\nwith st.write(None, 9) as w:\\n    w.upsert_instruments([Instrument(symbol='BBB', kind='equity')]); print('in', flush=True); time.sleep({0})\\n"
'''
S_ROWS = [
    Row("chaos", "A write that fails half way leaves nothing, but the run and its problem are kept", "def bad(w): w.upsert_instruments([eq('AAA')]); w.upsert_bars(bar()); w.log_issue('reject', 'x', symbol='AAA'); raise RuntimeError('boom')\na = fails(put, bad); x = st.runs(1).iloc[0]; r = [a, bars(), len(st.instruments()), x.status, 'boom' in x.error, st.issues().kind.tolist()]", ["RuntimeError", [], 0, "failed", True, ["reject"]], "high"),
    Row("chaos", "A program killed in the middle of a write leaves nothing, and the next writer goes on", "st.close(); p = child(WRITER.format(60)); p.stdout.readline(); p.kill(); p.wait(); seed(); r = st.instruments().symbol.tolist()", ["AAA"], "high"),
    Row("chaos", "A second program that wants to write meanwhile is told it is busy", "st.close(); p = child(WRITER.format(3)); p.stdout.readline(); a = fails(seed); p.wait(); r = a", "Busy", "high"),
    Row("chaos", "A reader waits for a short write and then sees it whole", "st.close(); p = child(WRITER.format(2)); p.stdout.readline(); q = Store.open(H, wait_seconds=30); r = q.instruments().symbol.tolist(); p.wait()", ["BBB"], "high"),
    Row("chaos", "A reader that may not wait so long is told it is busy", "st.close(); p = child(WRITER.format(4)); p.stdout.readline(); r = fails(Store.open, H, wait_seconds=0.5); p.wait()", "Busy"),
    Row("chaos", "A second writer in the same program is told it is busy while a run holds the store", "other = Store.open(H, read_only=False)\nwith st.hold(): r = fails(lambda: other.write(None, 5).__enter__())", "Busy", "high"),
    Row("data", "A bar stored twice is there once, with the newer price", "seed(); put(lambda w: w.upsert_bars(bar(c=100.0))); put(lambda w: w.upsert_bars(bar(c=101.0))); r = bars()", [["AAA", "2026-12-30", 101.0]], "high"),
    Row("data", "The same bar twice in one file is refused, and nothing of it stored", "seed(); r = [fails(put, lambda w: w.upsert_bars(pd.concat([bar(), bar(c=5.0)]))), bars()]", ["ValueError", []], "high"),
    Row("data", "One unknown stock refuses the whole write, naming it", "seed(); put(lambda w: w.upsert_bars(pd.concat([bar(), bar('ZZZ')]))); r = 1", Raises("ZZZ"), "high"),
    Row("data", "Bars without their source are refused", "seed(); put(lambda w: w.upsert_bars(bar().drop(columns='source'))); r = 1", Raises("source")),
    Row("data", "Bars of a day that does not exist are refused, and nothing stored", "seed(); r = [fails(put, lambda w: w.upsert_bars(bar(day='2026-02-30'))) != 'answered', bars()]", [True, []], "high"),
    Row("market", "Asked as of a day, no later bar shows", "seed(); [put(lambda w, d=d: w.upsert_bars(bar(day=d)), day=d) for d in ('2026-12-29', '2026-12-30')]; r = [len(bars(as_of='2026-12-29')), len(bars())]", [1, 2], "high"),
    Row("market", "A renamed company keeps its history under the new name", "a = seed('OLDCO', isin='INE001A01011'); put(lambda w: w.upsert_bars(bar('OLDCO'))); b = seed('NEWCO', isin='INE001A01011'); r = [a['OLDCO'] == b['NEWCO'], bars()]", [True, [["NEWCO", "2026-12-30", 100.0]]], "high"),
    Row("market", "A name another company takes later does not get the first one's history", "a = seed('AAA', isin='INE001A01011'); b = seed('AAA', isin='INE777B01011', listed='2026-06-01'); r = a['AAA'] != b['AAA']", True, "high"),
    Row("market", "Another share class under the same name is refused", "seed('AAA', isin='INE001A01011'); seed('AAA', isin='INE001A02027'); r = 1", Raises("own symbol")),
    Row("data", "A stock can't turn into an index", "seed('AAA', isin='INE001A01011'); put(lambda w: w.upsert_instruments([Instrument('AAA', 'index', isin='INE001A01011')])); r = 1", Raises("change kind")),
    Row("data", "A future without its stored stock is refused, naming it", "put(lambda w: w.upsert_instruments([Instrument('AAAFUT', 'future', underlying='QQQ', expiry='2027-01-28')])); r = 1", Raises("QQQ")),
    Row("data", "A stock's first listing day is kept when a later file says another", "seed('AAA', isin='INE001A01011', listed='2010-01-04'); seed('AAA', isin='INE001A01011', listed='2015-01-05'); r = st.instruments().listed.tolist()", ["2010-01-04"]),
    Row("market", "A surveillance list stored again replaces the day's list: a stock that left is gone", "seed('AAA', 'BBB')\ndef lists(*s): return pd.DataFrame([['2026-12-30', 'asm_lt', x, '1', 'nse'] for x in s], columns=['date', 'list', 'symbol', 'stage', 'source'])\nput(lambda w: w.upsert_surveillance(lists('AAA', 'BBB'))); put(lambda w: w.upsert_surveillance(lists('BBB'))); r = st.surveillance().symbol.tolist()", ["BBB"], "high"),
    Row("market", "Market caps asked as of a day come from the newest list up to then", "seed()\ndef cap(d, v): return pd.DataFrame([['AAA', d, v, 'nse']], columns=['symbol', 'date', 'market_cap', 'source'])\nput(lambda w: w.upsert_caps(cap('2026-11-30', 1.0))); put(lambda w: w.upsert_caps(cap('2026-12-30', 2.0))); r = [st.caps(d).market_cap.tolist() for d in ('2026-11-29', '2026-12-29', '2026-12-30')]", [[], [1.0], [2.0]], "high"),
    Row("data", "One action from two sources is stored once, the first given wins", "seed(); put(lambda w: w.upsert_actions([Action('AAA', '2026-12-30', 'split', 5.0, None, 'nse'), Action('AAA', '2026-12-30', 'split', 2.0, None, 'yahoo')], '2026-12-30')); r = [(a.ratio, a.source) for a in st.actions(None, None, None)]", [[5.0, "nse"]], "high"),
    Row("data", "A split and a dividend of one day are two actions", "seed(); put(lambda w: w.upsert_actions([Action('AAA', '2026-12-30', 'split', 5.0, None, 'nse'), Action('AAA', '2026-12-30', 'dividend', None, 2.0, 'nse')], '2026-12-30')); r = len(st.actions(None, None, None))", 2, "high"),
    Row("support", "A run with one good and one failed write is partial, with both counted", "seed(run=3); fails(put, lambda w: 1 / 0, run=3); x = st.runs(1).iloc[0]; r = [x.status, x.writes, x.failed]", ["partial", 2, 1]),
    Row("chaos", "A run that died without a word is closed as failed when the next one starts", "st.start_run(1); st.start_run(2); x = st.runs(2).set_index('run_id'); r = [x.status[1], st.running()['run_id']]", ["failed", 2], "high"),
    Row("support", "A finished run is not running any more", "st.start_run(1); st.finish_run(1, 'ok'); r = [st.running(), st.runs(1).status.tolist()]", [{}, ["ok"]]),
    Row("data", "A run can't end in a state nobody knows", "st.finish_run(1, 'fine'); r = 1", Raises("status"), "low"),
    Row("chaos", "A mark of how far a step has got is lost with the write that failed", "def bad(w): w.set_mark('caps', '2026-12-30'); raise RuntimeError\nput(lambda w: w.set_mark('caps', '2026-12-29')); fails(put, bad); r = st.mark('caps')", "2026-12-29", "high"),
    Row("architect", "Every write is seen by an open reader's next question", "seed(); a = st.generation(); put(lambda w: w.upsert_bars(bar())); r = st.generation() > a", True, "high"),
    Row("security", "A store opened to read can't write", "seed(); q = Store.open(H); q.write(None, 1).__enter__(); r = 1", Raises("read-only"), "high"),
    Row("security", "A home in the public repository is refused", "r = Store.open(Path.cwd() / 'data', read_only=False)", Raises("outside the repository"), "high"),
    Row("support", "Reading a home without a store says it is missing and makes nothing", "p = H.parent / 'none'; r = [fails(Store.open, p), p.exists()]", ["FileNotFoundError", False]),
    Row("data", "A calendar day of an unknown kind, or no day, is refused", "r = [fails(put, lambda w, d=d: w.set_calendar(d)) for d in ({'2026-12-30': 'half'}, {'30-12-2026': 'holiday'}, {'20261230': 'holiday'})]", ["ValueError"] * 3),
    Row("chaos", "A write used after its end is refused", "with st.write(None, 1) as w: pass\nr = fails(w.upsert_instruments, [eq('AAA')]) != 'answered' and len(st.instruments()) == 0", True),
]

OWNER = STORE + '''
from marketdata.services.owner import check_day, check_shown, check_size, wrong_entries
CL = pd.Series([100.0, 100.0], index=["2026-12-28", "2026-12-29"])
def size(kind, x, closes=CL):
    a = Action("AAA", "2026-12-30", kind, *((None, x) if kind == "dividend" else (x, None)), "owner")
    try: check_size(a, closes); return "ok"
    except ValueError as e: return "no"
def shown(x, after, kind="split"):
    """Whether prices of 100 before and `after` on the day show the action."""
    seed(); put(lambda w: w.upsert_bars(pd.concat([bar(day="2026-12-29"), bar(c=after)]))); a = Action("AAA", "2026-12-30", kind, x, None, "owner")
    try: check_shown(st, a, CL); return "ok"
    except ValueError as e: return "confirm" if "--confirm" in str(e) else str(e)
'''
O_ROWS = [
    Row("market", "A dividend as large as the price is a slip", "r = [size('dividend', x) for x in (99.0, 100.0, 5000.0)]", ["ok", "no", "no"], "high"),
    Row("market", "A split of one for one changes nothing and is refused", "r = [size('split', x) for x in (1.0, 1.00001, 5.0, 0.1)]", ["no", "no", "ok", "ok"]),
    Row("market", "A bonus typed as the new shares only (1:2 as 0.5) is refused", "r = [size('bonus', x) for x in (0.5, 1.5, 2.0, 101.0)]", ["no", "ok", "ok", "no"], "high"),
    Row("market", "The widest real splits pass, wider ones do not", "r = [size('split', x) for x in (100.0, 1000.0, 0.001, 1001.0, 0.0009)]", ["ok", "ok", "ok", "no", "no"]),
    Row("market", "A 5-for-1 split the prices show goes in without a question", "r = [shown(5.0, 20.0)]", ["ok"], "high"),
    Row("market", "A split of 5 typed as 10 asks for a confirmation", "r = shown(10.0, 20.0)", "confirm", "high"),
    Row("market", "A split typed upside down asks for a confirmation", "r = shown(0.2, 20.0)", "confirm", "high"),
    Row("market", "A split on a day the price did not move asks for a confirmation", "r = shown(2.0, 100.0)", "confirm", "high"),
    Row("market", "A day after the last stored session is refused: the price it would move is not there", "seed(); put(lambda w: w.upsert_bars(bar())); r = check_day(st, 'AAA', '2026-12-31')", Raises("after the last stored session"), "high"),
    Row("market", "A Sunday is refused with its name", "seed(); [put(lambda w, d=d: w.upsert_bars(bar(day=d)), day=d) for d in ('2026-12-24', '2026-12-30')]; r = check_day(st, 'AAA', '2026-12-27')", Raises("Sunday")),
    Row("market", "The stock's first day is refused: there is nothing before it to adjust", "seed(); put(lambda w: w.upsert_bars(bar())); r = check_day(st, 'AAA', '2026-12-30')", Raises("nothing to adjust")),
    Row("data", "A stock the store does not hold is refused", "r = check_day(st, 'ZZZ', '2026-12-30')", Raises("no such stock")),
    Row("support", "An entry stored before these rules is named as wrong", "seed(); put(lambda w: w.upsert_bars(pd.concat([bar(day='2026-12-29'), bar()]))); put(lambda w: w.upsert_actions([Action('AAA', '2026-12-30', 'bonus', 0.5, None, 'owner')], '2026-12-30')); r = [(x.kind, x.day) for x in wrong_entries(st)]", [["bonus", "2026-12-30"]]),
]

LOGS = '''
import argparse, logging, tempfile
from datetime import datetime, timezone
from pathlib import Path
from marketdata import runlog as rl
_T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True); H = Path(_T.name).resolve() / "md"
NOW = datetime(2026, 12, 30, 19, 0, tzinfo=timezone.utc)
def args(command, **k): return argparse.Namespace(command=command, **k)
def logged(command, act=lambda: None, home=None, **k):
    """The log's text after the command, None when no log was made."""
    home = home or H
    with rl.run_log(args(command, **k), home, NOW): act()
    p = rl.log_path(home, command, NOW); return p.read_text(encoding="utf-8") if p.exists() else None
from marketdata.services import schedule as sch
import xml.etree.ElementTree as ET
from pathlib import PureWindowsPath
def find(tag, at="20:30"): x = ET.fromstring(sch.task_xml(sch.python_cmd(PureWindowsPath("C:/r"), on_windows=True), PureWindowsPath("C:/r"), at).split("\\n", 1)[1]); return [e.text for e in x.iter("{" + sch.NS + "}" + tag)]
'''
G_ROWS = [
    Row("support", "The log's day is India's: 19:00 in London is already the 31st", "r = rl.log_path(Path('h'), 'update', NOW).name", "marketdata_update_2026-12-31.log"),
    Row("support", "The first line names the command as it was typed", "r = 'update --scheduled: started' in logged('update', scheduled=True)", True),
    Row("support", "The span of a backfill is in its log", "r = 'backfill --from 2026-01-01 --to 2026-06-30: started' in logged('backfill', start='2026-01-01', end='2026-06-30')", True, "low"),
    Row("support", "A second run of the day adds to the log, it does not replace it", "logged('update'); r = logged('update').count(': started')", 2),
    Row("support", "Questions leave no log", "r = [logged('status'), logged('check'), H.exists()]", [None, None, False]),
    Row("support", "A repair on a home without a store makes no folder", "r = [logged('add-action'), H.exists()]", [None, False]),
    Row("security", "A home in the repository gets no log", "p = Path.cwd() / 'zz-no-home'; r = [logged('update', home=p), p.exists()]", [None, False], "high"),
    Row("chaos", "A log that can't be opened does not stop the run", "H.parent.mkdir(exist_ok=True); H.write_text('a file'); did = []; logging.getLogger('marketdata').addHandler(logging.NullHandler())\nwith rl.run_log(args('update'), H, NOW) as h: did.append(1)\nr = [h, did]", [None, [1]], "high"),
    Row("chaos", "A settings file that fails to load is in the log with its cause", "rl.load_failed(args('update'), H, NOW, ValueError('bad key')); r = 'exit 1 (config)' in rl.log_path(H, 'update', NOW).read_text() and 'bad key' in rl.log_path(H, 'update', NOW).read_text()", True),
    Row("market", "The update starts at 20:30 India time and repeats until 23:30", "r = [find('StartBoundary'), find('Interval')[0], find('Duration')]", [["2026-01-01T20:30:00+05:30"], "PT30M", ["PT3H"]], "high"),
    Row("support", "A start time that is no time is refused", "out = []\nfor t in ('24:00', '8:30', '20:60', ''):\n    try: find('Interval', t); out.append('ok')\n    except ValueError: out.append('no')\nr = out", ["no"] * 4),
    Row("architect", "The task never starts a second update beside the first", "r = [find('MultipleInstancesPolicy'), find('ExecutionTimeLimit'), find('Arguments')]", [["IgnoreNew"], ["PT4H"], ["-m marketdata update --scheduled"]], "high"),
]

table("S5-WRD", 1, "NSE's own wordings", "marketdata", WORDS, W_ROWS)
table("S5-LIM", 1, "rate limits", "marketdata", LIMITS, L_ROWS)
table("S5-RTE", 1, "failover between sources", "marketdata", ROUTE, R_ROWS)
table("S5-STO", 1, "the store's writes", "marketdata", STORE, S_ROWS)
table("S5-OWN", 1, "the owner's actions", "marketdata", OWNER, O_ROWS)
table("S5-LOG", 1, "market data's log and task", "marketdata", LOGS, G_ROWS)
