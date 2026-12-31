"""Calls that are not what they should be: odd questions to the market data API, bars a backtest cannot fill, and a strategy's wrong answers."""
# ruff: noqa: E501 - a row is one question and its answer

from tests.campaign.suite_002.ask import Raises, Row, table

STORE = '''
from datetime import datetime
from marketdata.api import MarketData, live_bucket_rules
md = MarketData.open()
S = "RELIANCE"
PIT = {"sizes": {"Top": 10}, "rankWindow": 60, "rankMinObs": 40}
'''
A_ROWS = [
    Row("data", "No stock asked is no stock answered, not every stock", "r = [len(md.bars([], '2026-06-01', '2026-06-30')), md.panel('close', [], '2026-06-01', '2026-06-30').shape[1], len(md.actions([]))]", [0, 0, 0], "high"),
    Row("data", "A stock asked twice comes once", "a, b = (len(md.bars(s, '2026-06-01', '2026-06-30')) for s in ([S], [S, S])); r = a > 0 and a == b", True, "high"),
    Row("data", "A first day after the last day gives no rows", "r = [len(md.bars(S, '2026-06-30', '2026-06-01')), len(md.panel('close', [S], '2026-06-30', '2026-06-01'))]", [0, 0]),
    Row("data", "A first day written the Indian way is refused by name", "r = len(md.bars(S, '01-06-2026', '2026-06-30'))", Raises("start"), "high"),
    Row("data", "A last day that does not exist is refused by name", "r = len(md.bars(S, '2026-06-01', '2026-06-31'))", Raises("end"), "high"),
    Row("data", "A day without dashes is refused for the index too", "r = len(md.index('NIFTY 50', '20260601', '20260630'))", Raises("start")),
    Row("architect", "A clock time in place of a day is refused", "r = md.as_of(datetime(2026, 6, 30)).cut", Raises("as_of")),
    Row("market", "A view never shows a day after its own, whatever last day is asked", "b = md.as_of('2026-06-30').bars(S, '2026-06-01', '2030-01-01'); r = [b.date.max() <= '2026-06-30', len(b) > 0]", [True, True], "high"),
    Row("market", "The same holds for the index and for corporate actions", "v = md.as_of('2020-06-30'); r = [v.index('NIFTY 50', '2020-06-01', '2030-01-01').date.max() <= '2020-06-30', v.actions(None, '2020-01-01', '2030-01-01').ex_date.max() <= '2020-06-30']", [True, True], "high"),
    Row("chaos", "A view before the first stored day is empty, not an error", "v = md.as_of('1990-01-01'); r = [len(v.bars(S)), len(v.actions([S])), sum(map(len, v.universe('live').values()))]", [0, 0, 0]),
    Row("data", "An index nobody has answers empty, as an unknown stock does", "r = [len(md.tri('NIFTY 5O')), len(md.index('NIFTY 5O'))]", [0, 0]),
    Row("data", "A stock's name does not read an index, nor an index's name a stock", "r = [len(md.index(S)), len(md.bars('NIFTY 50', '2026-06-01', '2026-06-30'))]", [0, 0]),
    Row("data", "An expiry that is no day is refused", "r = len(md.instruments('future', expiry='DEC2026'))", Raises("expiry")),
    Row("architect", "A frame the caller changed does not change the next answer", "a = md.bars(S, '2026-06-01', '2026-06-30'); k = a.close.tolist(); a.loc[:, 'close'] = 0.0; r = md.bars(S, '2026-06-01', '2026-06-30').close.tolist() == k and len(k) > 0", True, "high"),
    Row("architect", "Size rules the caller changed do not change the next answer", "a = live_bucket_rules(); a['capBuckets'][0]['topN'] = 0; r = live_bucket_rules()['capBuckets'][0]['topN'] > 0", True, "high"),
    Row("data", "A size group of no or fewer than no stocks is refused", "r = md.as_of('2026-06-30').universe('pit', {**PIT, 'sizes': {'Top': -5}})", Raises("sizes")),
    Row("data", "A ranking window of zero days is refused", "r = md.as_of('2026-06-30').universe('pit', {**PIT, 'rankWindow': 0})", Raises("window")),
    Row("data", "A window that needs more days than it holds is refused", "r = md.as_of('2026-06-30').universe('pit', {**PIT, 'rankWindow': 20, 'rankMinObs': 40})", Raises("rankMinObs")),
]

FILL = '''
import math
from backtest.engine.execution import CircuitLock, Models, SqrtSlippage, VolumeCap, execute
C = {"brokerage": {"flatInr": 0, "pct": 0.0, "minInr": 0}, "sttPct": 0.0, "nseTxnPct": 0.0, "ipftPct": 0.0, "sebiPct": 0.0, "stampBuyPct": 0.0,
     "gstPct": 0.0, "dpSellInr": 0, "dpGstPct": 0.0, "slippageBpsPerSide": {"LargeCap": 10, "SmallCap": 50}}
NAN = math.nan
def flat(p, volume=1e9): return {"Open": p, "High": p, "Low": p, "Close": p, "Volume": volume}
def bar(volume=1e9, **ch): return {"Open": 100.0, "High": 105.0, "Low": 95.0, "Close": 101.0, "Volume": volume} | ch
def go(side="BUY", qty=100, b=None, prev=100.0, adv=1e9, cash=1e9, held=0, bucket="LargeCap", costs=C, **models):
    """[shares filled, price, shares left for the next day, warning]"""
    f, left, warn = execute({"ticker": "AAA", "bucket": bucket, "side": side, "qty": qty}, b or bar(), prev, adv, cash, held, Models(costs, **models))
    return [f and f["qty"], f and f["price"], left, warn]
def lock(own=None): return {"circuit": CircuitLock({"LargeCap": 20, "SmallCap": 20}, lambda t: own)}
def cap(pct): return {"volume_cap": VolumeCap({"LargeCap": pct})}
'''
F_ROWS = [
    Row("market", "A buy pays the open and ten basis points", "r = go()", [100, 100.1, 0, None], "high"),
    Row("market", "A sale gets the open less ten basis points", "r = go('SELL', held=100)", [100, 99.9, 0, None], "high"),
    Row("market", "One percent of 5,000 shares fills 50, the rest waits a day", "r = go(b=bar(5000), **cap(0.01))", [50, 100.1, 50, None], "high"),
    Row("chaos", "A day without a volume fills nothing and the whole order waits", "r = [go(b=bar(v), **cap(0.01)) for v in (NAN, None, 0)]", [[None, None, 100, None]] * 3, "high"),
    Row("chaos", "A volume below zero fills nothing", "r = go(b=bar(-5000), **cap(0.01))", [None, None, 100, None]),
    Row("market", "A size group without a volume limit fills whole", "r = go(b=bar(10), bucket='SmallCap', **cap(0.01))", [100, 100.5, 0, None]),
    Row("market", "Locked at the upper limit nobody sells to you, but you can sell", "r = [go(b=flat(120.0), **lock()), go('SELL', b=flat(120.0), held=100, **lock())]", [[None, None, 100, "CIRCUIT_LOCK:AAA"], [100, 119.88, 0, None]], "high"),
    Row("market", "Locked at the lower limit nobody buys from you, but you can buy", "r = [go('SELL', b=flat(80.0), held=100, **lock()), go(b=flat(80.0), **lock())]", [[None, None, 100, "CIRCUIT_LOCK:AAA"], [100, 80.08, 0, None]], "high"),
    Row("market", "A limit rounded to the tick is still the limit", "r = go(b=flat(121.60), prev=101.37, **lock())[3]", "CIRCUIT_LOCK:AAA", "high"),
    Row("market", "One price all day, far from the limit, is no lock", "r = go(b=flat(110.0), **lock())", [100, 110.11, 0, None]),
    Row("market", "A stock's own 5% band counts before its group's 20%", "r = go(b=flat(105.0), **lock(5.0))[3]", "CIRCUIT_LOCK:AAA", "high"),
    Row("chaos", "An unreadable band of its own leaves the group's", "r = go(b=flat(120.0), **lock(NAN))[3]", "CIRCUIT_LOCK:AAA"),
    Row("chaos", "Without a close of the day before there is no lock to see", "r = [go(b=flat(120.0), prev=p, **lock())[3] for p in (None, NAN, 0.0)]", [None] * 3),
    Row("market", "A locked sale waits with the shares held, not with those ordered", "r = go('SELL', qty=500, b=flat(80.0), held=100, **lock())[2]", 100, "high"),
    Row("chaos", "An open that is missing, zero, negative or endless fills nothing and says so", "r = [go(b=bar(Open=o)) for o in (None, NAN, 0.0, -5.0, math.inf)]", [[None, None, 0, "SHADOW_NO_OPEN:AAA"]] * 5, "high"),
    Row("economist", "A buy shrinks to the cash there is", "r = go(cash=5000.0)", [49, 100.1, 0, "SHADOW_SHORTFALL:AAA"], "high"),
    Row("economist", "A buy with no cash, or less than none, buys nothing", "r = [go(cash=c)[0] for c in (0.0, -1000.0)]", [None, None], "high"),
    Row("economist", "An order of 1% of a day's trade pays its fixed cost and a tenth of the impact rate", "r = SqrtSlippage(C, {'LargeCap': 100}).bps('LargeCap', 1e6, 1e8)", 0.002, "high"),
    Row("chaos", "Without a known day's trade only the fixed cost is paid", "r = [SqrtSlippage(C, {'LargeCap': 100}).bps('LargeCap', 1e6, a) for a in (0, -1, NAN, None)]", [0.001] * 4),
    Row("market", "Nothing held, nothing sold, nothing left over", "r = go('SELL', held=0)", [None, None, 0, None]),
]

TOOLS = '''
import numpy as np, pandas as pd
from strategy_sdk.core import pipeline, ranking as rk
from strategy_sdk.core.params import Param
from strategy_sdk.core.types import Exit, NoTradeBand, Order, RankRow, RunPlan, Target, Targets, Universe
NAN = float("nan")
U = Universe({"AAA": "LargeCap", "BBB": "LargeCap", "CCC": "SmallCap"})
def top(scores, n=1, **kw): return [[x.ticker, x.rank, x.status] for x in rk.top_n(pd.Series(scores), U, n, **kw).rows]
def ranked(n=2): return rk.top_n(pd.Series({"AAA": 3.0, "BBB": 2.0, "CCC": 1.0}), U, n)
def checked(weight): pipeline._check_targets(pipeline.Checks(), pipeline.Trail(), Targets((Target("AAA", "LargeCap", weight=weight),)))
def weights(t): return {x.ticker: round(x.weight, 9) for x in t.items}
'''
T_ROWS = [
    Row("chaos", "A stock whose score is not a number stops the ranking", "r = top({'AAA': 1.0, 'BBB': NAN})", Raises("BBB"), "high"),
    Row("chaos", "A score without end stops the ranking", "r = top({'AAA': float('inf')})", Raises("AAA"), "high"),
    Row("architect", "A scored stock outside the day's universe stops the ranking", "r = top({'AAA': 1.0, 'ZZZ': 2.0})", Raises("ZZZ"), "high"),
    Row("data", "A stock scored twice stops the ranking", "r = rk.top_n(pd.Series([1.0, 2.0], index=['AAA', 'AAA']), U, 1)", Raises("repeat")),
    Row("market", "Two equal scores are ranked by name, the same every day", "r = top({'BBB': 1.0, 'AAA': 1.0})", [["AAA", 1, "new"], ["BBB", 2, "out"]], "high"),
    Row("market", "A group without a number of places holds none", "r = top({'AAA': 1.0, 'CCC': 1.0}, {'LargeCap': 1})", [["AAA", 1, "new"], ["CCC", 1, "out"]]),
    Row("architect", "A reserve smaller than the places is refused", "r = top({'AAA': 1.0}, 3, keep_rank=2)", Raises("keep_rank")),
    Row("architect", "Half a place, or fewer than none, is refused", "r = [type(e).__name__ for n in (1.5, -1, True) for e in [None] if not top({'AAA': 1.0}, n)]", Raises("whole number")),
    Row("chaos", "A day with no score gives no pick and no weight", "x = rk.top_n(pd.Series(dtype=float), U, 2); r = [len(x.rows), len(rk.equal_weight(x).items)]", [0, 0]),
    Row("economist", "Weights that add up to more than all the money are refused", "r = rk.equal_weight(ranked(), 1.2)", Raises("total"), "high"),
    Row("economist", "Group shares that add up to more than all the money are refused", "r = rk.group_weights(ranked(), {'LargeCap': 0.7, 'SmallCap': 0.4})", Raises("add up"), "high"),
    Row("economist", "A pick in a group without a share is refused, not dropped", "r = rk.group_weights(ranked(), {'LargeCap': 0.7})", Raises("SmallCap"), "high"),
    Row("economist", "A group without a pick leaves its share in cash, or gives it to the others", "x = rk.top_n(pd.Series({'AAA': 1.0}), U, 1); s = {'LargeCap': 0.6, 'SmallCap': 0.2}; r = [weights(rk.group_weights(x, s, unused=u)) for u in ('cash', 'spread')]", [{"AAA": 0.6}, {"AAA": 0.8}], "high"),
    Row("chaos", "A share that is not a number is refused", "r = rk.group_weights(ranked(), {'LargeCap': NAN, 'SmallCap': 0.2})", Raises("shares"), "high"),
    Row("chaos", "A target weight that is not a number is refused", "r = checked(NAN)", Raises("BAD_TARGET", "Exception"), "high"),
    Row("chaos", "A target weight below zero is refused", "r = checked(-0.1)", Raises("BAD_TARGET", "Exception"), "high"),
    Row("architect", "A target with a weight and a number of shares is refused", "r = Target('AAA', 'LargeCap', weight=0.1, shares=5)", Raises("not both")),
    Row("architect", "Two targets for one stock are refused", "t = Target('AAA', 'LargeCap', weight=0.1); r = Targets((t, t))", Raises("more than once"), "high"),
    Row("chaos", "A quiet band that is no number is refused, not silently switched off", "r = NoTradeBand(relative=0.2, floor_pct=NAN).floor_pct", Raises("NoTradeBand")),
    Row("market", "An order for half a share, for none, or to HOLD is refused", "r = []\nfor side, q in (('BUY', 2.5), ('BUY', 0), ('HOLD', 5), ('buy', 5)):\n    try: Order('AAA', 'LargeCap', side, q, 'x'); r.append('taken')\n    except ValueError: r.append('refused')", ["refused"] * 4, "high"),
    Row("market", "A sale of no shares is refused, a sale of all is not", "r = Exit('STOP').qty is None and Exit('STOP', 0)", Raises("qty")),
    Row("market", "A day that does not run cannot rebalance", "r = RunPlan(False, True, None)", Raises("cannot rebalance")),
    Row("market", "A day that runs must say when its orders execute", "r = RunPlan(True, False, None)", Raises("execute_on"), "high"),
    Row("data", "A stock both in the universe and left out of it is refused", "r = Universe({'AAA': 'LargeCap'}, {'AAA': 'NOT_MEMBER'})", Raises("AAA")),
    Row("data", "A setting whose default breaks its own limits is refused", "r = Param.int(5, 10, default=20)", Raises("outside", "SettingsInvalid")),
    Row("data", "True is no number and 1 is no yes", "r = []\nfor p, v in ((Param.int(0, 5, default=1), True), (Param.float(0.0, 5.0, default=1.0), True), (Param.bool(default=False), 1), (Param.choice([1, 2], default=1), True)):\n    try: p.check('x', v); r.append('taken')\n    except Exception as e: r.append(type(e).__name__)", ["SettingsInvalid"] * 4),
    Row("data", "A decimal setting that is not a number is refused", "r = Param.float(0.0, 5.0, default=1.0).check('x', NAN)", Raises("finite", "SettingsInvalid"), "high"),
]

table("S4-ASK", 1, "market data API", "marketdata", STORE, A_ROWS)
table("S4-FLL", 1, "backtest fills", "backtest", FILL, F_ROWS)
table("S4-SDK", 1, "strategy tools", "strategy_sdk", TOOLS, T_ROWS)
