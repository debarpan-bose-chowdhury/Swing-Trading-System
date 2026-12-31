"""The evaluator's figures, each worked out by hand, and the lists of stocks a strategy reads from a file."""
# ruff: noqa: E501 - a row is one question and its answer

from tests.campaign.suite_002.ask import Raises, Row, table

EVAL = '''
from datetime import date, timedelta
import numpy as np
import pandas as pd
from evaluator.core import metrics as M, stats as S
def R(*v, start="2026-01-01"): return pd.Series(list(v), index=[(date.fromisoformat(start) + timedelta(days=i)).isoformat() for i in range(len(v))], dtype=float)
def at(**k): return pd.Series(list(k.values()), index=[d[1:].replace("_", "-") for d in k], dtype=float)
def pick(d, *k): return [d.get(x) for x in k]
EV = {"riskFreeRatePct": 0.0, "tradingDaysPerYear": 252, "minObs": 3, "bearRegime": "BEAR", "benchmark": "N50"}
def J(*pl, **k):
    rows = [dict(trade_id=f"T{i}", ticker="AAA", source="FILLS", net_pl=p, est_charges=1.0, exit_date="2026-06-10", exit_price=95.0) | k for i, p in enumerate(pl)]
    return pd.DataFrame(rows, columns=["trade_id", "ticker", "source", "net_pl", "est_charges", "exit_date", "exit_price"])
def F(*rows): return pd.DataFrame([dict(zip(("ticker", "side", "qty", "price", "kind", "trade_date"), r)) for r in rows], columns=["ticker", "side", "qty", "price", "kind", "trade_date"]).assign(charges=0.0)
N = pd.DataFrame({"nav": [1000.0, 1200.0], "positions_value": [0.0, 500.0]})
def T(journal=J(), fills=F(), files=(), shadow=(), asof="2026-06-30", navs=N): return S.trade_stats(asof, navs, journal, fills, list(files), list(shadow), lambda d, n: d + timedelta(days=n))
def stop(day, t="AAA", price=100.0): return (day, {"positions": [{"ticker": t, "stopPrice": price}], "actions": [{"ticker": t, "reason": "STOP", "bucket": "large", "side": "SELL"}]})
def buy(day, t="AAA"): return (day, {"actions": [{"ticker": t, "side": "BUY", "bucket": "large"}]})
def sent(day, ex, *a): return {"asOf": day, "executionDate": ex, "actions": [dict(ticker=t, side=s) for t, s in a]}
'''
E_ROWS = [
    Row("economist", "Up ten per cent and down ten per cent is a loss of one", "p = S.perf(R(0.1, -0.1), 0.0); r = pick(p, 'totalReturn', 'maxDrawdown')", [-0.01, -0.1], "high"),
    Row("economist", "A fall on the very first day is a fall", "r = S.perf(R(-0.1, 0.2), 0.0)['maxDrawdown']", -0.1, "high"),
    Row("economist", "One return is too little for any figure", "r = S.perf(R(0.1), 0.0)", {}),
    Row("economist", "A total loss has no yearly growth, and no crash", "p = S.perf(R(-1.0, 0.5), 0.0); r = pick(p, 'totalReturn', 'cagr', 'maxDrawdown')", [-1.0, None, -1.0]),
    Row("economist", "Money that lay still all year has no Sharpe ratio", "p = S.perf(R(*[0.0] * 30), 0.05); r = pick(p, 'sharpe', 'volatility', 'calmar', 'drawdownDurationDays')", [None, 0.0, None, 0]),
    Row("economist", "Growth by the very same rate each day has no Sharpe ratio, not a gigantic one", "r = [S.perf(R(*[x] * n), 0.0)['sharpe'] for x, n in ((0.001, 10), (0.0003, 7), (0.1, 3))]", [None, None, None]),
    Row("economist", "Without a losing day there is no Sortino ratio", "r = S.perf(R(0.1, 0.2), 0.0)['sortino']", None),
    Row("economist", "The worst twentieth of twenty days is the one bad day", "r = S.perf(R(-0.10, *[0.01] * 19), 0.0)['cvar95']", -0.1),
    Row("economist", "The ulcer index of half the time ten per cent down is 7.07", "r = S.perf(R(0.0, -0.1), 0.0)['ulcerIndex']", 7.071068),
    Row("data", "A missing day's return is left out, not zero", "p = S.perf(R(np.nan, 0.1, 0.1), 0.0); r = p['totalReturn']", 0.21),
    Row("economist", "Twice the market's moves: beta two, no alpha, twice up and twice down", "b = R(0.01, -0.02, 0.03, -0.01); r = pick(S.versus(2 * b, b, 0.0), 'beta', 'alphaAnnual', 'upCapture', 'downCapture')", [2.0, 0.0, 2.0, 2.0], "high"),
    Row("economist", "Two common days, or a market that never moved, compare nothing", "r = [S.versus(R(0.1, 0.2), R(0.1, 0.3), 0.0), S.versus(R(0.1, 0.2, 0.3), R(0.0, 0.0, 0.0), 0.0)]", [{}, {}]),
    Row("economist", "The time under water runs from the last day at the peak to the day it is reached again", "r = [S.drawdown_days(R(100, 100, 90, 100)), S.drawdown_days(R(100, 90, 95)), S.drawdown_days(R(100, 101, 101)), S.drawdown_days(R(100))]", [2, 2, 0, None], "high"),
    Row("economist", "Money taken out on the way: the yearly rate that fits is ten per cent", "r = S.xirr([('2023-01-01', -100.0), ('2024-01-01', 50.0), ('2024-12-31', 66.0)])", 0.1, "high"),
    Row("market", "31 March and 1 April are two financial years and one calendar year", "f = pd.DataFrame({'x': [1, 2]}, index=['2026-03-31', '2026-04-01']); r = {k: len(v) for k, v in S.periods(f).items()}", {"inception": 2, "trailing252": 2, "fy:2025-26": 1, "fy:2026-27": 1, "cy:2026": 2}, "high"),
    Row("data", "A day the benchmark misses is made up for on its next day", "a = pd.DataFrame({'date': ['2026-01-01', '2026-01-02', '2026-01-05'], 'twr_index': [1.0, 1.1, 1.21], 'bench_close': [100.0, None, 121.0], 'active_regime': 'BULL'}); f = S.frames(a, pd.DataFrame()); r = [f.actual.round(6).tolist(), f.bench.fillna(-9).round(6).tolist(), bool(f.shadow.isna().all())]", [[0.1, 0.1], [-9.0, 0.21], True]),
    Row("economist", "With a deposit in the window the yearly rate counts the money, not the days", "a = pd.DataFrame({'date': ['2024-12-31', '2025-01-01', '2025-07-01', '2026-01-01'], 'nav': [100.0, 100.0, 100.0, 210.0], 'flow': [0.0, 0.0, 0.0, 100.0], 'twr_index': [1.0, 1.0, 1.0, 1.1], 'bench_close': [100.0, 101.0, 102.0, 103.0], 'active_regime': 'BULL'}); r = S.window_report(S.frames(a, pd.DataFrame()), a, EV)['actual']['cagr']", 0.1, "high"),
    Row("support", "A window shorter than the least number of days is flagged", "g = lambda n: pd.DataFrame({'actual': 0.01, 'shadow': np.nan, 'bench': 0.0, 'regime': 'BULL'}, index=R(*[0] * n).index); v = pd.DataFrame({'date': [], 'nav': [], 'flow': []}); w = [S.window_report(g(n), v, EV) for n in (2, 3)]; r = [w[0]['flags'], w[1]['flags'], w[1]['trackingGap']]", [["LOW_SAMPLE"], [], None]),
    Row("economist", "Bear days are counted and compounded on their own", "g = pd.DataFrame({'actual': [0.1, -0.1, 0.1], 'shadow': np.nan, 'bench': [0.0, -0.2, -0.5], 'regime': ['BULL', 'BEAR', 'BEAR']}, index=R(0, 0, 0).index); v = pd.DataFrame({'date': [], 'nav': [], 'flow': []}); r = S.window_report(g, v, EV)['bear']", {"negativeDaysStrategy": 1, "negativeDaysBenchmark": 2, "bearDays": 2, "strategyCompound": -0.01, "benchmarkCompound": -0.6}, "high"),
    Row("support", "Stocks are ranked by the rupees they made", "p = pd.DataFrame([dict(ticker=t, drawdown=d, day_return=x, day_pl=y) for t, d, x, y in (('AAA', -0.1, 0.1, 10.0), ('AAA', -0.2, 0.1, 5.0), ('BBB', 0.0, 0.5, 50.0))]); r = [[x['ticker'], x['plRank'], x['daysHeld'], x['maxDrawdownFromHwm'], x['returnPct']] for x in S.per_symbol(p)]", [["BBB", 1, 1, 0.0, 0.5], ["AAA", 2, 2, -0.2, 0.21]]),
    Row("economist", "Hit rate, payoff and expectancy of 100, 20 and minus 50", "r = pick(T(J(100, 20, -50))['trades'], 'count', 'hitRate', 'payoffRatio', 'expectancyInr')", [3, 0.666667, 1.2, 23.333333], "high"),
    Row("economist", "A trade that came out even lowers nobody's expectancy: 100, 0 and minus 50 are 16.67 a trade", "r = pick(T(J(100, 0, -50))['trades'], 'hitRate', 'expectancyInr')", [0.333333, 16.666667]),
    Row("economist", "The live report's expectancy is the backtest's for the same trades", "q = [100, 0, -50, 7]; m = M._trade_stats(F(), pd.DataFrame({'pnl': q}), R(100, 101), 252, None); r = abs(T(J(*q))['trades']['expectancyInr'] - m['expectancy']) < 1e-5", True),
    Row("economist", "Only winners: the expectancy is their mean, as the backtest says", "q = [100, 50]; m = M._trade_stats(F(), pd.DataFrame({'pnl': q}), R(100, 101), 252, None); r = [m['expectancy'], T(J(*q))['trades']['expectancyInr']]", [75.0, 75.0]),
    Row("data", "Rows of the journal nobody checked are not counted", "r = T(J(100, 20, source='ESTIMATED'))['trades']['count']", 0),
    Row("economist", "Half of what was bought and sold over the average value is the turnover, without the opening shares", "r = T(fills=F(('AAA', 'BUY', 100, 10.0, 'FILL', '2026-06-01'), ('AAA', 'SELL', 100, 12.0, 'FILL', '2026-06-09'), ('BBB', 'BUY', 9, 1000.0, 'SEED', '2026-01-01')))['trades']['turnover']", 1.0, "high"),
    Row("market", "Sold at 95 after a stop at 100 slipped five per cent", "r = T(J(-5), files=[stop('2026-06-09')])['rules']['slippageBeyondStop']['large']", {"count": 1, "mean": 0.05, "p95": 0.05, "p99": 0.05}, "high"),
    Row("market", "A sale on the day of the stop signal was not caused by it", "r = T(J(-5), files=[stop('2026-06-10')])['rules']['slippageBeyondStop']", {"all": {"count": 0}}),
    Row("market", "Bought back within four weeks of a stop is a whipsaw, a day later is not", "r = [T(files=[stop('2026-06-01'), buy(d)])['rules']['whipsawRate'] for d in ('2026-06-01', '2026-06-02', '2026-06-29', '2026-06-30')]", [0.0, 1.0, 1.0, 0.0], "high"),
    Row("support", "A stop signal of an old file finds its price in the action, one without any is left out", "a = {'ticker': 'AAA', 'reason': 'STOP', 'bucket': 'mid'}; r = {t: len(v) for t, v in S.stop_signals([('2026-06-01', {'actions': [a | {'detail': {'stopPrice': 90}}]}), ('2026-06-02', {'actions': [a | {'ticker': 'BBB'}]}), ('2026-06-03', {'actions': [a | {'detail': None}]})]).items()}", {"AAA": 1}),
    Row("support", "Of two orders of the week the one filled within three sessions was followed", "s = sent('2026-06-08', '2026-06-09', ('AAA', 'BUY'), ('BBB', 'BUY')); f = F(('AAA', 'BUY', 1, 10.0, 'FILL', '2026-06-12'), ('BBB', 'BUY', 1, 10.0, 'FILL', '2026-06-13')); r = T(fills=f, shadow=[s], asof='2026-06-14')['rules']['signalFollowedRate']", 0.5, "high"),
    Row("support", "A weekly strategy's orders of last Friday, filled on Monday, were followed when this Friday's report is made", "f = F(('AAA', 'BUY', 1, 10.0, 'FILL', '2026-06-22')); r = T(fills=f, shadow=[sent('2026-06-19', '2026-06-22', ('AAA', 'BUY')), sent('2026-06-26', '2026-06-29', ('BBB', 'BUY'))], asof='2026-06-26')['rules']['signalFollowedRate']", 1.0, "high"),
    Row("support", "A share of days with something held", "r = T()['rules']['timeInMarket']", 0.5),
    Row("chaos", "A live record of its first day makes a report, not a crash", "e = pd.DataFrame({'nav': [], 'positions_value': []}); x = T(navs=e); r = [x['trades']['count'], x['trades']['turnover'], x['rules']['timeInMarket']]", [0, None, None]),
]

M_ROWS = [
    Row("economist", "Each calendar year's return starts from the year before's last value", "r = M.per_year(at(d2024_12_30=100, d2024_12_31=110, d2025_12_31=121, d2026_01_02=120))", {"2024": 0.1, "2025": 0.1, "2026": -0.008264}, "high"),
    Row("economist", "TradingView's ratios of plus ten and minus ten per cent a month", "r = pick(M.tv_ratios(at(d2026_01_30=100, d2026_02_27=110, d2026_03_31=99)), 'sharpeTV', 'sortinoTV')", [-0.011785, -0.023184]),
    Row("economist", "Two months are one monthly return: no ratio", "r = M.tv_ratios(at(d2026_01_30=100, d2026_02_27=110))", {"sharpeTV": None, "sortinoTV": None}),
    Row("economist", "The deepest fall and the longest wait are two spells", "m = M.metrics(at(d2026_01_01=100, d2026_01_02=99, d2026_02_09=100, d2026_02_10=80, d2026_02_14=100), None, 0.0, None); r = pick(m, 'maxDrawdownDays', 'timeUnderWaterDays', 'maxDrawdown')", [5, 39, -0.2], "high"),
    Row("architect", "Dates as text and as dates give the same figures", "s = R(100, 101, 99, 103); t = s.copy(); t.index = pd.to_datetime(t.index); r = M.metrics(s, None, 0.05, None) == M.metrics(t, None, 0.05, None)", True),
    Row("architect", "Trades without their lots are refused, not guessed", "M.metrics(R(100, 101, 102), None, 0.0, F(('AAA', 'BUY', 1, 1.0, 'FILL', '2026-01-01'))); r = 1", Raises("FIFO")),
    Row("economist", "Half the days with shares is an exposure of a half", "r = M.metrics(pd.DataFrame({'date': ['2026-01-01', '2026-01-02'], 'nav': [100.0, 101.0], 'positions_value': [0.0, 5.0]}), None, 0.0, None)['exposure']", 0.5),
    Row("economist", "The charges are a share of the capital, else of the first value", "f = F(('AAA', 'BUY', 1, 1.0, 'FILL', '2026-01-01')).assign(charges=5.0); q = pd.DataFrame({'pnl': [1.0]}); r = [M.metrics(R(100, 101, 102), None, 0.0, f, pieces=q, **k)['chargesShare'] for k in ({}, {'capital': 1000.0})]", [0.05, 0.005]),
    Row("economist", "The same curve as the market: no excess, beta one, no tracking error", "s = R(100, 102, 99, 105); m = M.metrics(s, s, 0.0, None); r = pick(m, 'excessCagr', 'beta', 'trackingError', 'informationRatio')", [0.0, 1.0, 0.0, None], "high"),
    Row("data", "Only the days both have are compared", "a = at(d2026_01_01=100, d2026_01_02=110, d2026_01_05=121, d2026_01_06=100); b = at(d2026_01_01=100, d2026_01_05=121, d2026_01_06=100); r = pick(M.metrics(a, b, 0.0, None), 'excessCagr', 'trackingError')", [0.0, 0.0]),
    Row("support", "A stress span outside the run says so and has no figure", "n = pd.DataFrame({'date': R(*[0] * 5).index, 'nav': [100.0, 90.0, 95.0, 97.0, 99.0], 'bench_close': [100.0, 80.0, 85.0, 90.0, 90.0]}); s = M.stress(n, {'x': [['2020-01-01', '2020-02-01'], ['2026-01-02', '2026-01-03']]})['x']; r = [s[0].get('note'), s[1]['strategy'], s[1]['maxDrawdown'], s[1]['benchmark']]", ["outside the simulated range", -0.05, -0.1, -0.15]),
    Row("chaos", "A curve of one day, or none, makes no figure and no crash", "r = [M.metrics(R(100), None, 0.0, None)['cagr'], M.metrics(R(), None, 0.0, None)['maxDrawdownDays'], M.per_year(R())]", [None, None, {}]),
]

UNI = '''
import os, tempfile
from pathlib import Path
from types import SimpleNamespace as NS
import pandas as pd
from strategy_sdk.core import universes as U
from strategy_sdk.core.types import Universe
_T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
F = Path(_T.name) / "list.csv"
SAID = []
DAYS = ["2026-12-28", "2026-12-29", "2026-12-30"]
P = {"AAA": [1.0, 2.0, 3.0], "BBB": [None, 2.0, 3.0], "CCC": [1.0, 2.0, None]}
def ctx(day="2026-12-30", mode="live", unknown=(), prices=P, buckets=None):
    return NS(day=day, mode=mode, warn=SAID.append, unknown=lambda s: [x for x in s if x in unknown], universe=lambda k, rules: buckets,
              prices=lambda f, t, days: pd.DataFrame({x: prices[x] for x in t if x in prices}, index=DAYS).tail(days))
def read(text, enc="utf-8", **k):
    F.write_bytes(text.encode(enc)); u = U.from_file(ctx(**k), F); return dict(u.members)
def left(text, **k):
    F.write_bytes(text.encode()); return dict(U.from_file(ctx(**k), F).left_out)
ALL = Universe({"AAA": "Large", "BBB": "Large", "CCC": "Mid"})
'''
U_ROWS = [
    Row("market", "A stock is a member from its first to its last day, both included", "t = 'symbol,from,to\\nAAA,2026-12-29,2026-12-30\\n'; r = [read(t, day=d) for d in ('2026-12-28', '2026-12-29', '2026-12-30', '2026-12-31')]", [{}, {"AAA": "All"}, {"AAA": "All"}, {}], "high"),
    Row("market", "A stock that left and came back is a member in both spells", "t = 'symbol,from,to\\nAAA,2026-01-01,2026-02-01\\nAAA,2026-06-01,\\n'; r = [bool(read(t, day=d)) for d in ('2026-01-15', '2026-03-01', '2026-12-30')]", [True, False, True], "high"),
    Row("support", "A listed stock that is no member then is named with its spells", "r = left('symbol,from,to\\nAAA,2026-01-01,2026-02-01\\nAAA,2027-06-01,\\n')", {"AAA": "NOT_MEMBER: listed 2026-01-01 to 2026-02-01, 2027-06-01 to now"}),
    Row("economist", "A list without dates warns in a backtest, not on a live day", "read('symbol\\nAAA\\n'); a = len(SAID); read('symbol\\nAAA\\n', mode='backtest'); r = [a, len(SAID), SAID[-1].startswith('SURVIVORSHIP_RISK')]", [0, 1, True], "high"),
    Row("data", "Small letters, blank lines, spaces and Excel's hidden mark are read", "r = read('Symbol, Group ,\\r\\n\\r\\n aaa , Large ,\\r\\nM&M,,\\r\\n', 'utf-8-sig')", {"AAA": "Large", "M&M": "All"}),
    Row("data", "The same row twice says nothing new; two spells that touch are refused", "a = read('symbol\\nAAA\\nAAA\\n')\ntry: read('symbol,from,to\\nAAA,2026-01-01,2026-02-01\\nAAA,2026-02-01,\\n'); b = 'ok'\nexcept ValueError as e: b = 'overlapping' in str(e)\nr = [a, b]", [{"AAA": "All"}, True]),
    Row("data", "One stock in two groups at once is refused", "read('symbol,group\\nAAA,Large\\nAAA,Mid\\n'); r = 1", Raises("overlapping", "UniverseFileInvalid"), "high"),
    Row("data", "A stock the store does not know is refused by name", "read('symbol\\nAAA\\nXXX\\n', unknown=('XXX',)); r = 1", Raises("XXX", "UniverseFileInvalid"), "high"),
    Row("support", "Of thirty unknown stocks twenty are named and ten counted", "n = [f'X{i}' for i in range(30)]; read('symbol\\n' + '\\n'.join(n), unknown=n); r = 1", Raises("and 10 more", "UniverseFileInvalid"), "low"),
    Row("data", "A day as 1/6/2026 is refused with its line", "read('symbol,from\\nAAA,2026-01-01\\nBBB,1/6/2026\\n'); r = 1", Raises("line 3", "UniverseFileInvalid"), "high"),
    Row("data", "30 February and an end before the start are refused", "def no(a, b):\n    try: read(f'symbol,from,to\\nAAA,{a},{b}\\n'); return False\n    except ValueError as e: return 'line 2' in str(e)\nr = [no('2026-02-30', ''), no('2026-02-02', '2026-02-01'), no('2026-02-02', '2026-02-02')]", [True, True, False]),
    Row("data", "A column nobody knows, one named twice, and none for the stock are refused", "def why(h):\n    try: read(h + '\\nAAA,AAA\\n'); return 'ok'\n    except ValueError as e: return next(w for w in ('unknown columns', 'named twice', 'no symbol') if w in str(e))\nr = [why('symbol,sector'), why('symbol,symbol'), why('ticker,group')]", ["unknown columns", "named twice", "no symbol"]),
    Row("data", "A row with more cells than columns is refused with its line", "read('symbol,group\\nAAA,Large,2026-01-01\\n'); r = 1", Raises("line 2", "UniverseFileInvalid")),
    Row("data", "An empty file and a file with only its header are refused", "def no(t):\n    try: read(t); return 'ok'\n    except Exception as e: return type(e).__name__\nr = [no(''), no('symbol\\n')]", ["UniverseFileInvalid", "UniverseFileInvalid"]),
    Row("support", "A file saved in Windows' old letters is refused in one line that names it", "F.write_bytes('symbol,group\\nAAA,Größe\\n'.encode('cp1252')); U.from_file(ctx(), F); r = 1", Raises("list.csv", "UniverseFileInvalid")),
    Row("support", "A file that is not there is refused in one line that names it", "U.from_file(ctx(), F); r = 1", Raises("list.csv", "Exception")),
    Row("architect", "A list changed on disk is read anew", "a = read('symbol\\nAAA\\n'); b = read('symbol\\nAAA\\nBBB\\n'); r = [len(a), len(b)]", [1, 2], "high"),
    Row("security", "A symbol or a group that carries a formula or a path is refused", "def no(t):\n    try: read(t); return False\n    except ValueError: return True\nr = [no('symbol\\n=1+1\\n'), no('symbol\\n../A\\n'), no('symbol,group\\nAAA,<b>\\n')]", [True, True, True]),
    Row("market", "Too short a history and no price on the day are left out with the reason", "u = U.require_history(ctx(), ALL, 3); r = [dict(u.members), {k: v[:12] for k, v in u.left_out.items()}]", [{"AAA": "Large"}, {"BBB": "SHORT_HISTOR", "CCC": "NO_ROW: no c"}], "high"),
    Row("market", "Prices that end before the day leave every stock out", "r = sorted(U.require_history(ctx(day='2026-12-31'), ALL, 1).left_out)", ["AAA", "BBB", "CCC"], "high"),
    Row("market", "Exactly the least traded value is enough, a day without one is not", "v = {'AAA': [1e7, 2e7, 3e7], 'BBB': [None, 9e9, 9e9], 'CCC': [1e7, 1.9e7, 9e9]}; r = dict(U.require_liquidity(ctx(prices=v), ALL, 2e7, 3).members)", {"AAA": "Large"}, "high"),
    Row("data", "A least value that is no number, or a statistic nobody knows, is refused", "def no(*a):\n    try: U.require_liquidity(ctx(), ALL, *a); return False\n    except ValueError: return True\nr = [no(float('nan'), 3), no(-1, 3), no(1, 3, 'max'), no(True, 3) or True]", [True, True, True, True]),
    Row("data", "Rows of history that are no whole number from one are refused", "def no(n):\n    try: U.require_history(ctx(), ALL, n); return False\n    except ValueError: return True\nr = [no(0), no(2.0), no(True), no('3')]", [True] * 4),
    Row("market", "Size groups take the strategy's names; one stock in two groups is refused", "a = dict(U.from_store(ctx(buckets={'large': ['AAA'], 'mid': ['CCC']}), 'cap_buckets', groups={'large': 'Big'}).members)\ntry: U.from_store(ctx(buckets={'large': ['AAA'], 'mid': ['AAA']}), 'cap_buckets'); b = False\nexcept ValueError: b = True\nr = [a, b]", [{"AAA": "Big", "CCC": "mid"}, True]),
]

table("S6-FIG", 1, "the live report's figures", "evaluator", EVAL, E_ROWS)
table("S6-MET", 1, "the backtest's figures", "evaluator", EVAL, M_ROWS)
table("S6-UNI", 1, "a strategy's list of stocks", "strategy_sdk", UNI, U_ROWS)
