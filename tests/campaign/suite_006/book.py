"""The book's rarer moves, each against an answer worked out by hand: reversals, demergers, consolidations, moves between the parts, corrections and orders that replace each other."""
# ruff: noqa: E501 - a row is one question and its answer

from tests.campaign.suite_002 import money
from tests.campaign.suite_002.ask import Raises, Row, table

BASE = money.PRELUDE + '''
FUT = "NFO:X31DEC26FUT"
def undo(b, *keys, day="2026-02-02", key="r"): b.apply(ev("Reverse", day, key, keys=list(keys))); return b
def lots(b, t="AAA", part="strategy"): return [[x.qty, round(x.price, 6), x.acquired] for x in b.position(t, part).lots]
def flows_of(b): return [list(f) for f in b.flows]
def est(day="2026-01-02"): return book(buy("AAA", 10, 100, "2026-01-01"), sell("AAA", 10, 120, day, key="s", source="ESTIMATED"))
def left(b): return [b.intent_left[k] for k in sorted(b.intent_left)]
'''
R_ROWS = [
    Row("architect", "Reversing a sale gives back the shares, the cash and the profit", "b = undo(book(buy('AAA', 10, 100, '2026-01-01'), sell('AAA', 4, 120, '2026-01-02', key='s')), 's'); r = [pos(b), b.cash, len(b.pieces)]", [[10, 100.0], 99000.0, 0], "high"),
    Row("economist", "Reversing a dividend takes back the cash and the income", "b = book(buy('AAA', 10, 100, '2026-01-01'), ev('Dividend', '2026-01-05', 'd', ticker='AAA', perShare=2.0)); a = b.cash; undo(b, 'd'); r = [a, b.cash, b.income]", [99020.0, 99000.0, []], "high"),
    Row("chaos", "Reversing one event twice changes nothing the second time", "b = book(buy('AAA', 10, 100, '2026-01-01'), ev('Dividend', '2026-01-05', 'd', ticker='AAA', perShare=2.0)); undo(b, 'd'); undo(b, 'd', key='r2'); r = [pos(b), b.cash]", [[10, 100.0], 99000.0]),
    Row("support", "A reversal of an event nobody recorded is refused by name", "r = undo(book(buy('AAA', 10, 100, '2026-01-01')), 'nope')", Raises("nope")),
    Row("support", "A book without a log says so when asked to reverse", "b = Book('t', 1000.0); b.apply(buy('AAA', 1, 100, '2026-01-01', key='b')); b.close_session(); r = undo(b, 'b')", Raises("keeps no log")),
    Row("market", "A reversed signal is no longer open", "b = book(want('AAA', 'BUY', 10, '2026-01-02', '2026-01-05', '2026-01-09', key='i')); a = len(b.open_intents('2026-01-05')); undo(b, 'i'); r = [a, len(b.open_intents('2026-01-05'))]", [1, 0], "high"),
    Row("architect", "A book restored from a snapshot can reverse what came after it", "a = book(buy('AAA', 10, 100, '2026-01-01')); b = Book.restore(json.loads(json.dumps(a.snapshot())), keep_log=True); fold(b, [sell('AAA', 4, 120, '2026-01-02', key='s')]); undo(b, 's'); r = [pos(b), b.cash]", [[10, 100.0], 99000.0], "high"),
    Row("architect", "And refuses to reverse what came before it", "a = book(buy('AAA', 10, 100, '2026-01-01', key='b')); b = Book.restore(a.snapshot(), keep_log=True); r = undo(b, 'b')", Raises("nothing to reverse")),
    Row("economist", "Reversing a deposit takes away the cash and the flow", "b = book(ev('CashFlow', '2026-01-05', 'c', type='DEPOSIT', amount=5000.0)); a = [b.cash, flows_of(b)]; undo(b, 'c'); r = [a, b.cash, b.flows]", [[105000.0, [["2026-01-05", 5000.0]]], 100000.0, []], "high"),
    Row("architect", "The sale first, then its buy: both can be reversed one after the other", "b = book(buy('AAA', 10, 100, '2026-01-01', key='b'), sell('AAA', 4, 120, '2026-01-02', key='s')); undo(b, 's'); undo(b, 'b', key='r2'); r = [pos(b), b.cash, len(b.pieces)]", [None, 100000.0, 0]),
    Row("architect", "A buy and its sale reversed in one step", "b = book(buy('AAA', 10, 100, '2026-01-01', key='b'), sell('AAA', 4, 120, '2026-01-02', key='s')); undo(b, 'b', 's'); r = [pos(b), b.cash]", [None, 100000.0]),
    Row("economist", "Reversing a correction brings the estimate back", "b = est(); b.apply(ev('Correct', '2026-01-05', 'c', target='s', price=125.0, cashAdjust=50.0)); a = [b.pieces[0].pnl, b.cash]; undo(b, 'c'); r = [a, b.pieces[0].pnl, b.cash, sorted(b.corrected)]", [[250.0, 100250.0], 200.0, 100200.0, []], "high"),
    Row("data", "Reversing a dividend leaves a later buy where it was", "b = book(buy('AAA', 10, 100, '2026-01-01'), ev('Dividend', '2026-01-05', 'd', ticker='AAA', perShare=2.0), buy('BBB', 5, 100, '2026-01-06')); undo(b, 'd'); r = [pos(b), pos(b, 'BBB'), b.cash]", [[10, 100.0], [5, 100.0], 98500.0]),
    # demergers, splits, dividends
    Row("economist", "A demerger lowers the cost of the shares held before it, not of a later buy", "b = book(buy('AAA', 10, 100, '2026-01-01'), buy('AAA', 10, 200, '2026-01-06'), ev('Demerger', '2026-01-05', 'x', ticker='AAA', ratio=1.25, valuePerShare=20.0)); r = [pos(b), [x[1] for x in lots(b)], flows_of(b)]", [[20, 140.0], [80.0, 200.0], [["2026-01-05", -200.0]]], "high"),
    Row("economist", "A demerger of the owner's shares is no flow of the strategy", "b = book(buy('AAA', 10, 100, '2026-01-01', 'own'), ev('Demerger', '2026-01-05', 'x', ticker='AAA', ratio=1.25, valuePerShare=20.0)); r = [pos(b, part='own'), b.flows, b.cash]", [[10, 80.0], [], 100000.0]),
    Row("market", "Ten old shares for one: the holding is floored and the half share paid in cash", "b = book(buy('AAA', 25, 10, '2026-01-01'), ev('Split', '2026-01-05', 'x', ticker='AAA', ratio=0.1, close=100.0)); r = [pos(b), b.cash]", [[2, 125.0], 99800.0], "high"),
    Row("market", "A consolidation too big for the holding leaves cash and no empty position", "b = book(buy('AAA', 5, 10, '2026-01-01'), ev('Split', '2026-01-05', 'x', ticker='AAA', ratio=0.1, close=1000.0)); r = [pos(b), b.cash]", [None, 100450.0]),
    Row("market", "Shares bought on the ex-date of a split are already new shares", "b = book(buy('AAA', 10, 100, '2026-01-01'), buy('AAA', 10, 50, '2026-01-05'), ev('Split', '2026-01-05', 'x', ticker='AAA', ratio=2.0)); r = [pos(b), [x[0] for x in lots(b)]]", [[30, 50.0], [20, 10]], "high"),
    Row("market", "Shares bought on the ex-date earn no dividend, the older ones do", "b = book(buy('AAA', 10, 100, '2026-01-02'), buy('AAA', 7, 100, '2026-01-05'), ev('Dividend', '2026-01-05', 'd', ticker='AAA', perShare=1.0)); r = [list(i) for i in b.income]", [["2026-01-05", "strategy", "AAA", 10.0]], "high"),
    Row("market", "Shares sold before the ex-date earn no dividend", "b = book(buy('AAA', 10, 100, '2026-01-01'), sell('AAA', 10, 100, '2026-01-02'), ev('Dividend', '2026-01-05', 'd', ticker='AAA', perShare=2.0)); r = [b.income, b.cash]", [[], 100000.0], "high"),
    Row("economist", "A dividend after a bonus counts the bonus shares too", "b = book(buy('AAA', 10, 100, '2026-01-01'), ev('Bonus', '2026-01-05', 'x', ticker='AAA', ratio=2.0), ev('Dividend', '2026-01-12', 'd', ticker='AAA', perShare=1.0)); r = b.income[0][3]", 20.0),
    # moves between the parts
    Row("economist", "The owner's shares given to the strategy count as money in, at their close", "b = book(buy('AAA', 10, 100, '2026-01-01', 'own'), ev('Move', '2026-01-05', 'm', 'own', ticker='AAA', qty=4, to='strategy', closeValue=480.0)); r = [pos(b), pos(b, part='own'), b.cash, flows_of(b)]", [[4, 100.0], [6, 100.0], 100000.0, [["2026-01-05", 480.0]]], "high"),
    Row("economist", "Moved shares are the oldest and keep the day they were bought", "b = book(buy('AAA', 5, 80, '2025-01-01', 'own'), buy('AAA', 5, 120, '2026-01-01', 'own'), ev('Move', '2026-01-05', 'm', 'own', ticker='AAA', qty=7, to='strategy', closeValue=700.0)); r = [lots(b), lots(b, part='own')]", [[[5, 80.0, "2025-01-01"], [2, 120.0, "2026-01-01"]], [[3, 120.0, "2026-01-01"]]], "high"),
    Row("market", "A holding joined by older shares starts on their day", "b = book(buy('AAA', 5, 80, '2025-12-01', 'own'), buy('AAA', 5, 100, '2026-01-01'), ev('Move', '2026-01-05', 'm', 'own', ticker='AAA', qty=5, to='strategy', closeValue=500.0)); r = [pos(b), b.position('AAA').opened, [x[2] for x in lots(b)]]", [[10, 90.0], "2025-12-01", ["2025-12-01", "2026-01-01"]]),
    Row("architect", "A futures contract the owner moves into the strategy is taken: Deba's choice of 1 January 2027", "b = book(buy(FUT, 50, 10, '2026-01-01', 'own')); r = b.apply(ev('Move', '2026-01-05', 'm', 'own', ticker=FUT, qty=50, to='strategy', closeValue=500.0)); r = b.held(FUT)", 50),
    Row("architect", "So is one bought into it", "r = book(buy(FUT, 50, 10, '2026-01-01', key='k')).held(FUT)", 50),
    # write-offs
    Row("market", "A share delisted worthless is a whole loss and no cash", "b = book(buy('AAA', 10, 100, '2026-01-01'), ev('WriteOff', '2026-01-05', 'w', ticker='AAA', lastClose=50.0, haircut=1.0)); r = [pos(b), b.cash, b.pieces[0].pnl]", [None, 99000.0, -1000.0]),
    Row("chaos", "Writing off a share nobody holds changes nothing", "b = book(ev('WriteOff', '2026-01-05', 'w', ticker='AAA', lastClose=50.0, haircut=0.5)); r = [b.cash, len(b.pieces), b.flags]", [100000.0, 0, []]),
    Row("economist", "Writing off the owner's shares brings the strategy no cash", "b = book(buy('AAA', 10, 100, '2026-01-01', 'own'), ev('WriteOff', '2026-01-05', 'w', 'own', ticker='AAA', lastClose=50.0, haircut=0.5)); r = [pos(b, part='own'), b.cash, b.pieces[0].pnl]", [None, 100000.0, -750.0], "high"),
    # corrections
    Row("economist", "A corrected day can make a gain long term", "b = book(buy('AAA', 10, 100, '2025-01-10'), sell('AAA', 10, 120, '2026-01-09', key='s', source='ESTIMATED')); a = b.pieces[0].long; b.apply(Event('t', 'strategy', '2026-01-15', 'Correct', 'c', {'target': 's', 'day': '2026-01-12'})); r = [a, b.pieces[0].long, b.pieces[0].pnl]", [False, True, 200.0], "high"),
    Row("support", "A second correction replaces the first price", "b = est()\nfor k, p in (('c1', 125.0), ('c2', 130.0)): b.apply(ev('Correct', '2026-01-05', k, target='s', price=p, cashAdjust=50.0))\nr = [b.pieces[0].pnl, b.cash]", [300.0, 100300.0]),
    Row("security", "A share's sale is never corrected to a price of 0", "b = est(); r = b.apply(ev('Correct', '2026-01-05', 'c', target='s', price=0.0))", Raises("contract only"), "high"),
    Row("security", "A real fill is never corrected", "b = book(buy('AAA', 10, 100, '2026-01-01', key='b')); r = b.apply(ev('Correct', '2026-01-05', 'c', target='b', price=90.0))", Raises("not an ESTIMATED"), "high"),
    # signals
    Row("market", "A newer buy list replaces the older one, it is never added", "b = book(want('AAA', 'BUY', 10, '2026-01-02', '2026-01-05', '2026-01-16'), want('AAA', 'BUY', 6, '2026-01-09', '2026-01-12', '2026-01-16')); r = [x.get('qty') for x in b.open_intents('2026-01-12')]", [6], "high"),
    Row("market", "A buy fills only the list that governs its day", "b = book(want('AAA', 'BUY', 10, '2026-01-02', '2026-01-05', '2026-01-16', key='i1'), want('AAA', 'BUY', 6, '2026-01-09', '2026-01-12', '2026-01-16', key='i2'), buy('AAA', 4, 100, '2026-01-12')); r = left(b)", [10, 2], "high"),
    Row("market", "A sale fills the oldest sell order first", "b = book(buy('AAA', 10, 100, '2026-01-01'), want('AAA', 'SELL', 5, '2026-01-02', '2026-01-05', '2026-01-16', key='i1'), want('AAA', 'SELL', 5, '2026-01-09', '2026-01-12', '2026-01-16', key='i2'), sell('AAA', 7, 100, '2026-01-12')); r = left(b)", [0, 3]),
    Row("market", "An order is open on its last day and gone the day after", "b = book(want('AAA', 'BUY', 10, '2026-01-02', '2026-01-05', '2026-01-09')); r = [len(b.open_intents(d)) for d in ('2026-01-09', '2026-01-10')]", [1, 0], "high"),
    Row("market", "A stock leaves the list on the first rebalance after its own, not on a daily value", "i = want('AAA', 'BUY', 10, '2026-01-02', '2026-01-05', '2026-01-16'); b = book(i, valued('2026-01-05', False), valued('2026-01-09'), valued('2026-01-16')); r = b.dropped_on(i)", "2026-01-09"),
    # rounding and refusals
    Row("economist", "A backtest rounds its cash at the close, not at each fill", "b = Book('t', 1000.0, Rounding.PER_SESSION); b.apply(buy('AAA', 1, 100.004, '2026-01-01')); r = [b.cash, b.close_session(), b.cash]", [899.996, 899.996, 900.0]),
    Row("architect", "A split among a backtest's open fills is refused", "b = Book('t', 1000.0, Rounding.PER_SESSION); b.apply(buy('AAA', 1, 100, '2026-01-01')); r = b.apply(ev('Split', '2026-01-01', 'x', ticker='AAA', ratio=2.0))", Raises("close the session", "RuntimeError")),
    Row("security", "Another portfolio's event is refused", "r = Book('live', 1000.0).apply(buy('AAA', 1, 100, '2026-01-01'))", Raises("not this book's"), "high"),
    Row("architect", "A snapshot in the middle of a session is refused", "b = Book('t', 1000.0); b.apply(buy('AAA', 1, 100, '2026-01-01')); r = b.snapshot()", Raises("close the session", "RuntimeError")),
    Row("market", "Shares sold on the ex-date still earn the dividend: they were held the evening before", "b = book(buy('AAA', 10, 100, '2026-01-01'), sell('AAA', 10, 100, '2026-01-05'), ev('Dividend', '2026-01-05', 'd', ticker='AAA', perShare=2.0)); r = [[list(i) for i in b.income], b.cash]", [[["2026-01-05", "strategy", "AAA", 20.0]], 100020.0], "high"),
    Row("market", "Of ten shares, four sold on the ex-date: all ten earn the dividend", "b = book(buy('AAA', 10, 100, '2026-01-01'), sell('AAA', 4, 100, '2026-01-05'), ev('Dividend', '2026-01-05', 'd', ticker='AAA', perShare=2.0)); r = [pos(b), sum(i[3] for i in b.income)]", [[6, 100.0], 20.0], "high"),
]
table("S6-BOK", 1, "portfolio", "portfolio", BASE, R_ROWS)
