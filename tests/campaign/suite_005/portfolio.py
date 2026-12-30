"""The portfolio's parts nobody asked yet: what a ticker is, worth and view, contracts, the copies for Excel, simulated days, the sync's helpers and its task."""
# ruff: noqa: E501 - a row is one question and its answer

from tests.campaign.suite_002 import money
from tests.campaign.suite_002.ask import Raises, Row, table

BASE = money.PRELUDE + '''
import tempfile
from pathlib import Path
from portfolio.core import valuation as val
from portfolio.core.view import view_of
FUT, CE, GOLD = "NFO:X31DEC26FUT", "NFO:X31DEC26100CE", "MCX:GOLD31DEC26FUT"
'''
N_ROWS = [
    Row("market", "A contract's kind is read from its symbol when the reply has none", "r = [ins.segment('NFO', '', s, False) for s in ('NIFTY31DEC2623000CE', 'NIFTY31DEC2623000PE', 'NIFTY31DEC26FUT')]", ["OPT", "OPT", "FUT"], "high"),
    Row("market", "Currency and commodity contracts pay their own charges", "r = [ins.segment('CDS', 'FUTCUR', 'X', False), ins.segment('CDS', 'OPTCUR', 'X', False), ins.segment('MCX', 'FUTCOM', 'X', False), ins.segment('MCX', 'OPTFUT', 'X', False)]", ["CUR_FUT", "CUR_OPT", "COM_FUT", "COM_OPT"], "high"),
    Row("market", "RELIANCE ends in CE and is still a share", "r = [ins.is_option('RELIANCE'), ins.segment('NSE', '', 'RELIANCE', True), ins.is_option('NFO:RELIANCE31DEC26FUT'), ins.is_delivery('RELIANCE')]", [False, "DELIVERY", False, True], "high"),
    Row("data", "An expiry is read in each form Angel One writes", "r = [ins.expiry(x, 'X') for x in ('26DEC2026', '26-Dec-2026', '2026-12-26', '26DEC26', ' 26dec2026 ')]", ["2026-12-26"] * 5),
    Row("market", "A contract whose expiry nobody knows never expires by itself", "r = [ins.expired('', '2030-01-01', t) for t in (FUT, GOLD)]", [False, False]),
    Row("architect", "An intraday trade names its share and a share with & survives the trip", "r = [ins.underlying(ins.intraday('M&M')), ins.is_intraday('M&M'), ins.can_short(ins.intraday('M&M')), ins.can_short('M&M'), ins.underlying(FUT)]", ["M&M", False, True, False, "NFO:X31DEC26FUT"]),
]

V_ROWS = [
    Row("economist", "The first day's index is 1", "row, jump = val.nav_row('2026-01-01', 60000, 40000, 100000, None); r = [row['nav'], row['twr_index'], jump]", [100000, 1.0, False]),
    Row("economist", "Money paid in on a day of gain counts for nothing in the return", "row, _ = val.nav_row('2026-01-02', 90000, 31000, 10000, {'nav': 100000, 'twr_index': 1.1}); r = [row['nav'], row['twr_index']]", [121000, 1.221], "high"),
    Row("economist", "The index carries on after all the money was taken out and some paid in again", "row, _ = val.nav_row('2026-01-02', 0, 0, -130000, {'nav': 130000, 'twr_index': 1.3}); a = row['twr_index']; row, _ = val.nav_row('2026-01-05', 0, 50000, 50000, row); r = [a, row['twr_index']]", [1.3, 1.3]),
    Row("support", "A move of over 15% without a flow is a warning, one of 14% is not", "p = {'nav': 100000, 'twr_index': 1.0}; r = [val.nav_row('d', n, 0, f, p)[1] for n, f in ((114000, 0), (116000, 0), (84000, 0), (86000, 0), (150000, 50000))]", [False, True, True, False, False], "high"),
    Row("economist", "Flows count after the last value up to today, that day's included", "f = [('2026-01-01', 1), ('2026-01-02', 10), ('2026-01-05', 100), ('2026-01-06', 1000)]; r = val.flow_between(f, '2026-01-01', '2026-01-05')", 110.0, "high"),
    Row("data", "A stock without a close is valued at its last known one and named", "r = val.positions_value({'AAA': 10, 'BBB': 2, 'CCC': 1}, {'AAA': 100.0}, {'BBB': 50.0})", [1100.0, ["BBB", "CCC"]]),
    Row("economist", "A lot bought on 29 February is long term from 1 March", "b = book(buy('AAA', 1, 100, '2024-02-29'), buy('BBB', 1, 100, '2025-01-10')); h = view_of(b, '2025-01-10', {}).holdings(); r = [h['AAA'].lots[0].long_from, h['BBB'].lots[0].long_from]", ["2025-03-01", "2026-01-11"], "high"),
    Row("market", "A short contract is worth less than nothing and gains as the price falls", "b = book(sell(FUT, 50, 10, '2026-12-01', 'own')); h = view_of(b, '2026-12-02', {FUT: 8.0}).own_holdings()[FUT]; r = [h.qty, h.value, h.unrealised, h.unrealised_pct, h.lots[0].unrealised]", [-50, -400.0, 100.0, 0.2, 100.0], "high"),
    Row("data", "The price is the close, then the last close, then Angel One's, then the cost", "b = book(*[buy(t, 1, 10, '2026-01-01') for t in ('A', 'B', 'C', 'D')]); h = view_of(b, '2026-01-02', {'A': 11.0}, (), {'A': 1.0, 'B': 12.0}, {'A': 1.0, 'B': 1.0, 'C': 13.0}).holdings(); r = [[x.value, x.priced] for x in h.values()]", [[11.0, "close"], [12.0, "last"], [13.0, "broker"], [10.0, "cost"]], "high"),
    Row("economist", "The owner's shares are shown and never part of the strategy's value", "b = book(buy('AAA', 10, 100, '2026-01-01'), buy('BBB', 10, 100, '2026-01-01', 'own')); v = view_of(b, '2026-01-02', {'AAA': 110.0, 'BBB': 500.0}); r = [v.positions_value, v.cash, v.nav, sorted(v.own_holdings())]", [1100.0, 99000.0, 100100.0, ["BBB"]], "high"),
    Row("market", "Cash after the open orders counts each side's charges", "b = book(buy('AAA', 10, 100, '2026-01-01'), want('AAA', 'SELL', 10, '2026-01-02', '2026-01-05', '2026-01-09'), want('BBB', 'BUY', 5, '2026-01-02', '2026-01-05', '2026-01-09')); r = view_of(b, '2026-01-05', {}).cash_after_orders(lambda t: 200.0, lambda side, v: 10.0)", 99980.0),
    Row("architect", "A view in the middle of a session is refused", "b = Book('t', 1000.0); b.apply(buy('AAA', 1, 100, '2026-01-01')); r = view_of(b, '2026-01-01', {})", Raises("unsettled", "RuntimeError")),
]

CONTRACTS = BASE + '''
from portfolio.services.sync import converted
END = {FUT: "2026-12-31", CE: "2026-12-31", GOLD: "2026-12-31"}
def gap(b, seen, day="2026-12-28", price=None):
    e, lines = rc.reconcile_contracts(b, seen, END, day, "run", lambda t: price)
    return [[[x.kind, x.get("qty"), x.get("price"), x.source] for x in e], [s.split()[0] for s in lines]]
def close(b, day="2026-12-31", price=None):
    return [[x.get("ticker"), x.kind, x.get("qty"), x.get("price")] for x in rc.close_expired(b, END, day, "run", lambda t: price)[0]]
def long(t, n=50, p=10): return book(buy(t, n, p, "2026-12-01", "own"))
def short(t, n=50, p=10): return book(sell(t, n, p, "2026-12-01", "own"))
'''
C_ROWS = [
    Row("market", "A contract only the broker shows is bought at its last price as an estimate", "r = gap(book(), {FUT: (50, '2026-12-31')}, price=12.0)", [[["Buy", 50, 12.0, "ESTIMATED"]], ["CONTRACT_GAP"]], "high"),
    Row("market", "A long that became a short is one sale through zero", "r = gap(long(FUT), {FUT: (-25, '2026-12-31')}, price=12.0)[0]", [["Sell", 75, 12.0, "ESTIMATED"]], "high"),
    Row("market", "A contract gone from the broker is sold at its cost when no price is known", "r = gap(long(FUT), {})[0]", [["Sell", 50, 10.0, "ESTIMATED"]]),
    Row("data", "A last price of zero is a price, not a missing one", "r = gap(long(CE), {}, price=0.0)[0]", [["Sell", 50, 0.0, "ESTIMATED"]]),
    Row("support", "A new contract without any price is named and not booked", "r = gap(book(), {FUT: (50, '2026-12-31')})", [[], ["CONTRACT_UNPRICED"]], "high"),
    Row("market", "On its expiry day a contract is left to the expiry, not booked as a gap", "r = [gap(long(FUT), {}, day='2026-12-31')[0], len(gap(long(GOLD), {}, day='2026-12-31')[0])]", [[], 1]),
    Row("market", "A sold option that expires worthless is bought back at zero", "r = close(short(CE))", [["NFO:X31DEC26100CE", "Buy", 50, 0.0]], "high"),
    Row("market", "Gold's contract is closed the day after its expiry, NSE's on the day", "r = [close(long(GOLD), d) for d in ('2026-12-31', '2027-01-01')] + [close(long(FUT), d) for d in ('2026-12-30', '2026-12-31')]", [[], [["MCX:GOLD31DEC26FUT", "Sell", 50, 10.0]], [], [["NFO:X31DEC26FUT", "Sell", 50, 10.0]]], "high"),
    Row("market", "An intraday buy kept overnight becomes the owner's shares at the same cost, no profit", "t = 'INTRADAY:AAA'; b = book(buy(t, 10, 100, '2026-01-01', 'own', c=5.0))\nfor e in converted(b, '2026-01-01', 'run'): b.apply(Event('t', e.part, e.day, e.kind, e.key, dict(e.payload), e.source))\nb.close_session(); l = b.position('AAA', 'own').lots[0]; r = [pos(b, t, 'own'), pos(b, 'AAA', 'own'), l.cps, sum(p.pnl for p in b.pieces), b.cash]", [None, [10, 100.0], 0.5, 0.0, 100000.0], "high"),
    Row("market", "Shares sold short intraday are never turned into a holding", "r = len(converted(short('INTRADAY:AAA', 5), '2026-01-01', 'run'))", 0),
]

COPIES = BASE + '''
from portfolio.services import exports as ex
def journal(b, notes={}, off=()): return ex.journal_rows(b, notes, frozenset(off))
def pick(rows, *cols): return [[x[c] for c in cols] for x in rows]
def est(): return book(buy('AAA', 10, 100, '2026-01-01'), sell('AAA', 10, 120, '2026-01-02', key='s', source='ESTIMATED'))
'''
E_ROWS = [
    Row("economist", "The journal's profit before and after both sides' charges", "r = pick(journal(book(buy('AAA', 10, 100, '2026-01-01', c=10.0), sell('AAA', 10, 120, '2026-01-02', c=20.0))), 'pl', 'pl_pct', 'charges', 'net_pl')", [["200.00", "20.00", "30.00", "170.00"]], "high"),
    Row("market", "A short's journal row begins with the sale and ends with the buy", "r = pick(journal(book(sell(FUT, 50, 10, '2026-12-01', 'own'), buy(FUT, 50, 8, '2026-12-02', 'own'))), 'direction', 'entry_date', 'entry_price', 'exit_date', 'exit_price', 'net_pl', 'pl_pct')", [["short", "2026-12-01", "10.0000", "2026-12-02", "8.0000", "100.00", "20.00"]], "high"),
    Row("support", "One sale over two lots is two numbered rows", "r = pick(journal(book(buy('AAA', 5, 100, '2026-01-01'), buy('AAA', 5, 110, '2026-01-02'), sell('AAA', 8, 120, '2026-01-05', key='s'))), 'trade_id', 'qty', 'net_pl')", [["s#1", 5, "100.00"], ["s#2", 3, "30.00"]], "high"),
    Row("support", "A note on one row counts before a note on the whole sale", "b = book(buy('AAA', 5, 100, '2026-01-01'), buy('AAA', 5, 110, '2026-01-02'), sell('AAA', 10, 120, '2026-01-05', key='s')); r = pick(journal(b, {'s': {'notes': 'all'}, 's#2': {'notes': 'second'}}), 'notes')", [["all"], ["second"]]),
    Row("support", "An estimate says so until its correction", "b = est(); a = pick(journal(b), 'source', 'exit_price'); b.apply(ev('Correct', '2026-01-05', 'c', target='s', price=125.0, cashAdjust=50.0)); r = a + pick(journal(b), 'source', 'exit_price')", [["ESTIMATED", "120.0000"], ["CORRECTED", "125.0000"]], "high"),
    Row("market", "A delisted share's row says it was written off", "b = book(buy('AAA', 10, 100, '2026-01-01'), ev('WriteOff', '2026-01-05', 'w', ticker='AAA', lastClose=50.0, haircut=0.5)); r = pick(journal(b, off=['w']), 'source', 'exit_price', 'net_pl')", [["WRITEOFF", "25.0000", "-750.00"]]),
    Row("economist", "Bonus shares cost nothing and their gain has no percentage", "b = book(buy('AAA', 10, 100, '2026-01-01'), ev('Bonus', '2026-01-05', 'x', ticker='AAA', ratio=2.0), sell('AAA', 20, 60, '2026-01-06')); r = pick(journal(b), 'entry_price', 'net_pl', 'pl_pct')", [["100.0000", "-400.00", "-40.00"], ["0.0000", "600.00", ""]]),
    Row("economist", "The holdings' percentage is in percent, as the journal's is", "b = book(buy('AAA', 10, 100, '2026-01-01')); h = ex.holdings_rows(view_of(b, '2026-01-02', {'AAA': 110.4})); r = pick(h, 'unrealised_pnl', 'unrealised_pct')", [["104.00", "10.40"]]),
    Row("support", "A holding without a price shows no price, and its worth at cost", "b = book(buy('AAA', 10, 100, '2026-01-01')); r = pick(ex.holdings_rows(view_of(b, '2026-01-02', {})), 'close', 'value', 'priced')", [["", "1000.00", "cost"]]),
    Row("economist", "A lot's open gain is after its buy charges, the holding's as the broker shows it", "b = book(buy('AAA', 10, 100, '2026-01-01', c=10.0)); v = view_of(b, '2026-01-02', {'AAA': 110.0}); r = pick(ex.lot_rows(v, b), 'unrealised_pnl') + pick(ex.holdings_rows(v), 'unrealised_pnl')", [["90.00"], ["100.00"]]),
    Row("economist", "Cash rows are the strategy's flows and dividends, not the owner's", "b = book(buy('AAA', 10, 100, '2026-01-01'), buy('AAA', 5, 100, '2026-01-01', 'own'), ev('CashFlow', '2026-01-06', 'c', type='WITHDRAWAL', amount=500.0), ev('Dividend', '2026-01-05', 'd', ticker='AAA', perShare=2.0)); r = pick(ex.cash_rows(b), 'date', 'kind', 'amount')", [["2026-01-05", "DIVIDEND", "20.00"], ["2026-01-06", "FLOW", "-500.00"]], "high"),
    Row("support", "Excel opens the copy: its mark, its line ends and a comma inside a note", "r = ex._csv(('a', 'b'), [{'a': 'x,y', 'b': '₹5'}])", '\ufeffa,b\r\n"x,y",₹5\r\n'),
    Row("chaos", "The five copies are written, and written again over the old ones", "b = book(buy('AAA', 10, 100, '2026-01-01')); v = view_of(b, '2026-01-02', {})\nwith tempfile.TemporaryDirectory() as f:\n    for _ in range(2): p = ex.write_all(Path(f), b, v, {})\n    r = [sorted(x.name for x in p), sorted(x.name for x in (Path(f) / 'exports').iterdir())]", [["cash.csv", "holdings.csv", "journal.csv", "lots.csv", "nav.csv"]] * 2),
]

SIM = BASE + '''
from portfolio import api
from portfolio.api import Pending
_T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
REC = api.open_portfolio("shadow", Path(_T.name) / "home", readonly=False)
class Market:
    def __init__(self, price=100.0, actions=()): self.price, self.acts, self.asked = price, list(actions), []
    def open_on(self, t, day): return self.price
    def actions(self, held, since, upto): self.asked.append([sorted(held), since, upto]); return [e for e in self.acts if e.get("ticker") in held and since < e.day <= upto]
WARN = []
FREE = costs(brokerage={"flatInr": 0, "pct": 0.0, "minInr": 0}, sttPct=0.0, nseTxnPct=0.0, stampBuyPct=0.0, dpSellInr=0, slippageBpsPerSide={"LargeCap": 0, "SmallCap": 0})
def start(cash=100000): api.open_with_cash(REC, "2026-01-02", cash)
def order(side="BUY", qty=10, t="AAA", asof="2026-01-02", due="2026-01-05"): return Pending(asof, due, t, side, qty, "LargeCap")
_N = [0]
def day(asof, *orders, market=None, c=FREE, carry=5):
    _N[0] += 1; b = api.simulate(REC, market or Market(), asof, f"run{_N[0]}", orders, c, carry, 10, WARN.append); return [pos(b), b.cash]
def act(kind, d, key, **k): return Event("shadow", "strategy", d, kind, key, k, "STORE_ACTION")
'''
D_ROWS = [
    Row("market", "A simulated buy pays the open, its slippage and its charges", "start(); r = day('2026-01-05', order(), c=C)", [[10, 100.1], 98991.68], "high"),
    Row("market", "A simulated sale is cut to what is held", "start(); day('2026-01-05', order()); r = day('2026-01-06', order('SELL', 15, asof='2026-01-05', due='2026-01-06'), market=Market(110.0))", [None, 100100.0], "high"),
    Row("market", "An order of today's signal is not filled today, nor one due tomorrow", "start(); r = [day('2026-01-05', order(asof='2026-01-05')), day('2026-01-05', order(due='2026-01-06'))]", [[None, 100000.0]] * 2, "high"),
    Row("market", "An order older than the days it may wait is not filled", "start(); r = [day('2026-01-08', order(), carry=5)[0], day('2026-01-07', order(), carry=5)[0]]", [None, [10, 100.0]]),
    Row("data", "Without an open nothing is filled and the warning names the stock", "start(); r = [day('2026-01-05', order(), market=Market(p))[0] for p in (None, 0.0, float('nan'))] + [WARN]", [None, None, None, ["SHADOW_NO_OPEN:AAA"] * 3], "high"),
    Row("architect", "The same day run again gives the same shares and cash", "start(); a = day('2026-01-05', order()); r = [a, day('2026-01-05', order()), day('2026-01-05', order())]", [[[10, 100.0], 99000.0]] * 3, "high"),
    Row("architect", "The day run again without the order takes the fill back", "start(); day('2026-01-05', order()); r = day('2026-01-05')", [None, 100000.0]),
    Row("architect", "An order filled yesterday is not filled again today", "start(); day('2026-01-05', order()); r = day('2026-01-06', order())", [[10, 100.0], 99000.0], "high"),
    Row("market", "A buy bigger than the cash is cut to what it pays for, with a warning", "start(1000); r = [day('2026-01-05', order(qty=20), c=C)[0], WARN]", [[9, 100.1], ["SHADOW_SHORTFALL:AAA"]]),
    Row("market", "A split is booked before the day's sale, and once", "start(); day('2026-01-05', order()); m = Market(50.0, [act('Split', '2026-01-06', 'x', ticker='AAA', ratio=2.0)]); a = day('2026-01-06', order('SELL', 5, asof='2026-01-05', due='2026-01-06'), market=m); r = [a, day('2026-01-07', market=m)]", [[[15, 50.0], 99250.0]] * 2, "high"),
    Row("market", "A dividend is paid on the shares held before its day", "start(); day('2026-01-05', order()); r = day('2026-01-06', market=Market(100.0, [act('Dividend', '2026-01-06', 'd', ticker='AAA', perShare=3.0)]))", [[10, 100.0], 99030.0], "high"),
    Row("architect", "A copy starts with the strategy's shares, dates and cash, not the owner's", "src = book(buy('AAA', 10, 100, '2026-01-01'), buy('BBB', 5, 50, '2026-01-01', 'own')); api.seed(REC, src, '2026-01-05', lambda d: d != 'UNKNOWN'); b = REC.book(); r = [pos(b), b.position('AAA').opened, pos(b, 'BBB'), b.cash, api.start_day_of(REC), api.opening(REC)]", [[10, 100.0], "2026-01-01", None, 99000.0, "2026-01-05", 99000.0]),
]

HELP = BASE + '''
import json
from datetime import date
from types import SimpleNamespace as NS
from portfolio.services import inputs, sync as sy
def fill(t): return {"ticker": t}
class Runs:
    def __init__(self, *rows): self.rows = [NS(status=s, summary=x) for s, x in rows]
    def runs(self, command=None): return self.rows
def files(folder, **texts):
    for name, text in texts.items(): (Path(folder) / f"{name}.json").write_text(text, encoding="utf-8")
'''
Y_ROWS = [
    Row("market", "After a gold trade the sync comes back until gold's market closes", "r = [sy.evening_open(book(), [fill(GOLD)], t) for t in ('16:30', '23:54', '23:55')] + [sy.evening_open(book(), [fill('AAA'), fill(FUT)], '16:30')]", [["MCX"], ["MCX"], [], []], "high"),
    Row("support", "The days between two syncs leave both out", "r = [sy._days_between('2026-01-02', '2026-01-05'), sy._days_between('2026-01-02', '2026-01-03'), sy._days_between('2026-01-02', '2026-01-02')]", [["2026-01-03", "2026-01-04"], [], []]),
    Row("support", "A failed sync is not the last one", "s = Runs(('ok', {'day': '2026-01-05'}), ('partial', {'day': '2026-01-06'}), ('failed', {'day': '2026-01-07'})); r = [sy.last_synced(s), sy.last_synced(s, '2026-01-06'), sy.synced_ok(s, '2026-01-06'), sy.synced_ok(s, '2026-01-05')]", ["2026-01-06", "2026-01-05", False, True], "high"),
    Row("economist", "Cash within a rupee of Angel One's is no gap", "r = [sy.cash_check(1000.0, {'availablecash': x}, Runs(), '2026-01-06')[1] == [] for x in ('1000.90', '999.10', '1001.50')]", [True, True, False]),
    Row("support", "A cash gap says how much it moved since the last check", "s = Runs(('ok', {'day': '2026-01-05', 'cashGap': 500.0})); d, l = sy.cash_check(1000.0, {'availablecash': '1700'}, s, '2026-01-06'); r = [d, '+200.00 since 2026-01-05' in l[0]]", [{"cashGap": 700.0}, True]),
    Row("chaos", "A funds reply that does not read books nothing and says so", "r = [[d, 'NOT CHECKED' in l[0]] for d, l in (sy.cash_check(1000.0, x, Runs(), '2026-01-06') for x in (None, {}, {'availablecash': 'abc'}, []))]", [[{}, True]] * 4, "high"),
    Row("chaos", "The last price comes from the newest reply that reads", "with tempfile.TemporaryDirectory() as f:\n    p = lambda x: json.dumps({'rows': [{'tradingsymbol': 'AAA-EQ', 'exchange': 'NSE', 'ltp': x}]})\n    files(f, **{'holdings_2026-01-05': p(100), 'holdings_2026-01-06': p(110), 'holdings_2026-01-07': '{\"rows\": ['}); r = sy.last_known_prices(Path(f), {'AAA'})", {"AAA": 110.0}),
    Row("support", "Old replies are cleared but the newest one always stays", "with tempfile.TemporaryDirectory() as f:\n    s = Path(f) / 'snapshots'; s.mkdir(); files(s, **{'holdings_2025-01-01': '1', 'holdings_2025-01-02': '1', 'tradebook_2025-01-01': '1', 'tradebook_2026-01-05': '1'})\n    sy.housekeeping(Path(f), date(2026, 1, 6), {'snapshotRetentionDays': 90, 'backupRetentionDays': 90}); r = sorted(x.stem for x in s.iterdir())", ["holdings_2025-01-02", "tradebook_2026-01-05"], "high"),
    Row("economist", "Taking out more than the strategy has is refused, a rupee of rounding is not", "w = lambda a: inputs.withdrawal_problem(ev('CashFlow', '2026-01-05', 'w', type='WITHDRAWAL', amount=a), 1000.0) is None; r = [w(1000.0), w(1001.0), w(1001.5)]", [True, True, False], "high"),
]

TASK = '''
import re, subprocess
from pathlib import Path, PureWindowsPath
from portfolio.services import schedule as sc
REPO = PureWindowsPath("C:/src/My Repo")
X = sc.task_xml([str(REPO / "portfolio" / ".venv" / "Scripts" / "python.exe")], REPO)
def tag(name, text=X): return re.findall(f"<{name}>([^<]*)</{name}>", text)
SEEN = []
def runner(code):
    def go(argv):
        f = Path(argv[argv.index("/XML") + 1]); SEEN.append([f, f.read_bytes()[:2] == b"\\xff\\xfe"]); return subprocess.CompletedProcess(argv, code, "", "Access is denied.")
    return go
'''
K_ROWS = [
    Row("support", "The half-hourly tries end at 23:30 whatever the start", "r = [sc.repeat(t)['Duration'] for t in ('16:30', '15:45', '23:00')]", ["PT7H0M", "PT7H45M", "PT0H30M"]),
    Row("support", "A start that leaves no second try, or is no clock time, is refused", "r = []\nfor t in ('23:01', '24:00', '9:5', '', '16.30'):\n    try: sc.task_xml(['python'], REPO, t); r.append('ok')\n    except ValueError: r.append('no')", ["no"] * 5),
    Row("support", "The task runs in the repo, daily at 16:30 and 23:58, with a quoted path", "r = [tag('WorkingDirectory'), tag('StartBoundary'), tag('Command')[0][:14].replace('&quot;', '\"')[0], tag('Arguments')]", [["C:\\src\\My Repo"], ["2026-01-01T16:30:00+05:30", "2026-01-01T23:58:00+05:30"], '"', ["-m portfolio sync --scheduled"]], "high"),
    Row("security", "The task holds no password and asks for no higher rights", "r = [tag('LogonType'), tag('RunLevel'), 'assword' in X]", [["S4U"], ["LeastPrivilege"], False], "high"),
    Row("chaos", "A refused install is a failure and leaves no file behind", "r = [sc.install(X, runner(1), on_windows=True), sc.install(X, runner(0), on_windows=True), [s[1] for s in SEEN], [s[0].exists() for s in SEEN]]", [1, 0, [True, True], [False, False]]),
]

for _prefix, _prelude, _rows in (("S5-INS", BASE, N_ROWS), ("S5-WOR", BASE, V_ROWS), ("S5-CTR", CONTRACTS, C_ROWS), ("S5-CPY", COPIES, E_ROWS),
                                 ("S5-SIM", SIM, D_ROWS), ("S5-SYN", HELP, Y_ROWS), ("S5-PTK", TASK, K_ROWS)):
    table(_prefix, 1, "portfolio", "portfolio", _prelude, _rows)
