"""Rarer parts of the layers: the momentum strategy's sizing, rename lists, secrets in addresses, the Engine's own clock, the press, very long lines, and a store filled two ways."""
# ruff: noqa: E501 - a row is one question and its answer

from tests.campaign.suite_002.ask import Raises, Row, table

MOM = '''
import math
from types import SimpleNamespace as NS
import pandas as pd
from examples.momentum_rotation import book as B
DAY = "2026-12-30"
DATES = ["2026-12-23", "2026-12-24", "2026-12-28", "2026-12-29", DAY]
SAID = []
def bars(c=100.0, adj=1.0, dates=DATES): return pd.DataFrame({"high": c, "low": c, "close": c, "adj_close": c * adj}, index=dates)
PX = {t: bars() for t in ("AAA", "BBB", "CCC")}
def lim(cash=1e6, cap=1.0, heat=math.inf, new=0.0, adjust=0.0, name=None, base=1e6): return B.NoLimits(base, cash, cap, heat, new, adjust, name or {})
def ctx(limits=None, charge=0.0, px=PX, day=DAY):
    return NS(day=day, limits=limits or lim(), nav=1e6, cash=1e6, scratch={}, warn=SAID.append, charge=lambda side, v: v * charge,
              bars=lambda t, since=None: px[t] if since is None else px[t][px[t].index >= since])
P = NS(buckets=("large", "mid"), clamp={"large": (0.08, 0.2), "mid": (0.10, 0.2)}, atr_multiplier=3.0, atr_period=2, risk_per_position=0.01,
       band_relative=0.2, band_absolute=0.01, band_floor=0.0, tax_deferral=True, tax_window_days=30, tax_min_gain=0.1, tax_require_above_trend=False,
       tax_trend_days=3, reentry_above_stop_close=True)
def pick(*t): return [{"ticker": x, "rank": i} for i, x in enumerate(t, 1)]
def held(t, value=100_000.0, stop=90.0, row=True, b="large", **k): return dict(ticker=t, bucket=b, qty=int(value / 100), avg=80.0, entry_date="2026-01-10", close=100.0, adj=100.0, has_row=row, value=value, stop=stop) | k
def tg(t, n, s=0.08, b="large"): return dict(ticker=t, bucket=b, rank=1, close=100.0, adj=100.0, s=s, n=n, limitedBy="RISK_TARGET")
def targets(c, picks, shares, cap=1.0): return [[x["ticker"], round(x["n"], 2), x["limitedBy"]] for x in B.size_targets(c, P, picks, shares, cap, 1e6)]
def cut(c, h, cap, cands=None):
    q = cands if cands is not None else B.new_cands(); B.reduce_to_cap(c, P, h, cap, 1e6, q, {}); return {t: [x["qty"] for x in v] for t, v in q.items()}
def buy(c, tgts, h=(), sells=None, cooldown=None, top=None, cap=1.0):
    out, no = B.buys(c, P, list(h), sells or {}, cooldown or {}, tgts, top or {}, 1e6, cap)
    return [[[x["ticker"], x["qty"], x["detail"]["limitedBy"]] for x in out], [[x["ticker"], x["reason"]] for x in no]]
'''
M_ROWS = [
    Row("market", "One per cent at risk with the narrowest stop of eight per cent is an eighth of the money", "r = targets(ctx(), {'large': pick('AAA')}, {'large': 1.0})", [["AAA", 125000.0, "RISK_TARGET"]], "high"),
    Row("market", "The risk manager's cap for one name holds the target down", "r = targets(ctx(lim(name={'large': 100_000.0})), {'large': pick('AAA')}, {'large': 1.0})", [["AAA", 100000.0, "NAME_CAP"]], "high"),
    Row("market", "Two targets above their group's share are both scaled to it", "r = targets(ctx(), {'large': pick('AAA', 'BBB')}, {'large': 0.2})", [["AAA", 100000.0, "BUCKET_BUDGET"], ["BBB", 100000.0, "BUCKET_BUDGET"]], "high"),
    Row("market", "The risk manager's invested cap binds when it is below the regime's", "r = targets(ctx(lim(cap=0.05)), {'large': pick('AAA')}, {'large': 1.0}, 0.9)", [["AAA", 50000.0, "BUCKET_BUDGET"]], "high"),
    Row("market", "The larger group is funded first, and a stock without a price today is left out and named", "r = [targets(ctx(px=PX | {'BBB': bars(dates=DATES[:-1])}), {'large': pick('AAA', 'BBB'), 'mid': pick('CCC')}, {'large': 0.3, 'mid': 0.6}), SAID]", [[["CCC", 100000.0, "RISK_TARGET"], ["AAA", 125000.0, "RISK_TARGET"]], ["NO_ROW:BBB"]], "high"),
    Row("market", "Over the regime's cap the riskiest holding is trimmed first, just enough", "r = cut(ctx(), [held('AAA', stop=95.0), held('BBB', stop=90.0)], 0.15)", {"BBB": [500]}, "high"),
    Row("market", "Far over the cap whole holdings go before a trim", "r = cut(ctx(), [held('AAA', stop=95.0), held('BBB', stop=90.0)], 0.05)", {"BBB": [1000], "AAA": [500]}, "high"),
    Row("market", "A stock already being sold today is counted as gone", "q = B.new_cands(); B.add(q, 'BBB', 'STOP', 1000); r = cut(ctx(), [held('AAA'), held('BBB')], 0.1, q)", {"BBB": [1000]}, "high"),
    Row("market", "A trim below the least order is not made, and said", "r = [cut(ctx(lim(adjust=6000.0)), [held('AAA')], 0.095), SAID]", [{}, ["CAP_NOT_REACHED:5000"]]),
    Row("market", "A stock without a price today can't be sold for the cap, and it is said", "r = [cut(ctx(), [held('AAA', row=False)], 0.0), SAID]", [{}, ["CAP_NOT_REACHED:100000"]]),
    Row("market", "Inside the band nothing moves; above it a trim, below it a top-up", "f = lambda v: B.plan_sells(ctx(), P, [held('AAA', v)], {'deferred': {}}, (q := B.new_cands()), [tg('AAA', 100_000.0)], {}, 1e6)[2] | {t: x[0]['qty'] for t, x in q.items()}; r = [f(115_000.0), f(130_000.0), f(70_000.0)]", [{}, {"AAA": 300}, {"AAA": 30000.0}], "high"),
    Row("economist", "Near its first anniversary a stock in profit is kept, a month earlier it is not", "f = lambda e, **k: B.deferral(ctx(), P, held('AAA', entry_date=e, **k), None)[0]; r = [f('2026-01-10'), f('2026-01-30'), f('2026-01-29'), f('2026-01-10', adj=87.0), f('UNKNOWN')]", ["HOLD", "SELL", "HOLD", "SELL", "SELL"], "high"),
    Row("economist", "A stock kept for the tax is released on its anniversary", "x = {'anniversary': '2026-12-30'}; y = {'anniversary': '2026-12-31'}; r = [B.deferral(ctx(), P, held('AAA'), q)[0] for q in (x, y)]", ["RELEASE", "HOLD"], "high"),
    Row("economist", "Bought on 29 February, the year is over on 28 February", "from datetime import date; r = [str(B.anniversary(date(2024, 2, 29))), str(B.anniversary(date(2023, 2, 28)))]", ["2025-02-28", "2024-02-28"]),
    Row("market", "Several reasons to sell make one order: the most urgent reason, the largest amount", "q = B.new_cands(); B.add(q, 'AAA', 'REBALANCE_TRIM', 10); B.add(q, 'AAA', 'STOP', 100); B.add(q, 'AAA', 'REGIME_CAP', 500); x = B.resolve(q, {'AAA': {'qty': 300}})['AAA']; r = [x['reason'], x['qty'], x['detail']['alsoTriggered']]", ["STOP", 300, ["REGIME_CAP", "REBALANCE_TRIM"]], "high"),
    Row("market", "The cash, the heat or the regime's cap holds a buy down, and says which", "t = [tg('AAA', 125_000.0)]; r = [buy(ctx(lim(cash=50_000.0)), t)[0], buy(ctx(lim(heat=4000.0)), t)[0], buy(ctx(), t, cap=0.03)[0]]", [[["AAA", 500, "INSUFFICIENT_CASH"]], [["AAA", 500, "HEAT_CAP"]], [["AAA", 300, "EXPOSURE_CAP"]]], "high"),
    Row("market", "The charges fit in the cash too", "c = ctx(lim(cash=50_000.0), charge=0.01); q = buy(c, [tg('AAA', 125_000.0)])[0][0][1]; r = [q, q * 100 * 1.01 <= 50_000]", [495, True], "high"),
    Row("market", "Today's sale pays for today's buy, less its charges", "s = {'BBB': {'qty': 1000}}; r = buy(ctx(lim(cash=0.0), charge=0.01), [tg('AAA', 125_000.0)], [held('BBB')], s)[0]", [["AAA", 980, "INSUFFICIENT_CASH"]], "high"),
    Row("market", "The first in rank takes the cash, the next gets what is left", "r = buy(ctx(lim(cash=150_000.0)), [tg('AAA', 125_000.0), tg('BBB', 125_000.0)])[0]", [["AAA", 1250, "RISK_TARGET"], ["BBB", 250, "INSUFFICIENT_CASH"]], "high"),
    Row("market", "Less than one share, or less than the least order, is refused with its reason", "r = [buy(ctx(), [tg('AAA', 99.0)])[1], buy(ctx(lim(new=5000.0)), [tg('AAA', 4900.0)])[1]]", [[["AAA", "ZERO_QTY"]], [["AAA", "BELOW_MIN_NOTIONAL"]]]),
    Row("market", "A stopped stock waits its time out, and then for a price above the stop day's", "c = lambda rel, adj: buy(ctx(px=PX | {'AAA': bars(100.0)}), [tg('AAA', 1000.0) | {'adj': adj}], cooldown={'AAA': {'release_after': rel, 'trigger_date': '2026-12-24'}})[1]; r = [c('2026-12-30', 101.0), c('2026-12-29', 100.0), c('2026-12-29', 101.0)]", [[["AAA", "COOLDOWN"]], [["AAA", "COOLDOWN"]], []], "high"),
    Row("market", "A stock sold today is not bought today", "r = buy(ctx(), [tg('AAA', 1000.0)], [held('AAA')], {'AAA': {'qty': 10}})", [[], []], "high"),
    Row("market", "After a 1:2 split the stop is shown in today's rupees", "r = B.raw_stops([held('AAA', close=100.0, adj=50.0, stop=45.0), held('BBB', stop=None)])", {"AAA": 90.0}, "high"),
]

MAP = '''
import tempfile
from pathlib import Path
from marketdata.services.symbols import read_symbol_map
_T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
F = Path(_T.name) / "map.csv"
def read(t, enc="utf-8"): F.write_bytes(t.encode(enc)); return read_symbol_map(F).values.tolist()
'''
A_ROWS = [
    Row("support", "Columns in any order and case, a note and Excel's mark are read", "r = read('Date, NEW ,note,old\\r\\n2020-01-01,B,why,A\\r\\n', 'utf-8-sig')", [["A", "B", "2020-01-01"]]),
    Row("support", "Empty rows are skipped", "r = read('old,new,date\\n\\n,,\\nA,B,2020-01-01\\n')", [["A", "B", "2020-01-01"]]),
    Row("support", "A bad row is named by its line in the file, with an empty line before it", "read('old,new,date\\n\\nA,B,2020-01-01\\nC,D,1/2/2020\\n'); r = 1", Raises("row 4")),
    Row("support", "A bad row is named by its line, without empty lines", "read('old,new,date\\nA,B,2020-01-01\\nC,D,1/2/2020\\n'); r = 1", Raises("row 3")),
    Row("data", "A name mapped to itself, or half a pair, is refused", "def no(x):\n    try: read('old,new,date\\n' + x); return False\n    except ValueError as e: return 'row 2' in str(e)\nr = [no('A,A,2020-01-01'), no('A,,2020-01-01'), no(',B,2020-01-01'), no('A,B,'), no('A')]", [True] * 5, "high"),
    Row("data", "30 February is no day", "read('old,new,date\\nA,B,2020-02-30\\n'); r = 1", Raises("row 2")),
    Row("support", "A file without its heading is refused, naming what lacks", "read('A,B,2020-01-01\\n'); r = 1", Raises("old, new, date")),
    Row("chaos", "An empty file is refused by name", "read(''); r = 1", Raises("map.csv")),
    Row("support", "A file saved in Windows' old letters is refused in a line that names it", "read('old,new,date,note\\nA,B,2020-01-01,café\\n', 'cp1252'); r = 1", Raises("map.csv")),
]

URL = "from marketdata.providers import http as H\nR = H.redact_url\n"
U_ROWS = [
    Row("security", "A key, a token or a password in an address is not logged", "r = [R('https://a.in/x?apiKey=S1&day=1'), R('https://a.in/x', {'feedToken': 'S2', 'Password': 'S3'}), R('https://a.in/x', [('jwt_auth', 'S4'), ('day', '2')])]", ["https://a.in/x?apiKey=redacted&day=1", "https://a.in/x?feedToken=redacted&Password=redacted", "https://a.in/x?jwt_auth=redacted&day=2"], "high"),
    Row("security", "A name and password before the host are dropped, the port stays", "r = R('https://me:S1@a.in:8443/x#S2')", "https://a.in:8443/x", "high"),
    Row("support", "Values that are None are left out, lists are written one by one, empty ones kept", "r = R('https://a.in/x?q=', {'a': None, 'b': [1, None, 2]})", "https://a.in/x?q=&b=1&b=2"),
    Row("security", "A key hidden in another spelling is still a key", "r = [R('https://a.in/?API%5FKEY=S1'), R('https://a.in/?acce%73sToken=S1')]", ["https://a.in/?API_KEY=redacted", "https://a.in/?accessToken=redacted"], "high"),
    Row("security", "Headers that carry a secret are hidden, the others shown", "r = H.redact_headers({'Authorization': 'S', 'X-PrivateKey': 'S', 'Accept': 'x'})", {"Authorization": "redacted", "X-PrivateKey": "redacted", "Accept": "x"}, "high"),
    Row("security", "Only NSE's own host counts as NSE's", "r = [H._is_nse(u) for u in ('https://www.nseindia.com/x', 'https://NSEINDIA.com', 'https://nseindia.com.evil.in/', 'https://evilnseindia.com/', 'https://a.in/?u=nseindia.com', 'https://www.nseindia.com@evil.in/')]", [True, True, False, False, False, False], "high"),
    Row("support", "Too many calls is read from the status, the code and the words, not from any number", "r = [H.is_rate_limited(429), H.is_rate_limited(403, 'Access denied because of exceeding access rate'), H.is_rate_limited(200, 'x AB1021 y'), H.is_rate_limited(200, 'AB10210'), H.is_rate_limited(500, '429 rows')]", [True, True, True, False, False], "high"),
]

CLOCK = '''
from datetime import datetime, timedelta
from app import health as H
ALL = lambda d: True
def exp(stage, t, ok=ALL): return H._expected_day(stage, datetime.fromisoformat(t).replace(tzinfo=H.IST), ok)
'''
C_ROWS = [
    Row("support", "A weekday's run is due the next morning at eight, not a minute before", "r = [exp('run', '2026-12-24T07:59:00'), exp('run', '2026-12-24T08:00:00')]", ["2026-12-22", "2026-12-23"], "high"),
    Row("support", "Friday's run is due on Monday at eight, not on Saturday", "r = [exp('run', t) for t in ('2026-12-19T12:00:00', '2026-12-21T07:59:00', '2026-12-21T08:00:00')]", ["2026-12-17", "2026-12-17", "2026-12-18"], "high"),
    Row("market", "A holiday is no day a run is due for", "r = exp('run', '2026-12-28T09:00:00', lambda d: d != '2026-12-25')", "2026-12-24", "high"),
    Row("support", "A market closed for weeks makes nothing due", "r = exp('run', '2026-12-28T09:00:00', lambda d: False)", None),
    Row("data", "Lengths of time are hours and minutes, anything else is refused", "def f(t):\n    try: return H._duration(t).total_seconds() / 60\n    except ValueError: return 'no'\nr = [f(t) for t in ('PT10H15M', 'PT2H', 'PT45M', '10:15', 'PT10H15MX', 'P1D')]", [615, 120, 45, "no", "no", "no"]),
    Row("support", "A partial run is a warning, a failed or an unknown one an alarm", "f = lambda s: H._stage_fresh('run', {'asOf': '2026-12-23', 'status': s}, '2026-12-23')['status']; r = [f(s) for s in ('ok', 'partial', 'failed', None, 'odd')]", ["ok", "degraded", "failed", "failed", "failed"], "high"),
    Row("support", "A good run of an older day is an alarm that names both days", "x = H._stage_fresh('run', {'asOf': '2026-12-22', 'status': 'ok'}, '2026-12-23'); r = [x['status'], '2026-12-22' in str(x), '2026-12-23' in str(x)]", ["failed", True, True], "high"),
    Row("support", "Nothing due is fine, and due but never run is an alarm", "r = [H._stage_fresh('run', None, None)['status'], H._stage_fresh('run', None, '2026-12-23')['status']]", ["ok", "failed"]),
]

PRESS = '''
from news.core.judge import judge, names_company, ratio_in, search_name
from news.core.models import Claim, Item
D = "2026-12-15"
def ask(text, name="Alpha Motors Ltd", symbol="ALPHA", k=5.0):
    v = judge(Claim(symbol, name, D, k), [Item(D, text, p) for p in ("Mint", "ET")]); return v.kind
'''
P_ROWS = [
    Row("market", "A bonus and a split on one day: the move is their product, and one of them is named", "r = ask('Alpha Motors turns ex-bonus 1:1 and ex-split 1:5 today', k=10.0) in ('bonus', 'split')", True),
    Row("market", "The time of day in a headline is no ratio", "r = ask('Alpha Motors stock split: shares open at 10:30 am after record date')", "split"),
    Row("market", "The ways papers write a split of five", "r = [ratio_in(t, 'split') for t in ('split 1:5', '5-for-1 split', '1 for 5 split', 'split from Rs 10 to Rs 2', 'face value from Rs.10/- to Rs.2/- each', 'from ₹10 each to ₹2 each', 'from Re 1 to Rs 5')]", [5.0, 5.0, 5.0, 5.0, 5.0, 5.0, 0.2], "high"),
    Row("market", "A bonus of one for two makes three shares of two", "r = [ratio_in('1:2 bonus', 'bonus'), ratio_in('bonus of 5:1', 'bonus'), ratio_in('bonus 0:1', 'bonus'), ratio_in('bonus issue', 'bonus')]", [1.5, 6.0, None, None], "high"),
    Row("market", "Mahindra & Mahindra is found under the name papers use", "r = ask('Mahindra & Mahindra shares crash 20% after results', 'Mahindra & Mahindra Limited', 'M&M', 1.25)", "crash"),
    Row("market", "Dr Reddy's is found with and without the point", "r = [ask(t, \"Dr. Reddy's Laboratories Limited\", 'DRREDDY', 1.25) for t in (\"Dr. Reddy's shares crash\", \"Dr Reddy's shares crash\")]", ["crash", "crash"]),
    Row("market", "Another company with a doctor in the line is not Dr Reddy's", "r = ask('Suven shares crash as Dr. Rao resigns', \"Dr. Reddy's Laboratories Limited\", 'DRREDDY', 1.25)", None),
    Row("market", "Larsen & Toubro is found by either name", "r = [ask(t, 'Larsen & Toubro Limited', 'LT', 1.25) for t in ('Larsen & Toubro shares crash', 'Larsen shares crash', 'LT shares crash')]", ["crash"] * 3, "high"),
    Row("market", "Another company of the house is not this one; banks 'of' a place share theirs, Deba's choice of 1 January 2027", "r = [ask('Tata Motors shares crash', 'Tata Steel Limited', 'TATASTEEL', 1.25), ask('Bank of Baroda shares crash', 'Bank of India', 'BANKINDIA', 1.25)]", [None, "crash"], "high"),
    Row("market", "A symbol inside another word is not named", "r = [names_company(t, Claim('ITC', None, D, 2.0)) for t in ('Pitch perfect: shares crash', 'ITC falls', 'ITC-Hotels', 'KITCO')]", [False, True, True, False]),
    Row("market", "A rise is not explained by a crash, nor a fall by a rally", "r = [ask('Alpha Motors shares crash', k=0.8), ask('Alpha Motors shares surge', k=1.25)]", [None, None], "high"),
    Row("market", "A split that does not fit the fall does not make it a crash either way", "r = ask('Alpha Motors 1:2 stock split', k=5.0)", None),
]

LONG = '''
import importlib, re, time
N = 20_000
TEXTS = ["a" * N, "1" * N, " " * N, "(" * N, "-" * N, "/" * N, "A1" * (N // 2), "rs " * (N // 3), "from 1 " * (N // 7), "from 1" * (N // 6), "1:" * (N // 2), "['" * (N // 2), "div " * (N // 4), "bonus " * (N // 6), "1,000," * (N // 6), "www." * (N // 4), "ab://" * (N // 5)]
FROM_START = {"_BARE", "PIN", "VERSION"}  # asked with match or fullmatch only
def slow(*names):
    """The patterns of these modules that need more than half a second for a line of 20,000 letters."""
    out = []
    for name in names:
        m = importlib.import_module(name)
        for k, v in vars(m).items():
            for p in ([v] if isinstance(v, re.Pattern) else [x for x in v.values() if isinstance(x, re.Pattern)] if isinstance(v, dict) else []):
                for t in TEXTS:
                    began = time.process_time(); p.match(t) if k in FROM_START else sum(1 for _ in p.finditer(t))
                    if time.process_time() - began > 0.5: out.append(f"{name}.{k}"); break
    return out
'''


def _long(project: str, *modules: str) -> tuple[str, Row]:
    return project, Row("performance", f"No pattern of {project} is slow on a line of 20,000 letters", f"r = slow{modules!r}" if len(modules) > 1 else f"r = slow({modules[0]!r})", [])


FILL = '''
import logging, tempfile
from pathlib import Path
from marketdata.config import load_config
from marketdata.services.backfill import run_backfill

from marketdata.storage.duckdb_store import Store
from tests.marketdata.fakes import INDICES, LAST, Market, ist, sources
logging.disable(logging.CRITICAL)
_T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
A, B = "2026-08-25", "2026-09-08"  # the rename of 1 September lies between
def cfg(start=A):
    c = load_config(env={}); c["quality"]["minStocksPerDay"] = 5; c["indices"] = list(INDICES); c["historyStart"] = start; return c
def store(name): return Store.open(Path(_T.name).resolve() / name, read_only=False)
def fill(st, a, b, now=LAST, src=None):
    m = Market(ist(now), stocks=8); return run_backfill(cfg(), a, b, src or sources(m), st, now=ist(now), env={})
def seen(st): return {"bars": st.bars(None, None, None).drop(columns="instrument_id").sort_values(["symbol", "date"]).values.tolist(), "stocks": sorted(st.instruments("equity").symbol), "links": st.links()[["old", "new", "date", "refused"]].values.tolist()}
def same(a, b): x, y = seen(a), seen(b); return [str(x[k]) == str(y[k]) for k in x] + [len(x["bars"]) > 50]
'''
F_ROWS = [
    Row("data", "Filled in two halves the store is the store filled at once", "s, t = store('one'), store('two'); fill(s, A, B); fill(t, A, '2026-08-31'); fill(t, '2026-09-01', B); r = same(s, t)", [True] * 4, "high"),
    Row("data", "Filled backwards, the later half first, it is the same store", "s, t = store('one'), store('two'); fill(s, A, B); fill(t, '2026-09-01', B); fill(t, A, B); r = same(s, t)", [True] * 4),
    Row("data", "Filled a second time nothing changes", "s = store('one'); fill(s, A, B); a = str(seen(s)); x = fill(s, A, B); r = [str(seen(s)) == a, x.status]", [True, "ok"], "high"),
    Row("chaos", "A source that fails in the middle leaves a hole that the next fill closes", "s, t = store('one'), store('two'); fill(s, A, B); m = Market(ist(LAST), stocks=8); q = sources(m)\ndef bad(method, *a):\n    from marketdata.errors import SourceError\n    if method in ('bars', 'history') and '2026-09-02' in a: raise SourceError('nse_files', 'down')\nfor x in q.values(): x.fail = bad\nx = fill(t, A, B, src=q); fill(t, A, B); r = [x.status != 'ok'] + same(s, t)", [True] * 5, "high"),
    Row("chaos", "A program stopped by hand in the middle goes on from there", "s, t = store('one'), store('two'); fill(s, A, B); m = Market(ist(LAST), stocks=8); q = sources(m)\ndef stop(method, *a):\n    if method == 'bars' and a[0] == '2026-09-02': raise KeyboardInterrupt\nq['nse_files'].fail = stop\ntry: fill(t, A, B, src=q); k = False\nexcept KeyboardInterrupt: k = True\nfill(t, A, B); r = [k] + same(s, t)", [True] * 5, "high"),
]

table("S6-MOM", 1, "the momentum strategy's orders", "strategy_sdk", MOM, M_ROWS)
table("S6-MAP", 1, "the owner's list of renames", "marketdata", MAP, A_ROWS)
table("S6-URL", 1, "secrets in addresses", "marketdata", URL, U_ROWS)
table("S6-CLK", 1, "when a run is due", "app", CLOCK, C_ROWS)
table("S6-NWS", 1, "what the press says", "news", PRESS, P_ROWS)
for _n, (_project, _row) in enumerate((
    _long("marketdata", "marketdata.providers.nse_site", "marketdata.providers.nse_bhav", "marketdata.providers.yahoo", "marketdata.providers.http", "marketdata.storage.lock"),
    _long("news", "news.core.judge"),
    _long("portfolio", "portfolio.core.instruments", "portfolio.adapters.angelone", "portfolio.files"),
    _long("risk", "risk.core.account", "risk.store.sqlite"),
    _long("strategy_sdk", "strategy_sdk.core.universes", "strategy_sdk.core.strategy", "strategy_sdk.loader", "strategy_sdk.store"),
    _long("app", "app.core.home", "app.fileio", "app.services.run"),
    _long("backtest", "backtest.config", "backtest.engine.report"),
), 1):
    table("S6-LNG", _n, "very long lines", _project, LONG, [_row])
table("S6-FIL", 1, "one store filled in different ways", "marketdata", FILL, F_ROWS)
