"""Suite 4, spoiled answers from the sources that need more than a file: Yahoo, SmartAPI's market data, the total-return index, the
broker's account and the news. Each source is given the answer in place of the network; no real credential is used, and no call leaves."""
# ruff: noqa: E501 - a row is one question and its answer

from __future__ import annotations

from tests.campaign.suite_002.ask import Raises, Row, table
from tests.campaign.suite_004.replies import refused

COMMON = '''
import base64, json, logging, os, sys, time
import numpy as np, pandas as pd
DAY = "2026-12-29"  # a Tuesday
def kind(f):
    try: f()
    except Exception as e: return type(e).__name__
    return "answered"
'''

YAHOO = COMMON + '''
from marketdata.errors import RateLimited, SourceError
from marketdata.providers.yahoo import Yahoo
COLS = ["Open", "High", "Low", "Close", "Volume", "Dividends", "Stock Splits"]
def frame(*rows):
    """rows: (day, close, volume, dividend, split)"""
    rows = [(*r, *[1000, 0.0, 0.0][len(r) - 2:]) for r in rows]
    return pd.DataFrame([[c, c, c, c, v, d, s] for _, c, v, d, s in rows], columns=COLS, index=pd.DatetimeIndex([r[0] for r in rows]))
def answer(**by): return pd.concat({f"{t}.NS": f for t, f in by.items()}, axis=1)
def source(reply, log=None):
    asked = []
    def download(tickers, **kw):
        asked.append((list(tickers), kw))
        if log: logging.getLogger("yfinance").error(log)
        if isinstance(reply, Exception): raise reply
        return reply
    y = Yahoo(download=download); y.asked = asked
    return y
def bars(reply, start="2026-12-01", end=DAY, symbols=("AAA",), log=None):
    y = source(reply, log)
    out = pd.concat([y.history(s, start, end) for s in symbols]) if len(symbols) > 1 else y.history(symbols[0], start, end)
    return out[["date", "close", "volume"]].values.tolist()
def acts(reply, symbols=("AAA",), start="2026-12-01", end=DAY):
    return [[a.symbol, a.ex_date, a.kind, a.ratio if a.amount is None else a.amount] for a in source(reply).actions(start, end, list(symbols))]
'''
D = "2026-12-29"
Y_ROWS = [
    Row("market", "A stock's days are read as traded", "r = bars(answer(AAA=frame(('2026-12-28', 10), (DAY, 11))))", [["2026-12-28", 10, 1000], [D, 11, 1000]], "high"),
    Row("market", "Prices and volume before a later split are put back as they traded", "r = bars(answer(AAA=frame(('2026-12-24', 20, 5000), ('2026-12-28', 21, 5000, 0, 5), (DAY, 22, 5000))))", [["2026-12-24", 100, 1000], ["2026-12-28", 21, 5000], [D, 22, 5000]], "high"),
    Row("market", "Two later splits multiply for the oldest day", "r = bars(answer(AAA=frame(('2026-12-23', 10, 6000), ('2026-12-24', 10, 6000, 0, 2), ('2026-12-28', 10, 6000, 0, 3))))", [["2026-12-23", 60, 1000], ["2026-12-24", 30, 2000], ["2026-12-28", 10, 6000]], "high"),
    Row("market", "A split after the last day asked still puts the asked days back", "r = bars(answer(AAA=frame(('2026-12-24', 20, 5000), (DAY, 21, 5000, 0, 5))), end='2026-12-24')", [["2026-12-24", 100, 1000]], "high"),
    Row("market", "A day Yahoo filled in with no trade is no day of the stock", "r = bars(answer(AAA=frame(('2026-12-28', 10, 0), (DAY, 11))))", [[D, 11, 1000]], "high"),
    Row("market", "A split told on a day without trade still counts for the days before", "r = bars(answer(AAA=frame(('2026-12-24', 20, 5000), ('2026-12-28', 20, 0, 0, 5), (DAY, 20, 5000))))", [["2026-12-24", 100, 1000], [D, 20, 5000]], "high"),
    Row("data", "A split of zero, minus, 'nan' or 'inf' changes nothing", "r = [bars(answer(AAA=frame(('2026-12-28', 10), (DAY, 10, 1000, 0, s)))) for s in (0.0, -5.0, float('nan'), float('inf'))]", [[["2026-12-28", 10, 1000], [D, 10, 1000]]] * 4, "high"),
    Row("data", "A day without any price is left out", "r = bars(answer(AAA=frame(('2026-12-28', float('nan')), (DAY, 11))))", [[D, 11, 1000]]),
    Row("data", "Two rows of one day leave one", "r = bars(answer(AAA=frame((DAY, 10), (DAY, 11))))", [[D, 11, 1000]]),
    Row("data", "Days in the exchange's own time zone keep their date", "f = frame(('2026-12-28', 10), (DAY, 11)); f.index = f.index.tz_localize('Asia/Kolkata'); r = [x[0] for x in bars(answer(AAA=f))]", ["2026-12-28", D], "high"),
    Row("data", "An answer grouped by price instead of by stock is read", "r = bars(answer(AAA=frame((DAY, 11)), BBB=frame((DAY, 12))).swaplevel(0, 1, axis=1))", [[D, 11, 1000]]),
    Row("data", "An answer for one stock without its name is that stock's", "r = bars(frame((DAY, 11)))", [[D, 11, 1000]]),
    Row("market", "A dividend is told a share as it was on its day", "r = acts(answer(AAA=frame(('2026-12-23', 10, 1000, 2.0), ('2026-12-28', 10, 1000, 0, 5))))", [["AAA", "2026-12-28", "split", 5], ["AAA", "2026-12-23", "dividend", 10]], "high"),
    Row("market", "A dividend and a bonus on one day: the dividend is a share before the bonus", "r = acts(answer(AAA=frame(('2026-12-28', 10, 1000, 5.5, 2.0))))", [["AAA", "2026-12-28", "split", 2], ["AAA", "2026-12-28", "dividend", 11]], "high"),
    Row("market", "A ratio within 5% of one is a rights issue, not a split", "r = acts(answer(AAA=frame(('2026-12-28', 10, 1000, 0, 1.03))))", []),
    Row("data", "A dividend of minus, 'nan' or 'inf' is none", "r = [acts(answer(AAA=frame((DAY, 10, 1000, d)))) for d in (-1.0, float('nan'), float('inf'))]", [[], [], []], "high"),
    Row("support", "A stock Yahoo does not answer for is named, not taken as without actions", "y = source(answer(AAA=frame((DAY, 10)))); y.actions('2026-12-01', DAY, ['AAA', 'BBB']); r = y.unanswered", ["BBB"], "high"),
    Row("chaos", "A download that breaks off is the source's error", "r = bars(ConnectionError('no route'))", refused("ConnectionError"), "high"),
    Row("security", "The error of a broken download does not repeat its address", "try: bars(ConnectionError('GET https://user:pw@example.com failed'))\nexcept SourceError as e: r = 'pw' in str(e)", False, "high"),
    Row("support", "'Too many requests' is a rate limit", "r = [kind(lambda: bars(RuntimeError('HTTP 429 Too Many Requests'))), kind(lambda: bars(None, log='Rate limited. Try after a while.'))]", ["RateLimited", "RateLimited"], "high"),
    Row("chaos", "A failed download Yahoo only writes to its log is a failure, not an empty answer", "r = bars(pd.DataFrame(), log=\"['AAA.NS']: ConnectionError('timed out')\")", refused("failed"), "high"),
    Row("support", "A stock Yahoo does not know is no failure", "r = bars(pd.DataFrame(), log=\"['AAA.NS']: possibly delisted; no price data found\")", []),
    Row("chaos", "An answer of nothing at all is no day", "r = [bars(None), bars(pd.DataFrame())]", [[], []]),
    Row("chaos", "Prices that are texts are missing, not read as numbers", "f = frame(('2026-12-28', 10), (DAY, 11)).astype(object); f.iloc[1, 3] = 'n/a'; r = bars(answer(AAA=f))", [["2026-12-28", 10, 1000], [D, "nan", 1000]]),
    Row("support", "A hundred and one stocks are three downloads, no stock twice", "y = source(pd.DataFrame()); y.bars(DAY, [f'S{i}' for i in range(101)]); r = [[len(a[0]) for a in y.asked], len({t for a in y.asked for t in a[0]})]", [[50, 50, 1], 101]),
]

SMART = COMMON + '''
from marketdata.errors import BodyError, Paused, RateLimited, SourceError
from marketdata.providers.smartapi import SmartApi
KEYS = {"ANGEL_API_KEY": "key-of-a-test", "ANGEL_CLIENT_CODE": "T000", "ANGEL_MPIN": "0000", "ANGEL_TOTP_SECRET": "JBSWY3DPEHPK3PXP"}
SCRIPS = [{"token": "11", "symbol": "AAA-EQ", "exch_seg": "NSE", "lotsize": "1", "tick_size": "5.000000", "instrumenttype": ""},
          {"token": "12", "symbol": "BBB-BE", "exch_seg": "NSE", "lotsize": "1", "tick_size": "5.000000", "instrumenttype": ""},
          {"token": "99", "symbol": "Nifty 50", "exch_seg": "NSE", "lotsize": "1", "tick_size": "0", "instrumenttype": "AMXIDX"}]
OK = {"status": True, "message": "SUCCESS", "errorcode": "", "data": {"jwtToken": "a.b.c"}}
def no(code, text="refused"): return {"status": False, "message": text, "errorcode": code, "data": None}
def data(x): return {"status": True, "message": "SUCCESS", "errorcode": "", "data": x}
class Broker:
    """Scripted answers: each call takes the next one of its kind, the last one stays."""
    def __init__(self, candles=(), login=(OK,), scrips=SCRIPS):
        self.by, self.scrips, self.calls, self.bodies = {"login": list(login), "candle": list(candles), "logout": [data(None)]}, scrips, [], []
    def get(self, url, params=None):
        self.calls.append("scrips"); return self.scrips if isinstance(self.scrips, bytes) else json.dumps(self.scrips).encode()
    def post_json(self, url, body, headers):
        k = "logout" if "logout" in url else "login" if "loginBy" in url else "candle"
        self.calls.append(k); self.bodies.append(body)
        a = self.by[k].pop(0) if len(self.by[k]) > 1 else self.by[k][0]
        if isinstance(a, Exception): raise a
        return a
def api(*candles, env=KEYS, **kw):
    return SmartApi(Broker([c if isinstance(c, (dict, Exception)) and not (isinstance(c, dict) and "x" in c) else data(c["x"] if isinstance(c, dict) else c) for c in candles], **kw), env, clock=lambda: 1000.0, sleep=lambda s: None)
def day(*candles, symbol="AAA", **kw):
    return api(*candles, **kw).history(symbol, "2026-12-01", DAY)[["date", "close", "volume"]].values.tolist()
def bar(stamp="2026-12-29T00:00:00+05:30", close=10, volume=1000): return [stamp, close, close, close, close, volume]
'''
S_ROWS = [
    Row("market", "A day's candle is read on its Indian date", "r = day([bar(), bar('2026-12-27T18:30:00Z', 9)])", [["2026-12-28", 9, 1000], [D, 10, 1000]], "high"),
    Row("data", "A time without a zone is Indian time already", "r = day([bar('2026-12-29T00:00:00')])", [[D, 10, 1000]]),
    Row("data", "A price sent as a text is read, a word is missing", "r = day([bar(close='10.5'), bar('2026-12-28T00:00:00+05:30', 'n/a')])", [["2026-12-28", "nan", 1000], [D, 10.5, 1000]]),
    Row("data", "One day twice in the answer is one day", "r = day([bar(close=9), bar(close=10)])", [[D, 10, 1000]]),
    Row("data", "Candles of days not asked for are left out", "r = day([bar('2026-11-30T00:00:00+05:30'), bar()])", [[D, 10, 1000]]),
    Row("market", "A stock listed only in BE is asked by that row's number", "a = api([bar()]); a.history('BBB', DAY, DAY); r = a.http.bodies[-1]['symboltoken']", "12"),
    Row("market", "A stock SmartAPI does not list gives no row and asks nothing", "a = api([bar()]); r = [len(a.history('ZZZ', DAY, DAY)), a.http.calls]", [0, ["scrips"]]),
    Row("support", "A thousand days are asked in three parts without a gap", "a = api([bar()]); a.history('AAA', '2024-01-01', '2026-09-26'); r = [[b['fromdate'][:10], b['todate'][:10]] for b in a.http.bodies if 'fromdate' in b]", [["2024-01-01", "2025-02-03"], ["2025-02-04", "2026-03-10"], ["2026-03-11", "2026-09-26"]]),
    Row("chaos", "No candles is no row", "r = [day({'x': None}), day([])]", [[], []]),
    Row("chaos", "Candles that are a number are the source's error, not a crash", "r = day({'x': 5})", refused("")),
    Row("chaos", "Candles that are a text are the source's error", "r = day({'x': 'none today'})", refused("unreadable")),
    Row("chaos", "A candle with a field missing is the source's error", "r = day([['2026-12-29T00:00:00+05:30', 1, 2]])", refused("unreadable"), "high"),
    Row("chaos", "A candle that is null is the source's error", "r = day([None])", refused("unreadable")),
    Row("chaos", "A candle whose time does not read is the source's error", "r = day([bar('yesterday')])", refused("unreadable")),
    Row("support", "An error answer names its code", "r = day(no('AB1004', 'Something went wrong'))", Raises("AB1004", "BodyError"), "high"),
    Row("security", "A wrong PIN is tried once, and nothing is asked after it", "a = api([bar()], login=[no('AB1007', 'Invalid mpin')])\nr = [kind(lambda: a.history('AAA', DAY, DAY)), kind(lambda: a.history('AAA', DAY, DAY)), a.http.calls.count('login'), a.http.calls.count('candle')]", ["Paused", "Paused", 1, 0], "high"),
    Row("security", "A log-in without a session is not tried again", "a = api([bar()], login=[data(None)])\nr = [kind(lambda: a.history('AAA', DAY, DAY)), kind(lambda: a.history('AAA', DAY, DAY)), a.http.calls.count('login')]", ["Paused", "Paused", 1], "high"),
    Row("security", "A log-in answer that is a list is a refusal, not a crash", "a = api([bar()], login=[data([1])]); r = [kind(lambda: a.history('AAA', DAY, DAY)), a.http.calls.count('login')]", ["Paused", 1]),
    Row("support", "A late one-time code is tried once more, with the next code", "a = api([bar()], login=[no('AB1050'), OK]); a.history('AAA', DAY, DAY); t = [b['totp'] for b in a.http.bodies if 'totp' in b]; r = [len(t), t[0] == t[1]]", [2, False], "high"),
    Row("security", "Two late one-time codes stop the log-in", "a = api([bar()], login=[no('AB1050')]); r = [kind(lambda: a.history('AAA', DAY, DAY)), a.http.calls.count('login')]", ["Paused", 2], "high"),
    Row("security", "Three log-ins that break off are the most a run sends", "a = api([bar()], login=[SourceError('smartapi', 'HTTP 502', 502)]); r = [[kind(lambda: a.history('AAA', DAY, DAY)) for _ in range(5)], a.http.calls.count('login')]", [["SourceError", "SourceError", "SourceError", "Paused", "Paused"], 3], "high"),
    Row("support", "A session that ran out is renewed once and the call repeated", "a = api(no('AG8001'), [bar()]); r = [len(a.history('AAA', DAY, DAY)), a.http.calls]", [1, ["scrips", "login", "candle", "login", "candle"]], "high"),
    Row("security", "A session refused again after it was renewed stops the source", "a = api(no('AG8001')); r = [kind(lambda: a.history('AAA', DAY, DAY)), a.http.calls.count('login')]", ["Paused", 2], "high"),
    Row("security", "Without credentials no call is made", "a = api([bar()], env={}); r = [kind(lambda: a.history('AAA', DAY, DAY)), a.http.calls]", ["Paused", []], "high"),
    Row("security", "A one-time secret that is no secret is not repeated in the error", "a = api([bar()], env={**KEYS, 'ANGEL_TOTP_SECRET': 'not-base-32-1890'})\ntry: a.history('AAA', DAY, DAY)\nexcept Paused as e: r = ['1890' in str(e) or '1890' in repr(e.__context__) or '1890' in repr(a), 'ANGEL_TOTP_SECRET' in str(e)]", [False, True], "high"),
    Row("chaos", "A page in place of the list of instruments is the source's error", "r = day([bar()], scrips=b'<html></html>')", refused("not a list"), "high"),
    Row("chaos", "Rows of the list of instruments that are no objects are passed over", "r = day([bar()], scrips=[None, 5, 'x', *SCRIPS])", [[D, 10, 1000]]),
    Row("chaos", "An index row without its number is the source's error or no row, not a crash", "a = api([bar()], scrips=[{'symbol': 'Nifty 50', 'exch_seg': 'NSE', 'instrumenttype': 'AMXIDX'}]); k = kind(lambda: a.index_bars('NIFTY 50', DAY, DAY)); r = k in ('answered', 'SourceError')", True),
    Row("data", "A tick of five paise is 0.05 rupees; a lot that is no number is missing", "a = api(scrips=[{'token': '1', 'symbol': f'{s}-EQ', 'exch_seg': 'NSE', 'lotsize': l, 'tick_size': t} for s, l, t in (('A', '1', '5.000000'), ('B', '', '-1'), ('C', 'inf', 'nan'))]); r = [[i.symbol, i.lot_size, i.tick_size] for i in a.instruments(DAY)]", [["A", 1, 0.05], ["B", None, None], ["C", None, None]]),
    Row("market", "The contracts and other exchanges in the list are no stocks", "a = api(scrips=[*SCRIPS, {'token': '5', 'symbol': 'AAA-EQ', 'exch_seg': 'BSE'}, {'token': '6', 'symbol': 'AAA26DECFUT', 'exch_seg': 'NFO'}, {'token': '7', 'symbol': 'CCC-SM', 'exch_seg': 'NSE'}]); r = sorted(i.symbol for i in a.instruments(DAY))", ["AAA", "BBB"]),
]

TRI = COMMON + '''
from marketdata.errors import Paused, RateLimited, SourceError
from marketdata.providers.niftyindices import NiftyIndices
class Site:
    def __init__(self, *answers): self.answers, self.asked = list(answers), []
    def post_json(self, url, body, headers):
        self.asked.append((url, body["cinfo"]))
        a = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(a, Exception): raise a
        return a
def row(day="29 Dec 2026", value="39000.5"): return {"Date": day, "TotalReturnsIndex": value, "NTR_Value": "1"}
def tri(*answers, start="2026-12-01", end=DAY): return NiftyIndices(Site(*answers)).tri("NIFTY 50", start, end)[["date", "value"]].values.tolist()
'''
T_ROWS = [
    Row("market", "The total-return index is read oldest first, whatever the answer's order", "r = tri([row(), row('28 Dec 2026', '38,900')])", [["2026-12-28", 38900], [D, 39000.5]], "high"),
    Row("data", "The older wrapped answer is read too", "r = [tri({'d': json.dumps([row()])}), tri({'d': [row()]})]", [[[D, 39000.5]], [[D, 39000.5]]]),
    Row("data", "A value of zero, minus, 'nan', 'inf' or a dash is left out", "r = tri([row(f'{d} Dec 2026', v) for d, v in ((21, '0'), (22, '-5'), (23, 'nan'), (24, 'inf'), (28, '-'), (29, '7'))])", [[D, 7]], "high"),
    Row("data", "Days outside the range asked are left out", "r = tri([row('30 Nov 2026'), row(), row('30 Dec 2026')])", [[D, 39000.5]]),
    Row("data", "One day twice is one day", "r = tri([row(value='1'), row(value='2')])", [[D, 2]]),
    Row("support", "Two years are asked in parts that touch and do not overlap", "s = Site([]); NiftyIndices(s).tri('NIFTY 50', '2025-01-01', '2026-12-29'); r = [b.split(\"'\")[7::4][:2] for _, b in s.asked]", [["01-Jan-2025", "31-Dec-2025"], ["01-Jan-2026", "29-Dec-2026"]]),
    Row("chaos", "A row without its value is the source's error", "r = tri([{'Date': '29 Dec 2026'}])", refused("unreadable"), "high"),
    Row("chaos", "A row whose date does not read is the source's error", "r = tri([row('29/12/26')])", refused("unreadable")),
    Row("chaos", "An answer of null is the source's error", "r = tri({'d': None})", refused("")),
    Row("chaos", "An answer of numbers is the source's error", "r = tri([1, 2])", refused("no rows")),
    Row("support", "The site's own message is in the error, on one line", "r = tri({'Message': 'Invalid\\n  request'})", refused("Invalid request")),
    Row("support", "When the first address fails the second is asked, and first from then on", "s = Site(SourceError('niftyindices', 'POST: not JSON'), [row()]); n = NiftyIndices(s); n.tri('NIFTY 50', DAY, DAY); n.tri('NIFTY 50', DAY, DAY); u = [a[0] for a in s.asked]; r = [len(u), u[0] == u[1], u[1] == u[2]]", [3, False, True]),
    Row("support", "A rate limit is not taken to the second address", "s = Site(RateLimited('niftyindices', '429', 429)); r = [kind(lambda: NiftyIndices(s).tri('NIFTY 50', DAY, DAY)), len(s.asked)]", ["RateLimited", 1], "high"),
]

BROKER = COMMON + '''
import requests
from portfolio.adapters import angelone as an
SECRETS = {"ANGEL_API_KEY": "key-of-a-test", "ANGEL_CLIENT_CODE": "T000", "ANGEL_MPIN": "0000", "ANGEL_TOTP_SECRET": "JBSWY3DPEHPK3PXP"}
CFG = {"broker": {"timeoutSeconds": 15, "minCallGapSeconds": 1.0, "maxRetries": 3, "backoffSeconds": [2, 4, 8], "loginAttempts": 3, "loginRetryGapSeconds": 60,
                  "clientLocalIp": "127.0.0.1", "clientPublicIp": "127.0.0.1", "clientMacAddress": "00:00:00:00:00:00"}}
class Reply:
    def __init__(self, body, status_code=200): self.text, self.status_code = body if isinstance(body, str) else json.dumps(body), status_code
    def json(self): return json.loads(self.text)
OK = {"status": True, "data": {"jwtToken": "a.b.c"}}
def data(x): return {"status": True, "message": "SUCCESS", "errorcode": "", "data": x}
def no(code): return {"status": False, "message": "refused", "errorcode": code, "data": None}
class Session:
    def __init__(self, answers, login): self.by, self.calls = {"login": list(login), "other": list(answers)}, []
    def request(self, method, url, **kw):
        k = "login" if "loginBy" in url else "other"; self.calls.append(k)
        a = self.by[k].pop(0) if len(self.by[k]) > 1 else self.by[k][0]
        if isinstance(a, Exception): raise a
        return a if isinstance(a, Reply) else Reply(a)
def broker(*answers, login=(OK,)):
    log = logging.getLogger("t"); log.addHandler(logging.NullHandler()); log.propagate = False
    return an.AngelOne(CFG, SECRETS, log, session=Session(answers, login), sleep=lambda s: None)
def tries(*answers, route="holdings", **kw):
    """[what came of the call, how many calls went out]"""
    b = broker(*answers, **kw)
    try: got = getattr(b, route)()
    except Exception as e: got = f"{type(e).__name__}: {e}"
    return [got, len(b.session.calls)]
KNOWN = {"AAA", "BBB", "BAJAJ-AUTO", "M&M"}
def fill(**kw):
    return {"tradingsymbol": "AAA-EQ", "producttype": "DELIVERY", "exchange": "NSE", "transactiontype": "BUY", "fillprice": "100.5", "fillsize": "10",
            "fillid": "7", "filltime": "09:16:01", "orderid": "o1", **kw}
def fills(*rows, cols=("ticker", "side", "qty", "price")): return [[f[c] for c in cols] for f in an.tradebook_rows(list(rows), DAY, KNOWN)]
def held(**kw): return {"tradingsymbol": "AAA-EQ", "exchange": "NSE", "quantity": 10, "t1quantity": 0, "averageprice": 100.0, "ltp": 101.0, "product": "DELIVERY", **kw}
def pos(**kw): return {"tradingsymbol": "AAA-EQ", "exchange": "NSE", "producttype": "DELIVERY", "netqty": "5", "avgnetprice": "100", "averageprice": "0", **kw}
def shares(holdings=(), positions=(), fields=("quantity", "t1quantity")): return an.observed_positions(list(holdings), list(positions), list(fields), KNOWN)
def ltp(*values, **kw): return an.last_prices([[{"tradingsymbol": "AAA-EQ", "exchange": "NSE", "ltp": v, **kw} for v in values]], KNOWN)
'''
B_ROWS = [
    Row("support", "Holdings are read after one log-in", "b = broker(data([held()])); b.login(); r = [len(b.holdings()), b.session.calls]", [1, ["login", "other"]], "high"),
    Row("chaos", "A log-in answer that is a list is a refused log-in, not a crash", "broker(data([]), login=[data([1])]).login()", Raises("", "LoginFailed")),
    Row("chaos", "A log-in answer that is a text is a refused log-in, not a crash", "broker(data([]), login=[data('ok')]).login()", Raises("", "LoginFailed")),
    Row("security", "A wrong PIN is sent once", "b = broker(data([]), login=[no('AB1007')]); r = [kind(b.login), len(b.session.calls)]", ["LoginFailed", 1], "high"),
    Row("security", "A late one-time code is tried three times at most", "b = broker(data([]), login=[no('AB1050')]); r = [kind(b.login), len(b.session.calls)]", ["LoginFailed", 3], "high"),
    Row("chaos", "An answer whose status is the text 'false' is an error", "r = tries({'status': 'false', 'errorcode': 'AB2000', 'data': []})[0]", "BrokerError: holdings: AB2000", "high"),
    Row("chaos", "An answer without a status is an error, not an empty account", "r = tries({'data': []})[0]", "BrokerError: holdings: HTTP_200", "high"),
    Row("chaos", "A page from the broker's gateway is an error that names its status", "r = tries(Reply('<html>Bad gateway</html>', 502))", ["BrokerError: holdings: HTTP_502", 1], "high"),
    Row("chaos", "An answer that is a list is an error", "r = tries([1])[0]", "BrokerError: holdings: NOT_AN_OBJECT"),
    Row("support", "'Exceeding access rate' is waited out three times, then an error", "r = tries(Reply('Access denied because of exceeding access rate', 403))", ["BrokerError: holdings: RATE_LIMITED", 4], "high"),
    Row("support", "A busy answer is asked again and then read", "r = tries(no('AB1004'), data([]))", [[], 2], "high"),
    Row("security", "A timeout is asked again; its error names no address", "r = tries(requests.ConnectTimeout('https://apiconnect.angelone.in/?key=1'))", ["BrokerError: holdings: ConnectTimeout", 4], "high"),
    Row("support", "A session that ran out is renewed once", "r = [tries(no('AG8001'), data([]))[1], tries(no('AG8001'))]", [3, ["BrokerError: holdings: AG8001", 3]], "high"),
    Row("data", "The wrapped holdings answer is read, and an empty demat is no holding", "r = [len(tries(data({'holdings': [held()], 'totalholding': {}}))[0]), tries(data({'holdings': None, 'totalholding': None}))[0], tries(data(None))[0]]", [1, [], []], "high"),
    Row("chaos", "Holdings that are missing though there is a total are an error, never an empty demat", "r = tries(data({'holdings': None, 'totalholding': {'totalprofitandloss': 5}}))[0]", "BrokerError: holdings: NOT_A_LIST", "high"),
    Row("chaos", "Holdings that are an empty object, a number or texts are an error, never an empty demat", "r = [tries(data(x))[0] for x in ({}, 5, ['AAA'])]", ["BrokerError: holdings: NOT_A_LIST"] * 3, "high"),
    Row("chaos", "Funds that are missing are refused as cash, not read as zero", "r = an.available_cash(broker(data(None)).funds())", Raises("availablecash"), "high"),
    Row("chaos", "Funds that are a list are refused as cash", "r = an.available_cash(broker(data([{'availablecash': '5'}])).funds())", Raises("funds")),
    Row("data", "Cash is a number: minus is read, empty, a word and a comma are refused", "r = [an.available_cash({'availablecash': '-12.5'})] + [kind(lambda: an.available_cash({'availablecash': v})) for v in ('', None, 'NA', '1,000', 'nan', True)]", [-12.5] + ["ValueError"] * 6, "high"),
    Row("market", "A fill is read with its side, shares and price", "r = fills(fill(), fill(transactiontype='sell', fillid='8'), cols=('key', 'ticker', 'side', 'qty', 'price', 'segment', 'fill_time'))", [["FILL-2026-12-29-7", "AAA", "BUY", 10, 100.5, "DELIVERY", "2026-12-29T09:16:01+05:30"], ["FILL-2026-12-29-8", "AAA", "SELL", 10, 100.5, "DELIVERY", "2026-12-29T09:16:01+05:30"]], "high"),
    Row("data", "Names with a dash or & keep them", "r = [x[0] for x in fills(fill(tradingsymbol='BAJAJ-AUTO'), fill(tradingsymbol='BAJAJ-AUTO-EQ'), fill(tradingsymbol='M&M-EQ'), fill(tradingsymbol='AAA'))]", ["BAJAJ-AUTO", "BAJAJ-AUTO", "M&M", "AAA"], "high"),
    Row("market", "An intraday fill and a contract are kept apart from the shares", "r = [x[0] for x in fills(fill(producttype='INTRADAY'), fill(exchange='NFO', tradingsymbol='AAA29DEC26FUT', producttype='CARRYFORWARD'))]", ["INTRADAY:AAA", "NFO:AAA29DEC26FUT"], "high"),
    Row("chaos", "A second fill that lacks its price field is refused by row and field", "r = fills(fill(), {k: v for k, v in fill().items() if k != 'fillprice'})", Raises("row 2: field(s) not found: fillprice"), "high"),
    Row("data", "A number of shares that is a part, minus, zero, 'inf' or true is refused", "r = [kind(lambda: fills(fill(fillsize=v))) for v in ('10.5', '-10', '0', 'inf', True, None, '')]", ["ValueError"] * 7, "high"),
    Row("data", "A price of zero, 'nan' or a word is refused for a share", "r = [kind(lambda: fills(fill(fillprice=v))) for v in ('0', 'nan', 'market', None)]", ["ValueError"] * 4, "high"),
    Row("market", "An option can trade at zero", "r = fills(fill(exchange='NFO', tradingsymbol='NIFTY29DEC2626000CE', fillprice='0'))", [["NFO:NIFTY29DEC2626000CE", "BUY", 10, 0]]),
    Row("data", "A side that is no buy and no sale is refused", "r = [kind(lambda: fills(fill(transactiontype=v))) for v in ('B', '', None, 'SHORT')]", ["ValueError"] * 4, "high"),
    Row("data", "A fill time that is no time of day is not kept as one", "r = [fills(fill(filltime=v), cols=('fill_time',))[0][0] for v in ('99:99:99', 'midnight', '', None)]", ["", "", "", ""]),
    Row("data", "Two fills without a number are told apart by what they are, the same on every run", "f = lambda: [x[0] for x in fills(fill(fillid=''), fill(fillid='', filltime='09:17:00'), cols=('key',))]\na = f(); r = [a == f(), a[0] == a[1]]", [True, False], "high"),
    Row("support", "A fill of an exchange nobody knows is left out and named", "r = [fills(fill(exchange='XYZ')), an.unknown_exchanges([fill(exchange='XYZ'), fill()])]", [[], ["XYZ"]]),
    Row("market", "Shares on NSE and BSE are one holding at the mean cost", "r = shares([held(), held(exchange='BSE', tradingsymbol='AAA', quantity=30, averageprice=200.0)])", {"AAA": [40, 175]}, "high"),
    Row("market", "Shares still settling count, an empty field for them is zero", "r = [shares([held(t1quantity=5)]), shares([held(t1quantity='')])]", [{"AAA": [15, 100]}, {"AAA": [10, 100]}], "high"),
    Row("chaos", "Holdings without a number of shares are refused, not read as sold", "r = [kind(lambda: shares([held(quantity=v)])) for v in (None, '', 'NA', -5, 'nan')]", ["ValueError"] * 5, "high"),
    Row("chaos", "Holdings that lost the field of settling shares are refused by name", "r = shares([{k: v for k, v in held().items() if k != 't1quantity'}])", Raises("t1quantity"), "high"),
    Row("market", "Shares bought today are read from the positions until the holdings show them", "r = [shares([], [pos()]), shares([held()], [pos()])]", [{"AAA": [5, 100]}, {"AAA": [10, 100]}], "high"),
    Row("market", "Bought on NSE and sold on BSE today leaves what is left", "r = shares([], [pos(netqty='10'), pos(exchange='BSE', tradingsymbol='AAA', netqty='-4')])", {"AAA": [6, 100]}, "high"),
    Row("market", "An intraday position is no holding", "r = shares([], [pos(producttype='INTRADAY')])", {}),
    Row("chaos", "A position without its net shares is refused", "r = shares([], [{k: v for k, v in pos().items() if k != 'netqty'}])", Raises("netqty"), "high"),
    Row("market", "Open contracts are read with their sign and expiry", "r = an.observed_contracts([pos(exchange='NFO', tradingsymbol='AAA29DEC26FUT', netqty='-50', expirydate='29DEC2026'), pos()])", {"NFO:AAA29DEC26FUT": [-50, D]}, "high"),
    Row("data", "An expiry reads in each layout, else from the contract's name, else not at all", "from portfolio.core.instruments import expiry\nr = [expiry(*x) for x in (('29DEC2026', ''), ('2026-12-29', ''), ('29-Dec-2026', ''), ('31FEB2027', 'NIFTY29DEC26FUT'), (None, '360ONE29DEC26FUT'), ('', 'GOLD'))]", [D, D, D, D, D, ""]),
    Row("market", "The newest price wins, a share at zero has no price, an option at zero has", "r = [ltp(101, 102), ltp(0, 102), an.last_prices([[{'tradingsymbol': 'NIFTY29DEC2626000CE', 'exchange': 'NFO', 'ltp': 0}]], KNOWN)]", [{"AAA": 101}, {"AAA": 102}, {"NFO:NIFTY29DEC2626000CE": 0}], "high"),
    Row("data", "A last price that is no price is passed over", "r = [ltp(v) for v in ('nan', 'inf', -5, 'NA', None, '', {})]", [{}] * 7, "high"),
    Row("data", "A last price of true, or beyond any price, is passed over", "r = [ltp(True), ltp(1e300)]", [{}, {}]),
]

NEWS = COMMON.replace("import numpy as np, pandas as pd\n", "") + '''
import requests
from news import api
from news.adapters import google as gg, nse as nn, web
from news.core.judge import judge
from news.core.models import Claim, Item
CLAIM = Claim("AAA", "Alpha Motors Ltd", DAY, 2.0)
class Reply:
    def __init__(self, body, status_code=200): self.content, self.status_code, self.cookies = body if isinstance(body, bytes) else json.dumps(body).encode(), status_code, {}
    def json(self): return json.loads(self.content)
def ask(source, body):
    """[the verdict, its confidence, the sources not asked]"""
    web.get = lambda *a, **k: Reply(body)
    v = api.verify(CLAIM, {"it": source}); return [v.kind, v.confidence, list(v.failed)]
def rss(*items): return ("<rss><channel>" + "".join(f"<item><title>{t}</title><pubDate>{d}</pubDate><source>{s}</source><link>l</link></item>" for t, d, s in items) + "</channel></rss>").encode()
WHEN = "Tue, 29 Dec 2026 10:00:00 GMT"
def filed(text="Stock split 1:2", day="29-Dec-2026 10:00:00"): return {"an_dt": day, "desc": "Updates", "attchmntText": text, "attchmntFile": "f"}
def items(*texts): return [Item(DAY, t, f"paper {n}") for n, t in enumerate(texts)]
def said(*texts, k=2.0):
    v = judge(Claim("AAA", "Alpha Motors Ltd", DAY, k), items(*texts)); return [v.kind, v.confidence]
def web_calls(*answers, times=1, home=None):
    """What came of calling web.get that many times, and how many requests went out."""
    sent, left = [], list(answers)
    def send(url, **kw):
        sent.append(url); a = left.pop(0) if len(left) > 1 else left[0]
        if isinstance(a, Exception): raise a
        return a
    web.requests.get = send
    return [[kind(lambda: web.get("https://host.example/x", 0, home)) for _ in range(times)], len(sent)]
'''
N_ROWS = [
    Row("market", "Two papers that call it a split confirm the split", "r = ask(gg.google, rss(('Alpha Motors stock split 1:2 today', WHEN, 'P1'), ('AAA: share split takes effect', WHEN, 'P2')))", ["split", 0.75, []], "high"),
    Row("chaos", "A page in place of the headlines is 'not asked', not 'nothing found'", "r = ask(gg.google, b'<html><p>Before you continue</html>')", [None, 0, ["it"]], "high"),
    Row("support", "No headline at all is 'nothing found'", "r = ask(gg.google, rss())", [None, 0, []]),
    Row("chaos", "A headline without a date makes the source 'not asked', not a crash", "r = ask(gg.google, b'<rss><channel><item><title>Alpha Motors split 1:2</title></item></channel></rss>')", [None, 0, ["it"]]),
    Row("chaos", "One headline whose date does not read does not hide the others", "r = ask(gg.google, rss(('Alpha Motors stock split 1:2', WHEN, 'P1'), ('AAA share split', 'soon', 'P2'), ('AAA share split', WHEN, 'P3')))[0]", "split"),
    Row("security", "A headline file that swells without end is stopped", "import pyexpat\nb = '<!DOCTYPE l [<!ENTITY a \"aaaaaaaaaa\">' + ''.join(f'<!ENTITY {c} \"{(\"&\" + p + \";\") * 10}\">' for p, c in zip('abcdefgh', 'bcdefghi')) + ']><rss><item><title>&i;</title></item></rss>'\nr = ask(gg.google, b.encode()) if pyexpat.version_info >= (2, 4, 1) else 'the XML reader has no limit'", [None, 0, ["it"]], "high"),
    Row("market", "The company's own notice of a split is one voice", "r = ask(nn.nse, [filed()])", ["split", 0.5, []], "high"),
    Row("support", "No notice at all is 'nothing found'", "r = ask(nn.nse, [])", [None, 0, []]),
    Row("chaos", "Notices that are an object or null make the source 'not asked'", "r = [ask(nn.nse, x)[2] for x in ({'error': 'maintenance'}, None, 'x')]", [["it"]] * 3, "high"),
    Row("chaos", "An empty object in place of the notices is 'not asked', not 'nothing found'", "r = ask(nn.nse, {})[2]", ["it"]),
    Row("chaos", "A notice without a date makes the source 'not asked', not a crash", "r = ask(nn.nse, [{'desc': 'split'}])[2]", ["it"]),
    Row("data", "A notice without a text is no event", "r = ask(nn.nse, [{'an_dt': '29-Dec-2026 10:00:00', 'desc': None, 'attchmntText': None}])", [None, 0, []]),
    Row("market", "Papers that fall short of a date near the move do not count", "r = ask(gg.google, rss(('Alpha Motors stock split 1:2', 'Tue, 15 Dec 2026 10:00:00 GMT', 'P1'), ('AAA share split', 'Tue, 05 Jan 2027 10:00:00 GMT', 'P2')))[0]", None, "high"),
    Row("market", "A split told from face value 10 to 2 explains a fall to a fifth, not to a half", "t = 'Alpha Motors stock split from Rs 10 to Rs 2'; r = [said(t, k=5.0)[0], said(t, k=2.0)[0]]", ["split", None], "high"),
    Row("data", "A ratio with a zero in it does not break the reading", "r = [said('Alpha Motors bonus issue 1:0')[0], said('Alpha Motors stock split from Rs 0 to Rs 2')[0]]", ["bonus", "split"]),
    Row("support", "A host that refuses is not asked again", "r = web_calls(Reply(b'', 429), times=3)", [["Unavailable"] * 3, 1], "high"),
    Row("support", "A host that is down is asked again next time", "r = web_calls(requests.ConnectionError('x'), Reply(b'ok'), times=2)", [["ConnectionError", "answered"], 2]),
    Row("support", "NSE's first refusal is answered with one visit to its home page", "r = web_calls(Reply(b'', 401), Reply(b'', 403), Reply(b'[]'), home='https://host.example/')", [["answered"], 3], "high"),
    Row("chaos", "An answer of more than five million bytes is refused", "r = web_calls(Reply(b'x' * 5_000_001))", [["Unavailable"], 1]),
]

table("S4-YHO", 1, "Yahoo", "marketdata", YAHOO, Y_ROWS)
table("S4-SMA", 1, "SmartAPI prices", "marketdata", SMART, S_ROWS)
table("S4-TRI", 1, "total-return index", "marketdata", TRI, T_ROWS)
table("S4-BRK", 1, "Angel One account", "portfolio", BROKER, B_ROWS)
table("S4-NWS", 1, "news", "news", NEWS, N_ROWS)
