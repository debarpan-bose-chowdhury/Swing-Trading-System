"""Suite 2, the portfolio's sums: charges, lots, the book, routing and reconciliation, each against an answer worked out by hand."""
# ruff: noqa: E501 - a row is one question and its answer

from __future__ import annotations

from tests.campaign.suite_002.ask import Raises, Row, table

PRELUDE = '''
import copy, json, sys
from collections import deque
from portfolio.core import charges as ch, instruments as ins, lots as lm, reconcile as rc, routing as rt
from portfolio.core.book import Book, fold
from portfolio.core.events import Event, canonical, validate
from portfolio.core.money import Rounding
# round rates, so a charge can be checked on paper
C = {"brokerage": {"flatInr": 20, "pct": 0.001, "minInr": 5}, "sttPct": 0.001, "nseTxnPct": 0.0001, "ipftPct": 0.0, "sebiPct": 0.0,
     "stampBuyPct": 0.0002, "gstPct": 0.2, "dpSellInr": 20, "dpGstPct": 0.2, "slippageBpsPerSide": {"LargeCap": 10, "SmallCap": 50}, "asOf": "2026-01-01"}
def costs(**change):
    c = copy.deepcopy(C); c.update(change); return c
def lot(i, qty, price, day="2025-01-01", cps=0.0):
    return lm.Lot(i, qty, price, cps, day, "FILL")
def ls(q):
    return [[x.lot_id, x.qty, x.price] for x in q]
def ev(kind, day, key, part="strategy", source="FILL", **payload):
    return Event("t", part, day, kind, key, payload, source)
def buy(t, qty, price, day, part="strategy", key=None, source="FILL", c=0.0):
    return ev("Buy", day, key or f"B{day}{t}{part}", part, source, ticker=t, qty=qty, price=price, charges=c, cashDelta=-qty * price - c)
def sell(t, qty, price, day, part="strategy", key=None, source="FILL", c=0.0):
    return ev("Sell", day, key or f"S{day}{t}{part}", part, source, ticker=t, qty=qty, price=price, charges=c, cashDelta=qty * price - c)
def want(t, side, qty, day, first, last, key=None):
    return ev("Intent", day, key or f"I{day}{t}{side}", ticker=t, side=side, qty=qty, executionDate=first, expires=last)
def valued(day, rebalance=True):
    return ev("Valued", day, f"V{day}", closes={}, positionsValue=0.0, nav=1.0, flow=0.0, twrIndex=1.0, rebalance=rebalance)
def book(*events, cash=100000.0, **kw):
    return fold(Book("t", cash, keep_log=True, **kw), events)
def pos(b, t="AAA", part="strategy"):
    p = b.position(t, part)
    return None if p is None else [p.qty, round(p.avg, 6)]
def tomorrow(day):
    from datetime import date, timedelta
    return (date.fromisoformat(day) + timedelta(days=1)).isoformat()
def meet(b, seen, day="2026-01-08", actions={}, first=False, bar=None, ltp=None, waiting=None, synced=None, next_day=None):
    return rc.reconcile(b, seen, day, "run", lambda t: ltp, lambda t: bar, actions, first, waiting_since=waiting, synced=synced, next_day=next_day)
def flows(*rows, imported=None, head="date,type,amount_inr,note", raw=None):
    """What the reader makes of a cash_flows.csv holding these rows."""
    import tempfile
    from pathlib import Path
    from portfolio.services.inputs import read_cash_flows
    with tempfile.TemporaryDirectory() as folder:
        f = Path(folder) / "cash_flows.csv"
        f.write_bytes(raw if raw is not None else "\\n".join([head, *rows, ""]).encode("utf-8"))
        return read_cash_flows(f, imported, "2026-01-31")
def told(events):
    return [[e.day, e.get("type"), e.get("amount")] for e in events]
OPEN = "2026-01-01,OPENING,100000,"
def booked(got):
    return [[e.kind, e.part, e.get("qty"), e.get("price"), e.source] for e in got[0]]
'''

ROWS = [
    # charges
    Row("market", "Charges on a buy of 10,000 add up on paper", "r = ch.buy_charges(C, 10000)", 25.2, "high"),
    Row("market", "Charges on a sale of 10,000 add STT and the DP fee, no stamp duty", "r = ch.sell_charges(C, 10000)", 47.2, "high"),
    Row("market", "A buy of 1,000 pays the 5 rupee minimum brokerage", "r = ch.buy_charges(C, 1000)", 7.32),
    Row("market", "A buy of 1,00,000 pays the flat 20 rupees, not 0.1%", "r = ch.buy_charges(C, 100000)", 156.0),
    Row("market", "One sell order filled in two rows pays brokerage once", "r = ch.Charges(C).group_total('SELL', [dict(qty=50, price=100, order_id='1')] * 2)", 47.2, "high"),
    Row("market", "Two sell orders on a day pay two brokerages and one DP fee", "r = ch.Charges(C).group_total('SELL', [dict(qty=100, price=100, order_id=i) for i in '12'])", 70.4, "high"),
    Row("support", "Charges split over three rows follow their value and add up", "r = ch.Charges(C).group('BUY', [dict(qty=1, price=p, order_id='1') for p in (1000, 3000, 6000)])", [2.52, 7.56, 15.12]),
    Row("support", "A rerun leaves a booked row's charge and gives the rest to the new row", "r = ch.Charges(C).group('SELL', [dict(qty=50, price=100, order_id='1')] * 2, [30.0, None])", [30.0, 17.2]),
    Row("support", "A row booked too high never gives the next row a negative charge", "r = ch.Charges(C).group('SELL', [dict(qty=50, price=100, order_id='1')] * 2, [60.0, None])", [60.0, 0.0]),
    Row("economist", "Slippage of 50 basis points on 10,000 is 50 rupees", "r = [ch.slippage(C, 'SmallCap', 10000), ch.slippage(C, 'LargeCap', 10000)]", [50.0, 10.0]),
    Row("chaos", "A side that is neither BUY nor SELL is refused", "r = ch.Charges(C).total('buy', 10000)", Raises("buy")),
    Row("chaos", "Fills of a segment with no rates are refused, not charged as delivery", "r = ch.Charges(C).group_total('BUY', [dict(qty=1, price=100, segment='FUT', exchange='NFO')])", Raises("FUT"), "high"),
    Row("security", "STT typed in percent instead of a fraction is refused", "r = ch.check_costs(costs(sttPct=0.1), 'costs')", Raises("sttPct"), "high"),
    Row("security", "Brokerage above SEBI's 2.5% ceiling is refused", "r = ch.check_costs(costs(brokerage=dict(flatInr=20, pct=0.03, minInr=5)), 'costs')", Raises("brokerage.pct")),
    Row("security", "A minimum brokerage above the flat fee is refused", "r = ch.check_costs(costs(brokerage=dict(flatInr=20, pct=0.001, minInr=21)), 'costs')", Raises("minInr")),
    Row("security", "Slippage above 10% a side is refused", "r = ch.check_costs(costs(slippageBpsPerSide={'LargeCap': 1001}), 'costs')", Raises("LargeCap")),
    Row("security", "A size group without slippage is refused when the groups are known", "r = ch.check_costs(C, 'costs', ['LargeCap', 'MidCap'])", Raises("MidCap")),
    Row("security", "A mistyped cost key is refused", "r = ch.check_costs(costs(sttpct=0.001), 'costs')", Raises("sttpct")),
    # lots
    Row("market", "A sale over two lots gives one piece a lot, oldest first", "q = deque([lot('a', 10, 100), lot('b', 10, 110), lot('c', 10, 120)]); p = lm.reduce_fifo(q, 15, 'AAA', 's', 130, 0, '2025-06-01'); r = [[x.lot_id, x.qty, x.pnl] for x in p] + ls(q)", [["a", 10, 300], ["b", 5, 100], ["b", 5, 110], ["c", 10, 120]], "high"),
    Row("market", "Profit is after the charges of both sides", "r = lm.reduce_fifo(deque([lot('a', 10, 100, cps=1.0)]), 10, 'AAA', 's', 110, 2.0, '2025-06-01')[0].pnl", 70.0, "high"),
    Row("economist", "Exactly one year is short term, a day more is long term", "r = [lm.holding_is_long('2025-01-10', d) for d in ('2026-01-10', '2026-01-11')]", [False, True], "high"),
    Row("economist", "Bought on 28 February before a leap day: 29 February is long term", "r = [lm.holding_is_long('2023-02-28', d) for d in ('2024-02-28', '2024-02-29')]", [False, True]),
    Row("market", "A 2-for-1 consolidation of two single-share lots keeps the whole cost in one lot", "q = deque([lot('a', 1, 100), lot('b', 1, 100)]); f = lm.split(q, 0.5); r = [ls(q), f]", [[["a", 1, 200]], 0.0]),
    Row("market", "A 3-for-2 split of two odd lots gives nine shares and keeps the cost", "q = deque([lot('a', 3, 30), lot('b', 3, 60)]); f = lm.split(q, 1.5); r = [ls(q), f, sum(x.qty * x.price for x in q)]", [[["a", 5, 18], ["b", 4, 45]], 0.0, 270.0], "high"),
    Row("market", "A 1-for-3 consolidation of ten shares leaves a third of a share in cash", "q = deque([lot('a', 10, 30)]); f = lm.split(q, 1 / 3); r = [ls(q), f]", [[["a", 3, 100]], 1 / 3]),
    Row("chaos", "A consolidation too big for the holding leaves no lot, only a fraction", "q = deque([lot('a', 5, 10)]); f = lm.split(q, 0.1); r = [ls(q), f]", [[], 0.5]),
    Row("market", "A 1-for-2 bonus on five shares gives two and a half share in cash", "q = deque([lot('a', 5, 100)]); b, f = lm.bonus(q, 1.5, '2025-06-01', 'k'); r = [ls(q), f]", [[["a", 5, 100], ["k", 2, 0]], 0.5]),
    Row("market", "A short is closed oldest sale first", "q = deque([lot('a', 10, 100), lot('b', 5, 110)]); p = lm.cover_fifo(q, 12, 'NFO:X', 'k', 90, 0, '2025-06-01'); r = [[x.lot_id, x.qty, x.pnl, x.short] for x in p] + ls(q)", [["a", 10, 100, True], ["b", 2, 40, True], ["b", 3, 110]]),
    Row("chaos", "A sale above the lots is refused", "r = lm.reduce_fifo(deque([lot('a', 5, 10)]), 6, 'AAA', 's', 10, 0, '2025-06-01')", Raises("exceeds")),
    # the book
    Row("market", "The average cost ignores sales while profit follows the oldest lot", "b = book(buy('AAA', 10, 100, '2026-01-01'), buy('AAA', 10, 120, '2026-01-02'), sell('AAA', 5, 130, '2026-01-05')); r = [pos(b), b.pieces[0].pnl]", [[15, 110.0], 150.0], "high"),
    Row("architect", "A split that reaches the record late leaves later buys alone", "b = book(buy('AAA', 10, 100, '2026-01-01'), buy('AAA', 10, 50, '2026-01-05'), ev('Split', '2026-01-02', 'x', ticker='AAA', ratio=2.0)); r = [pos(b), [[x.qty, x.price] for x in b.position('AAA').lots]]", [[30, 50.0], [[20, 50.0], [10, 50.0]]], "high"),
    Row("market", "A same-day sale that arrives before its buy still settles", "b = book(sell('AAA', 10, 110, '2026-01-01'), buy('AAA', 10, 100, '2026-01-01')); r = [pos(b), b.pieces[0].pnl, b.cash, b.flags]", [None, 100.0, 100100.0, []]),
    Row("support", "Selling more than is held is flagged and never leaves a negative holding", "b = book(buy('AAA', 10, 100, '2026-01-01'), sell('AAA', 15, 100, '2026-01-02')); r = [pos(b), b.flags, sum(x.qty for x in b.pieces)]", [None, ["OVERSELL:AAA"], 10], "high"),
    Row("architect", "A backtest book refuses to sell more than it holds", "r = book(buy('AAA', 10, 100, '2026-01-01'), sell('AAA', 15, 100, '2026-01-02'), refuse_oversell=True)", Raises("exceeds")),
    Row("market", "The owner's own trades never move the strategy's cash", "b = book(buy('AAA', 10, 100, '2026-01-01', 'own'), sell('AAA', 4, 150, '2026-01-02', 'own')); r = [b.cash, pos(b, part='own'), pos(b)]", [100000.0, [6, 100.0], None], "high"),
    Row("market", "A dividend on the owner's shares is income but no strategy cash", "b = book(buy('AAA', 10, 100, '2026-01-01', 'own'), ev('Dividend', '2026-01-05', 'd', ticker='AAA', perShare=2.0)); r = [b.cash, [list(i) for i in b.income]]", [100000.0, [["2026-01-05", "own", "AAA", 20.0]]]),
    Row("market", "A contract sold then bought back is a short's profit", "b = book(sell('NFO:X26DECFUT', 50, 10, '2026-01-01', 'own'), buy('NFO:X26DECFUT', 50, 8, '2026-01-02', 'own')); r = [pos(b, 'NFO:X26DECFUT', 'own'), b.pieces[0].pnl, b.pieces[0].short]", [None, 100.0, True]),
    Row("market", "Selling through a long contract opens a short of the rest", "b = book(buy('NFO:X26DECFUT', 50, 10, '2026-01-01', 'own'), sell('NFO:X26DECFUT', 80, 12, '2026-01-02', 'own')); r = [pos(b, 'NFO:X26DECFUT', 'own'), b.pieces[0].pnl]", [[-30, 12.0], 100.0]),
    Row("market", "Buying through a short contract opens a long of the rest", "b = book(sell('NFO:X26DECFUT', 30, 12, '2026-01-01', 'own'), buy('NFO:X26DECFUT', 50, 10, '2026-01-02', 'own')); r = [pos(b, 'NFO:X26DECFUT', 'own'), b.pieces[0].pnl]", [[20, 10.0], 60.0]),
    Row("market", "A write-off pays the last close less the haircut and books the loss", "b = book(buy('AAA', 10, 100, '2026-01-01'), ev('WriteOff', '2026-01-05', 'w', ticker='AAA', lastClose=50.0, haircut=0.5)); r = [pos(b), b.cash, b.pieces[0].pnl]", [None, 99250.0, -750.0]),
    Row("market", "Shares moved to the owner keep their cost and count as money out", "b = book(buy('AAA', 5, 80, '2025-12-01', 'own'), buy('AAA', 10, 100, '2026-01-01'), ev('Move', '2026-01-05', 'm', ticker='AAA', qty=10, to='own', closeValue=1200.0)); r = [pos(b), pos(b, part='own'), b.cash, [list(f) for f in b.flows]]", [None, [15, 93.333333], 99000.0, [["2026-01-05", -1200.0]]]),
    Row("chaos", "Moving more shares than the part holds is refused", "r = book(buy('AAA', 10, 100, '2026-01-01'), ev('Move', '2026-01-05', 'm', ticker='AAA', qty=11, to='own', closeValue=1.0))", Raises("fewer")),
    Row("architect", "Reversing a buy whose shares were sold is refused and changes nothing", "b = book(buy('AAA', 10, 100, '2026-01-01', key='b'), sell('AAA', 4, 100, '2026-01-02'))\ntry:\n    b.apply(ev('Reverse', '2026-01-05', 'r', keys=['b'])); said = 'taken'\nexcept ValueError:\n    said = 'refused'\nr = [said, pos(b), b.cash]", ["refused", [6, 100.0], 99400.0], "high"),
    Row("architect", "Reversing a split puts the shares and the average back", "b = book(buy('AAA', 10, 100, '2026-01-01'), ev('Split', '2026-01-02', 'x', ticker='AAA', ratio=5.0)); one = pos(b); b.apply(ev('Reverse', '2026-01-05', 'r', keys=['x'])); r = [one, pos(b), b.cash]", [[50, 20.0], [10, 100.0], 99000.0]),
    Row("market", "A bonus on odd holdings in both parts pays the strategy's half share in cash", "b = book(buy('AAA', 3, 100, '2026-01-01'), buy('AAA', 3, 100, '2026-01-01', 'own'), ev('Bonus', '2026-01-05', 'x', ticker='AAA', ratio=1.5, close=100.0)); r = [pos(b), pos(b, part='own'), b.cash]", [[4, 75.0], [4, 75.0], 99750.0]),
    Row("security", "A withdrawal typed with a minus sign is refused, it never adds cash", "r = flows('2026-01-01,OPENING,100000,', '2026-01-05,WITHDRAWAL,-500,')", Raises("above 0"), "high"),
    Row("architect", "A book restored from its snapshot answers the same", "a = book(buy('AAA', 10, 100, '2026-01-01'), sell('AAA', 4, 120, '2026-01-02')); s = json.loads(json.dumps(a.snapshot())); b = Book.restore(s); r = b.snapshot() == a.snapshot()", True, "high"),
    Row("security", "An event's text for its hash does not depend on the order of its fields", "a = Event('t', 'strategy', '2026-01-01', 'Split', 'k', {'ticker': 'A', 'ratio': 2}); b = Event('t', 'strategy', '2026-01-01', 'Split', 'k', {'ratio': 2.0, 'ticker': 'A'}); r = canonical(a) == canonical(b)", True, "high"),
    Row("chaos", "A fill with a price that is not a number is refused", "r = validate(buy('AAA', 10, float('nan'), '2026-01-01'))", Raises("price"), "high"),
    Row("chaos", "A fill of zero shares is refused", "r = validate(ev('Buy', '2026-01-01', 'k', ticker='AAA', qty=0, price=1.0, charges=0.0, cashDelta=0.0))", Raises("qty")),
    # routing
    Row("market", "A buy above the signal's quantity gives the rest to the owner", "b = book(want('AAA', 'BUY', 100, '2026-01-01', '2026-01-02', '2026-01-09')); r = rt.split_buy(b, 'AAA', '2026-01-02', 150, tomorrow)", [["strategy", 100], ["own", 50]], "high"),
    Row("market", "The second day's room is what the first day's fill left", "b = book(want('AAA', 'BUY', 100, '2026-01-01', '2026-01-02', '2026-01-09'), buy('AAA', 60, 10, '2026-01-02')); r = rt.buy_room(b, 'AAA', '2026-01-05', tomorrow)", 40),
    Row("market", "A newer listing replaces the older one, it is not added", "b = book(want('AAA', 'BUY', 100, '2026-01-01', '2026-01-02', '2026-01-20'), want('AAA', 'BUY', 30, '2026-01-08', '2026-01-09', '2026-01-20')); r = rt.buy_room(b, 'AAA', '2026-01-09', tomorrow)", 30),
    Row("market", "A stock dropped from the list may be bought one more trading day", "b = book(want('AAA', 'BUY', 100, '2026-01-01', '2026-01-02', '2026-01-30'), valued('2026-01-08')); r = [rt.buy_room(b, 'AAA', d, tomorrow) for d in ('2026-01-08', '2026-01-09', '2026-01-10')]", [100, 100, 0]),
    Row("market", "A sale beyond the strategy's order comes from the owner's shares", "b = book(buy('AAA', 10, 100, '2026-01-01'), buy('AAA', 10, 100, '2026-01-01', 'own'), want('AAA', 'SELL', 10, '2026-01-02', '2026-01-05', '2026-01-09')); r = rt.split_sell(b, 'AAA', '2026-01-05', 15)", [[["strategy", 10], ["own", 5]], []], "high"),
    Row("market", "A sale with no strategy order takes the owner's shares first and flags the rest", "b = book(buy('AAA', 10, 100, '2026-01-01'), buy('AAA', 10, 100, '2026-01-01', 'own')); r = rt.split_sell(b, 'AAA', '2026-01-05', 15)", [[["strategy", 5], ["own", 10]], ["SELL_WITHOUT_SIGNAL:AAA"]], "high"),
    # reconciliation
    Row("support", "Shares missing at the broker are an estimated sale at the last price", "r = booked(meet(book(buy('AAA', 10, 100, '2026-01-01')), {'AAA': (4, 100.0)}, ltp=120.0))", [["Sell", "strategy", 6, 120.0, "ESTIMATED"]], "high"),
    Row("support", "Extra shares at the broker are bought at the price its average implies", "r = booked(meet(book(buy('AAA', 10, 100, '2026-01-01')), {'AAA': (15, 110.0)}, bar=(120.0, 140.0, 125.0)))", [["Buy", "own", 5, 130.0, "BROKER_AVG"]], "high"),
    Row("support", "An implied price outside the day's range gives way to the close", "r = booked(meet(book(buy('AAA', 10, 100, '2026-01-01')), {'AAA': (15, 110.0)}, bar=(100.0, 110.0, 105.0)))", [["Buy", "own", 5, 105.0, "BROKER_AVG"]]),
    Row("market", "Twice the shares at half the cost waits for the split, no trade is booked", "g = meet(book(buy('AAA', 10, 100, '2026-01-01')), {'AAA': (20, 50.0)}); r = [booked(g), g[3], g[1][0].split()[0]]", [[], {"AAA": "2026-01-08"}, "AWAITING_STORE"], "high"),
    Row("market", "After ten days the split is booked from the broker's quantity", "g = meet(book(buy('AAA', 10, 100, '2026-01-01')), {'AAA': (20, 50.0)}, day='2026-01-15', waiting={'AAA': '2026-01-05'}); r = [[e.kind, e.day, e.get('ratio')] for e in g[0]]", [["Split", "2026-01-05", 2.0]]),
    Row("market", "Twice the shares at the same cost is a buy, not a split", "r = booked(meet(book(buy('AAA', 10, 100, '2026-01-01')), {'AAA': (20, 100.0)}))", [["Buy", "own", 10, 100.0, "BROKER_AVG"]], "high"),
    Row("market", "A split the broker has not credited yet books nothing", "g = meet(book(buy('AAA', 20, 50, '2026-01-01')), {'AAA': (10, 100.0)}, actions={'AAA': (2.0, '2026-01-05')}); r = [booked(g), g[3], sorted(g[2])]", [[], {"AAA": "2026-01-05"}, []], "high"),
    Row("support", "A credit still missing after ten days holds the stock back", "g = meet(book(buy('AAA', 20, 50, '2026-01-01')), {'AAA': (10, 100.0)}, day='2026-01-20', actions={'AAA': (2.0, '2026-01-05')}, waiting={'AAA': '2026-01-05'}); r = [booked(g), sorted(g[2])]", [[], ["AAA"]]),
    Row("support", "On the first sync an unknown holding is the owner's at the broker's average", "r = booked(meet(book(), {'AAA': (7, 88.0)}, first=True, ltp=120.0))", [["Buy", "own", 7, 88.0, "UNKNOWN"]]),
    Row("chaos", "Shares with no price from any source are held back, not booked at zero", "g = meet(book(), {'AAA': (5, 0.0)}); r = [booked(g), sorted(g[2])]", [[], ["AAA"]]),
    Row("market", "An expired option with no price closes at zero, a future at its cost", "b = book(buy('NFO:X30DEC26100CE', 50, 10, '2026-12-01', 'own'), buy('NFO:X30DEC26FUT', 50, 90, '2026-12-01', 'own')); e, _ = rc.close_expired(b, {'NFO:X30DEC26100CE': '2026-12-30', 'NFO:X30DEC26FUT': '2026-12-30'}, '2026-12-30', 'run', lambda t: None); r = {x.get('ticker'): [x.kind, x.get('price')] for x in e}", {"NFO:X30DEC26100CE": ["Sell", 0.0], "NFO:X30DEC26FUT": ["Sell", 90.0]}),
    Row("market", "A commodity contract still trades on its expiry evening, an NSE one does not", "r = [ins.expired('2026-12-30', '2026-12-30', t) for t in ('NFO:X30DEC26FUT', 'MCX:GOLD30DEC26FUT')] + [ins.expired('2026-12-30', '2026-12-31', 'MCX:GOLD30DEC26FUT')]", [True, False, True]),
    Row("support", "A contract's expiry is read from a symbol that starts with digits", "r = [ins.expiry('', '360ONE26DEC26FUT'), ins.expiry('30DEC2026', 'X'), ins.expiry('', 'NIFTYFUT')]", ["2026-12-26", "2026-12-30", ""]),
    # the cash-flow file the owner types
    Row("support", "Blank lines, Excel's file mark and small letters are read", "r = told(flows(raw=('\\ufeffdate,type,amount_inr,note\\r\\n\\r\\n2026-01-01,opening,100000,\\r\\n,,,\\r\\n').encode('utf-8')))", [["2026-01-01", "OPENING", 100000.0]]),
    Row("support", "A deposit before any OPENING row is refused", "r = flows('2026-01-05,DEPOSIT,500,')", Raises("OPENING"), "high"),
    Row("support", "Two OPENING rows are refused", "r = flows(OPEN, '2026-01-02,OPENING,5,')", Raises("OPENING"), "high"),
    Row("support", "A date typed day first is refused, not read the wrong way round", "r = flows(OPEN, '05-01-2026,DEPOSIT,500,')", Raises("row 3"), "high"),
    Row("support", "A deposit dated in the future is refused", "r = flows(OPEN, '2026-02-01,DEPOSIT,500,')", Raises("future")),
    Row("support", "An amount with a comma in quotes is refused by its row", "r = flows(OPEN, '2026-01-05,DEPOSIT,\"1,00,000\",')", Raises("row 3")),
    Row("market", "A dividend typed as a cash flow is refused: the store books it", "r = flows(OPEN, '2026-01-05,DIVIDEND,500,')", Raises("DIVIDEND"), "high"),
    Row("chaos", "A file saved in Windows' own code page says how to save it", "r = flows(raw='date,type,amount_inr,note\\n2026-01-01,OPENING,5,caf\\xe9\\n'.encode('cp1252'))", Raises("UTF-8")),
    Row("chaos", "A column the file should not have is refused by name", "r = flows(OPEN, head='date,type,amount_inr,note,bank')", Raises("bank")),
    Row("support", "The same deposit twice is refused, with a note it is two deposits", "two = told(flows(OPEN, '2026-01-05,DEPOSIT,500,', '2026-01-05,DEPOSIT,500,second'))\ntry:\n    flows(OPEN, '2026-01-05,DEPOSIT,500,', '2026-01-05,DEPOSIT,500,'); said = 'taken'\nexcept ValueError:\n    said = 'refused'\nr = [len(two), said]", [3, "refused"], "high"),
    Row("security", "Changing a row the record already took is refused", "old = {e.key: e for e in flows(OPEN, '2026-01-05,DEPOSIT,500,')}; r = flows(OPEN, '2026-01-05,DEPOSIT,900,', imported=old)", Raises("append-only"), "high"),
    Row("market", "A deposit dated before the opening cash is refused once there is a record", "old = {e.key: e for e in flows(OPEN)}; r = flows(OPEN, '2025-12-31,DEPOSIT,900,', imported=old)", Raises("OPENING"), "high"),
]

table("S2-PF", 1, "portfolio", "portfolio", PRELUDE, ROWS)
