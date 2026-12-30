"""Two layers, one answer: where the daily run, the backtest, the risk review and the reports each work a figure out, they must agree."""
# ruff: noqa: E501 - a row is one question and its answer

from tests.campaign.suite_002.ask import Row, table

LAYERS = '''
import math
from datetime import date, timedelta
from types import SimpleNamespace as NS
import numpy as np, pandas as pd
from backtest.engine import risk_facts as rf
from evaluator import api as ev
from evaluator.adapters import portfolio as evp
from evaluator.core import metrics as em, stats
from marketdata.api import Calendar, surveillance_lists
from marketdata.core.calendar import rebalance_dates
from portfolio import api as pf
from portfolio.core import charges as ch, fills as fl
from portfolio.core.book import Book, fold
from portfolio.core.events import Event
from portfolio.core.valuation import nav_row
from portfolio.sim import SimLedger, fifo_pieces
from risk.adapters import marketdata as rmd, portfolio as rpf
from risk.core.account import parse_account
from risk.core.drawdown import replay_drawdown
from risk.core.ports import Surveillance
from strategy_sdk.core import schedules as sch
NAN = math.nan
COSTS = pf.cost_model()
SIZES = (1.0, 999.99, 10_000.0, 66_666.67, 100_000.0, 2_500_000.0)
def spread(*values): return max(values) - min(values)
def fill(day, side, qty, price, charges=0.0, ticker="AAA"):
    cash = -qty * price - charges if side == "BUY" else qty * price - charges
    return {"trade_date": day, "ticker": ticker, "bucket": "LargeCap", "side": side, "qty": qty, "price": price, "charges": charges, "cash_delta": cash}
TRADES = [fill("2025-01-10", "BUY", 100, 200.0, 25.0), fill("2025-06-02", "BUY", 50, 260.0, 17.5), fill("2026-01-09", "SELL", 60, 300.0, 41.0),
          fill("2026-01-12", "SELL", 60, 290.0, 39.5), fill("2026-06-03", "SELL", 30, 210.0, 22.0)]
def ledger(trades=TRADES, paise=True):
    s = SimLedger(1_000_000.0, paise)
    for f in trades: s.apply(f, "x"); s.close_session()
    return s
def record(trades=TRADES):
    """The live record's book of the same trades."""
    es = [Event("live", "strategy", "2025-01-01", "CashFlow", "O", {"type": "OPENING", "amount": 1_000_000.0})]
    es += [Event("live", "strategy", f["trade_date"], "Buy" if f["side"] == "BUY" else "Sell", str(i),
                 {"ticker": f["ticker"], "qty": f["qty"], "price": f["price"], "charges": f["charges"], "cashDelta": f["cash_delta"]}, "FILL") for i, f in enumerate(trades)]
    b = fold(Book("live"), es); b.close_session(); return b
def cut(pieces): return [[p.buy_day, p.sell_day, p.qty, round(p.pnl, 6), p.long] for p in pieces]
def cut_frame(f): return [[r.buy_date, r.sell_date, r.qty, round(r.pnl, 6), r.long] for r in f.itertuples()]
CAL = Calendar({"2026-01-26": "holiday", "2026-03-31": "holiday", "2026-04-03": "holiday", "2026-05-01": "holiday", "2026-10-02": "holiday", "2026-11-08": "special",
                "2026-12-25": "holiday", "2026-02-01": "special"})
def span(first, last): a, b = date.fromisoformat(first), date.fromisoformat(last); return [a + timedelta(n) for n in range((b - a).days + 1)]
YEAR = span("2026-01-01", "2026-12-20")
def lists(*rows): return pd.DataFrame([dict(date="2026-12-29", list=l, symbol=s, stage=g) for l, s, g in rows], columns=["date", "list", "symbol", "stage"])
def both(*rows, asof="2026-12-29"):
    """The surveillance facts of one day's stored rows: as the daily run reads them, and as the backtest does."""
    f = lists(*rows)
    live = rmd.surveillance(NS(surveillance=lambda: f, calendar=lambda: CAL), asof)
    test = rf.surveillance({"data": surveillance_lists(f, "2026-12-29")}, asof, CAL)
    return [facts(live), facts(test)]
def facts(s): return {"out": {k: sorted(v) for k, v in s.exit_lists.items() if v}, "blocked": sorted(s.entry_blocked), "band": dict(s.band_pct), "age": s.age_days}
def bars(*rows): return pd.DataFrame([dict(symbol=s, date=d, close=c, volume=v) for s, d, c, v in rows], columns=["symbol", "date", "close", "volume"]).astype({"close": float, "volume": float})
def money(b, asof, n, t="AAA"):
    """The usual daily trade in rupees: [the daily run's, the backtest's]."""
    view = NS(bars=lambda names, start, end, adjust: b[b.symbol.isin(names) & (b.date <= end) & (b.date >= (start or ""))])
    x = b[b.symbol == t]
    feed = NS(ohlcv=lambda k: {"Close": x.close.to_numpy(), "Value": (x.close * x.volume).to_numpy()}, data=NS(dates={t: x.date.to_numpy(str)}))
    return [rmd.prices(view, [t], asof, n).adv_value.get(t), rf.median_value(feed, t, asof, n)]
def days(n, last="2026-12-29"):
    out, d = [], date.fromisoformat(last)
    while len(out) < n:
        if CAL.is_trading_day(d): out.append(d.isoformat())
        d -= timedelta(1)
    return out[::-1]
def path(*values): return pd.Series([float(v) for v in values], index=days(len(values)))
RULE = parse_account(open(sys.path[0] + "/backtest/config/accounts/default.json", encoding="utf-8").read()).drawdown
def fall(p): return replay_drawdown(RULE, list(p.items()), set())
'''

CHARGES = [
    Row("economist", "A buy costs the same in the sync, the review and the backtest", "a, b, c = pf.charges(), rpf.Charges(None), rf.Charges(COSTS); r = max(spread(a.total('BUY', n), b.buy(n), c.buy(n)) for n in SIZES)", 0, "high"),
    Row("economist", "A sale costs the same in the sync, the review and the backtest", "a, b, c = pf.charges(), rpf.Charges(None), rf.Charges(COSTS); r = max(spread(a.total('SELL', n), b.sell(n), c.sell(n)) for n in SIZES)", 0, "high"),
    Row("economist", "One order the sync books costs what the review counted", "a, b = pf.charges(), rpf.Charges(None); r = max(spread(a.group_total(s, [{'qty': q, 'price': 123.45}]), f(q * 123.45)) for q in (1, 7, 900) for s, f in (('BUY', b.buy), ('SELL', b.sell)))", 0, "high"),
    Row("economist", "A simulated buy is charged by the same model", "f, _ = fl.fill_action(COSTS, {'ticker': 'AAA', 'bucket': 'LargeCap', 'side': 'BUY', 'qty': 90}, 123.45, 1e9, 0); n = 90 * 123.45 * (1 + ch.slippage(COSTS, 'LargeCap', 1.0)); r = spread(f['charges'], rpf.Charges(None).buy(n))", 0, "high"),
    Row("economist", "A simulated sale is charged by the same model", "f, _ = fl.fill_action(COSTS, {'ticker': 'AAA', 'bucket': 'LargeCap', 'side': 'SELL', 'qty': 90}, 123.45, 0.0, 90); n = 90 * 123.45 * (1 - ch.slippage(COSTS, 'LargeCap', 1.0)); r = spread(f['charges'], rpf.Charges(None).sell(n))", 0, "high"),
    Row("economist", "The tax report adds back the transaction tax the sync charged", "r = evp.stt_pct() - COSTS['sttPct']", 0, "high"),
    Row("economist", "The backtest starts from the portfolio's cost model", "from backtest.config import run_costs\nr = run_costs({}) == COSTS", True, "high"),
    Row("economist", "Every size group the account names has a slippage of its own", "from marketdata.api import live_bucket_names\nr = sorted(set(live_bucket_names()) - set(COSTS['slippageBpsPerSide']))", [], "high"),
]

BOOKS = [
    Row("economist", "The record and the backtest's book hold the same shares at the same cost", "a, b = record().positions(), ledger().positions(); r = [[t, a[t].qty == b[t].qty, abs(a[t].avg - b[t].avg) < 1e-9, a[t].opened == b[t].opened] for t in sorted(set(a) | set(b))]", [], "high"),
    Row("economist", "With shares left over they agree too", "a, b = record(TRADES[:4]).position('AAA'), ledger(TRADES[:4]).position('AAA'); r = [a.qty, b.qty, spread(a.avg, b.avg), a.opened == b.opened]", [30, 30, 0, True], "high"),
    Row("economist", "The record and the backtest's book end with the same cash", "r = spread(record().cash, ledger().cash)", 0, "high"),
    Row("economist", "The record and the tax report cut the sales into the same pieces", "a, b = cut(record().pieces), cut_frame(fifo_pieces(pd.DataFrame(TRADES))); r = [a == b, len(a)]", [True, 4], "high"),
    Row("economist", "The profit of the pieces is the change in cash once all is sold", "r = [round(sum(p.pnl for p in record().pieces), 6), round(record().cash - 1_000_000, 6)]", [8555, 8555], "high"),
    Row("economist", "The live tax estimate and the backtest's tax of the same trades are equal", "j = pd.DataFrame([dict(trade_id=str(i), ticker='AAA', entry_date=p.buy_day, exit_date=p.sell_day, qty=p.qty, entry_price=p.buy_price, exit_price=p.sell_price, net_pl=p.pnl, source='FILLS') for i, p in enumerate(record().pieces)])\na = ev.tax_estimate(j, pd.DataFrame({'date': ['2026-06-30'], 'nav': [1e6]}), [], '2026-06-30'); b = ev.tax_by_year(pd.DataFrame(TRADES)); r = {y: spread(a[y]['estimatedTaxInr'], b[y]['taxInr']) for y in b}", {"2025-26": 0, "2026-27": 0}, "high"),
    Row("market", "Long term means the same to the record, the tax report and the holding's own note", "b = record(TRADES[:1]); v = b.position('AAA') and pf.view_of(b, '2026-01-12', {'AAA': 1.0}).holdings()['AAA'].lots[0].long_from; r = [v, [[pf.holding_is_long('2025-01-10', d), evp.is_long('2025-01-10', d), d >= v] for d in ('2026-01-10', '2026-01-11')]]", ["2026-01-11", [[False] * 3, [True] * 3]], "high"),
    Row("market", "The note and the rule agree around every 29 February", "r = [d.isoformat() for d in span('2024-02-25', '2024-03-05') for n in (364, 365, 366, 367) if pf.holding_is_long(d.isoformat(), (d + timedelta(n)).isoformat()) != ((d + timedelta(n)) > pf.anniversary(d))]", [], "high"),
    Row("economist", "Both books value the shares and the cash at the same worth", "a = pf.view_of(record(TRADES[:4]), '2026-01-12', {'AAA': 290.0}); b = ledger(TRADES[:4]).view('2026-01-12', {'AAA': 290.0}); r = [spread(a.nav, b.nav), round(a.nav - a.cash, 2)]", [0, 8700], "high"),
    Row("economist", "A half and half dividend leaves both with the same cash", "d = lambda b, p: b.apply(Event(p, 'strategy', '2026-01-13', 'Dividend', 'D', {'ticker': 'AAA', 'perShare': 1.335}, 'STORE_ACTION')); a, b = record(TRADES[:4]), ledger(TRADES[:4]).core; d(a, 'live'); d(b, 'backtest'); r = spread(a.cash, b.cash)", 0, "high"),
]

LISTS = [
    Row("market", "An empty surveillance day is the same to both", "a, b = both(('BAND', 'ZZZ', 20)); r = [a == b, b['blocked']]", [True, []], "high"),
    Row("market", "A stock on ASM blocks buys in both and is on the ASM list in both", "a, b = both(('ASM', 'AAA', 1)); r = [a == b, b['blocked']]", [True, ["AAA"]], "high"),
    Row("market", "A stage that could not be read (0) still blocks in both", "a, b = both(('ASM', 'AAA', 0), ('GSM', 'BBB', 0)); r = [a == b, b['blocked']]", [True, ["AAA", "BBB"]], "high"),
    Row("market", "GSM and trade-for-trade are exit lists in both", "a, b = both(('GSM', 'AAA', 2), ('T2T', 'BBB', 'BE')); r = [a == b, b['out']]", [True, {"GSM": ["AAA"], "T2T": ["BBB"]}], "high"),
    Row("market", "A 5% price band is the same number in both", "a, b = both(('BAND', 'AAA', 5), ('BAND', 'BBB', '2')); r = [a == b, b['band']]", [True, {"AAA": 5, "BBB": 2}], "high"),
    Row("market", "One stock on three lists is the same in both", "a, b = both(('ASM', 'AAA', 1), ('GSM', 'AAA', 1), ('BAND', 'AAA', 5)); r = [a == b, b['blocked'], sorted(b['out'])]", [True, ["AAA"], ["ASM", "GSM"]], "high"),
    Row("market", "Lists of Tuesday are two sessions old on Thursday in both", "r = [x['age'] for x in both(('ASM', 'AAA', 1), asof='2026-12-31')]", [2, 2], "high"),
    Row("market", "Over a weekend the lists age by sessions, not days, in both", "r = [x['age'] for x in both(('ASM', 'AAA', 1), asof='2027-01-04')]", [4, 4], "high"),
    Row("market", "No list at all is 'unknown' in both, never 'nothing is on it'", "a, b = (rmd.surveillance(NS(surveillance=lambda: lists(), calendar=lambda: CAL), '2026-12-29'), rf.surveillance(None, '2026-12-29', CAL)); r = [facts(a) == facts(b), a.age_days, a.asof]", [True, None, None], "high"),
]

CLOCK = [
    Row("market", "The strategy's weekly day is the calendar's on every day of the year", "r = [d.isoformat() for d in YEAR if sch.is_week_end(CAL, d) != (CAL.live_rebalance_date(d) == d)]", [], "high"),
    Row("market", "The risk review counts the same weekly days as the strategy", "a = rmd.rebalance_days(NS(calendar=lambda: CAL), '2026-01-01', '2026-12-18'); b = {d.isoformat() for d in span('2026-01-01', '2026-12-18') if sch.is_week_end(CAL, d)}; r = sorted(a ^ b)", [], "high"),
    Row("market", "The backtest's price days give the same weekly days", "n = pd.DatetimeIndex([pd.Timestamp(d) for d in YEAR if CAL.is_trading_day(d)]); a = {x.date() for x in rebalance_dates(n)}; b = {d for d in YEAR if sch.is_week_end(CAL, d)}; r = sorted(x.isoformat() for x in a ^ b)", [], "high"),
    Row("market", "The strategy's monthly day is the calendar's on every day of the year", "r = [d.isoformat() for d in YEAR if sch.is_month_end(CAL, d) != (CAL.live_rebalance_date(d) == d and CAL.scheduled(d, 'monthly'))]", [], "high"),
    Row("market", "The strategy's next session is the day the calendar places the order", "r = [d.isoformat() for d in YEAR if sch.next_session(CAL, d) != CAL.execution_date(d).isoformat()]", [], "high"),
    Row("market", "The year has twelve monthly days, all of them weekly days", "m = [d for d in span('2026-01-01', '2026-12-31') if sch.rebalances(CAL, d, 'monthly')]; r = [len(m), len({d.month for d in m}), all(sch.rebalances(CAL, d, 'weekly') for d in m)]", [12, 12, True], "high"),
    Row("market", "A Sunday session trades but is no weekly day and takes no order, in all three", "d = date(2026, 2, 1); r = [CAL.is_trading_day(d), sch.is_weekday_session(CAL, d), sch.is_week_end(CAL, d), '2026-02-01' in rmd.rebalance_days(NS(calendar=lambda: CAL), '2026-01-26', '2026-02-08'), sch.next_session(CAL, '2026-01-30')]", [True, False, False, False, "2026-02-02"], "high"),
    Row("market", "A text, a date and a timestamp of one day get one answer", "r = [sch.is_week_end(CAL, x) for x in ('2026-04-02', date(2026, 4, 2), pd.Timestamp('2026-04-02 15:30'))]", [True, True, True]),
]

TRADED = [
    Row("market", "The usual daily trade is the same in the daily run and the backtest", "r = money(bars(*[('AAA', d, 100.0 + i, 1000 + 7 * i) for i, d in enumerate(days(30))]), '2026-12-29', 20); r = [r[0] == r[1], r[0] > 0]", [True, True], "high"),
    Row("market", "A stock listed a week ago has the median of its few days in both", "r = money(bars(*[('AAA', d, 100.0, v) for d, v in zip(days(3), (10, 30, 20))]), '2026-12-29', 20)", [2000, 2000], "high"),
    Row("chaos", "A day with a close of zero or none is no day of trade in either", "r = money(bars(*[('AAA', d, c, 10) for d, c in zip(days(5), (100.0, 0.0, NAN, 300.0, 200.0))]), '2026-12-29', 3)", [2000, 2000], "high"),
    Row("chaos", "A day without a volume is left out by both", "r = money(bars(*[('AAA', d, 100.0, v) for d, v in zip(days(5), (10, 20, NAN, 30, 40))]), '2026-12-29', 3)", [3500, 3500], "high"),
    Row("market", "A day of no trade at all counts as zero rupees in both", "r = money(bars(*[('AAA', d, 100.0, v) for d, v in zip(days(3), (0, 0, 50))]), '2026-12-29', 3)", [0, 0], "high"),
    Row("market", "Neither sees a day after the session", "r = money(bars(*[('AAA', d, 100.0, v) for d, v in zip(days(4), (10, 20, 30, 9999))]), days(4)[2], 3)", [2000, 2000], "high"),
    Row("chaos", "A stock back after eight months without a trade has the same figure in both", "r = money(bars(*[('AAA', d, 100.0, 10) for d in days(20, '2026-04-10')], ('AAA', '2026-12-29', 100.0, 90)), '2026-12-29', 20)\nr = r[0] == r[1]", True, "high"),
    Row("chaos", "A stock that never traded has no figure in either", "r = money(bars(('BBB', '2026-12-29', 1.0, 1)), '2026-12-29', 20)", [None, None]),
]

WORTH = [
    Row("economist", "The fall the risk rule sees is the fall the report shows", "p = path(100, 110, 99, 104, 88, 120, 111); r = [round(fall(p).drawdown_pct, 4), round(1 - 111 / 120, 4)]", [0.075, 0.075], "high"),
    Row("economist", "The largest fall is the same in the live report and the backtest's", "p = path(100, 110, 99, 104, 88, 120, 111); m = ev.metrics(p, None); r = [m['maxDrawdown'], stats.perf(p.pct_change().dropna(), 0.0)['maxDrawdown']]", [-0.2, -0.2], "high"),
    Row("economist", "The days under water are the same in the live report and the backtest's", "p = path(100, 110, 99, 104, 88, 120, 111); r = ev.metrics(p, None)['timeUnderWaterDays'] == stats.drawdown_days(p)", True, "high"),
    Row("economist", "The index of the record grows as the value does", "p, prev, k = [1_000_000.0, 1_010_000.0, 985_000.0, 1_200_000.0], None, []\nfor i, v in enumerate(p): prev, _ = nav_row(f'2026-12-0{i + 1}', v * 0.7, v * 0.3, 0.0, prev); k.append(prev['twr_index'])\nr = [round(a, 8) == round(v / p[0], 8) for a, v in zip(k, p)]", [True] * 4, "high"),
    Row("economist", "Each year's return compounds to the whole of the run", "p = pd.Series(np.linspace(100, 180, 900), index=[d.isoformat() for d in span('2024-06-01', '2026-11-17')]); r = round(math.prod(1 + v for v in ev.per_year(p).values()), 4)", 1.8, "high"),
    Row("economist", "The metrics' yearly growth is the verdict's", "from evaluator.core.verdict import versus\np = path(*np.linspace(100, 130, 300)); s = ev.settings()['tax']['schedule']; v = versus(p, p, s, days=252, is_long=evp.is_long); r = v['cagr'] == ev.metrics(p, None)['cagr']", True, "high"),
    Row("economist", "Financial years are cut alike by the tax report and the estimate", "r = [ev.fy(d) for d in ('2026-03-31', '2026-04-01', '1999-12-31')]", ["2025-26", "2026-27", "1999-00"], "high"),
    Row("market", "A stock in two size groups counts in the first, as the groups are ordered", "g = {'LargeCap': ['AAA'], 'MidCap': ['AAA', 'BBB']}; r = rf.buckets(g, ['AAA', 'BBB', 'CCC'])", {"AAA": "LargeCap", "BBB": "MidCap"}),
    Row("market", "The daily run and the backtest put each stock in the same size group", "g = {'LargeCap': ['AAA'], 'MidCap': ['BBB'], 'SmallCap': ['CCC']}; r = dict(rmd.buckets(NS(universe=lambda k: g), ['AAA', 'CCC', 'ZZZ'])) == rf.buckets(g, ['AAA', 'CCC', 'ZZZ'])", True, "high"),
]

table("S4-AGC", 1, "charges in every layer", "backtest", LAYERS, CHARGES)
table("S4-AGB", 1, "the record and the backtest's book", "backtest", LAYERS, BOOKS)
table("S4-AGS", 1, "surveillance in both runs", "backtest", LAYERS, LISTS)
table("S4-AGD", 1, "days in every layer", "backtest", LAYERS, CLOCK)
table("S4-AGL", 1, "traded value in both runs", "backtest", LAYERS, TRADED)
table("S4-AGV", 1, "value and return in every layer", "backtest", LAYERS, WORTH)
