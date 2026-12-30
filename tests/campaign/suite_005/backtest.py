"""The backtest engine's parts asked alone: its days, its order queue, its locked holdout, its price feed and its trade report."""
# ruff: noqa: E501 - a row is one question and its answer

from tests.campaign.suite_002.ask import Raises, Row, table

BASE = '''
import json, math, tempfile
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace as NS
import numpy as np, pandas as pd
from backtest.engine.feed import Feed
from backtest.pit import PitData
def bars(t, days, close=100.0, volume=1000):
    c = pd.Series(close if isinstance(close, list) else [close] * len(days), dtype=float)
    return pd.DataFrame({"Ticker": t, "Date": days, "Open": c - 1, "High": c + 1, "Low": c - 2, "Close": c, "AdjClose": c, "Volume": volume})
def week(first, n):
    out, d = [], date.fromisoformat(first)
    while len(out) < n:
        if d.weekday() < 5: out.append(d.isoformat())
        d += timedelta(days=1)
    return out
DAYS = week("2026-03-02", 15)  # Monday 2 March to Friday 20 March
def feed(bench=None, traded=None, **stocks):
    stocks = stocks or {"AAA": bars("AAA", DAYS)}
    return Feed(PitData(stocks, bench if bench is not None else bars("^NSEI", DAYS, [10000.0 + i for i in range(15)]), {"LargeCap": sorted(stocks)}, traded))
'''
CLOCK = BASE + '''
from backtest.engine.clock import sessions
from marketdata.api import Calendar
def cal(**d): return Calendar({f"2026-03-{k[1:]}": v for k, v in d.items()})
def without(*days): return feed(bars("^NSEI", [d for d in DAYS if d[-2:] not in days], [10000.0 + i for i, d in enumerate(DAYS) if d[-2:] not in days]))
def run(f, start="2026-03-02", end=None, c=None): return [d[-2:] for d in sessions(c or cal(), f, start, end)]
'''
K_ROWS = [
    Row("market", "A run that starts on a Sunday begins on Monday", "r = run(feed(), '2026-03-08', '2026-03-10')", ["09", "10"]),
    Row("market", "Both the first and the last day are in the run", "r = run(feed(), '2026-03-03', '2026-03-05')", ["03", "04", "05"], "high"),
    Row("data", "A run asked past the data ends with the data", "r = run(feed(), '2026-03-19', '2027-01-01')", ["19", "20"], "high"),
    Row("data", "A run wholly before or after the data has no day", "r = [run(feed(), '2026-01-01', '2026-02-01'), run(feed(), '2026-05-01'), run(feed(), '2026-03-10', '2026-03-05')]", [[], [], []]),
    Row("market", "A holiday is no session although the index has a row for it", "r = run(feed(), '2026-03-09', '2026-03-12', cal(d10='holiday'))", ["09", "11", "12"], "high"),
    Row("market", "A special Saturday is a session", "r = run(feed(bars('^NSEI', sorted([*DAYS, '2026-03-07']))), '2026-03-06', '2026-03-09', cal(d07='special'))", ["06", "07", "09"], "high"),
    Row("data", "A day the index misses is a session at the close before it, and remembered", "f = without('10'); r = [run(f, '2026-03-09', '2026-03-11'), f.bench_close('2026-03-10'), sorted(f.carried)]", [["09", "10", "11"], 10005.0, ["2026-03-10"]], "high"),
    Row("data", "Five missing index days in a row are carried, six stop the run by name", "a = len(run(without('09', '10', '11', '12', '13')))\ntry:\n    run(without('09', '10', '11', '12', '13', '16')); b = 'ran'\nexcept ValueError as e:\n    b = ['2026-03-09 to 2026-03-16' in str(e), '6 consecutive' in str(e)]\nr = [a, b]", [15, [True, True]], "high"),
    Row("data", "A long gap that ended before the run does not stop it", "r = run(without('03', '04', '05', '06', '09', '10'), '2026-03-18')", ["18", "19", "20"]),
    Row("economist", "The index history a day sees does not depend on where the run starts", "a, b = without('05', '12'), without('05', '12'); run(a, '2026-03-02'); run(b, '2026-03-16'); d = '2026-03-17'; r = a.at(d).index_closes().equals(b.at(d).index_closes())", True, "high"),
    Row("data", "A gap after the run's end is left as it is", "f = without('05', '12'); run(f, end='2026-03-09'); r = sorted(f.carried)", ["2026-03-05"]),
    Row("support", "A first day that is no ISO date is refused, not compared as text", "r = []\nfor d in ('02-03-2026', '20260302', '2026-3-2', '2026-02-30', ''):\n    try: r.append(len(run(feed(), d)))\n    except ValueError: r.append('no')", ["no"] * 5, "high"),
]

BROKER = BASE + '''
from backtest.engine.broker import Broker
from backtest.engine.execution import CircuitLock, Models, VolumeCap
from backtest.engine.orders import Order
from portfolio.sim import SimLedger
FREE = {"brokerage": {"flatInr": 0, "pct": 0.0, "minInr": 0}, "sttPct": 0.0, "nseTxnPct": 0.0, "ipftPct": 0.0, "sebiPct": 0.0, "stampBuyPct": 0.0,
        "gstPct": 0.0, "dpSellInr": 0, "dpGstPct": 0.0, "slippageBpsPerSide": {"LargeCap": 0}}
class Market:
    """Opens at 100 on every day but those in `closed`; `volume` shares a day; `flat` maps a day to its one price."""
    def __init__(self, closed=(), volume=500, flat={}): self.closed, self.volume, self.flat = closed, volume, flat
    def open(self, t, day): return None if day[-2:] in self.closed else self.flat.get(day[-2:], 100.0)
    def bar(self, t, day):
        p = self.open(t, day)
        if p is None: return None
        w = 0 if day[-2:] in self.flat else 5
        return {"Open": p, "High": p + w, "Low": p - w, "Close": p, "Volume": self.volume}
    def prev_close(self, t, day): return 100.0
    def adv_value(self, t, day, n=20): return 1e9
def O(q=10, side="BUY", t="AAA"): return Order(t, "LargeCap", side, q, "test")
def D(n): return f"2026-01-{n:02d}"
class Run:
    def __init__(self, life=5, cash=100000.0, market=None, cap=None, lock=None, hold=0, t="AAA"):
        m = Models(FREE, volume_cap=VolumeCap({"LargeCap": cap}) if cap else None, circuit=CircuitLock({"LargeCap": 20}, lambda t: None) if lock else None)
        self.b, self.l, self.m, self.w = Broker(life, m), SimLedger(cash, True), market or Market(), []
        if hold:
            self.l.apply({"ticker": t, "bucket": "LargeCap", "side": "BUY", "qty": hold, "price": 100.0, "charges": 0.0, "cash_delta": 0.0, "date": D(1)}, "start"); self.l.close_session()
    def send(self, asof, due, *orders): self.b.submit(D(asof), D(due), list(orders)); return self
    def day(self, n, t="AAA"): self.w += self.b.fill(D(n), self.m, self.l); self.l.close_session(); return self.l.held(t)
    def queue(self): return [[o.side, o.qty] for o in self.b.open_orders()]
'''
B_ROWS = [
    Row("market", "An order fills on its own day, not on the signal's or before", "x = Run().send(2, 7, O()); r = [x.day(n) for n in (2, 5, 6, 7)]", [0, 0, 0, 10], "high"),
    Row("market", "An order waits five days for an open and is gone on the sixth", "r = []\nfor back in (7, 8):\n    x = Run(market=Market(closed=['05', '06'] + ['07'] * (back == 8))).send(2, 5, O()); [x.day(n) for n in (5, 6, 7, 8)]; r.append([x.l.held('AAA'), x.queue()])", [[10, []], [0, []]], "high"),
    Row("data", "Each day without an open warns once", "x = Run(market=Market(closed=['05', '06'])).send(2, 5, O()); [x.day(n) for n in (5, 6, 7)]; r = [x.w, x.l.held('AAA')]", [["SHADOW_NO_OPEN:AAA"] * 2, 10]),
    Row("market", "A buy cut to the cash there is, is done; the rest is not bought later", "x = Run(cash=550.0).send(2, 5, O()); r = [x.day(5), x.queue(), x.w]", [5, [], ["SHADOW_SHORTFALL:AAA"]], "high"),
    Row("market", "A sale pays for the buy after it on the same open", "x = Run(cash=0.0, hold=10, t='BBB').send(2, 5, O(10, 'SELL', 'BBB'), O(10)); r = [x.day(5), x.l.held('BBB'), x.l.cash]", [10, 0, 0.0], "high"),
    Row("market", "A sale bigger than the holding sells the holding", "x = Run(hold=10).send(2, 5, O(15, 'SELL')); r = [x.day(5), x.l.cash]", [0, 101000.0], "high"),
    Row("architect", "Two buys of one stock on one day fill once", "x = Run().send(2, 5, O(10), O(10)); r = [x.day(5), x.queue()]", [10, []]),
    Row("architect", "The older signal's order comes first when the cash is for one", "x = Run(cash=1000.0, market=Market(closed=['05'])).send(2, 5, O(10, t='OLD')).send(5, 6, O(10, t='NEW')); x.day(5); x.day(6); r = [x.l.held('OLD'), x.l.held('NEW')]", [10, 0]),
    Row("architect", "A stop sent again each day sells once", "x = Run(hold=10).send(2, 5, O(10, 'SELL')); a = x.day(5); x.send(5, 6, O(10, 'SELL')); r = [a, x.day(6), len([f for f in x.l.fills if f['side'] == 'SELL'])]", [0, 0, 1], "high"),
    Row("market", "One percent of 500 shares a day fills twelve in three days", "x = Run(cap=0.01).send(2, 5, O(12)); r = [[x.day(n) for n in (5, 6, 7)], x.w, x.queue()]", [[5, 10, 12], ["VOLUME_CAP:AAA"] * 2, []], "high"),
    Row("market", "What the volume held back ends with its order's own days", "x = Run(life=5, cap=0.01).send(2, 5, O(100)); r = [[x.day(n) for n in (5, 6, 7, 8)], x.queue()]", [[5, 10, 15, 15], []], "high"),
    Row("architect", "A new order takes the place of the rest of the old one", "x = Run(cap=0.01).send(2, 5, O(12)); x.day(5); a = x.queue(); x.send(5, 6, O(3)); r = [a, x.queue(), x.day(6)]", [[["BUY", 7]], [["BUY", 3]], 8], "high"),
    Row("architect", "The rest of a buy stays when the new order is a sale", "x = Run(cap=0.01).send(2, 5, O(12)); x.day(5); x.send(5, 6, O(3, 'SELL')); r = x.queue()", [["BUY", 7], ["SELL", 3]]),
    Row("architect", "The rest of a sale is dropped once nothing is held", "x = Run(cap=0.01, hold=8).send(2, 5, O(8, 'SELL')); x.day(5); x.l.apply({'ticker': 'AAA', 'bucket': 'LargeCap', 'side': 'SELL', 'qty': 3, 'price': 100.0, 'charges': 0.0, 'cash_delta': 300.0, 'date': D(5)}, 'other'); x.l.close_session(); a = x.queue(); r = [a, x.day(6), x.queue()]", [[["SELL", 3]], 0, []]),
    Row("market", "Locked at the upper limit a buy waits a day and says why", "x = Run(lock=True, market=Market(flat={'05': 120.0})).send(2, 5, O()); a = x.day(5); r = [a, x.queue(), x.w, x.day(6)]", [0, [["BUY", 10]], ["CIRCUIT_LOCK:AAA"], 10], "high"),
    Row("market", "Locked at the lower limit a sale waits with what is held", "x = Run(lock=True, hold=10, market=Market(flat={'05': 80.0})).send(2, 5, O(10, 'SELL')); r = [x.day(5), x.queue(), x.day(6)]", [10, [["SELL", 10]], 0], "high"),
    Row("architect", "An order the review cut keeps its own days", "from dataclasses import replace\nx = Run(market=Market(closed=['05', '06', '07'])).send(2, 5, O(10)); x.day(5); p = x.b.pending(); x.b.requeue([replace(p[0], order=O(4))]); a = x.queue(); [x.day(n) for n in (6, 7)]; r = [a, x.day(8), x.queue()]", [[["BUY", 4]], 0, []]),
    Row("architect", "Changing the list of waiting orders one was given changes nothing", "x = Run().send(2, 5, O()); x.b.pending().clear(); r = x.day(5)", 10, "low"),
    Row("chaos", "A day with no orders and no market is quiet", "x = Run(market=Market(closed=['05'])); r = [x.day(5), x.w, x.queue(), x.l.cash]", [0, [], [], 100000.0], "low"),
]

HOLD = '''
import json, tempfile
from datetime import date
from pathlib import Path
from backtest.engine.holdout import Holdout, HoldoutError, holdout_of
_T = tempfile.TemporaryDirectory(); F = Path(_T.name) / "holdout.json"; H = Holdout(F)
def put(text): F.write_text(text if isinstance(text, str) else json.dumps(text), encoding="utf-8")
def opened(s="m.a", why=None, day="2026-12-30"): return H.record(s, "1", "abc", {"passed": True}, why, date.fromisoformat(day))
def no(f):
    try: return f()
    except HoldoutError: return "refused"
'''
L_ROWS = [
    Row("economist", "The holdout is the last 730 days of the data, a leap day counted", "r = [H.peek_start(d)[0] for d in ('2026-12-10', '2025-01-31')]", ["2024-12-10", "2023-02-01"], "high"),
    Row("security", "Asking where the holdout starts writes nothing", "r = [H.peek_start('2026-12-10'), F.exists()]", [["2024-12-10", False], False], "high"),
    Row("security", "Once pinned, the start stays when the data grows", "a = H.start('2026-12-10'); r = [a, H.start('2027-06-30'), H.peek_start('2027-06-30')]", ["2024-12-10", "2024-12-10", ["2024-12-10", True]], "high"),
    Row("security", "The first opening needs no reason, the second does", "r = [no(opened), no(opened), no(lambda: opened(why='  ')), no(lambda: opened(why='data fixed')), H.openings('m.a')]", [1, "refused", "refused", 2, 2], "high"),
    Row("architect", "Another strategy's opening is its own first one", "opened(); r = [no(lambda: opened('m.b')), H.openings('m.a'), H.openings('m.b'), H.openings('m.c')]", [1, 1, 1, 0]),
    Row("security", "Asking whether an opening is allowed does not count as one", "r = [H.check_open('m.a', None), H.check_open('m.a', None), H.openings('m.a'), F.exists()]", [1, 1, 0, False], "high"),
    Row("security", "An opening keeps the pinned start and the openings before it", "put({'start': '2024-12-11', 'strategies': {'m.z': [{'date': '2026-01-01', 'version': '1', 'configHash': 'x', 'reason': None, 'result': None}]}}); opened(); d = json.loads(F.read_text()); r = [d['start'], sorted(d['strategies']), d['strategies']['m.z'][0]['configHash']]", ["2024-12-11", ["m.a", "m.z"], "x"], "high"),
    Row("chaos", "A spoiled holdout file is refused by name and left as it is", "put('{\"start\": \"2024-12-11\"')\ntry:\n    H.start('2026-12-10'); a = 'read'\nexcept ValueError as e:\n    a = 'holdout.json' in str(e)\nr = [a, F.read_text()]", [True, '{"start": "2024-12-11"'], "high"),
    Row("security", "A start named twice in the file is refused, not read from the last", "put('{\"start\": \"2024-12-11\", \"start\": \"2026-01-01\"}'); r = H.peek_start('2026-12-10')", Raises("start"), "high"),
    Row("security", "A start typed day first is refused: as text it is before every day", "put({'start': '11-12-2024', 'strategies': {}}); r = H.peek_start('2026-12-10')", Raises("start"), "high"),
    Row("security", "A start that is an empty text is refused, not taken as a holdout that begins before all data", "put({'start': '', 'strategies': {}}); r = H.peek_start('2026-12-10')", Raises("start")),
    Row("security", "A holdout file outside the repository is refused", "r = holdout_of({'evaluation': {'holdoutFile': '../elsewhere/holdout.json', 'holdoutDays': 730}})", Raises("outside"), "high"),
]

FEED = BASE + '''
from backtest.dividends import Dividends
F = feed(AAA=bars("AAA", DAYS, [100.0 + i for i in range(15)]), GAP=bars("GAP", [DAYS[0], DAYS[1], DAYS[9]], [50.0, 51.0, 60.0]))
'''
F_ROWS = [
    Row("market", "On a day the strategy sees that day's close and nothing later", "a, v = F.at('2026-03-04').panels(); r = [len(a), str(a.index[-1].date()), a.AAA.iloc[-1], len(v)]", [3, "2026-03-04", 102.0, 3], "high"),
    Row("market", "The index it sees ends that day too", "s = F.at('2026-03-04').index_closes(); r = [len(s), float(s.iloc[-1])]", [3, 10002.0], "high"),
    Row("market", "On a Sunday it sees up to Friday", "r = [len(F.at('2026-03-08').panels()[0]), F.at('2026-03-08').bench_close()]", [5, None]),
    Row("data", "A stock that did not trade that day has no open, no bar, and is not filled from the day before", "r = [F.open('GAP', '2026-03-04'), F.bar('GAP', '2026-03-04'), F.has_row('GAP', '2026-03-04'), F.open('GAP', '2026-03-03')]", [None, None, False, 50.0], "high"),
    Row("data", "After a suspension the close before is the last one it had", "r = [F.prev_close('GAP', '2026-03-13'), F.prev_close('AAA', '2026-03-13'), F.prev_close('GAP', '2026-03-02')]", [51.0, 108.0, None], "high"),
    Row("market", "The usual traded value at the open leaves that day out", "r = [F.adv_value('AAA', '2026-03-04'), F.adv_value('AAA', '2026-03-04', 1)]", [100500.0, 101000.0], "high"),
    Row("chaos", "Before a stock's first day it has no usual traded value", "r = [F.adv_value('AAA', '2026-03-02'), F.adv_value('NONE', '2026-03-04')]", ["nan", "nan"]),
    Row("data", "A day without a volume is left out of the usual traded value, not counted as none", "f = feed(AAA=bars('AAA', DAYS, 100.0, pd.array([1000, None, 3000] + [1000] * 12, dtype='Int64'))); r = f.adv_value('AAA', '2026-03-05')", 200000.0),
    Row("market", "Before a demerger the rupees traded are those of the day, not of the lowered price", "f = feed(traded={'AAA': np.array([250000.0] * 15)}); r = f.adv_value('AAA', '2026-03-10')", 250000.0, "high"),
    Row("chaos", "A stock nobody has gives no price and no row", "r = [F.open('NONE', DAYS[0]), F.bar('NONE', DAYS[0]), F.prev_close('NONE', DAYS[0]), F.has_row('NONE', DAYS[0]), F.last_date('NONE')]", [None, None, None, False, None]),
    Row("economist", "A dividend on the holdout's first day is not in a locked run", "d = Dividends(pd.DataFrame({'Ticker': ['A', 'B', 'C'], 'ExDate': ['2024-12-10', '2024-12-11', '2025-01-01'], 'Amount': [1, 2, 3]})); d.cut('2024-12-11'); r = dict(d.by_date)", {"2024-12-10": [["A", 1.0]]}, "high"),
    Row("economist", "Two dividends of one stock on one day both count", "d = Dividends(pd.DataFrame({'Ticker': ['A', 'A'], 'ExDate': ['2024-12-10'] * 2, 'Amount': [1.5, 2]})); r = sum(a for _, a in d.by_date['2024-12-10'])", 3.5, "high"),
    Row("architect", "The data's fingerprint changes with one paisa and with nothing else", "h = lambda c: feed(AAA=bars('AAA', DAYS, c)).data_hash(); r = [h(100.0) == h(100.0), h(100.0) == h([100.0] * 14 + [100.01])]", [True, False], "high"),
    Row("support", "A stock of the universe without prices is named", "p = PitData({'AAA': bars('AAA', DAYS)}, bars('^NSEI', DAYS), {'LargeCap': ['AAA', 'ZZZ'], 'SmallCap': ['YYY']}); r = p.missing()", ["YYY", "ZZZ"]),
    Row("chaos", "An index close cannot be carried to a day before the first one", "r = F.carry_bench(['2026-02-27'])", Raises("2026-02-27")),
]

REPORT = BASE + '''
from backtest import diagnose as dg
C = {"slippageBpsPerSide": {"LargeCap": 10}}
def f(day, side, qty, price, charges=0.0, t="AAA"): return dict(trade_date=f"2026-03-{day}", ticker=t, bucket="LargeCap", side=side, qty=qty, price=price, charges=charges)
def result(*fills, why=None, nav=None, dividends=()):
    n = pd.DataFrame({"date": DAYS, "nav": nav or [100000.0] * 15, "positions_value": [50000.0] * 15, "active_regime": ["bull"] * 5 + ["bear"] * 10,
                      "rung": [0] * 15, "bench_close": [100.0 + i for i in range(15)]})
    return NS(fills=pd.DataFrame(list(fills)), reasons=why or ["ENTRY" if x["side"] == "BUY" else "STOP" for x in fills], nav=n, dividends=list(dividends))
DATA = feed(AAA=bars("AAA", DAYS, [100.0 + i for i in range(15)])).data
def rows(x, *cols): return [[r[c] for c in cols] for r in dg.trades(x, DATA, C).to_dict("records")]
TRIP = [f("03", "BUY", 10, 100.0, 5.0), f("10", "SELL", 10, 110.0, 7.0)]
'''
R_ROWS = [
    Row("economist", "A round trip's profit before and after charges, its days and its reasons", "r = rows(result(*TRIP), 'gross', 'charges', 'net', 'sessions', 'buyReason', 'exitReason', 'entryRegime')", [[100.0, 12.0, 88.0, 5, "ENTRY", "STOP", "bull"]], "high"),
    Row("economist", "One sale over two buys is two rows, the oldest buy first", "r = rows(result(f('03', 'BUY', 10, 100.0), f('04', 'BUY', 10, 105.0), f('10', 'SELL', 15, 110.0)), 'qty', 'buyPrice', 'net', 'exitReason')", [[10, 100.0, 100.0, "STOP"], [5, 105.0, 25.0, "STOP"], [5, 105.0, 45.0, "OPEN"]], "high"),
    Row("economist", "A holding still open is worth its last close less the buy's charges", "r = rows(result(TRIP[0]), 'sellDate', 'sellPrice', 'net', 'exitReason')", [["2026-03-20", 114.0, 135.0, "OPEN"]], "high"),
    Row("economist", "The slippage inside both prices is taken out at ten basis points", "r = rows(result(f('03', 'BUY', 10, 100.1), f('10', 'SELL', 10, 99.9)), 'slip')", [[2.0]]),
    Row("support", "A list of reasons shorter than the fills is refused", "r = rows(result(*TRIP, why=['ENTRY']), 'net')", Raises("reasons")),
    Row("economist", "Lots and dividends explain the whole change of value", "x = result(*TRIP, nav=[100000.0] * 14 + [100108.0], dividends=[{'amountInr': 20.0}]); r = dg.reconcile(x, dg.trades(x, DATA, C), 100000.0)", {"navChange": 108.0, "lotsNet": 88.0, "dividends": 20.0, "unexplained": 0.0}, "high"),
    Row("chaos", "A run without a trade reports that, it does not fail", "x = result(); r = [dg.report(x, DATA, C, 100000.0)[1], len(dg.trades(x, DATA, C))]", ["no trades", 0]),
    Row("economist", "The first 21 days after a stop are left empty when the data ends before", "r = rows(result(*TRIP), 'after21', 'after63')", [["nan", "nan"]]),
    Row("economist", "Each regime's days and the index's return in them", "s = dg.by_state(result(*TRIP)).set_index('state'); r = [[int(s.days[k]), float(s.invested[k]), float(s['index'][k])] for k in ('active_regime=bull', 'active_regime=bear')]", [[5, 0.5, 0.04], [10, 0.5, 0.0962]], "high"),
    Row("economist", "A sale that finishes in the first week is in the under-a-week group", "r = [str(x) for x in dg.trades(result(f('03', 'BUY', 1, 100.0), f('09', 'SELL', 1, 100.0)), DATA, C).holdBand]", ["<1w"], "low"),
]

for _prefix, _prelude, _rows in (("S5-CLK", CLOCK, K_ROWS), ("S5-BRK", BROKER, B_ROWS), ("S5-HLD", HOLD, L_ROWS), ("S5-FED", FEED, F_ROWS),
                                 ("S5-RPT", REPORT, R_ROWS)):
    table(_prefix, 1, "backtest", "backtest", _prelude, _rows)
