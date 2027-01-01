"""Market data's store beyond one write: renamed companies joined and kept apart, what each reading function answers, the symbol links' own rules."""
# ruff: noqa: E501 - a row is one question and its answer

from tests.campaign.suite_002.ask import Raises, Row, table
from tests.campaign.suite_005.market import STORE

JOIN = STORE + '''
def link(o, n, d, source="manual", run=5, **k): put(lambda w: w.add_links(pd.DataFrame([dict(old=o, new=n, date=d)]), source, **k), day=None, run=run)
def held(): return sorted([int(r.instrument_id), r.symbol] for r in st.instruments().itertuples())
def kinds(): return st.issues().kind.tolist()
def told(): return st.links()[["old", "new", "date", "refused", "inferred"]].values.tolist()
def act(s, day, kind="dividend", size=1.0): return Action(s, day, kind, None if kind == "dividend" else size, size if kind == "dividend" else None, "nse")
def acts(): return [[a.symbol, a.ex_date, a.kind, a.amount if a.ratio is None else a.ratio] for a in st.actions(None, None, None)]
def two(a="2026-12-28", b="2026-12-30", oc=90.0, nc=100.0, oi=None, ni=None):
    """OLD (id 1) with a bar on day a and NEW (id 2) with one on day b."""
    seed("OLD", isin=oi); seed("NEW", isin=ni)
    put(lambda w: w.upsert_bars(bar("OLD", a, oc))); put(lambda w: w.upsert_bars(bar("NEW", b, nc)))
X, Y, X2 = "INE009A01013", "INE123A01012", "INE009A01021"
'''
J_ROWS = [
    Row("market", "A rename joins the two halves of a company's history under the new name", "two(); link('OLD', 'NEW', '2026-12-30'); r = [held(), bars(), kinds()]", [[[1, "NEW"]], [["NEW", "2026-12-28", 90.0], ["NEW", "2026-12-30", 100.0]], ["merge"]], "high"),
    Row("market", "Two names that traded on one day before the rename are two companies: refused", "two(b='2026-12-28'); link('OLD', 'NEW', '2026-12-30'); r = [held(), told()[0][3], kinds()]", [[[1, "OLD"], [2, "NEW"]], True, ["link_conflict"]], "high"),
    Row("data", "Both names on the day of the rename itself: joined, the new name's price counts, the loss is told", "two(a='2026-12-30'); link('OLD', 'NEW', '2026-12-30'); r = [bars(), kinds()]", [[["NEW", "2026-12-30", 100.0]], ["merge", "merge_conflict"]]),
    Row("market", "A typed link between two companies' ISINs is refused", "two(oi=X, ni=Y); link('OLD', 'NEW', '2026-12-30'); r = [held(), told()[0][3], kinds()]", [[[1, "OLD"], [2, "NEW"]], True, ["merge_refused"]], "high"),
    Row("market", "A new ISIN after a face value split is the same share: joined", "two(oi=X, ni=X2); link('OLD', 'NEW', '2026-12-30'); r = held()", [[1, "NEW"]], "high"),
    Row("market", "A refused link never leads the old name's prices to the other company", "two(oi=X, ni=Y); link('OLD', 'NEW', '2026-12-30'); put(lambda w: w.upsert_bars(bar('OLD', '2026-12-31', 91.0))); r = bars()", [["OLD", "2026-12-28", 90.0], ["OLD", "2026-12-31", 91.0], ["NEW", "2026-12-30", 100.0]], "high"),
    Row("architect", "A link stored before its companies joins them when they arrive", "link('OLD', 'NEW', '2026-12-30'); seed('OLD'); put(lambda w: w.upsert_instruments([eq('NEW')])); r = held()", [[1, "NEW"]], "high"),
    Row("architect", "A link stored before its companies is refused once their ISINs name two", "link('OLD', 'NEW', '2026-12-30'); seed('OLD', isin=X); put(lambda w: w.upsert_instruments([eq('NEW', isin=Y)])); r = [held(), told()[0][3]]", [[[1, "OLD"], [2, "NEW"]], True], "high"),
    Row("market", "Three names in a row become one company, whichever link came first", "seed('A', 'B', 'C'); link('B', 'C', '2026-12-20'); link('A', 'B', '2026-12-10'); put(lambda w: w.upsert_bars(bar('A', '2026-12-01'))); r = [held(), bars()]", [[[1, "C"]], [["C", "2026-12-01", 100.0]]], "high"),
    Row("market", "A company that takes its old name back stays one company", "seed('A'); link('A', 'B', '2026-06-01'); put(lambda w: w.upsert_instruments([eq('B')]), '2026-06-01'); put(lambda w: w.upsert_bars(bar('B', '2026-06-01'))); link('B', 'A', '2026-12-30'); put(lambda w: w.upsert_instruments([eq('A')])); put(lambda w: w.upsert_bars(bar('A'))); r = [len(held()), len(set(b[0] for b in bars()))]", [1, 1]),
    Row("data", "A name linked to itself is no link", "seed('A'); link('A', 'A', '2026-12-30'); r = told()", []),
    Row("data", "A link without its source is refused", "link('A', 'B', '2026-12-30', None); r = 1", Raises("source")),
    Row("data", "A link on a day that does not exist is refused, and nothing stored", "e = fails(link, 'A', 'B', '2026-02-30'); r = [e, told()]", ["ValueError", []]),
    Row("support", "The same link stored again joins and tells nothing new", "two(); link('OLD', 'NEW', '2026-12-30'); link('OLD', 'NEW', '2026-12-30', run=6); r = [len(told()), kinds()]", [1, ["merge"]]),
    Row("data", "A guessed link day seen for sure is sure, and stays so", "link('A', 'B', '2026-12-30', inferred=True); a = told()[0][4]; link('A', 'B', '2026-12-30'); b = told()[0][4]; link('A', 'B', '2026-12-30', inferred=True); r = [a, b, told()[0][4]]", [True, False, False]),
    Row("market", "The old name's dividend belongs to the joined company", "two(); put(lambda w: w.upsert_actions([act('OLD', '2026-12-28', size=3.0)], '2026-12-28')); link('OLD', 'NEW', '2026-12-30'); r = acts()", [["NEW", "2026-12-28", "dividend", 3.0]], "high"),
    Row("data", "One dividend under both names: the new name's amount, the earlier first sight", "two(); put(lambda w: w.upsert_actions([act('OLD', '2026-12-28', size=3.0)], '2026-12-01')); put(lambda w: w.upsert_actions([act('NEW', '2026-12-28', size=4.0)], '2026-12-29')); link('OLD', 'NEW', '2026-12-30'); f = st.action_frame(None, None, None, with_seen=True); r = f[['amount', 'first_seen']].values.tolist()", [[4.0, "2026-12-01"]], "high"),
    Row("market", "Market caps and surveillance move with the company", "two(); put(lambda w: w.upsert_caps(pd.DataFrame([dict(symbol='OLD', date='2026-12-28', market_cap=5e9)]), 'nse')); put(lambda w: w.upsert_surveillance(pd.DataFrame([dict(symbol='OLD', date='2026-12-28', list='ASM', stage='1')]), 'nse')); link('OLD', 'NEW', '2026-12-30'); r = [st.caps()[['symbol', 'market_cap']].values.tolist(), st.surveillance()[['symbol', 'list']].values.tolist()]", [[["NEW", 5e9]], [["NEW", "ASM"]]], "high"),
    Row("market", "A future on the joined share points to the share that stays", "two(); put(lambda w: w.upsert_instruments([Instrument('NEW27JANFUT', 'future', segment='FO', underlying='NEW', expiry='2027-01-28', lot_size=50)])); link('OLD', 'NEW', '2026-12-30'); f = st.instruments('future'); r = f[['underlying', 'underlying_id']].values.tolist()", [["NEW", 1]], "high"),
    Row("chaos", "A write that fails after a join takes the join back, and tells of none", "two()\ndef f(w): w.add_links(pd.DataFrame([dict(old='OLD', new='NEW', date='2026-12-30')]), 'manual'); raise RuntimeError('cut')\ne = fails(put, f); r = [e, held(), told(), 'merge' in kinds()]", ["RuntimeError", [[1, "OLD"], [2, "NEW"]], [], False], "high"),
    Row("architect", "Dropping one source's link leaves the other source's and the refused ones", "link('A', 'B', '2026-12-10', 'nse'); link('A', 'B', '2026-12-11', 'manual'); two(oi=X, ni=Y); link('OLD', 'NEW', '2026-12-30', 'nse'); put(lambda w: w.drop_links([('A', 'B'), ('OLD', 'NEW')], 'nse')); r = [t[:3] for t in told()]", [["A", "B", "2026-12-11"], ["OLD", "NEW", "2026-12-30"]]),
    Row("data", "Of a pair's links the one seen is kept before a later guessed one", "link('A', 'B', '2026-12-10', 'ISIN'); link('A', 'B', '2026-12-20', 'ISIN', inferred=True); put(lambda w: w.keep_one_link([('A', 'B')], 'ISIN')); r = [t[2] for t in told()]", ["2026-12-10"]),
    Row("data", "Of two seen links of a pair the later is kept", "link('A', 'B', '2026-12-10', 'ISIN'); link('A', 'B', '2026-12-20', 'ISIN'); put(lambda w: w.keep_one_link([('A', 'B')], 'ISIN')); r = [t[2] for t in told()]", ["2026-12-20"]),
    Row("market", "Both names in one day's file before the rename: the link is refused, naming the day", "link('A', 'B', '2026-12-30'); g = []; put(lambda w: g.extend(w.refuse_crossed_links(['A', 'B', 'C'], '2026-12-15'))); r = [g, told()[0][3], '2026-12-15' in st.issues().detail.iloc[0]]", [[["A", "B", "2026-12-30"]], True, True], "high"),
    Row("market", "Both names on the rename's own day refuse nothing", "link('A', 'B', '2026-12-30'); g = []; put(lambda w: g.extend(w.refuse_crossed_links(['A', 'B'], '2026-12-30'))); r = [g, told()[0][3]]", [[], False]),
    Row("market", "Where the day's file gives both ISINs they decide, not the names", "link('A', 'B', '2026-12-30'); g = []; put(lambda w: g.extend(w.refuse_crossed_links(['A', 'B'], '2026-12-15', ['A', 'B']))); h = []; put(lambda w: h.extend(w.refuse_crossed_links(['A', 'B'], '2026-12-15', ['A']))); r = [len(g), len(h)]", [0, 1]),
    Row("architect", "A link the ISINs themselves showed is never refused by names", "link('A', 'B', '2026-12-30', 'ISIN'); g = []; put(lambda w: g.extend(w.refuse_crossed_links(['A', 'B'], '2026-12-15'))); r = [g, told()[0][3]]", [[], False]),
    Row("market", "A fund's new scheme code under the same symbol is the same ETF", "seed('GOLDETF', isin='INF109K01012'); put(lambda w: w.upsert_instruments([eq('GOLDETF', isin='INF109KC1AB2')])); r = held()", [[1, "GOLDETF"]]),
    Row("data", "A file without ISINs does not wipe the stored one", "seed('AAA', isin=X); put(lambda w: w.upsert_instruments([eq('AAA')])); r = st.instruments()['isin'].tolist()", ["INE009A01013"], "high"),
    Row("data", "The old name in a late file does not rename the company back", "two(); link('OLD', 'NEW', '2026-12-30'); put(lambda w: w.upsert_instruments([eq('OLD')]), day='2026-12-28'); r = held()", [[1, "NEW"]], "high"),
]

READ = JOIN + '''
def week(s="AAA", days=("2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24", "2026-12-28", "2026-12-29")):
    for d in days: put(lambda w: w.upsert_bars(bar(s, d)))
'''
R_ROWS = [
    Row("market", "The last session is the stock market's: an index bar of a later day does not move it", "seed(); put(lambda w: w.upsert_instruments([Instrument('NIFTY 50', 'index')])); put(lambda w: w.upsert_bars(bar('AAA', '2026-12-29'))); put(lambda w: w.upsert_bars(bar('NIFTY 50', '2026-12-30'), kind='index')); r = [st.last_session('bars'), st.last_session('bars', '2026-12-28')]", ["2026-12-29", None], "high"),
    Row("support", "A dataset nobody knows is refused by name", "st.last_session('prices'); r = 1", Raises("prices")),
    Row("data", "The days with bars are the stocks', or the asked instruments'", "seed(); put(lambda w: w.upsert_instruments([Instrument('NIFTY 50', 'index')])); put(lambda w: w.upsert_bars(bar('AAA', '2026-12-29'))); put(lambda w: w.upsert_bars(bar('NIFTY 50', '2026-12-30'), kind='index')); r = [st.bar_dates('2026-12-01', '2026-12-31'), st.bar_dates('2026-12-01', '2026-12-31', [2]), st.bar_dates('2026-12-01', '2026-12-31', [])]", [["2026-12-29"], ["2026-12-30"], []]),
    Row("data", "A stock with no bar by the day has no last bar then, but its first and newest", "seed(); week(); s = st.bar_spans('2026-12-01').iloc[0]; r = [s['first'], None if pd.isna(s['last']) else s['last'], s['newest']]", ["2026-12-21", None, "2026-12-29"]),
    Row("data", "The last bar as of a holiday is the session before it", "seed(); week(); r = st.bar_spans('2026-12-25').iloc[0]['last']", "2026-12-24"),
    Row("market", "A dividend learned of late is not shown to a day before the store knew it", "seed(); put(lambda w: w.upsert_actions([act('AAA', '2026-12-01')], '2026-12-20')); r = [len(st.actions(None, None, None, d)) for d in ('2026-12-19', '2026-12-20')]", [0, 1], "high"),
    Row("data", "A dividend stored again with an earlier sight keeps the earlier, with the newer amount", "seed(); put(lambda w: w.upsert_actions([act('AAA', '2026-12-01', size=2.0)], '2026-12-05')); put(lambda w: w.upsert_actions([act('AAA', '2026-12-01', size=3.0)], '2026-12-20')); f = st.action_frame(None, None, None, with_seen=True); r = f[['amount', 'first_seen']].values.tolist()", [[3.0, "2026-12-05"]]),
    Row("market", "A stock not listed yet, or gone from this day, is not on the day's list", "seed('AAA', listed='2026-12-10'); seed('BBB', delisted='2026-12-20'); r = [st.instruments(as_of=d).symbol.tolist() for d in ('2026-12-09', '2026-12-10', '2026-12-19', '2026-12-20')]", [["BBB"], ["AAA", "BBB"], ["AAA", "BBB"], ["AAA"]], "high"),
    Row("performance", "A factor asks only for the first and last bar and the two around the ex-date", "seed(); week(); put(lambda w: w.upsert_actions([act('AAA', '2026-12-24', 'split', 2.0)], '2026-12-24')); r = st.factor_rows(None).date.tolist()", ["2026-12-21", "2026-12-23", "2026-12-24", "2026-12-29"], "high"),
    Row("market", "An ex-date on a day the stock did not trade takes the next bar", "seed(); week(); put(lambda w: w.upsert_actions([act('AAA', '2026-12-25', 'split', 2.0)], '2026-12-24')); r = st.factor_rows(None).date.tolist()", ["2026-12-21", "2026-12-24", "2026-12-28", "2026-12-29"], "high"),
    Row("performance", "A stock without any action asks for no bar", "seed(); week(); r = len(st.factor_rows(None))", 0),
    Row("architect", "A mark nobody set is nothing; set twice it holds the last", "a = st.mark('checked'); put(lambda w: w.set_mark('checked', '2026-12-01')); put(lambda w: w.set_mark('checked', '2026-12-02')); r = [a, st.mark('checked')]", [None, "2026-12-02"]),
    Row("data", "The fast read gives days counted from 1970 and refuses a column it does not have", "seed(); put(lambda w: w.upsert_bars(bar())); g = st.bar_arrays(None, None, None, ['close']); r = [g['day'].tolist(), g['close'].tolist(), fails(st.bar_arrays, None, None, None, ['symbol'])]", [[20817], [100.0], "ValueError"]),
    Row("data", "A total return index day given twice in one file is refused", "put(lambda w: w.upsert_tri(pd.DataFrame([['N50', '2026-12-30', 1.0], ['N50', '2026-12-30', 2.0]], columns=['index', 'date', 'value']), 'csv')); r = 1", Raises("repeat")),
    Row("data", "A total return index day stored again has the newer value, and both ends of a range count", "q = lambda v: pd.DataFrame([['N50', d, v] for d in ('2026-12-28', '2026-12-29', '2026-12-30')], columns=['index', 'date', 'value']); put(lambda w: w.upsert_tri(q(1.0), 'csv')); put(lambda w: w.upsert_tri(q(2.0), 'csv')); r = st.tri('N50', '2026-12-29', '2026-12-30')[['date', 'value']].values.tolist()", [["2026-12-29", 2.0], ["2026-12-30", 2.0]]),
    Row("support", "The runs come newest first, no more than asked", "for n in (1, 2, 3): seed('AAA', run=n)\nr = st.runs(2).run_id.tolist()", [3, 2]),
    Row("chaos", "A source's error of a million letters is stored cut", "from marketdata.storage import duckdb_store as d; put(lambda w: w.log_issue('gap', 'x' * 1_000_000)); r = len(st.issues().detail.iloc[0]) == d.TEXT_MAX < 100_000", True),
    Row("support", "Issues are found by kind and from a day on", "put(lambda w: (w.log_issue('gap', 'a', date='2026-12-01'), w.log_issue('drift', 'b', date='2026-12-20'))); r = [st.issues('2026-12-10').kind.tolist(), st.issues(kinds=['gap']).detail.tolist(), st.issues(kinds=[]).detail.tolist()]", [["drift"], ["a"], []]),
    Row("data", "Stocks the store came to know after a day: by a later bar, else by their first sight", "seed('AAA', 'BBB'); put(lambda w: w.upsert_bars(bar('AAA', '2026-12-10'))); put(lambda w: w.upsert_instruments([eq('CCC')]), day='2026-12-20'); r = [st.known_after([1, 2, 3], '2026-12-09') >= {1, 3}, 3 in st.known_after([1, 2, 3], '2026-12-20'), 1 in st.known_after([1], '2026-12-10')]", [True, False, False]),
    Row("data", "Taking back an action says how many rows went", "seed(); put(lambda w: w.upsert_actions([act('AAA', '2026-12-24', 'split', 2.0), act('AAA', '2026-12-24')], '2026-12-24')); n = []; put(lambda w: n.extend([w.drop_actions([(1, '2026-12-24', 'split'), (1, '2026-12-25', 'split')]), w.drop_actions([])])); r = [n, acts()]", [[1, 0], [["AAA", "2026-12-24", "dividend", 1.0]]]),
    Row("market", "A demerger may lack its size, but a size of one or less, or no number, is refused", "def f(k, v): return fails(Action, 'A', '2026-12-24', k, v, None, 'x')\nr = [f('demerger', None), f('demerger', 1.0), f('demerger', 1.2), f('split', float('nan')), f('split', float('inf')), f('bonus', 0.0)]", ["answered", "ValueError", "answered", "ValueError", "ValueError", "ValueError"], "high"),
    Row("data", "A day that does not exist is refused by every question", "r = [fails(f) for f in (lambda: st.bars(None, '2026-02-30', None), lambda: st.caps('30-12-2026'), lambda: st.surveillance('2026-13-01'), lambda: st.instruments(as_of=''), lambda: st.known_after([1], 'today'), lambda: st.tri('N50', '2026-2-3', None))]", ["ValueError"] * 6),
]

LINKS = '''
import pandas as pd
from marketdata.core.links import combine, new_links, resolve
def L(*rows): return pd.DataFrame([list(r) for r in rows], columns=["old", "new", "date"])
def S(*rows): return pd.DataFrame([list(r) for r in rows], columns=["old", "new", "date", "source", "refused", "inferred"])
def pairs(f): return f[["old", "new"]].values.tolist()
def add(stored=S(), manual=L(), nse=L(), first="2007-01-01", last="2026-12-30"): return new_links(stored, manual, nse, first, last).values.tolist()
D = "2020-01-01"
'''
K_ROWS = [
    Row("market", "Every older name leads to the newest", "r = resolve(L(('A', 'B', D), ('B', 'C', D)))", {"A": "C", "B": "C"}, "high"),
    Row("chaos", "Links in a ring end, and none of the ring is used", "r = [pairs(combine(L(('A', 'B', D), ('B', 'A', D), ('X', 'Y', D)))), len(resolve(L(('A', 'B', D), ('B', 'A', D))))]", [[["X", "Y"]], 2], "high"),
    Row("chaos", "A name that leads into a ring is not used either", "r = pairs(combine(L(('Z', 'A', D), ('A', 'B', D), ('B', 'A', D))))", []),
    Row("architect", "The first table's link of a name wins over a later table's", "r = pairs(combine(L(('A', 'B', D)), L(('A', 'C', D), ('D', 'E', D))))", [["A", "B"], ["D", "E"]]),
    Row("chaos", "No tables and empty tables give an empty table with its columns", "r = [list(combine().columns)[:2], list(combine(L()).columns)[:2], resolve(L())]", [["old", "new"], ["old", "new"], {}]),
    Row("data", "A table without its columns is refused", "combine(pd.DataFrame({'old': ['A']})); r = 1", Raises("new")),
    Row("performance", "A chain of fifteen hundred names is followed in seconds", "import time; t = time.process_time(); m = resolve(combine(L(*[(f'N{i}', f'N{i+1}', D) for i in range(1500)]))); r = [m['N0'], time.process_time() - t < 5]", ["N1500", True]),
    Row("architect", "The owner's map wins over NSE's file for a name it holds", "r = add(manual=L(('A', 'B', D)), nse=L(('A', 'C', D), ('D', 'E', D)))", [["A", "B", "2020-01-01", "manual"], ["D", "E", "2020-01-01", "nse_symbolchange"]], "high"),
    Row("market", "A rename after the newest session, or before the history, is not stored yet", "r = add(nse=L(('A', 'B', '2026-12-31'), ('C', 'D', '2006-12-31'), ('E', 'F', '2026-12-30'), ('G', 'H', '2007-01-01')))", [["E", "F", "2026-12-30", "nse_symbolchange"], ["G", "H", "2007-01-01", "nse_symbolchange"]], "high"),
    Row("support", "A pair already stored for sure is not added again, on any day", "r = add(S(('A', 'B', '2019-12-31', 'ISIN', False, False)), nse=L(('A', 'B', D)))", []),
    Row("support", "A refused pair is not tried again", "r = add(S(('A', 'B', '2019-12-31', 'manual', True, True)), manual=L(('A', 'B', D)))", [], "high"),
    Row("data", "A pair stored with a guessed day gets NSE's exact one", "r = add(S(('A', 'B', '2019-06-01', 'ISIN', False, True)), nse=L(('A', 'B', D)))", [["A", "B", "2020-01-01", "nse_symbolchange"]], "high"),
    Row("data", "A pair twice in NSE's file is added once, on its latest day", "r = add(nse=L(('A', 'B', '2015-01-01'), ('A', 'B', D)))", [["A", "B", "2020-01-01", "nse_symbolchange"]]),
    Row("data", "A name mapped to itself is not added", "r = add(manual=L(('A', 'A', D)), nse=L(('B', 'B', D)))", [], "low"),
]

table("S6-JOI", 1, "companies that change their name", "marketdata", JOIN, J_ROWS)
table("S6-RED", 1, "the store's answers", "marketdata", READ, R_ROWS)
table("S6-LNK", 1, "the links between names", "marketdata", LINKS, K_ROWS)
