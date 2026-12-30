"""Suite 2, market data's own rules: price adjustment, splits, the calendar, size groups, renames and the checks on a day's file."""
# ruff: noqa: E501 - a row is one question and its answer

from __future__ import annotations

from tests.campaign.suite_002.ask import Raises, Row, table

PRELUDE = '''
import json, sys
from datetime import date, datetime, timezone
import numpy as np, pandas as pd
from marketdata.core import adjust as ad, links as lk, names as nm, universe as un, validate as va
from marketdata.core.calendar import Calendar, IST, rebalance_dates
from marketdata.core.models import BAR_COLS, Action, Instrument
D = ["2026-01-01", "2026-01-02", "2026-01-05", "2026-01-06"]
def act(kind, day, size, sym="AAA", source="nse"):
    return Action(sym, day, kind, None if kind == "dividend" else size, size if kind == "dividend" else None, source)
def f(closes, acts, mode="total"):
    return [round(float(x), 9) for x in ad.factors(D[:len(closes)], np.array(closes, float), acts, mode)]
def bars(rows, sym="AAA"):
    """rows: (day, close[, volume[, prev_close]])"""
    out = []
    for day, close, *more in rows:
        vol, prev = (more + [1000, None][len(more):])[:2]
        out.append((sym, day, close, close, close, close, prev, vol, None, None))
    return pd.DataFrame(out, columns=list(BAR_COLS))
def daily(n, start="2025-01-01"):
    return [d.strftime("%Y-%m-%d") for d in pd.bdate_range(start, periods=n)]
RULES = {"maxJumpWithoutAction": 0.25, "minStocksPerDay": 3, "rejectShareRollback": 0.05}
def bad(rows, previous=None, actions=(), calendar=None):
    kept, no = va.check_bars(rows, previous, actions, RULES, calendar)
    return [len(kept), [[x.rule, x.severity] for x in no]]
def caps(rows, listed=None, day="2026-01-01"):
    c = pd.DataFrame([(s, day, v) for s, v in rows], columns=["symbol", "date", "market_cap"])
    i = pd.DataFrame([(s, (listed or {}).get(s, "2000-01-01")) for s, _ in rows], columns=["symbol", "listed"])
    return c, i
BUCKETS = {"minInceptionDays": 365, "capBuckets": [{"name": "Large", "minMarketCap": 100, "topN": 2}, {"name": "Small", "minMarketCap": 10, "topN": 2}]}
def traded(**by):
    days = daily(10)
    return pd.DataFrame([(s, d, float(v)) for s, v in by.items() for d in days], columns=["symbol", "date", "value"])
def links(*rows):
    return pd.DataFrame(rows, columns=["old", "new"])
C = Calendar({"2026-01-26": "holiday", "2026-02-01": "special", "2026-04-03": "holiday"})
'''

ROWS = [
    # adjustment
    Row("market", "A 1:5 split divides every earlier price by five", "r = f([500, 510, 102, 103], [act('split', D[2], 5.0)])", [0.2, 0.2, 1, 1], "high"),
    Row("market", "A dividend of 2 on a close of 100 lowers earlier prices by 2%", "r = f([99, 100, 98, 98], [act('dividend', D[2], 2.0)])", [0.98, 0.98, 1, 1], "high"),
    Row("market", "A split and a dividend on one day use the price before the split", "r = f([100, 100, 49, 49], [act('split', D[2], 2.0), act('dividend', D[2], 2.0)])", [0.49, 0.49, 1, 1], "high"),
    Row("market", "Two actions on different days multiply for the oldest price only", "r = f([100, 50, 50, 25], [act('split', D[1], 2.0), act('bonus', D[3], 2.0)])", [0.25, 0.5, 0.5, 1]),
    Row("market", "Split-only prices leave dividends alone; raw prices leave everything", "a = [act('split', D[2], 2.0), act('dividend', D[1], 2.0)]; r = [f([100, 98, 49], a, m) for m in ('splits', 'raw')]", [[0.5, 0.5, 1], [1, 1, 1]]),
    Row("market", "A demerger lowers earlier prices but not the number of shares", "a = [act('demerger', D[2], 1.25)]; r = [f([100, 100, 80], a, 'splits'), f([100, 100, 80], a, 'shares')]", [[0.8, 0.8, 1], [1, 1, 1]], "high"),
    Row("market", "An action on the first day, or after the last, changes nothing", "r = f([100, 100], [act('split', D[0], 2.0), act('split', D[3], 2.0)])", [1, 1]),
    Row("market", "An action on a day the stock did not trade adjusts the days before", "r = [round(float(x), 6) for x in ad.factors([D[0], D[3]], np.array([100.0, 50.0]), [act('split', D[1], 2.0)], 'total')]", [0.5, 1]),
    Row("chaos", "A dividend as large as the price is refused, not turned into zero prices", "r = f([100, 100, 1], [act('dividend', D[2], 100.0)])", Raises("dividend"), "high"),
    Row("chaos", "Days out of order are refused", "r = ad.factors([D[1], D[0]], np.array([1.0, 1.0]), [], 'total')", Raises("ascending")),
    Row("market", "Volume before a 1:2 split doubles, so traded value stays level", "o = ad.adjust_frame(bars([(D[0], 100, 1000), (D[1], 50, 2000)]), [act('split', D[1], 2.0)], 'splits'); r = [o.close.tolist(), o.volume.tolist()]", [[50, 50], [2000, 2000]], "high"),
    Row("market", "The previous close after a split is on the new share basis", "o = ad.adjust_frame(bars([(D[0], 100, 1000, 100), (D[1], 50, 2000, 100)]), [act('split', D[1], 2.0)], 'splits'); r = o.prev_close.tolist()", [50, 50]),
    Row("security", "One stock's actions are never applied to another", "r = ad.adjust_frame(bars([(D[0], 100), (D[1], 50)]), [act('split', D[1], 2.0, 'BBB')], 'splits')", Raises("BBB"), "high"),
    # finding splits
    Row("market", "A previous close at a fifth of yesterday's close is a 1:5 split", "r = [[a.kind, a.ex_date, a.ratio] for a in ad.implied_actions(bars([(D[0], 500), (D[1], 101, 1000, 100)]))]", [["split", "2026-01-02", 5.0]], "high"),
    Row("market", "A previous close at ten times yesterday's is a 10-to-1 consolidation", "r = [a.ratio for a in ad.implied_actions(bars([(D[0], 5), (D[1], 50, 1000, 50)]))]", [0.1]),
    Row("market", "A previous close 30% lower is no usual split", "r = len(ad.implied_actions(bars([(D[0], 100), (D[1], 70, 1000, 70)])))", 0),
    Row("market", "The exchange's date wins when a source is two days off", "used, notes = ad.confirm([act('split', '2026-01-05', 5.0)], [act('split', '2026-01-07', 5.0, source='nse_prev_close')], 0.01); r = [[[a.source, a.ex_date, a.ratio] for a in used], len(notes)]", [[["nse", "2026-01-07", 5.0]], 1]),
    Row("market", "A source split four days off is another event", "used, _ = ad.confirm([act('split', '2026-01-05', 5.0)], [act('split', '2026-01-09', 5.0)], 0.01); r = len(used)", 2),
    Row("market", "The exchange's ratio replaces a source's wrong one, the kind stays", "used, _ = ad.confirm([act('bonus', '2026-01-05', 3.0)], [act('split', '2026-01-05', 2.0)], 0.01); r = [[a.kind, a.ratio] for a in used]", [["bonus", 2.0]]),
    Row("market", "A split and a bonus on one day together make the exchange's ratio", "used, notes = ad.confirm([act('split', '2026-01-05', 5.0), act('bonus', '2026-01-05', 2.0)], [act('split', '2026-01-05', 10.0)], 0.01); r = [sorted(a.kind for a in used), notes]", [["bonus", "split"], []]),
    Row("market", "Price halves and volume doubles for good: a split", "d = daily(30); r = [[a.ex_date == d[15], a.ratio] for a in ad.tape_actions(bars([(x, 100 if i < 15 else 50, 1000 if i < 15 else 2000) for i, x in enumerate(d)]))[0]]", [[True, 2.0]], "high"),
    Row("market", "Price halves on a one-day panic: a crash, not a split", "d = daily(30); r = ad.tape_actions(bars([(x, 100 if i < 15 else 50, 9000 if i == 15 else 1000) for i, x in enumerate(d)]))", [[], []], "high"),
    Row("market", "A halving two days before the last row waits for more days", "d = daily(17); r = ad.tape_actions(bars([(x, 100 if i < 15 else 50, 1000 if i < 15 else 2000) for i, x in enumerate(d)]))", [[], []]),
    Row("chaos", "An action with a ratio that is not a number is refused", "r = act('split', D[1], float('nan'))", Raises("finite"), "high"),
    # calendar
    Row("market", "Friday to Tuesday over Republic Day: one session", "r = C.sessions_between('2026-01-23', '2026-01-27')", ["2026-01-27"]),
    Row("market", "A special Sunday session is a trading day but never a rebalance or order day", "r = [C.is_trading_day('2026-02-01'), str(C.live_rebalance_date(date(2026, 2, 1))), str(C.execution_date(date(2026, 1, 30)))]", [True, "2026-01-30", "2026-02-02"], "high"),
    Row("market", "Good Friday moves the week's rebalance to Thursday and its orders to Monday", "r = [str(C.live_rebalance_date(date(2026, 3, 31))), str(C.execution_date(date(2026, 4, 2)))]", ["2026-04-02", "2026-04-06"], "high"),
    Row("market", "Monthly: the last weekly date of the month, not the one before", "r = [C.scheduled(d, 'monthly') for d in ('2026-01-23', '2026-01-30', '2026-02-06')]", [False, True, False], "high"),
    Row("architect", "Today's session is final from 20:00 India time, whatever the PC's zone", "r = [str(C.last_final_session(datetime(2026, 1, 28, h, m, tzinfo=timezone.utc))) for h, m in ((14, 29), (14, 30))]", ["2026-01-27", "2026-01-28"], "high"),
    Row("chaos", "A clock without a time zone is refused", "r = C.last_final_session(datetime(2026, 1, 28, 21, 0))", Raises("timezone")),
    Row("chaos", "A week with no session has no rebalance date", "c = Calendar({f'2026-01-{d}': 'holiday' for d in (12, 13, 14, 15, 16)}); r = c.live_rebalance_date(date(2026, 1, 14))", None),
    # size groups
    Row("market", "A company at the threshold is in the group above it; a third large one is dropped, not demoted", "c, i = caps([('A', 300), ('B', 100), ('X', 200), ('S', 99)]); r = un.live_buckets(c, i, '2026-01-01', BUCKETS)", {"Large": ["A", "X"], "Small": ["S"]}, "high"),
    Row("market", "A share listed 364 days ago waits one more day", "c, i = caps([('A', 300), ('B', 200)], {'A': '2025-01-02', 'B': '2025-01-01'}); r = un.live_buckets(c, i, '2026-01-01', BUCKETS)['Large']", ["B"]),
    Row("architect", "Tomorrow's market caps are never used for today", "c, i = caps([('A', 300)], day='2026-01-02'); r = un.live_buckets(c, i, '2026-01-01', BUCKETS)", {"Large": [], "Small": []}, "high"),
    Row("chaos", "A stock twice in one day's market caps is refused", "c, i = caps([('A', 300)]); r = un.live_buckets(pd.concat([c, c]), i, '2026-01-01', BUCKETS)", Raises("duplicate")),
    Row("economist", "Point-in-time groups rank by the median traded value, so one huge day does not count", "v = traded(A=100, B=50, X=10); v.loc[(v.symbol == 'X') & (v.date == daily(10)[-1]), 'value'] = 1e9; m = un.pit_membership(v, {'Large': 1, 'Mid': 1}, 10, 5, None, dates=[daily(10)[-1]]); r = {k: sorted(s) for k, s in m.at('2026-12-31').items()}", {"Large": ["A"], "Mid": ["B"]}, "high"),
    Row("economist", "A later jump in traded value never changes an earlier list", "d = daily(10); v = traded(A=100, B=50); w = v.copy(); w.loc[(w.symbol == 'B') & (w.date > d[5]), 'value'] = 1e9; g = lambda x: sorted(un.pit_membership(x, {'Large': 1}, 5, 3, None, dates=[d[5]]).at(d[5])['Large']); r = [g(v), g(w)]", [["A"], ["A"]], "high"),
    Row("economist", "Before the first list there are no members", "m = un.pit_membership(traded(A=1), {'Large': 1}, 5, 3, None, dates=[daily(10)[-1]]); r = m.at('2024-12-31')", {"Large": []}),
    # renames
    Row("architect", "Three renames in a row lead to the newest name", "r = lk.resolve(lk.combine(links(('A', 'B'), ('B', 'X'), ('X', 'Y'))))", {"A": "Y", "B": "Y", "X": "Y"}),
    Row("chaos", "Renames that go round in a circle are dropped, not followed for ever", "r = lk.resolve(lk.combine(links(('A', 'B'), ('B', 'A'), ('P', 'Q'))))", {"P": "Q"}, "high"),
    Row("architect", "On a day before the rename the stock has its old name", "i = pd.DataFrame({'instrument_id': [1], 'symbol': ['NEW'], 'first': ['2020-01-01']}); l = pd.DataFrame({'old': ['OLD'], 'new': ['NEW'], 'date': ['2024-06-01']}); r = [nm.names_at(i, l, d)[1] for d in ('2024-05-31', '2024-06-01', None)]", ["OLD", "NEW", "NEW"], "high"),
    # a day's file
    Row("chaos", "A price of zero drops the row", "r = bad(bars([(D[0], 0)]))", [0, [["NON_POSITIVE", "reject"]]], "high"),
    Row("chaos", "The same stock and day twice drops both rows", "r = bad(bars([(D[0], 100), (D[0], 101)]))", [0, [["DUP_IN_BATCH", "reject"]] * 2]),
    Row("chaos", "A close above the day's high drops the row", "b = bars([(D[0], 100)]); b['high'] = 99.0; r = bad(b)", [0, [["OHLC", "reject"]]]),
    Row("market", "A halving is quiet with its 1:2 split; a dividend of 1 rupee explains no halving", "b, p = bars([(D[1], 50)]), bars([(D[0], 100)]); r = [bad(b, p, a) for a in ([], [act('split', D[1], 2.0)], [act('dividend', D[1], 1.0)])]", [[1, [["JUMP", "warn"]]], [1, []], [1, [["JUMP", "warn"]]]]),
    Row("support", "A file of two stocks where three are the least is refused", "r = [x.rule for x in va.check_day(pd.concat([bars([(D[0], 1)], s) for s in 'AB']), RULES)]", ["SHORT_DAY"], "high"),
    Row("support", "Exactly 5% bad rows is kept, one more rolls back", "r = [va.too_many_rejects(n, 100, RULES) for n in (5, 6)]", [False, True]),
]

table("S2-MD", 1, "marketdata", "marketdata", PRELUDE, ROWS)
