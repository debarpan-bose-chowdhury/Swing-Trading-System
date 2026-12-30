"""Suite 2, the Evaluator's figures (S2-EV-058 on): tax set-off across a rate change, holding periods round 29 February, spells under
water, windows at their exact length, and the overfitting checks at their edges. Every answer is worked out by hand from the module
texts of evaluator/core and the capital-gains rules; suite 1's figures (S1-EV-010 to 053) are not repeated."""

# ruff: noqa: E501 - a row is one question and its answer
from __future__ import annotations

from tests.campaign.suite_002.ask import Raises, Row, table

PRELUDE = '''
import json
from datetime import date, timedelta
import numpy as np
import pandas as pd
from evaluator import api
from evaluator.core import metrics as M, overfitting as O, stats as S, tax as T, verdict as V
CFG = api.settings({})
def fills(*rows):
    return pd.DataFrame([dict(trade_date=d, ticker=t, side=s, qty=q, price=p, charges=0.0) for d, t, s, q, p in rows],
                        columns=["trade_date", "ticker", "side", "qty", "price", "charges"])
def trip(name, bought, sold, gain):  # one round trip of 1,000 shares bought at 1,000 with this gain
    return [(bought, name, "BUY", 1000, 1000.0), (sold, name, "SELL", 1000, 1000.0 + gain / 1000)]
def tax(*trips):
    return api.tax_by_year(fills(*[f for t in trips for f in t]), stt_pct=0.0, cfg=CFG)
def pick(rep, *keys):
    return [rep[k] for k in keys]
def nav(**days):
    return pd.Series([float(v) for v in days.values()], index=[k[1:].replace("_", "-") for k in days])
def grow(first, last, yearly=0.10, start=100.0):  # a value every calendar day
    n = (date.fromisoformat(last) - date.fromisoformat(first)).days
    return pd.Series([start * (1 + yearly) ** (i / 365) for i in range(n + 1)],
                     index=[(date.fromisoformat(first) + timedelta(i)).isoformat() for i in range(n + 1)])
def noise(n, columns, seed=7):
    return pd.DataFrame(np.random.default_rng(seed).normal(0.0005, 0.01, (n, columns)))
def journal(*rows):
    return pd.DataFrame([dict(trade_id=str(i), ticker="AAA", entry_date=a, exit_date=b, qty=1, entry_price=1.0, exit_price=1.0, net_pl=g, source="FILLS")
                         for i, (a, b, g) in enumerate(rows)], columns=["trade_id", "ticker", "entry_date", "exit_date", "qty", "entry_price", "exit_price", "net_pl", "source"])
def estimate(rows, held=(), asof="2026-06-30"):
    return api.tax_estimate(journal(*rows), pd.DataFrame({"date": [asof], "nav": [100000.0]}), list(held), asof, stt_pct=0.0, cfg=CFG)
def lot(entry):
    return {"ticker": "AAA", "entry_date": entry, "avg": 100.0, "close": 110.0}
'''
E, M, A = "economist", "market", "architect"

table("S2-EV", 58, "evaluator", "evaluator", PRELUDE, [
    # --- tax
    Row(E, "The exemption spans the July 2024 rate change, lowest rate first",
        'r = tax(trip("A", "2022-01-03", "2024-06-03", 100000), trip("B", "2022-01-03", "2024-09-02", 100000))["2024-25"]["taxInr"]', 9750.0, "high"),
    Row(E, "A short-term loss after the rate change lowers the gain made before it",
        'r = tax(trip("A", "2024-05-02", "2024-06-03", 100000), trip("B", "2024-08-01", "2024-09-02", -50000))["2024-25"]["taxInr"]', 7800.0, "high"),
    Row(E, "A loss is spread over the gains of both rates in proportion",
        'r = tax(trip("A", "2024-05-02", "2024-06-03", 100000), trip("B", "2024-08-01", "2024-09-02", 100000), '
        'trip("C", "2024-08-01", "2024-09-02", -50000))["2024-25"]["taxInr"]', 27300.0, "high"),
    Row(E, "A short-term loss above the long-term gain leaves no tax and no negative tax",
        'r = pick(tax(trip("A", "2024-08-01", "2024-09-02", -100000), trip("B", "2022-01-03", "2024-09-02", 60000))["2024-25"], '
        '"netShortTermGainInr", "netLongTermGainInr", "taxInr")', [0, 0, 0], "high"),
    Row(E, "The rest of a long-term gain after a short-term loss still has its exemption",
        'r = tax(trip("A", "2025-05-01", "2025-06-02", -100000), trip("B", "2022-01-03", "2025-06-02", 325000))["2025-26"]["taxInr"]', 13000.0, "high"),
    Row(E, "A year of losses only is not paid back as a negative tax",
        'r = tax(trip("A", "2025-05-01", "2025-06-02", -100000))["2025-26"]["taxInr"]', 0, "high"),
    Row(E, "A loss of last year does not lower this year's tax (no carry-forward, as the note says)",
        'r = tax(trip("A", "2024-08-01", "2024-09-02", -100000), trip("B", "2025-05-01", "2025-06-02", 100000))["2025-26"]["taxInr"]', 20800.0),
    Row(E, "The cess of 2017-18 is 3%", 'r = tax(trip("A", "2017-05-02", "2017-06-01", 100000))["2017-18"]["taxInr"]', 15450.0),
    Row(E, "A long-term gain one rupee over the exemption is taxed on that rupee",
        'r = tax(trip("A", "2022-01-03", "2025-06-02", 125001))["2025-26"]["ltcgTaxInr"]', 0.12, "low"),
    Row(E, "Two long-term sales in one year share one exemption, not two",
        'r = tax(trip("A", "2022-01-03", "2025-06-02", 100000), trip("B", "2022-01-03", "2025-09-01", 100000))["2025-26"]["taxInr"]', 9750.0, "high"),
    Row(M, "Shares bought on 29 February and sold a year later on 28 February are short-term",
        'r = tax(trip("A", "2024-02-29", "2025-02-28", 100000))["2024-25"]["netShortTermGainInr"]', 100000, "high"),
    Row(M, "Shares bought on 29 February and sold on 1 March of the next year are held more than 12 months",
        'r = tax(trip("A", "2024-02-29", "2025-03-01", 100000))["2024-25"]["netLongTermGainInr"]', 100000, "high"),
    Row(M, "A sale across an old and a new lot is long-term for the first and short-term for the second",
        'r = pick(tax([("2023-01-02", "A", "BUY", 100, 100.0), ("2024-05-02", "A", "BUY", 100, 150.0), ("2024-06-03", "A", "SELL", 150, 200.0)])'
        '["2024-25"], "netLongTermGainInr", "netShortTermGainInr")', [10000, 2500], "high"),
    Row(M, "A buy and a sale on one day are short-term", 'r = tax(trip("A", "2025-06-02", "2025-06-02", 1000))["2025-26"]["netShortTermGainInr"]', 1000),
    Row(A, "Shares still held give no tax year", 'r = tax([("2025-06-02", "A", "BUY", 10, 100.0)])', {}),
    Row(A, "No trade at all gives no tax year", "r = tax()", {}),
    Row(E, "A tax year that ends on a Sunday is paid on the last session before it",
        'n = pd.DataFrame({"date": ["2024-03-27", "2024-03-28", "2024-04-01"], "nav": [100.0, 100.0, 100.0]}); '
        'r = list(api.post_tax_curve(n, {"2023-24": {"taxInr": 10.0}}))', [100, 90, 90]),
    Row(E, "A year still open when the run ends is paid on the run's last day",
        'n = pd.DataFrame({"date": ["2024-05-02", "2024-05-03"], "nav": [100.0, 100.0]}); '
        'r = list(api.post_tax_curve(n, {"2024-25": {"taxInr": 10.0}}))', [100, 90]),
    Row(M, "A lot 56 days from its first anniversary is named", 'r = len(estimate([], [lot("2025-08-25")])["2026-27"]["nearTwelveMonth"])', 1),
    Row(M, "A lot 57 days from its first anniversary is not named", 'r = len(estimate([], [lot("2025-08-26")])["2026-27"]["nearTwelveMonth"])', 0),
    Row(M, "A lot on its anniversary is still short-term, so it is named",
        'r = [x["daysToTwelveMonths"] for x in estimate([], [lot("2025-06-30")])["2026-27"]["nearTwelveMonth"]]', [0]),
    Row(A, "The current year is in the estimate without a sale", 'r = pick(estimate([])["2026-27"], "estimatedTaxInr", "realisedNetPlInr")', [0, 0]),
    Row(A, "A malformed exit date is listed, not taxed and not a crash",
        'e = estimate([("2025-05-01", "2026-05-01", 100.0), ("2025-05-01", "", 900.0)])["2026-27"]; r = [e["realisedNetPlInr"], e["excludedUnknownEntryDate"]]',
        [100, ["1"]]),
    # --- figures of a run
    Row(E, "Calendar years: the first over the first NAV, the next over the last of the year before",
        "r = api.per_year(nav(_2023_06_01=100, _2023_12_29=110, _2024_12_31=99))", {"2023": 0.1, "2024": -0.1}),
    Row(E, "A fall never recovered lasts to the last day", 'm = api.metrics(nav(_2024_01_01=100, _2024_01_05=95, _2024_01_11=90), None, cfg=CFG); '
        'r = pick(m, "maxDrawdown", "maxDrawdownDays", "timeUnderWaterDays")', [-0.1, 10, 10]),
    Row(E, "A fall starts on the last day at the peak, not the first",
        'r = api.metrics(nav(_2024_01_01=100, _2024_01_05=100, _2024_01_10=90, _2024_01_20=100), None, cfg=CFG)["maxDrawdownDays"]', 15),
    Row(E, "The deepest fall and the longest one may be two spells",
        'm = api.metrics(nav(_2024_01_01=100, _2024_01_02=80, _2024_01_03=100, _2024_02_01=99, _2024_03_03=100), None, cfg=CFG); '
        'r = pick(m, "maxDrawdownDays", "timeUnderWaterDays")', [2, 60]),
    Row(E, "Wins only: no profit factor is made up", 'm = api.metrics(nav(_2024_01_01=100, _2024_01_02=101), None, fills(*trip("A", "2024-01-01", "2024-01-02", 10)), '
        'cfg=CFG); r = pick(m, "profitFactor", "winRate", "avgLoss")', [None, 1, None]),
    Row(E, "Losses only: profit factor 0", 'm = api.metrics(nav(_2024_01_01=100, _2024_01_02=99), None, fills(*trip("A", "2024-01-01", "2024-01-02", -10)), cfg=CFG); '
        'r = pick(m, "profitFactor", "winRate", "avgWin")', [0, 0, None]),
    Row(E, "A trade that breaks even is no win", 'f = fills(*trip("A", "2024-01-01", "2024-01-02", 0), *trip("B", "2024-01-01", "2024-01-02", 10)); '
        'r = api.metrics(nav(_2024_01_01=100, _2024_01_02=101), None, f, cfg=CFG)["winRate"]', 0.5),
    Row(E, "Turnover counts both sides over the average NAV and a year",
        'c = pd.Series([1000000.0] * 253, index=grow("2024-01-01", "2024-09-09").index); '
        'r = api.metrics(c, None, fills(*trip("A", "2024-01-02", "2024-01-03", 0)), cfg=CFG)["turnover"]', 2),
    Row(E, "Exposure is the share of sessions with a position", 'n = pd.DataFrame({"date": ["2024-01-01", "2024-01-02", "2024-01-03", "2024-01-04"], '
        '"nav": [100.0] * 4, "positions_value": [0.0, 5.0, 5.0, 0.0]}); r = api.metrics(n, None, cfg=CFG)["exposure"]', 0.5),
    Row(E, "A total loss: drawdown 100%, no CAGR", 'r = pick(api.metrics(nav(_2024_01_01=100, _2024_01_02=50, _2024_01_03=0), None, cfg=CFG), "cagr", "maxDrawdown")',
        [None, -1], "high"),
    Row(E, "Twice the benchmark's daily move is beta 2 and both captures 2",
        'b = noise(300, 1)[0]; i = grow("2024-01-01", "2024-10-26").index; s = pd.Series((1 + 2 * b).cumprod().to_numpy(), index=i); '
        'x = pd.Series((1 + b).cumprod().to_numpy(), index=i); r = pick(api.metrics(s, x, cfg=CFG), "beta", "upCapture", "downCapture")', [2, 2, 2]),
    Row(A, "A benchmark of other years gives no comparison and no crash",
        'r = pick(api.metrics(grow("2024-01-01", "2024-03-01"), grow("2010-01-01", "2010-03-01"), cfg=CFG), *api.VS_BENCH_KEYS)', [None] * 7),
    Row(A, "Days out of order give the figures of the days in order",
        'c = grow("2024-01-01", "2024-03-01") * pd.Series(np.tile([1.0, 0.9], 31)[:61], index=grow("2024-01-01", "2024-03-01").index); '
        'r = api.metrics(c, None, cfg=CFG) == api.metrics(c.iloc[::-1], None, cfg=CFG)', True),
    Row(A, "A NAV indexed by timestamps gives the figures of ISO days",
        'c = grow("2024-01-01", "2024-03-01"); t = c.copy(); t.index = pd.to_datetime(t.index); r = api.metrics(c, None, cfg=CFG) == api.metrics(t, None, cfg=CFG)', True),
    Row(E, "One monthly return is too few for TradingView's ratios", 'r = pick(api.metrics(grow("2024-01-01", "2024-02-20"), None, cfg=CFG), "sharpeTV", "sortinoTV")',
        [None, None]),
    Row(E, "A stress span outside the run says so", 'n = pd.DataFrame({"date": ["2024-01-01", "2024-01-02"], "nav": [1.0, 1.0], "bench_close": [1.0, 1.0]}); '
        'r = api.stress(n, {"covid": [["2020-02-20", "2020-03-23"]]})["covid"][0]["note"]', "outside the simulated range"),
    Row(E, "A stress span counts the move into its first day", 'n = pd.DataFrame({"date": ["2024-01-01", "2024-01-02", "2024-01-03"], "nav": [100.0, 110.0, 121.0], '
        '"bench_close": [100.0, 90.0, 81.0]}); s = api.stress(n, {"x": [["2024-01-02", "2024-01-03"]]})["x"][0]; r = [s["strategy"], s["benchmark"]]', [0.21, -0.19]),
    # --- the windows and the verdict
    Row(E, "A curve of exactly three years is one window", 'c = grow("2020-01-01", "2023-01-01"); r = len(api.windows(c, c, CFG))', 1),
    Row(E, "One day less than three years is no window", 'c = grow("2020-01-01", "2022-12-31"); r = len(api.windows(c, c, CFG))', 0),
    Row(E, "A run that starts on 29 February has its window end on 28 February",
        'c = grow("2020-02-29", "2023-02-28"); w = api.windows(c, c, CFG); r = [list(w.start), list(w.end)]', [["2020-02-29"], ["2023-02-28"]]),
    Row(E, "No window is not a pass, even with the holdout beaten", 'c = grow("2020-01-01", "2021-01-01"); r = api.verdict(api.windows(c, c, CFG), 0.05, CFG)',
        {"windows": "failed", "windowShare": None, "holdout": "passed", "pass": False}, "high"),
    Row(E, "A holdout that only equals the benchmark fails", 'r = pick(api.verdict(pd.DataFrame({"won": [True]}), 0.0, CFG), "holdout", "pass")', ["failed", False], "high"),
    Row(E, "A holdout whose excess is NaN fails", 'r = pick(api.verdict(pd.DataFrame({"won": [True]}), float("nan"), CFG), "holdout", "pass")', ["failed", False], "high"),
    Row(E, "All windows won but the holdout not opened is no pass", 'r = pick(api.verdict(pd.DataFrame({"won": [True]}), None, CFG), "holdout", "pass")',
        ["not opened", False], "high"),
    Row(A, "A benchmark without a value in the window is refused", 'api.versus_taxed_benchmark(grow("2024-01-01", "2024-03-01"), grow("2010-01-01", "2010-03-01"), CFG)',
        Raises("benchmark"), "high"),
    # --- overfitting
    Row(E, "Neighbours without a value count as worse", 'r = O.plateau(1.0, [1.0, None, float("nan"), float("-inf")], 0.0)', 0.25, "high"),
    Row(E, "A best setting without neighbours is refused, not passed", "O.plateau(1.0, [], 0.1)", Raises("neighbours"), "high"),
    Row(E, "Steady growth keeps all of its return out of sample", "r = O.retention(pd.Series([0.0005] * 1600), 20)", 1.0),
    Row(E, "A losing training span has no retention", "O.retention(pd.Series([-0.0005] * 1600), 20)", Raises("not positive"), "high"),
    Row(E, "Too few years for one fold are refused", "O.retention(pd.Series([0.0005] * 1511), 0)", Raises("fits")),
    Row(E, "Five years of training and one of testing are just enough", "r = O.retention(pd.Series([0.0005] * 1512), 0)", 1.0),
    Row(E, "More lifetime tries lower the deflated Sharpe", 'x = noise(1000, 1)[0]; s = [0.01, 0.03, 0.05, 0.02]; '
        'a, b, c = (O.deflated_sharpe(x, s, n) for n in (1, 10, 1000)); r = a > b > c', True, "high"),
    Row(E, "Flat returns have no deflated Sharpe", "O.deflated_sharpe(pd.Series([0.001] * 500), [0.1, 0.2], 5)", Raises("flat"), "high"),
    Row(E, "No lifetime try is refused", "O.deflated_sharpe(noise(500, 1)[0], [0.1, 0.2], 0)", Raises("at least 1")),
    Row(E, "Tries that are all the same prove nothing: PBO 1", "x = noise(400, 1); r = O.pbo(pd.concat([x[0]] * 4, axis=1))", 1.0, "high"),
    Row(E, "PBO on one try is refused", "O.pbo(noise(400, 1))", Raises("at least 2 tries")),
    Row(E, "The gate passes a value at its limit and names the check that fails",
        'g = api.overfitting(CFG).judge(matrix=noise(1600, 5), best_returns=pd.Series([0.0005, 0.0006] * 800), n=5, purge_sessions=20, best_value=1.0, '
        'neighbour_values=[1.0, 1.0, 1.0, 1.0, 0.0], tolerance=0.0); r = [g.checks["plateau"]["passed"], g.checks["plateau"]["value"]]', [True, 0.8], "high"),
    # --- the live weekly figures
    Row(E, "The money-weighted return of one year is the plain return", 'r = S.xirr([("2023-01-01", -100.0), ("2024-01-01", 110.0)])', 0.1),
    Row(E, "Money that only goes in has no return", 'r = S.xirr([("2023-01-01", -100.0), ("2024-01-01", -10.0)])', None),
    Row(M, "A stock bought back 28 days after its stop counts, on day 29 it does not",
        'f = lambda d: [(d, {"actions": [{"ticker": "A", "side": "BUY"}]})]; r = [S.bought_again(f("2026-01-29"), "A", date(2026, 1, 1)), '
        'S.bought_again(f("2026-01-30"), "A", date(2026, 1, 1))]', [True, False]),
    Row(M, "The stop a sale broke is the held position's, before the action's own",
        'r = S.stop_signals([("2026-01-01", {"positions": [{"ticker": "A", "stopPrice": 95}], "actions": [{"ticker": "A", "reason": "STOP", "bucket": "L", '
        '"detail": {"stopPrice": 90}}]})])["A"][0]["stopPrice"]', 95),
], tol=2e-6)
