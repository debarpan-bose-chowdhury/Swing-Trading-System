"""One strategy's day from schedule to orders, and the drawdown rule day by day, each against an answer worked out by hand."""
# ruff: noqa: E501 - a row is one question and its answer

from tests.campaign.suite_002.ask import Raises, Row, table

DAYPART = '''
import json
from datetime import date, timedelta
from types import SimpleNamespace as NS
import pandas as pd
from strategy_sdk import Exit, ExitPlan, NoTradeBand, Ranked, RankRow, RunPlan, Strategy, Target, Targets, Universe, run_session
from strategy_sdk.core.context import SessionContext
from strategy_sdk.core.errors import StrategyCheckFailed
DAY, NEXT = "2026-02-02", "2026-02-03"  # a Monday and its Tuesday
CLOSE = {"AAA": 100.0, "BBB": 50.0, "CCC": 200.0}
ASKED = []
class Cal:
    def is_trading_day(self, d): return date.fromisoformat(str(d)).weekday() < 5
    def sessions_between(self, after, through):
        d, out = date.fromisoformat(after) + timedelta(days=1), []
        while d.isoformat() <= through:
            if d.weekday() < 5: out.append(d.isoformat())
            d += timedelta(days=1)
        return out
class Mkt:
    def __init__(self, last=DAY, first=None): self.last, self.first = last, first
    def panel(self, field, tickers, start, end): return pd.DataFrame({t: [CLOSE.get(t)] for t in tickers}, index=[self.last], dtype=float)
    def symbols(self): return CLOSE
    def first_day(self): return self.first
class S(Strategy):
    name, version, params, warmup_days = "asked", "1.0.0", {}, 1
    a = {}
    def _say(self, section, ctx, default):
        ASKED.append(section)
        v = self.a.get(section, default)
        return v(ctx) if callable(v) else v
    def schedule(self, ctx): return self._say("schedule", ctx, RunPlan(True, True, NEXT))
    def universe(self, ctx): return self._say("universe", ctx, Universe({t: "All" for t in CLOSE}))
    def score(self, ctx, universe): return self._say("score", ctx, pd.Series({t: 1.0 for t in universe.members}))
    def rank(self, ctx, scores, universe): return self._say("rank", ctx, Ranked([RankRow(t, "All", 1.0, i, "new") for i, t in enumerate(scores.index, 1)]))
    def exits(self, ctx): return self._say("exits", ctx, ExitPlan())
    def weights(self, ctx, ranked, exits): return self._say("weights", ctx, Targets(()))
def T(t, w=None, n=None, stop=1.0, p=9): return Target(t, "All", weight=w, shares=n, stop=stop, priority=p)
def context(held={}, nav=100000.0, mode="backtest", market=None):
    return SessionContext(DAY, Cal(), market or Mkt(), "t", tuple(NS(ticker=t, qty=q, avg_cost=1.0, opened=DAY, close=None, value=0.0) for t, q in held.items()), 0.0, nav, mode)
def go(*targets, band=None, cash="", ctx=None, status=None, warmup=1, held={}, nav=100000.0, mode="backtest", market=None, **sections):
    if targets or cash: sections["weights"] = Targets(targets, band, cash_reason=cash)
    cls = type("A", (S,), {"a": sections, "warmup_days": warmup})
    return run_session(cls(), ctx or context(held, nav, mode, market), status)
def orders(d): return [[o.ticker, o.side, o.qty] for o in d.orders]
def boom(e):
    def f(ctx): raise e
    return f
REST = RunPlan(True, False, NEXT)  # a day that runs without a rebalance
'''


def fails(code: str) -> Raises:
    return Raises(code, "StrategyCheckFailed")


S_ROWS = [
    Row("market", "A tenth of a lakh at 100 rupees is a hundred shares", "r = orders(go(T('AAA', 0.1)))", [["AAA", "BUY", 100]], "high"),
    Row("market", "A buy never goes above its weight", "r = orders(go(T('AAA', 0.00999)))", [["AAA", "BUY", 9]], "high"),
    Row("market", "A sale never goes below its weight", "r = orders(go(T('AAA', 0.0505), held={'AAA': 100}))", [["AAA", "SELL", 49]], "high"),
    Row("data", "A weight a hair below a whole share by rounding still buys it", "r = [0.29 * 100000 < 29000, orders(go(T('AAA', 0.29)))]", [True, [["AAA", "BUY", 290]]]),
    Row("market", "Sales go before buys whatever their priority", "r = orders(go(T('BBB', n=10, p=1), T('AAA', n=4, p=9), held={'AAA': 10}))", [["AAA", "SELL", 6], ["BBB", "BUY", 10]], "high"),
    Row("market", "Buys go by priority, then in the strategy's own order", "r = [x[0] for x in orders(go(T('CCC', n=1, p=5), T('AAA', n=1, p=5), T('BBB', n=1, p=1)))]", ["BBB", "CCC", "AAA"]),
    Row("market", "A holding no target names is left alone", "r = orders(go(T('BBB', n=10), held={'AAA': 10}))", [["BBB", "BUY", 10]], "high"),
    Row("market", "A stock sold by its stop is not bought back the same day", "d = go(T('AAA', n=10), held={'AAA': 10}, exits=ExitPlan({'AAA': Exit('STOP')})); r = [orders(d), 'exit STOP' in d.trail[0]['skipped']]", [[["AAA", "SELL", 10]], True], "high"),
    Row("market", "A part sold and a target of the rest is one sale", "r = orders(go(T('AAA', n=6), held={'AAA': 10}, exits=ExitPlan({'AAA': Exit('TRIM', 4)})))", [["AAA", "SELL", 4]]),
    Row("architect", "A target that sells more than the exit does is refused", "go(T('AAA', n=3), held={'AAA': 10}, exits=ExitPlan({'AAA': Exit('TRIM', 4)}))", fails("BAD_TARGET")),
    Row("economist", "A change of half a percent stays inside a band of one", "r = orders(go(T('AAA', 0.105), held={'AAA': 100}, band=NoTradeBand(absolute_pct=0.01)))", [], "high"),
    Row("economist", "A change of exactly the band does not trade", "r = orders(go(T('AAA', 0.11), held={'AAA': 100}, band=NoTradeBand(absolute_pct=0.01)))", []),
    Row("economist", "The band never keeps out a new stock", "r = orders(go(T('CCC', 0.01), band=NoTradeBand(absolute_pct=0.05)))", [["CCC", "BUY", 5]], "high"),
    Row("economist", "The band never keeps the last share of a full sale", "r = orders(go(T('AAA', n=0), held={'AAA': 1}, band=NoTradeBand(absolute_pct=0.05)))", [["AAA", "SELL", 1]], "high"),
    Row("economist", "A band of a fifth of the weight: 1.5% stays, 2.5% trades", "b = NoTradeBand(relative=0.2); r = [orders(go(T('AAA', 0.1), held={'AAA': n}, band=b)) for n in (85, 75)]", [[], [["AAA", "BUY", 25]]], "high"),
    Row("architect", "Weights above the whole are refused", "go(T('AAA', 0.6), T('BBB', 0.5))", fails("BAD_TARGET"), "high"),
    Row("chaos", "A weight below 0 or not a number is refused", "r = []\nfor w in (-0.1, float('nan'), float('inf')):\n    try: r.append(orders(go(T('AAA', w))))\n    except StrategyCheckFailed as e: r.append(e.check)", ["BAD_TARGET"] * 3, "high"),
    Row("architect", "Shares worth more than the portfolio are refused, worth all of it are not", "r = [orders(go(T('AAA', n=1000)))]\ntry: go(T('AAA', n=1001))\nexcept StrategyCheckFailed as e: r.append(e.check)", [[["AAA", "BUY", 1000]], "BAD_TARGET"], "high"),
    Row("economist", "A weight of a portfolio worth nothing is refused", "go(T('AAA', 0.1), nav=0.0)", fails("NO_NAV")),
    Row("security", "A buy without a stop is refused", "go(T('AAA', n=1, stop=None))", fails("MISSING_STOP"), "high"),
    Row("security", "A stop at the price is no stop below it", "go(T('AAA', n=1, stop=100.0))", fails("MISSING_STOP"), "high"),
    Row("market", "Adding to a holding uses the stop it already has", "d = go(T('AAA', n=20, stop=None), held={'AAA': 10}, exits=ExitPlan(stops={'AAA': 90.0})); r = [orders(d), d.orders[0].stop, dict(d.stops)]", [[["AAA", "BUY", 10]], 90.0, {"AAA": 90.0}]),
    Row("data", "A target without a price stops the day", "go(T('DDD', n=1))", fails("MISSING_PRICE"), "high"),
    Row("data", "Yesterday's price is not today's", "go(T('AAA', n=1), market=Mkt(last='2026-01-30'))", fails("MISSING_PRICE"), "high"),
    Row("market", "A suspended holding only warns, the strategy goes on", "d = go(schedule=REST, held={'DDD': 5}); r = [w.split(':')[0] for w in d.warnings]", ["NO_PRICE", "NO_STOP"]),
    Row("market", "A suspended holding can still be told to go", "r = orders(go(schedule=REST, held={'DDD': 5}, exits=ExitPlan({'DDD': Exit('DROP')})))", [["DDD", "SELL", 5]]),
    Row("security", "Selling a stock nobody holds is refused", "go(exits=ExitPlan({'AAA': Exit('STOP')}))", fails("BAD_EXIT"), "high"),
    Row("security", "Selling more than is held is refused", "go(held={'AAA': 5}, exits=ExitPlan({'AAA': Exit('STOP', 6)}))", fails("BAD_EXIT"), "high"),
    Row("chaos", "A stop of 0 or not a number is refused", "r = []\nfor s in (0.0, -1.0, float('nan'), None, 'x'):\n    try: go(held={'AAA': 5}, exits=ExitPlan(stops={'AAA': s})); r.append('taken')\n    except StrategyCheckFailed as e: r.append(e.check)", ["BAD_EXIT"] * 5, "high"),
    Row("market", "A stop for a stock not held is not passed on", "r = dict(go(schedule=REST, held={'AAA': 5}, exits=ExitPlan(stops={'AAA': 90.0, 'BBB': 40.0})).stops)", {"AAA": 90.0}),
    Row("support", "A day with no eligible stock and no reason is refused", "go(universe=Universe({}))", fails("EMPTY_UNIVERSE"), "high"),
    Row("architect", "With a reason nothing is scored and the day ends in cash", "d = go(universe=Universe({}, empty_reason='bear'), cash='bear'); r = [d.cash_reason, orders(d), ASKED]", ["bear", [], ["schedule", "universe", "exits", "weights"]]),
    Row("support", "Stocks eligible, none bought, no reason: refused", "go()", fails("EMPTY_DECISION"), "high"),
    Row("chaos", "A score that is not a number is refused", "go(score=pd.Series({'AAA': float('nan')}))", fails("BAD_SCORE"), "high"),
    Row("chaos", "A score for a stock left out of the universe is refused", "go(score=pd.Series({'ZZZ': 1.0}))", fails("BAD_SCORE")),
    Row("chaos", "A stock scored twice is refused", "go(score=pd.Series([1.0, 2.0], index=['AAA', 'AAA']))", fails("BAD_SCORE")),
    Row("chaos", "No score at all is refused", "go(score=pd.Series(dtype=float))", fails("EMPTY_SCORE")),
    Row("architect", "A rank for a stock that was not scored is refused", "go(rank=Ranked([RankRow('ZZZ', 'All', 1.0, 1, 'new')]))", fails("SECTION_ERROR")),
    Row("market", "A live day cannot fill at today's close, a backtest can", "p = RunPlan(True, True, DAY, 'close'); r = [orders(go(T('AAA', n=1), schedule=p))]\ntry: go(T('AAA', n=1), schedule=p, mode='live')\nexcept StrategyCheckFailed as e: r.append(e.check)", [[["AAA", "BUY", 1]], "CLOSE_NOT_LIVE"], "high"),
    Row("market", "Live orders for today or a Saturday are refused", "r = []\nfor d in (DAY, '2026-02-07', NEXT):\n    try: r.append(orders(go(T('AAA', n=1), schedule=RunPlan(True, True, d), mode='live')))\n    except StrategyCheckFailed as e: r.append(e.check)", ["EXECUTE_DAY", "EXECUTE_DAY", [["AAA", "BUY", 1]]], "high"),
    Row("architect", "A failed day puts the strategy's memory back", "c = context(); c.state['n'] = 1\ndef change(ctx): ctx.state['n'] = 2; ctx.state['x'] = 3; return RunPlan(True, True, NEXT)\ntry: go(ctx=c, schedule=change, exits=boom(ValueError('no')))\nexcept StrategyCheckFailed: pass\nr = dict(c.state)", {"n": 1}, "high"),
    Row("chaos", "A strategy that calls exit stops its own day, not the program", "go(exits=boom(SystemExit(3)))", fails("SECTION_ERROR"), "high"),
    Row("chaos", "A section that gives another kind of answer is refused", "go(exits={'AAA': 1})", fails("SECTION_ERROR")),
    Row("data", "Data that is not ready stops the day before the strategy is asked", "try: go(status='late')\nexcept StrategyCheckFailed as e: r = [e.check, ASKED]", ["DATA_NOT_READY", []], "high"),
    Row("data", "Six sessions of prices are too few for a warm-up of ten", "go(warmup=10, market=Mkt(first='2026-01-26'))", Raises("6 sessions", "StrategyCheckFailed"), "high"),
    Row("security", "A price from after the day stops the session", "go(T('AAA', n=1), market=Mkt(last=NEXT))", fails("LOOKAHEAD"), "high"),
    Row("architect", "A day without a rebalance asks only the exits", "d = go(schedule=REST, held={'AAA': 5}, exits=ExitPlan({'AAA': Exit('STOP')}, {'AAA': 120.0})); r = [orders(d), dict(d.stops), ASKED]", [[["AAA", "SELL", 5]], {"AAA": 120.0}, ["schedule", "exits"]], "high"),
    Row("architect", "A day that does not run asks nothing more", "d = go(schedule=RunPlan(False, False, None)); r = [orders(d), ASKED]", [[], ["schedule"]]),
    Row("architect", "One stock targeted twice is refused", "go(weights=lambda c: Targets((T('AAA', n=1), T('AAA', n=2))))", fails("SECTION_ERROR")),
]
table("S6-SES", 1, "strategies", "strategy_sdk", DAYPART, S_ROWS)

FALL = '''
from risk.core.account import Drawdown
from risk.core.drawdown import replay_drawdown, volatility_cap
def cushion(m=5.0, dd=0.2, again=None): return Drawdown("cushion", dd, m, (), None, None, again)
def steps(per=1, again=None, levels=((0.05, 0.75), (0.1, 0.5), (0.2, 0.0))): return Drawdown("steps", None, None, levels, 2, per, again)
def after(rule, *points, on=()): return replay_drawdown(rule, [("2026-" + d, v) for d, v in points], {"2026-" + d for d in on})
def caps(rule, *points, on=()): return [after(rule, *points[:n], on=on).cap for n in range(1, len(points) + 1)]
def rungs(rule, *points, on=()): return [after(rule, *points[:n], on=on).rung for n in range(1, len(points) + 1)]
A, B = ("01-01", 100.0), ("01-02", 89.0)
'''
D_ROWS = [
    Row("economist", "Cushion: a fall of 2% and of 10% under a floor of 20%", "r = [after(cushion(), A, ('01-02', v)).cap for v in (98.0, 90.0)]", [0.918367, 0.555556], "high"),
    Row("economist", "At a new high all may be invested, whatever the multiplier", "r = after(cushion(m=3.33, dd=0.3), A, ('01-02', 101.0)).cap", 1.0, "high"),
    Row("economist", "At exactly the floor nothing may be invested and the day is kept", "s = after(cushion(), A, ('01-02', 80.0)); r = [s.cap, s.locked, s.locked_since, s.reason]", [0.0, True, "2026-01-02", "DRAWDOWN"], "high"),
    Row("security", "A new high does not lift the lock", "s = after(cushion(), A, ('01-02', 80.0), ('01-05', 150.0)); r = [s.cap, s.locked]", [0.0, True], "high"),
    Row("economist", "The owner's restart after the lock begins from that day's value", "s = after(cushion(again='2026-01-05'), A, ('01-02', 80.0), ('01-05', 82.0)); r = [s.cap, s.locked, s.peak]", [1.0, False, 82.0], "high"),
    Row("security", "A restart dated on or before the lock does not lift it", "r = [after(cushion(again=d), A, ('01-02', 80.0), ('01-05', 82.0)).locked for d in ('2026-01-01', '2026-01-02')]", [True, True], "high"),
    Row("security", "A restart dated later does not lift it yet", "r = [after(cushion(again='2026-01-06'), A, ('01-02', 80.0), *p).locked for p in ([('01-05', 82.0)], [('01-05', 82.0), ('01-07', 82.0)])]", [True, False]),
    Row("security", "One restart lifts one lock, the next lock stays", "s = after(cushion(again='2026-01-05'), A, ('01-02', 80.0), ('01-05', 100.0), ('01-06', 80.0), ('01-07', 99.0)); r = [s.cap, s.locked, s.locked_since]", [0.0, True, "2026-01-06"], "high"),
    Row("data", "A hair above the floor by rounding counts as the floor", "r = after(cushion(), A, ('01-02', 80.00004)).locked", True),
    Row("economist", "Without any history all may be invested", "s = after(cushion()); r = [s.cap, s.locked, s.peak, s.reason]", [1.0, False, 0.0, "NONE"]),
    Row("economist", "Steps: a fall of 11% goes down two steps at once", "s = after(steps(), A, B); r = [s.cap, s.rung]", [0.5, 2], "high"),
    Row("economist", "Steps: up one step, two weeks later, on a rebalance day", "r = [after(steps(), A, B, ('01-16', 100.0), on=o).rung for o in ((), ('01-16',))]", [2, 1], "high"),
    Row("economist", "Steps: one week later is too early", "r = after(steps(), A, B, ('01-09', 100.0), on=('01-09',)).rung", 2),
    Row("economist", "Steps: weeks are calendar weeks, so Friday to the second Monday is two", "r = [after(steps(), A, B, (d, 100.0), on=(d,)).rung for d in ('01-11', '01-12')]", [2, 1]),
    Row("economist", "Steps: each step up starts the wait again", "r = rungs(steps(), A, B, ('01-16', 100.0), ('01-23', 100.0), ('01-30', 100.0), on=('01-16', '01-23', '01-30'))", [0, 2, 1, 1, 0], "high"),
    Row("economist", "Steps: never above the step the fall still asks for", "r = rungs(steps(), A, B, ('01-16', 94.0), ('01-30', 94.0), ('02-13', 94.0), on=('01-16', '01-30', '02-13'))", [0, 2, 1, 1, 1], "high"),
    Row("economist", "Steps: two steps a time when the rule says two", "r = after(steps(per=2), A, B, ('01-16', 100.0), on=('01-16',)).rung", 0),
    Row("security", "Steps: the last step is a lock that no rebalance lifts", "s = after(steps(), A, ('01-02', 79.0), ('02-13', 120.0), on=('02-13',)); r = [s.cap, s.rung, s.locked, s.locked_since]", [0.0, 3, True, "2026-01-02"], "high"),
    Row("economist", "Steps: a restart begins one step above the bottom, then climbs", "p = [A, ('01-02', 79.0), ('01-05', 80.0), ('01-19', 80.0)]; s = after(steps(again='2026-01-05'), *p[:3]); r = [s.cap, s.rung, s.peak, after(steps(again='2026-01-05'), *p, on=('01-19',)).rung]", [0.5, 2, 80.0, 1], "high"),
    Row("economist", "Steps: a deeper fall on the rebalance day goes down, not up", "r = after(steps(), A, ('01-02', 94.0), ('01-16', 89.0), on=('01-16',)).rung", 2),
    Row("architect", "Steps without a step, and a cushion without its multiplier, are refused", "r = []\nfor f in (lambda: steps(levels=()), lambda: cushion(m=None)):\n    try: after(f(), A); r.append('taken')\n    except ValueError as e: r.append('level' in str(e) or 'multiplier' in str(e))", [True, True]),
    Row("chaos", "A day twice, a day in short form or a value of no number is refused", "r = []\nfor p in ([A, A], [('0105', 1.0)], [('01-05', float('nan'))], [('01-05', -1.0)]):\n    try: after(cushion(), *p); r.append('taken')\n    except ValueError: r.append('no')", ["no"] * 4, "high"),
    Row("economist", "The volatility limit looks at its window only, and a flat one is no limit", "t = [('2026-01-0%d' % d, v) for d, v in ((1, 100.0), (2, 200.0), (5, 100.0), (6, 100.0), (7, 100.0), (8, 100.0))]; r = [volatility_cap(0.1, 3, t), volatility_cap(None, 3, t), volatility_cap(0.1, 5, t) < 0.05]", [1.0, 1.0, True], "high"),
    Row("architect", "A volatility window of one day is refused", "volatility_cap(0.1, 1, [])", Raises("at least 2")),
]
table("S6-DDN", 1, "risk", "risk", FALL, D_ROWS)
