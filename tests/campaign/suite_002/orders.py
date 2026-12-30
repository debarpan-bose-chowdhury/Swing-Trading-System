"""Suite 2, the risk manager's review of orders: one account, one day, one question each, the answer worked out by hand."""
# ruff: noqa: E501 - a row is one question and its answer

from __future__ import annotations

import math

from tests.campaign.suite_001.risk import PRELUDE as RISK
from tests.campaign.suite_002.ask import Raises, Row, table

# NAV 10,00,000 and every stock at 100: LargeCap 1,000 shares a name, open risk 1,20,000, cash buffer 20,000, a new buy 25,000 or more
PRELUDE = "import json, sys\n" + RISK + '''
from risk.core.drawdown import replay_drawdown, volatility_cap
from risk.core.account import Drawdown
NONE = {"none": "LargeCap"}
def rv(orders, a=None, **kw):
    return review(account(**(a or {})), orders, facts(**kw))
def got(v):
    return [[x.ticker, x.status, x.rule, x.qty_out] for x in v.verdicts]
def one(orders, a=None, **kw):
    return got(rv(orders, a, **kw))
STEPS = Drawdown("steps", None, None, ((0.10, 0.5), (0.20, 0.0)), 2, 1, None)
'''


def _refused(rule: str, ticker: str = "AAA") -> list:
    return [[ticker, "REFUSED", rule, 0]]


ROWS = [
    Row("market", "A buy inside every limit is approved whole", "r = one([B('AAA', 500)])", [["AAA", "APPROVED", None, 500]], "high"),
    Row("market", "A large company stops at 10% of NAV", "r = one([B('AAA', 1500)])", [["AAA", "TRIMMED", "NAME_CAP", 1000]], "high"),
    Row("market", "A small company stops at 6% of NAV, a mid-sized one at 8%", "r = one([B('AAA', 1500), B('BBB', 1500, p=2)], bucket={'AAA': 'SmallCap', 'BBB': 'MidCap'})", [["AAA", "TRIMMED", "NAME_CAP", 600], ["BBB", "TRIMMED", "NAME_CAP", 800]], "high"),
    Row("market", "A stock with no size group gets the smallest limit and a warning", "v = rv([B('AAA', 1500)], bucket=NONE); r = [got(v), list(v.warnings)]", [[["AAA", "TRIMMED", "NAME_CAP", 600]], ["UNKNOWN_BUCKET:AAA"]]),
    Row("market", "A top-up counts the shares already held", "r = one([B('AAA', 500)], holdings=[('AAA', 900, 100.0, 95.0)])", [["AAA", "TRIMMED", "NAME_CAP", 100]], "high"),
    Row("market", "A top-up trimmed below 10,000 is dropped", "r = one([B('AAA', 500)], holdings=[('AAA', 950, 100.0, 95.0)])", _refused("MIN_ORDER")),
    Row("market", "A name grown past its limit takes no buy and is not sold", "r = one([B('AAA', 100)], holdings=[('AAA', 1200, 100.0, 95.0)])", _refused("NAME_CAP")),
    Row("economist", "Open risk already used leaves the second buy what is left", "r = one([B('AAA', 1000, 0.0), B('BBB', 800, 50.0, 2)])", [["AAA", "APPROVED", None, 1000], ["BBB", "TRIMMED", "HEAT_CAP", 400]], "high"),
    Row("economist", "A buy cut by open risk below the smallest order is dropped", "r = one([B('AAA', 1000, 0.0), B('BBB', 800, 0.0, 2)])[1]", ["BBB", "REFUSED", "MIN_ORDER", 0]),
    Row("market", "An order is at most 1% of a day's traded value", "r = one([B('AAA', 1000)], adv={'AAA': 5e6})", [["AAA", "TRIMMED", "LIQUIDITY", 500]], "high"),
    Row("market", "A stock with no traded value on record is not bought", "v = rv([B('AAA', 1000)], adv={'BBB': 1e9}); r = [got(v), list(v.warnings)]", [_refused("LIQUIDITY"), ["NO_ADV:AAA"]]),
    Row("market", "The cash buffer is never spent", "r = one([B('AAA', 1000)], cash=51000.0)", [["AAA", "TRIMMED", "CASH", 310]], "high"),
    Row("market", "Charges count in the cash a buy needs", "r = one([B('AAA', 1000)], cash=51000.0, charges=Rate(b=0.01))", [["AAA", "TRIMMED", "CASH", 306]]),
    Row("market", "A sale pays for a buy listed before it", "r = one([B('AAA', 500), S('BBB', 500)], cash=20000.0, holdings=[('BBB', 1000, 100.0, 95.0)])", [["BBB", "APPROVED", None, 500], ["AAA", "APPROVED", None, 500]], "high"),
    Row("market", "The owner's largest order in rupees is kept", "r = one([B('AAA', 1000)], {'maxOrderInr': 30000})", [["AAA", "TRIMMED", "MAX_ORDER", 300]]),
    Row("market", "A sale uses up the day's orders but is itself never dropped", "r = one([B('AAA', 500), S('BBB', 500), S('CCC', 500, 2)], {'maxOrdersPerDay': 1}, holdings=[('BBB', 500, 100.0, 95.0), ('CCC', 500, 100.0, 95.0)])", [["BBB", "APPROVED", None, 500], ["CCC", "APPROVED", None, 500], ["AAA", "REFUSED", "MAX_ORDERS_PER_DAY", 0]]),
    Row("market", "With one order a day the most important buy wins, not the first listed", "r = one([B('AAA', 500, p=2), B('BBB', 500, p=1)], {'maxOrdersPerDay': 1})", [["BBB", "APPROVED", None, 500], ["AAA", "REFUSED", "MAX_ORDERS_PER_DAY", 0]]),
    Row("chaos", "The same stock bought twice in one list counts once", "r = one([B('AAA', 500), B('AAA', 500)])", [["AAA", "APPROVED", None, 500], ["AAA", "REFUSED", "BAD_ORDER", 0]], "high"),
    Row("chaos", "Quantities of zero, minus, a part share and true are refused", "r = [one([B('AAA', q)])[0][1:3] for q in (0, -5, 1.5, True)]", [["REFUSED", "BAD_ORDER"]] * 4, "high"),
    Row("chaos", "A side in small letters is refused, not guessed", "r = one([ProposedOrder('AAA', 'buy', 500, 'ENTRY', 1, 95.0)])", _refused("BAD_ORDER")),
    Row("chaos", "Stops at the price, below zero or not a number are refused", "r = [one([B('AAA', 500, s)])[0][2] for s in (100.0, -1.0, float('nan'), None)]", ["BAD_STOP", "BAD_STOP", "BAD_STOP", "NO_STOP"], "high"),
    Row("market", "A stock with no price today is not bought", "r = one([B('EEE', 500)])", _refused("NO_PRICE", "EEE")),
    Row("market", "A stock on the do-not-trade list can be sold, not bought", "r = one([B('AAA', 500), S('BBB', 500)], {'doNotTrade': ['AAA', 'BBB']}, holdings=[('BBB', 500, 100.0, 95.0)])", [["BBB", "APPROVED", None, 500], ["AAA", "REFUSED", "DO_NOT_TRADE", 0]]),
    Row("market", "A held stock moved to trade-to-trade is sold whole", "r = one([], holdings=[('AAA', 500, 100.0, 95.0)], s=surv({'T2T': ['AAA']}))", [["AAA", "RISK_SELL", "RISK_SURVEILLANCE", 500]], "high"),
    Row("market", "A held stock on ASM is not sold", "r = one([], holdings=[('AAA', 500, 100.0, 95.0)], s=surv({'ST': ['AAA'], 'LT': ['AAA']}))", []),
    Row("support", "Old lists sell nothing and stop every buy; the strategy's sale still goes", "r = one([B('BBB', 500), S('AAA', 500)], holdings=[('AAA', 500, 100.0, 95.0)], s=surv({'T2T': ['AAA']}, age=4))", [["AAA", "APPROVED", None, 500], ["BBB", "REFUSED", "NO_SURVEILLANCE_DATA", 0]], "high"),
    Row("support", "Lists of an unknown day count as old", "r = one([B('BBB', 500)], s=surv(age=None))", _refused("NO_SURVEILLANCE_DATA", "BBB"), "high"),
    Row("market", "A 5% price band stops a buy, a 10% band does not", "r = one([B('AAA', 500), B('BBB', 500, p=2)], s=surv(bands={'AAA': 5.0, 'BBB': 10.0}))", [["AAA", "REFUSED", "SURVEILLANCE", 0], ["BBB", "APPROVED", None, 500]]),
    Row("market", "Halted makes no order at all, sells-only makes sells", "h = [('BBB', 500, 100.0, 95.0)]; o = [B('AAA', 500), S('BBB', 500)]; r = [one(o, {'tradingState': s}, holdings=h) for s in ('halted', 'sellsOnly')]", [[["BBB", "REFUSED", "TRADING_STATE", 0], ["AAA", "REFUSED", "TRADING_STATE", 0]], [["BBB", "APPROVED", None, 500], ["AAA", "REFUSED", "TRADING_STATE", 0]]], "high"),
    Row("economist", "Above the invested limit the holding with most at risk is trimmed", "r = one([], {'maxInvestedPct': 0.5}, holdings=[('AAA', 3000, 100.0, 95.0), ('BBB', 3000, 100.0, 80.0)])", [["BBB", "RISK_SELL", "RISK_INVESTED_CAP", 1000]], "high"),
    Row("economist", "A holding with no stop counts as the riskiest", "r = one([], {'maxInvestedPct': 0.5}, holdings=[('AAA', 3000, 100.0, None), ('BBB', 3000, 100.0, 1.0)])", [["AAA", "RISK_SELL", "RISK_INVESTED_CAP", 1000]]),
    Row("support", "A suspended stock above the limit is reported, not sold", "v = rv([], {'maxInvestedPct': 0.5}, cash=400000.0, holdings=[('AAA', 6000, None, 95.0, 100.0)]); r = [got(v), sorted(v.warnings)]", [[], ["CAP_NOT_REACHED:100000", "NO_ROW:AAA"]]),
    Row("economist", "A 15% fall lowers the invested limit to 58.8%", "r = caps(account(), facts(twr=[('2026-01-01', 100.0), ('2026-01-02', 85.0)])).drawdown.cap", round(3.33 * 0.15 / 0.85, 6), "high"),
    Row("economist", "A 30% fall sells everything", "r = one([B('CCC', 500)], holdings=[('AAA', 500, 100.0, 95.0), ('BBB', 500, 100.0, 90.0)], twr=[('2026-01-01', 100.0), ('2026-01-02', 70.0)])", [["BBB", "RISK_SELL", "RISK_DRAWDOWN", 500], ["AAA", "RISK_SELL", "RISK_DRAWDOWN", 500], ["CCC", "REFUSED", "INVESTED_CAP", 0]], "high"),
    Row("market", "A sale above the holding is cut to it", "r = one([S('AAA', 900)], holdings=[('AAA', 500, 100.0, 95.0)])", [["AAA", "TRIMMED", "HELD_QTY", 500]]),
    Row("security", "The strategy can't sell the owner's shares or shares nobody holds", "r = one([S('AAA', 500), S('BBB', 500)], own=['AAA'])", [["AAA", "REFUSED", "OWN_PART", 0], ["BBB", "REFUSED", "NOT_HELD", 0]], "high"),
    Row("market", "A smaller strategy sale joins the forced sale; a buy of that stock is refused", "h = [('AAA', 500, 100.0, 95.0)]; s = surv({'T2T': ['AAA']}); r = [one([o], holdings=h, s=s) for o in (S('AAA', 200), B('AAA', 200))]", [[["AAA", "RISK_SELL", "RISK_SURVEILLANCE", 500], ["AAA", "MERGED", "MERGED_INTO_RISK_SELL", 0]], [["AAA", "RISK_SELL", "RISK_SURVEILLANCE", 500], ["AAA", "REFUSED", "RISK_OVERRIDE", 0]]]),
    Row("market", "A strategy sale of the whole holding replaces the forced one", "r = one([S('AAA', 500)], holdings=[('AAA', 500, 100.0, 95.0)], s=surv({'T2T': ['AAA']}))", [["AAA", "APPROVED", None, 500]]),
    Row("market", "A capital limit of 1,00,000 sizes buys on that, not on NAV", "r = one([B('AAA', 500)], {'capitalCapInr': 100000})", [["AAA", "TRIMMED", "NAME_CAP", 100]]),
    Row("architect", "A holding priced differently from the session stops the review", "r = one([], holdings=[('AAA', 500, 101.0, 95.0)], closes={'AAA': 100.0})", Raises("close"), "high"),
    Row("economist", "Steps: a 11% fall halves the limit, a 21% fall locks it at nothing", "r = [[(s := replay_drawdown(STEPS, [('2026-01-01', 100.0), ('2026-01-02', v)], set())).cap, s.rung, s.locked] for v in (89.0, 79.0)]", [[0.5, 1, False], [0.0, 2, True]]),
    Row("economist", "Steps: the limit comes back only on a rebalance day two weeks later", "t = [('2026-01-01', 100.0), ('2026-01-02', 89.0), ('2026-01-16', 95.0)]; r = [replay_drawdown(STEPS, t, d).cap for d in (set(), {'2026-01-16'})]", [0.5, 1.0]),
    Row("economist", "The volatility limit is the target over the realised yearly figure", "t = [('2026-01-01', 100.0), ('2026-01-02', 110.0), ('2026-01-05', 100.0)]; r = [volatility_cap(0.2, 2, t), volatility_cap(0.2, 3, t), volatility_cap(None, 2, t)]", [0.2 / (math.log(1.1) * math.sqrt(2) * math.sqrt(252)), 1.0, 1.0]),
    Row("chaos", "An index of zero or a day out of order stops the drawdown rule", "import itertools\nr = []\nfor t in ([('2026-01-01', 0.0)], [('2026-01-02', 1.0), ('2026-01-01', 1.0)]):\n    try:\n        replay_drawdown(account().drawdown, t, set()); r.append('taken')\n    except ValueError:\n        r.append('refused')", ["refused", "refused"]),
]

table("S2-RK", 45, "risk", "risk", PRELUDE, ROWS)
