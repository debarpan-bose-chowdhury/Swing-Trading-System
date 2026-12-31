"""The market port's rules, size groups and memberships, the backtest's own book, the risk manager's forced sells, and splits only the prices show."""
# ruff: noqa: E501 - a row is one question and its answer

from tests.campaign.suite_002.ask import Raises, Row, table

PORT = '''
import pandas as pd
from strategy_sdk.contract import check_market_port
from tests.strategy_sdk.test_contract import DAYS, Port, check
def port(**methods): return type("P", (Port,), methods)()
def reshaped(change): return port(panel=lambda self, f, t, s, e: change(Port.panel(self, f, t, s, e)))
'''
BROKEN = "ContractBroken"
table("S6-CON", 1, "strategy", "strategy_sdk", PORT, [
    Row("architect", "A market port that keeps every rule passes", "r = check(Port())", None, "high"),
    Row("data", "A size group holding a number for a stock's name is named", "check(port(universe=lambda self, k, rules, day: {'LargeCap': [1]}))", Raises("universe", BROKEN)),
    Row("data", "A stock list holding a number is named", "check(port(symbols=lambda self: {'A', 1}))", Raises("symbols", BROKEN)),
    Row("data", "A day written the Indian way round is refused", "check(reshaped(lambda f: f.set_axis(['21-09-2026', '22-09-2026', '23-09-2026'][:len(f)])))", Raises("not ISO day", BROKEN)),
    Row("data", "The same day twice is refused", "check(reshaped(lambda f: pd.concat([f, f.iloc[-1:]])))", Raises("each day once", BROKEN), "high"),
    Row("data", "Rows from before the start asked for are refused", "check(port(panel=lambda self, f, t, s, e: Port.panel(self, f, t, None, e)))", Raises("before its start", BROKEN)),
    Row("data", "Columns in another order than asked are refused: a price would go to another stock", "check(reshaped(lambda f: f[f.columns[::-1]]))", Raises("in order", BROKEN), "high"),
    Row("data", "A bar without a close is refused", "check(port(bars=lambda self, t, s, e: Port.bars(self, t, s, e).assign(close=float('nan'))))", Raises("no close", BROKEN)),
    Row("data", "A check that saw no bar at all does not pass", "check_market_port(Port(), DAYS[-1], ['NONE'], 'NIFTY 50')", Raises("none of the tickers", BROKEN)),
    Row("data", "An index without closes is refused", "check(port(index_closes=lambda self, n, s, e: Port.index_closes(self, n, s, e).iloc[:0]))", Raises("not a series with rows", BROKEN)),
    Row("support", "A look into the future refused with the wrong error is named as a broken rule", "def cut(self, end):\n    if end > DAYS[-1]: raise KeyError(end)\ncheck(port(_cut=cut))", Raises("LookaheadRefused", BROKEN), "low"),
    Row("data", "A port that can't say its first day, though it has closes, is refused", "check(port(first_day=lambda self: None))", Raises("first_day", BROKEN)),
])

CAPS = '''
import pandas as pd
from marketdata.core import universe as un
D = [f"2026-01-{n:02d}" for n in range(1, 11)]  # 1 January 2026 is a Thursday
def rules(days=365, **first): return {"minInceptionDays": days, "capBuckets": [{"name": "Large", "minMarketCap": 100, "topN": 2} | first, {"name": "Small", "minMarketCap": 10, "topN": 2}]}
def ask(x): return un.check_live_rules(x, "liveBuckets")
def traded(**v): return pd.DataFrame([(s, d, float(x)) for s, xs in v.items() for d, x in zip(D, xs) if x is not None], columns=["symbol", "date", "value"])
def members(v, sizes={"Large": 1}, window=10, least=3, exclude=None, dates=(D[-1],), **k): return un.pit_membership(v, sizes, window, least, exclude, dates=dates, **k)
'''
table("S6-CAP", 1, "marketdata", "marketdata", CAPS, [
    Row("architect", "Good size group settings give the groups' names", "r = ask(rules())", ["Large", "Small"], "high"),
    Row("chaos", "True is no number of days", "ask(rules(True))", Raises("minInceptionDays")),
    Row("chaos", "A floor that is not a number is refused", "ask(rules(minMarketCap=float('nan')))", Raises("minMarketCap")),
    Row("chaos", "Two groups with one floor are refused: one would stay empty", "ask(rules(minMarketCap=10))", Raises("same floor")),
    Row("chaos", "A group of no stocks is refused", "ask(rules(topN=0))", Raises("topN")),
    Row("chaos", "A group of 2.0 stocks is refused", "ask(rules(topN=2.0))", Raises("topN")),
    Row("chaos", "Two groups of one name are refused", "ask(rules(name='Small'))", Raises("name")),
    Row("support", "Missing group settings are said to be missing, and where", "ask(None)", Raises("liveBuckets: missing")),
    Row("market", "Only the newest day's market caps count: a stock gone from them is gone", "c = pd.DataFrame([('A', '2025-12-29', 500), ('B', '2025-12-30', 500)], columns=['symbol', 'date', 'market_cap']); i = pd.DataFrame({'symbol': ['A', 'B'], 'listed': '2000-01-01'}); r = un.live_buckets(c, i, '2025-12-31', rules())['Large']", ["B"], "high"),
    Row("chaos", "A stock twice in the list of stocks is refused", "c = pd.DataFrame([('A', D[0], 500)], columns=['symbol', 'date', 'market_cap']); un.live_buckets(c, pd.DataFrame({'symbol': ['A', 'A'], 'listed': '2000-01-01'}), D[0], rules())", Raises("duplicate")),
    Row("data", "On a day both names of a renamed company traded the larger value counts", "p = un.value_panel(traded(OLD=[100], NEW=[30, 50]), {'OLD': 'NEW'}); r = {c: p[c].tolist() for c in p}", {"NEW": [100.0, 50.0]}),
    Row("economist", "Ranks count on through the groups", "r = members(traded(A=[40] * 10, B=[30] * 10, C=[20] * 10, E=[10] * 10), {'Large': 2, 'Small': 2}).table[['bucket', 'symbol', 'rank']].values.tolist()", [["Large", "A", 1], ["Large", "B", 2], ["Small", "C", 3], ["Small", "E", 4]], "high"),
    Row("economist", "A company that stopped trading leaves its place to the next, and the hole is counted", "m = members(traded(A=[100] * 4, B=[50] * 10)); r = [m.at(D[-1]), m.holes]", [{"Large": ["B"]}, {"2026-01-10": 1}], "high"),
    Row("economist", "A halt of five days is no death", "m = members(traded(A=[100] * 5, B=[50] * 10)); r = [m.at(D[-1]), m.holes]", [{"Large": ["A"]}, {"2026-01-10": 0}]),
    Row("market", "A rights entitlement is no company, however much it trades", "v = traded(A=[50] * 10, X=[900] * 10); v['symbol'] = v.symbol.replace('X', 'X-RE'); r = members(v, exclude='-RE$').at(D[-1])", {"Large": ["A"]}, "high"),
    Row("market", "A renamed company keeps its trading history", "v = traded(OLD=[90] * 5, NEW=[None] * 5 + [90] * 5, B=[50] * 10); r = [members(v, least=8, final=f).at(D[-1])['Large'] for f in (None, {'OLD': 'NEW'})]", [["B"], ["NEW"]], "high"),
    Row("market", "Without dates asked, the list is drawn on each week's last weekday", "r = members(traded(A=[5] * 10), least=1, dates=None).days", ["2026-01-02", "2026-01-09"]),
    Row("economist", "A list holds until the day of the next one", "m = members(traded(A=[100] * 5 + [1] * 5, B=[50] * 10), window=2, least=1, dates=[D[2], D[9]]); r = [m.at(D[8])['Large'], m.at(D[9])['Large']]", [["A"], ["B"]], "high"),
    Row("architect", "Of two equals the same one is chosen, whatever the order of the rows", "v = traded(A=[7] * 10, B=[7] * 10); r = members(v).at(D[-1]) == members(v.iloc[::-1].reset_index(drop=True)).at(D[-1])", True),
    Row("chaos", "A look at nobody's trading is refused", "members(traded(A=[1] * 10), scope_top=0)", Raises("scope_top")),
    Row("architect", "The mark of a list does not depend on its rows' order", "t = members(traded(A=[2] * 10, B=[1] * 10), {'Large': 2}).table; r = un.Membership(t, ['Large']).hash_bytes() == un.Membership(t.iloc[::-1], ['Large']).hash_bytes()", True),
])

SIM = '''
from types import SimpleNamespace as NS
import pandas as pd
from portfolio.sim import FILL_COLS, SimLedger, fifo_pieces
S = ["2026-01-05", "2026-01-06", "2026-01-07", "2026-01-08", "2026-01-09"]
def F(t, side, qty, price, day=S[0], charges=0.0):
    sign = -1 if side == "BUY" else 1
    return dict(ticker=t, side=side, qty=qty, price=price, date=day, charges=charges, bucket="LargeCap", cash_delta=sign * qty * price - charges)
def led(*fills):
    x = SimLedger(100_000.0, True)
    for f in fills: x.apply(f, "ENTRY"); x.close_session()
    return x
ONE = F("AAA", "BUY", 10, 100.0)
def feed(last=S[0], rows=()): return NS(last_date=lambda t: last, last_close=lambda t: 100.0, has_row=lambda t, d: d in rows)
def gone(x, day, grace=0, cut=0.5, f=None): return x.delist(day, f or feed(), grace, cut, S)
def pay(day=S[1], t="AAA", amount=2.5): return NS(by_date={day: [(t, amount)]})
def pieces(*rows): return fifo_pieces(pd.DataFrame([(d, t, "LargeCap", s, q, p, c, "") for t, s, q, p, d, c in rows], columns=FILL_COLS))
'''
table("S6-SIM", 1, "backtest", "backtest", SIM, [
    Row("architect", "Today's buy counts as held at once, and is in the book after the close", "x = led(); x.apply(ONE, 'ENTRY'); a = [x.held('AAA'), len(x.book())]; x.close_session(); r = a + [len(x.book())]", [10, 0, 1], "high"),
    Row("chaos", "More than is held can't be sold", "led(ONE, F('AAA', 'SELL', 11, 100.0, S[1]))", Raises("AAA"), "high"),
    Row("chaos", "A trade without a day is refused", "led(ONE | {'date': None})", Raises("date")),
    Row("chaos", "A price that is not a number is refused, and nothing changes", "x = led()\ntry: x.apply(F('AAA', 'BUY', 10, float('nan')), 'ENTRY'); no = False\nexcept ValueError: no = True\nr = [no, len(x.fills), x.cash]", [True, 0, 100000.0], "high"),
    Row("market", "Two buys make one average price", "x = led(ONE, F('AAA', 'BUY', 10, 120.0, S[1])); r = x.book()[['ticker', 'qty', 'avg_price', 'entry_date']].values.tolist()", [["AAA", 20, 110.0, "2026-01-05"]], "high"),
    Row("market", "A dividend is paid on the shares held", "x = led(ONE); d = x.credit_dividends(pay(), S[1]); r = [d[0]['qty'], d[0]['amountInr'], x.cash]", [10, 25.0, 99025.0], "high"),
    Row("market", "A dividend of a stock not held pays nothing", "x = led(ONE); r = [x.credit_dividends(pay(t='BBB'), S[1]), x.cash]", [[], 99000.0]),
    Row("market", "Shares sold the day before the ex-date earn no dividend", "x = led(ONE, F('AAA', 'SELL', 10, 100.0, S[1])); r = [x.credit_dividends(pay(S[2]), S[2]), x.cash]", [[], 100000.0], "high"),
    Row("architect", "Dividends come before the day's trades, or not at all", "x = led(); x.apply(ONE, 'ENTRY'); x.credit_dividends(pay(), S[1])", Raises("before the session", "RuntimeError")),
    Row("market", "A vanished stock is sold the next session at half its last price", "x = led(ONE); d = gone(x, S[1]); r = [d[0]['price'], d[0]['qty'], x.cash, x.held('AAA')]", [50.0, 10, 99500.0, 0], "high"),
    Row("market", "With two days' grace it goes on the third day without a price", "x = led(ONE); r = [len(gone(x, d, 2)) for d in S[1:4]]", [0, 0, 1], "high"),
    Row("support", "During the grace the stock is named", "x = led(ONE); gone(x, S[1], 2); r = x.warnings", ["DELIST_GRACE:AAA"]),
    Row("market", "A stock that trades again later is not written off", "x = led(ONE); d = gone(x, S[3], 2, f=feed(S[4])); r = [d, x.warnings, x.held('AAA')]", [[], ["DELIST_GRACE:AAA"], 10], "high"),
    Row("chaos", "A stock with no prices at all is never written off by guess", "x = led(ONE); r = [gone(x, S[3], f=feed(None)), x.held('AAA')]", [[], 10]),
    Row("economist", "A whole loss brings no cash", "x = led(ONE); gone(x, S[1], cut=1.0); r = [x.cash, x.held('AAA')]", [99000.0, 0], "high"),
    Row("market", "The oldest shares are sold first", "p = pieces(('AAA', 'BUY', 10, 100.0, '2026-01-01', 0.0), ('AAA', 'BUY', 10, 120.0, '2026-02-02', 0.0), ('AAA', 'SELL', 15, 130.0, '2026-03-02', 0.0)); r = p[['buy_date', 'qty', 'pnl']].values.tolist()", [["2026-01-01", 10, 300.0], ["2026-02-02", 5, 50.0]], "high"),
    Row("market", "The charges of both sides come off the profit", "r = pieces(('AAA', 'BUY', 10, 100.0, '2026-01-01', 10.0), ('AAA', 'SELL', 10, 110.0, '2026-03-02', 11.0)).pnl.tolist()", [79.0], "high"),
    Row("economist", "Exactly twelve months is short term, a day more is long term", "r = [bool(pieces(('AAA', 'BUY', 1, 100.0, '2025-01-10', 0.0), ('AAA', 'SELL', 1, 110.0, d, 0.0)).long.iloc[0]) for d in ('2026-01-10', '2026-01-11')]", [False, True], "high"),
    Row("chaos", "A sale of more than was bought realises only what was bought", "r = pieces(('AAA', 'BUY', 10, 100.0, '2026-01-01', 0.0), ('AAA', 'SELL', 15, 110.0, '2026-03-02', 0.0)).qty.tolist()", [10]),
    Row("support", "Each piece points to its own buy and sale", "p = pieces(('AAA', 'BUY', 1, 1.0, '2026-01-01', 0.0), ('BBB', 'BUY', 1, 1.0, '2026-01-01', 0.0), ('BBB', 'SELL', 1, 2.0, '2026-01-02', 0.0)); r = p[['ticker', 'buy_row', 'sell_row']].values.tolist()", [["BBB", 1, 2]]),
    Row("market", "A sale carries the day the holding began", "r = led(ONE, F('AAA', 'BUY', 5, 100.0, S[1]), F('AAA', 'SELL', 15, 100.0, S[2])).fills[-1]['book_entry_date']", "2026-01-05"),
    Row("market", "Sold out and bought again, the holding begins anew", "x = led(ONE, F('AAA', 'SELL', 10, 100.0, S[1]), F('AAA', 'BUY', 4, 90.0, S[3])); r = x.book()[['qty', 'avg_price', 'entry_date']].values.tolist()", [[4, 90.0, "2026-01-08"]], "high"),
])

FORCED = '''
from risk.core.checks import State
from risk.core.forced import forced_sells
from tests.risk.factory import account, facts, held, surveillance
def go(holdings, cap=0.5, sells={}, **k):
    s = State.start(account(), facts(holdings=holdings, **k), cap)
    return [[[o.ticker, o.qty] for o in forced_sells(s, "RISK_DRAWDOWN", sells)], s.warnings]
def flagged(*t): return surveillance(exit_lists={"T2T": frozenset(t)})
'''
table("S6-FRC", 1, "risk", "risk", FORCED, [
    Row("market", "Six lakh held where five are allowed: one lakh is sold", "r = go([held('AAA', 6000)])", [[["AAA", 1000]], []], "high"),
    Row("market", "Exactly at the limit nothing is sold", "r = go([held('AAA', 5000)])", [[], []], "high"),
    Row("market", "A part share is rounded up, so the limit is really met", "r = go([held('AAA', 2000, 333.0, 300.0)])", [[["AAA", 499]], []]),
    Row("market", "A holding without a stop goes first", "r = go([held('AAA', 3000), held('BBB', 3000, stop=None)])", [[["BBB", 1000]], []], "high"),
    Row("market", "Of two equal risks the smaller company goes first", "r = go([held('AAA', 3000), held('BBB', 3000)], bucket={'AAA': 'LargeCap', 'BBB': 'SmallCap'})", [[["BBB", 1000]], []]),
    Row("market", "What the strategy sells anyway is counted first", "r = go([held('AAA', 6000)], sells={'AAA': 1000})", [[], []], "high"),
    Row("market", "A strategy sale and the cut of one stock become one sale", "r = go([held('AAA', 6000)], sells={'AAA': 400})", [[["AAA", 1000]], []], "high"),
    Row("market", "A cut too small to trade is not made, and said", "r = go([held('AAA', 5050)])", [[], ["CAP_NOT_REACHED:5000"]]),
    Row("market", "A suspended stock can't be sold, counts all the same, and it is said", "r = go([held('AAA', 6000, None)])", [[], ["NO_ROW:AAA", "CAP_NOT_REACHED:100000"]], "high"),
    Row("chaos", "A book worth nothing is no reason to sell everything", "r = go([held('AAA', 100)], nav=0.0)", [[], ["NO_CAPITAL"]], "high"),
    Row("market", "The owner's own shares on a watch list are named, never sold", "r = go([held('AAA', 100)], own=['OWN'], surv=flagged('AAA', 'OWN'))", [[["AAA", 100]], ["OWN_PART_FLAGGED:OWN"]], "high"),
    Row("market", "A sale for the watch list counts towards the limit", "r = go([held('AAA', 2000), held('BBB', 5000)], surv=flagged('AAA'))", [[["AAA", 2000]], []], "high"),
    Row("market", "With nothing allowed everything goes, the largest risk first", "r = go([held('AAA', 100), held('BBB', 200)], 0.0)", [[["BBB", 200], ["AAA", 100]], []], "high"),
])

VET = '''
from types import SimpleNamespace as NS
import pandas as pd
from marketdata.core.models import Action
from marketdata.services import actions as A
from news.core.models import Verdict
DAY, ASKED = "2026-06-10", []
def split(day=DAY, ratio=2.0, source=A.TAPE_SOURCE, kind="split"): return Action("AAA", day, kind, None if kind == "dividend" else ratio, 5.0 if kind == "dividend" else None, source)
def run(verdict=Verdict(None, 0.0), stored=(), value=None):
    def news(claim): ASKED.append(claim.symbol); return verdict
    bars = pd.DataFrame({"value": [] if value is None else [value]}, dtype=float)
    store = NS(actions=lambda *a: list(stored), instruments=lambda kind: pd.DataFrame({"symbol": ["AAA"], "instrument_id": [1], "name": ["Triple A"]}), bars=lambda *a: bars)
    return NS(store=store, news=news)
def vet(rn, *actions, **k):
    out, told = A.vet(rn, [A.Batch("x", list(actions))], **k)
    return [[a.kind, a.source] for b in out for a in b.actions] + [len(told), len(ASKED)]
'''
table("S6-VET", 1, "marketdata", "marketdata", VET, [
    Row("market", "A split seen in the prices three days from the listed one is that split, and the press is not asked", "r = vet(run(), split(), split('2026-06-07', source='nse'))", [["split", "nse"], 0, 0], "high"),
    Row("market", "So is one the store already holds", "r = vet(run(stored=[split('2026-06-12', source='nse')]), split())", [0, 0], "high"),
    Row("market", "A dividend near by explains no halved price: the press is asked", "r = vet(run(), split(), split('2026-06-09', source='nse', kind='dividend'))", [["dividend", "nse"], 1, 1], "high"),
    Row("market", "A split the press calls a demerger is stored as a demerger", "r = vet(run(Verdict('demerger', 0.8)), split())", [["demerger", "news"], 1, 1], "high"),
    Row("performance", "The press is not asked about a stock hardly traded, and a doubtful split stays out", "r = vet(run(Verdict('split', 0.9), value=1000.0), split(), least_value=1e6)", [1, 0]),
    Row("performance", "With no split from the prices nobody is asked", "r = vet(run(), split(source='nse'))", [["split", "nse"], 0, 0]),
])
