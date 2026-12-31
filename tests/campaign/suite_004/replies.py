"""Suite 4, spoiled answers from the market data sources: cut off, another day's, another shape, a page in place of the data. A source
must read what is right, leave out only what its own text says it leaves out, and refuse the rest as its own error (SourceError),
so the update asks the next source and names the failure. No case reaches the network: each source is given the answer."""
# ruff: noqa: E501 - a row is one question and its answer

from __future__ import annotations

from tests.campaign.suite_002.ask import Raises, Row, table

DAY = "2026-12-29"  # the day every answer is about, a Tuesday


def refused(word: str) -> Raises:
    return Raises(word, "SourceError")


MD = '''
import io, json, os, sys, tempfile, time, zipfile
from datetime import date, datetime, timezone
from pathlib import Path
import numpy as np, pandas as pd
from marketdata.core.calendar import Calendar
from marketdata.errors import BodyError, NoData, NotPublished, Paused, RateLimited, SourceError
from marketdata.providers import nse_bhav as nb, nse_site as ns
from marketdata.providers.nse_files import NseFiles
DAY = "2026-12-29"  # a Tuesday; 25 December, a Friday, is the holiday
CAL = Calendar({"2026-12-25": "holiday"})
EVENING = lambda: datetime(2026, 12, 29, 15, 0, tzinfo=timezone.utc)  # 20:30 in India: the session is final, the files may be late
NIGHT = lambda: datetime(2026, 12, 29, 17, 0, tzinfo=timezone.utc)  # 22:30: every file is due
class Web:
    """The HTTP client's place: the answer of the first key found in the address, else a 404. An exception is raised."""
    def __init__(self, by): self.by, self.asked = by, []
    def get(self, url, params=None):
        self.asked.append(url)
        for part, answer in self.by.items():
            if part in url:
                if isinstance(answer, Exception): raise answer
                return answer if isinstance(answer, bytes) else json.dumps(answer).encode()
        raise SourceError("nse", f"GET {url}: HTTP 404", 404)
PAGE = b"<!DOCTYPE html><html><body>Access Denied, reference 18.abc</body></html>"
def zipped(files):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files.items(): z.writestr(name, data)
    return b.getvalue()
OLD = "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN"
NEW = "TradDt,TckrSymb,SctySrs,OpnPric,HghPric,LwPric,ClsPric,PrvsClsgPric,TtlTradgVol,TtlTrfVal,ISIN"
def old(*rows, head=OLD, end="\\n"):
    """The old layout. A row: a text as it is, or (symbol, series, close[, date])."""
    out = [r if isinstance(r, str) else "{0},{1},{2},{2},{2},{2},{2},{2},1000,5000,{3},10,INE000A01000".format(*r, *["29-DEC-2026"][len(r) - 3:]) for r in rows]
    return end.join([head, *out, ""]).encode()
def new(*rows, head=NEW):
    out = [r if isinstance(r, str) else "{3},{0},{1},{2},{2},{2},{2},{2},1000,5000,INE000A01000".format(*r, *[DAY][len(r) - 3:]) for r in rows]
    return "\\n".join([head, *out, ""]).encode()
def read(payload, *cols):
    return nb.parse_bhav(payload, DAY)[list(cols or ("symbol", "series", "close"))].values.tolist()
INDEX = "Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,Points Change,Change(%),Volume,Turnover (Rs. Cr.),P/E,P/B,Div Yield"
def index(*rows, head=INDEX):
    return "\\n".join([head, *(r if isinstance(r, str) else "{0},{1},{2},{2},{2},{2},10,0.1,1000,2.5,20,3,1".format(*r) for r in rows), ""]).encode()
def ix(payload, *cols, day=DAY):
    return nb.parse_index(payload, day)[list(cols or ("symbol", "close"))].values.tolist()
def changes(text):
    return nb.parse_symbol_changes(text if isinstance(text, bytes) else text.encode()).values.tolist()
def files(by, now=NIGHT, **kw):
    return NseFiles(Web(by), calendar=CAL, now=now, **kw)
def kind(f):
    try: f()
    except Exception as e: return type(e).__name__
    return "answered"
def site(by, now=NIGHT): return ns.NseSite(Web(by), calendar=CAL, now=now)
LISTED = "SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE"
def listed(*rows, head=LISTED): return "\\n".join([head, *rows, ""]).encode()
def stocks(payload, as_of=DAY): return [[i.symbol, i.series, i.listed, i.isin] for i in site({"EQUITY_L": payload}).instruments(as_of)]
def report(day="29-Dec-2026", file="PR291226.zip", path="https://nsearchives.nseindia.com/archives/equities/bhavcopy/pr/"):
    return {"displayName": "Bhavcopy (PR)(zip)", "tradingDate": day, "filePath": path, "fileActlName": file}
MCAP = "Trade Date,Symbol,Series,Security Name,Category,Last Trade Date,Face Value(Rs.),Issue Size,Close Price/Paid up value(Rs.),Market Cap(Rs.)"
def mcap(*rows, head=MCAP): return "\\n".join([head, *(f"29 DEC 2026,{s},{e},X,Listed,29 DEC 2026,10,100,5,{c}" for s, e, c in rows), ""])
def caps(*rows, files=None, reports=None, now=NIGHT, zip=None, head=MCAP):
    by = {"daily-reports": {"CurrentDay": [report()]} if reports is None else reports,
          ".zip": zip if zip is not None else zipped(files or {"mcap29122026.csv": mcap(*rows, head=head)})}
    return site(by, now).caps(DAY)[["symbol", "market_cap"]].values.tolist()
def holidays(cm, year=2026): return site({"holiday-master": cm}).holidays(year)
def hol(day, text="Christmas"): return {"tradingDate": day, "weekDay": "Friday", "description": text}
LISTS = {"reportASM": b"SYMBOL,ASM STAGE\\nAAA,Stage I\\n", "reportGSM": b"SYMBOL,GSM STAGE\\nBBB,GSM Stage - 2\\n",
         "series_change": b"Symbol,From Series,To Series\\nCCC,EQ,BE\\n", "sec_list": b"Symbol,Series,Band\\nDDD,EQ,5\\n"}
def lists(now=EVENING, day=DAY, **change):
    return site({**LISTS, **change}, now).lists(day)[["list", "symbol", "stage"]].values.tolist()
def ca(subject, day="29-Dec-2026", symbol="AAA", series="EQ", face="10"):
    return {"symbol": symbol, "series": series, "exDate": day, "subject": subject, "faceVal": face}
def acts(answer, start="2026-12-01", end="2026-12-31", symbols=None):
    return [[a.symbol, a.ex_date, a.kind, a.ratio if a.amount is None else a.amount] for a in site({"corporateActions": answer}).actions(start, end, symbols)]
def says(subject, face=10.0): return [list(x) for x in ns.parse_subject(subject, face)]
'''

BHAV = [
    Row("market", "An old-layout bhavcopy is read stock by stock", "r = read(old(('BBB', 'EQ', 20), ('AAA', 'EQ', 10)))", [["AAA", "EQ", 10], ["BBB", "EQ", 20]], "high"),
    Row("market", "A new-layout bhavcopy is read stock by stock", "r = read(new(('BBB', 'EQ', 20), ('AAA', 'BE', 10)))", [["AAA", "BE", 10], ["BBB", "EQ", 20]], "high"),
    Row("market", "A stock that trades in two series keeps its EQ row, wherever it stands", "r = read(old(('AAA', 'BZ', 9), ('AAA', 'BE', 10), ('AAA', 'EQ', 11)))", [["AAA", "EQ", 11]], "high"),
    Row("market", "Without an EQ row the BE row is kept before BZ", "r = read(new(('AAA', 'BZ', 9), ('AAA', 'BE', 10)))", [["AAA", "BE", 10]]),
    Row("data", "A stock in two series is one row though one of its names has a space after it", "r = read(old(('AAA ', 'BE', 10), ('AAA', 'EQ', 11)))", [["AAA", "EQ", 11]]),
    Row("data", "Names and series with spaces round them read as written", "r = read(new((' AAA ', ' EQ ', 10)))", [["AAA", "EQ", 10]]),
    Row("market", "Bonds, rights and SME shares in the file are left out", "r = read(old(('AAA', 'EQ', 10), ('BBB', 'N1', 5), ('CCC', 'GS', 5), ('DDD', 'SM', 5)))", [["AAA", "EQ", 10]]),
    Row("data", "Stocks named NA, NULL and TRUE keep their names", "r = [x[0] for x in read(old(('NA', 'EQ', 1), ('NULL', 'EQ', 2), ('TRUE', 'EQ', 3)))]", ["NA", "NULL", "TRUE"]),
    Row("data", "A stock's name made of digits stays a text", "r = read(old(('0123', 'EQ', 10)))", [["0123", "EQ", 10]]),
    Row("data", "Excel's file mark and Windows line ends are read", "r = read(b'\\xef\\xbb\\xbf' + old(('AAA', 'EQ', 10), end='\\r\\n'))", [["AAA", "EQ", 10]]),
    Row("data", "Columns in another order, and new ones, are read by name", "r = read(b'ISIN,NEWCOL,TIMESTAMP,CLOSE,OPEN,HIGH,LOW,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,SERIES,SYMBOL\\nINE1,x,29-DEC-2026,10,8,12,7,9,100,1000,EQ,AAA\\n', 'open', 'high', 'low', 'close', 'prev_close', 'volume', 'value', 'isin')", [[8, 12, 7, 10, 9, 100, 1000, "INE1"]], "high"),
    Row("data", "Spaces round the column names are read", "r = read(old(('AAA', 'EQ', 10), head=OLD.replace(',', ' , ')))", [["AAA", "EQ", 10]]),
    Row("data", "A price with a comma in quotes is one number", "r = read(old('AAA,EQ,\"1,000\",\"1,300.5\",990,\"1,234.5\",1,1,1000,5000,29-DEC-2026,10,INE1'), 'open', 'high', 'close')", [[1000, 1300.5, 1234.5]]),
    Row("data", "A price written as a dash is missing, not zero", "r = read(old('AAA,EQ,-,12,8,10,10,-,1000,5000,29-DEC-2026,10,INE1'), 'open', 'close', 'prev_close')", [["nan", 10, "nan"]]),
    Row("data", "The files of 2007 had no ISIN column and are read", "r = read(old('AAA,EQ,1,1,1,1,1,1,1000,5000,29-DEC-2026,10', head=OLD[:-5]), 'symbol', 'isin')", [["AAA", None]]),
    Row("data", "An empty ISIN is missing, not a text", "r = read(old('AAA,EQ,1,1,1,1,1,1,1000,5000,29-DEC-2026,10,'), 'isin')", [[None]]),
    Row("data", "A year written with two digits is read", "r = read(old(('AAA', 'EQ', 10, '29-Dec-26')))", [["AAA", "EQ", 10]]),
    Row("data", "Another day's file is refused", "r = read(old(('AAA', 'EQ', 10, '28-DEC-2026')))", Raises("2026-12-28"), "high"),
    Row("data", "A file whose rows are of two days is refused", "r = read(new(('AAA', 'EQ', 10), ('BBB', 'EQ', 10, '2026-12-28')))", Raises("2026-12-28"), "high"),
    Row("data", "Last year's file with a two-digit year is not taken for this year's", "r = read(old(('AAA', 'EQ', 10, '29-Dec-25')))", Raises("2025-12-29"), "high"),
    Row("chaos", "A file without its closing price is refused by the column's name", "r = read(old(('AAA', 'EQ', 10), head=OLD.replace('CLOSE,LAST', 'CLOSING,LAST')))", Raises("close=CLOSE"), "high"),
    Row("chaos", "A page in place of the file is refused", "r = read(PAGE)", Raises("columns not found")),
    Row("chaos", "An empty file is refused", "r = read(b'')", Raises("")),
    Row("chaos", "A file cut in its last row is refused by the source (old layout)", "r = files({'BhavCopy': zipped({'cm.csv': old(('AAA', 'EQ', 10), 'BBB,EQ,20,20')})}).bars(DAY, None).symbol.tolist()", refused("unreadable"), "high"),
    Row("chaos", "A file cut in its last row never gives that stock a half row (new layout)", "r = read(new(('AAA', 'EQ', 10), '2026-12-29,BBB,EQ,20,2'), 'symbol', 'isin')", Raises(""), "high"),
    Row("chaos", "A row with a field too many is refused, not read one column off", "r = read(old(('AAA', 'EQ', 10), 'BBB,EQ,20,20,20,20,20,20,1000,5000,29-DEC-2026,10,INE1,9,9'))", Raises(""), "high"),
    Row("chaos", "Bytes that are no text are refused", "r = read(old(('AAA', 'EQ', 10)) + b'\\xff\\xfe\\x00')", Raises("")),
    Row("chaos", "A date that is no date is refused by the source, not a crash", "r = files({'BhavCopy': zipped({'cm.csv': old(('AAA', 'EQ', 10, '31-FEB-2026'))})}).bars(DAY, None)", refused("unreadable")),
    Row("chaos", "A price of 'inf' never passes the day's checks", "from marketdata.core.validate import check_bars\nk, no = check_bars(nb.parse_bhav(old(('AAA', 'EQ', 10), ('BBB', 'EQ', 'inf')), DAY), None, (), {'maxJumpWithoutAction': 0.25})\nr = [k.symbol.tolist(), [x.symbol for x in no]]", [["AAA"], ["BBB"]], "high"),
]

INDEX = [
    Row("market", "The index file gives the close, the close before and the turnover in rupees", "r = ix(index(('Nifty 50', '29-12-2026', 26000)), 'symbol', 'close', 'prev_close', 'value')", [["Nifty 50", 26000, 25990, 2.5e7]], "high"),
    Row("data", "An index with dashes for its volume and change keeps its close", "r = ix(index('Nifty 50,29-12-2026,1,1,1,1,-,-,-,-,-,-,-'), 'close', 'prev_close', 'volume', 'value')", [[1, "nan", "nan", "nan"]]),
    Row("data", "A date with slashes, day first, is read", "r = ix(index(('Nifty 50', '29/12/2026', 5)))", [["Nifty 50", 5]]),
    Row("data", "A date written month first is read only when day first gives no working day", "r = nb.parse_index(index(('Nifty 50', '04-06-2023', 5)), '2023-04-06').close.tolist()", [5]),
    Row("data", "A file whose date is another working day is refused, though its month first would fit", "r = nb.parse_index(index(('Nifty 50', '03-02-2026', 5)), '2026-03-02').close.tolist()", Raises("2026-02-03"), "high"),
    Row("data", "Yesterday's index file is refused", "r = ix(index(('Nifty 50', '28-12-2026', 5)))", Raises("2026-12-28"), "high"),
    Row("data", "An index file of two days is refused", "r = ix(index(('Nifty 50', '29-12-2026', 5), ('Nifty Bank', '28-12-2026', 5)))", Raises("dates")),
    Row("chaos", "An index file without its closing value is refused by name", "r = ix(index(('Nifty 50', '29-12-2026', 5), head=INDEX.replace('Closing', 'Final')))", Raises("Closing Index Value"), "high"),
    Row("chaos", "A page in place of the index file is the source's own error", "r = files({'ind_close': PAGE}).index_bars('NIFTY 50', DAY, DAY).close.tolist()", refused("unreadable")),
    Row("market", "The index asked for is found whatever its letters and spaces, and keeps the name asked", "r = files({'ind_close': index(('Nifty  50', '29-12-2026', 5), ('Nifty Bank', '29-12-2026', 6))}).index_bars('NIFTY 50', DAY, DAY)[['symbol', 'close']].values.tolist()", [["NIFTY 50", 5]]),
    Row("market", "An index is found under its old name, and its own name wins", "r = [files({'ind_close': index(*rows)}).index_bars('NIFTY 50', DAY, DAY).close.tolist() for rows in ([('CNX Nifty', '29-12-2026', 5)], [('CNX Nifty', '29-12-2026', 5), ('Nifty 50', '29-12-2026', 6)])]", [[5], [6]]),
    Row("market", "An index the file does not have gives no row", "r = len(files({'ind_close': index(('Nifty Bank', '29-12-2026', 5))}).index_bars('NIFTY 50', DAY, DAY))", 0),
    Row("chaos", "An index file cut in its last row is the source's own error, not a crash", "r = files({'ind_close': index(('Nifty 50', '29-12-2026', 5), 'Nifty Ba')}).index_bars('NIFTY 50', DAY, DAY).close.tolist()", refused("unreadable")),
]

CHANGES = [
    Row("market", "A rename is read from the end of the line, though the company's name has commas", "r = changes('Tata, Sons, Ltd,OLDA,NEWA,01-JAN-2020')", [["OLDA", "NEWA", "2020-01-01"]], "high"),
    Row("data", "The header and a line without a date are passed over", "r = changes('SM_NAME,SM_KEY_SYMBOL,SM_NEW_SYMBOL,SM_APPLICABLE_FROM\\nX,A,B,soon\\nX,C,D,05-MAR-2021')", [["C", "D", "2021-03-05"]]),
    Row("data", "The same rename twice counts once", "r = changes('X,A,B,05-MAR-2021\\nY,A,B,05-MAR-2021')", [["A", "B", "2021-03-05"]]),
    Row("data", "Symbols with & and - are renamed too", "r = changes('X,M&M,M-M,05-MAR-2021')", [["M&M", "M-M", "2021-03-05"]]),
    Row("data", "A rename to the same name is no rename", "r = changes('X,A,A,05-MAR-2021\\nX,C,D,05-MAR-2021')", [["C", "D", "2021-03-05"]]),
    Row("data", "Quotes, spaces, Excel's mark and Windows line ends are read", "r = changes(b'\\xef\\xbb\\xbf\"X, Ltd\", \"A\" ,B ,05-Mar-2021\\r\\n')", [["A", "B", "2021-03-05"]]),
    Row("chaos", "A page in place of the renames is refused", "r = changes(PAGE)", Raises("no line"), "high"),
    Row("chaos", "An empty list of renames is refused", "r = changes(b'')", Raises("no line"), "high"),
    Row("chaos", "A page in place of the renames falls back to the saved copy, and says so", "with tempfile.TemporaryDirectory() as t:\n    (Path(t) / 'symbolchange.csv').write_bytes(b'X,A,B,05-MAR-2021\\n')\n    n = files({'symbolchange': PAGE}, cache_dir=t)\n    r = [n.symbol_changes(DAY).new.tolist(), len(n.notes), (Path(t) / 'symbolchange.csv').read_bytes().decode().strip()]", [["B"], 1, "X,A,B,05-MAR-2021"], "high"),
    Row("chaos", "With no saved copy a page in place of the renames is the source's error", "r = files({'symbolchange': PAGE}).symbol_changes(DAY)", refused("symbolchange.csv")),
    Row("market", "A rename that applies later than the day asked is left out", "r = files({'symbolchange': b'X,A,B,05-MAR-2021\\nX,C,D,30-DEC-2026\\n'}).symbol_changes(DAY).new.tolist()", ["B"]),
]

FILES = [
    Row("support", "A bhavcopy that is not there at 20:30 is 'not published yet'", "r = files({}, EVENING).bars(DAY, None)", Raises("not published", "NotPublished"), "high"),
    Row("support", "A bhavcopy that is not there at 22:30 is a day without data", "r = files({}).bars(DAY, None)", Raises("404", "NoData"), "high"),
    Row("chaos", "A server's error is a failure, never a day without data", "r = kind(lambda: files({'BhavCopy': SourceError('nse', 'HTTP 503', 503)}).bars(DAY, None))", "SourceError", "high"),
    Row("chaos", "A server's error in the middle of a stock's history stops it, a missing file does not", "r = [files({'20261229': zipped({'a.csv': new(('AAA', 'EQ', 10))})}).history('AAA', '2026-12-28', DAY).date.tolist(), kind(lambda: files({'20261229': zipped({'a.csv': new(('AAA', 'EQ', 10))}), '20261228': SourceError('nse', 'HTTP 500', 500)}).history('AAA', '2026-12-28', DAY))]", [["2026-12-29"], "SourceError"], "high"),
    Row("chaos", "A zip cut in half is the source's error and is not kept", "z = zipped({'a.csv': new(*[(f'S{i}', 'EQ', i + 1) for i in range(300)])})\nwith tempfile.TemporaryDirectory() as t:\n    r = [kind(lambda: files({'BhavCopy': z[:len(z) // 2]}, cache_dir=t).bars(DAY, None)), os.listdir(t)]", ["SourceError", []], "high"),
    Row("chaos", "A zip with one byte changed is the source's error and is not kept", "z = bytearray(zipped({'a.csv': new(*[(f'S{i}', 'EQ', i + 1) for i in range(300)])})); z[len(z) // 3] ^= 255\nwith tempfile.TemporaryDirectory() as t:\n    r = [kind(lambda: files({'BhavCopy': bytes(z)}, cache_dir=t).bars(DAY, None)), os.listdir(t)]", ["SourceError", []], "high"),
    Row("chaos", "An empty zip is the source's error", "r = files({'BhavCopy': zipped({})}).bars(DAY, None)", refused("unreadable")),
    Row("chaos", "A file of a few stocks is answered but not kept, a whole one is", "out = []\nfor n in (5, 150):\n    with tempfile.TemporaryDirectory() as t:\n        out.append([len(files({'BhavCopy': zipped({'a.csv': new(*[(f'S{i}', 'EQ', i + 1) for i in range(n)])})}, cache_dir=t).bars(DAY, None)), os.listdir(t)])\nr = out", [[5, []], [150, ["2026-12-29.csv"]]]),
    Row("chaos", "A file of headings only is never kept", "with tempfile.TemporaryDirectory() as t:\n    r = [len(files({'BhavCopy': zipped({'a.csv': new()})}, cache_dir=t).bars(DAY, None)), os.listdir(t)]", [0, []]),
    Row("support", "A damaged file in the cache is refused by its name", "with tempfile.TemporaryDirectory() as t:\n    (Path(t) / f'{DAY}.csv').write_bytes(PAGE)\n    r = files({'BhavCopy': zipped({'a.csv': new(('AAA', 'EQ', 10))})}, cache_dir=t).bars(DAY, None)", refused("2026-12-29.csv")),
    Row("data", "Another day's file saved under this day's name is refused", "with tempfile.TemporaryDirectory() as t:\n    (Path(t) / f'{DAY}.csv').write_bytes(new(('AAA', 'EQ', 10, '2026-12-28')))\n    r = files({}, cache_dir=t).bars(DAY, None)", refused("2026-12-28"), "high"),
    Row("data", "A 'missing' mark made before the files were due is not believed", "with tempfile.TemporaryDirectory() as t:\n    out = []\n    for hour in (12, 18):\n        m = Path(t) / f'{DAY}.missing'; m.write_text(''); s = datetime(2026, 12, 29, hour, 0, tzinfo=timezone.utc).timestamp(); os.utime(m, (s, s))\n        n = files({'BhavCopy': zipped({'a.csv': new(('AAA', 'EQ', 10))})}, local_dirs=[t])\n        out.append([kind(lambda: n.bars(DAY, None)), len(n.http.asked)])\nr = out", [["answered", 1], ["NoData", 0]]),
    Row("market", "The stocks of a holiday are read from the trading day before", "n = files({'20261224': zipped({'a.csv': new(('AAA', 'EQ', 10, '2026-12-24'))})}); r = [[i.symbol for i in n.instruments('2026-12-27')], len(n.http.asked)]", [["AAA"], 1]),
    Row("market", "Asking for two stocks gives those two only", "r = files({'BhavCopy': zipped({'a.csv': new(('AAA', 'EQ', 1), ('BBB', 'EQ', 2), ('CCC', 'EQ', 3))})}).bars(DAY, ['CCC', 'AAA', 'ZZZ']).symbol.tolist()", ["AAA", "CCC"]),
]

STOCKS = [
    Row("market", "The list of stocks gives symbol, series, first day and ISIN", "r = stocks(listed('AAA,A Ltd,EQ,06-OCT-2008,5,1,INE1,5'))", [["AAA", "EQ", "2008-10-06", "INE1"]], "high"),
    Row("market", "A stock listed after the day asked, and other series, are left out", "r = stocks(listed('AAA,A Ltd,EQ,30-DEC-2026,5,1,INE1,5', 'BBB,B Ltd,SM,06-OCT-2008,5,1,INE2,5', 'CCC,C Ltd,BZ,06-OCT-2008,5,1,INE3,5'))", [["CCC", "BZ", "2008-10-06", "INE3"]]),
    Row("chaos", "A page in place of the list of stocks is refused, not read as no stocks", "r = stocks(PAGE)", refused("EQUITY_L"), "high"),
    Row("chaos", "A list of stocks whose series column has another name is refused, not read as no stocks", "r = stocks(listed('AAA,A Ltd,EQ,06-OCT-2008,5,1,INE1,5', head=LISTED.replace('SERIES', 'SECURITY SERIES')))", refused(""), "high"),
    Row("chaos", "An empty answer in place of the list of stocks is refused", "r = stocks(b'')", refused(""), "high"),
    Row("chaos", "Bytes that are no text are the source's error", "r = stocks(b'\\xff\\xfe\\x00')", refused("CSV")),
    Row("data", "A stock whose first day does not read is kept, without a first day", "r = stocks(listed('AAA,A Ltd,EQ,2008-10-06,5,1,INE1,5'))", [["AAA", "EQ", None, "INE1"]]),
]

CAPS = [
    Row("market", "Market caps are read for the day asked", "r = caps(('AAA', 'EQ', '1000'), ('BBB', 'BE', '2000'))", [["AAA", 1000], ["BBB", 2000]], "high"),
    Row("market", "Yesterday's entry listed first is passed over for today's", "r = caps(('AAA', 'EQ', '1000'), reports={'PreviousDay': [report('28-Dec-2026', 'PR281226.zip')], 'CurrentDay': [report()]})", [["AAA", 1000]], "high"),
    Row("data", "Market caps with commas in quotes are read whole", "r = caps(('AAA', 'EQ', '\"1,23,456.5\"'))", [["AAA", 123456.5]]),
    Row("data", "A market cap of 'nan', 'inf', zero, minus or a dash is left out, the others stay", "r = caps(('AAA', 'EQ', 'nan'), ('BBB', 'EQ', 'inf'), ('CCC', 'EQ', '0'), ('DDD', 'EQ', '-5'), ('EEE', 'EQ', '-'), ('FFF', 'EQ', '7'))", [["FFF", 7]], "high"),
    Row("data", "Only 'nan' market caps are the source's error", "r = caps(('AAA', 'EQ', 'nan'))", refused("no usable")),
    Row("data", "Yesterday's market-cap file at 22:30 is refused", "r = caps(files={'mcap28122026.csv': mcap(('AAA', 'EQ', '1'))})", refused("2026-12-28"), "high"),
    Row("support", "Yesterday's market-cap file at 20:30 is 'not published yet'", "r = caps(files={'mcap28122026.csv': mcap(('AAA', 'EQ', '1'))}, now=EVENING)", Raises("2026-12-28", "NotPublished")),
    Row("support", "Only yesterday's zip in the list at 20:30 is 'not published yet', and it is not fetched", "s = site({'daily-reports': {'CurrentDay': [report('28-Dec-2026', 'PR281226.zip')]}}, EVENING)\nr = [kind(lambda: s.caps(DAY)), len(s.http.asked)]", ["NotPublished", 1]),
    Row("data", "A market-cap file without a date in its name is refused", "r = caps(files={'mcap.csv': mcap(('AAA', 'EQ', '1'))})", refused("no date")),
    Row("chaos", "A page in place of the zip is the source's error", "r = caps(zip=PAGE)", refused("unreadable"), "high"),
    Row("chaos", "A zip cut in half is the source's error", "z = zipped({'mcap29122026.csv': mcap(*[(f'S{i}', 'EQ', i + 1) for i in range(300)])}); r = caps(zip=z[:len(z) // 2])", refused("unreadable")),
    Row("chaos", "A zip without the market-cap file is the source's error", "r = caps(files={'pd291226.csv': 'a,b\\n1,2\\n'})", refused("mcap")),
    Row("chaos", "A market-cap file without its cap column is the source's error", "r = caps(('AAA', 'EQ', '1'), head=MCAP.replace('Market Cap', 'Value'))", refused("no usable"), "high"),
    Row("chaos", "A page in place of the list of reports is the source's error", "r = caps(reports=PAGE)", refused("not JSON")),
    Row("chaos", "A list of reports without the zip's entry is the source's error", "r = caps(reports={'CurrentDay': [{'displayName': 'Something else'}]})", refused("not found")),
    Row("chaos", "A list of reports that is 'null' is the source's error, not a crash", "r = caps(reports=b'null')", refused("")),
    Row("chaos", "An entry whose path is a number is the source's error, not a crash", "r = caps(reports={'CurrentDay': [report(path=5)]})", refused("")),
    Row("chaos", "An entry whose path is empty is the source's error", "r = caps(reports={'CurrentDay': [report(path=None)]})", refused("filePath")),
    Row("security", "The zip is fetched from NSE's own host, whatever host the list names", "w = Web({'daily-reports': {'CurrentDay': [report(path='https://files.example.com/pr/')]}, '.zip': zipped({'mcap29122026.csv': mcap(('AAA', 'EQ', '1'))})})\ntry: ns.NseSite(w, calendar=CAL, now=NIGHT).caps(DAY)\nexcept SourceError: pass\nr = [u for u in w.asked if not u.split('/')[2].endswith('nseindia.com')]", [], "high"),
    Row("security", "The zip is never fetched without encryption", "w = Web({'daily-reports': {'CurrentDay': [report(path='http://nsearchives.nseindia.com/pr/')]}, '.zip': zipped({'mcap29122026.csv': mcap(('AAA', 'EQ', '1'))})})\ntry: ns.NseSite(w, calendar=CAL, now=NIGHT).caps(DAY)\nexcept SourceError: pass\nr = [u for u in w.asked if not u.startswith('https://')]", []),
]

HOLIDAYS = [
    Row("market", "A holiday is a holiday, one with a star has a special session", "r = holidays({'CM': [hol('25-Dec-2026'), hol('08-Nov-2026', 'Diwali Laxmi Pujan*')]})", {"2026-12-25": "holiday", "2026-11-08": "special"}, "high"),
    Row("market", "Only the shares' own list counts, not the currency market's", "r = holidays({'CD': [hol('01-Apr-2026')], 'CM': [hol('25-Dec-2026')]})", {"2026-12-25": "holiday"}, "high"),
    Row("data", "A holiday of another year in the answer is left out", "r = holidays({'CM': [hol('25-Dec-2026'), hol('26-Jan-2027')]})", {"2026-12-25": "holiday"}),
    Row("chaos", "A holiday whose date does not read stops the answer", "r = holidays({'CM': [hol('25-Dec-2026'), hol('Friday')]})", refused("Friday"), "high"),
    Row("chaos", "An answer without the shares' list is refused", "r = holidays({'message': 'maintenance'})", refused("no CM list"), "high"),
    Row("chaos", "A list of holidays with a text in it is the source's error, not a crash", "r = holidays({'CM': ['25-Dec-2026']})", refused("")),
    Row("data", "A holiday without a description is a holiday", "r = holidays({'CM': [{'tradingDate': '25-Dec-2026', 'description': None}]})", {"2026-12-25": "holiday"}),
]

SURV = [
    Row("market", "The four lists give stage, series and price band", "r = lists()", [["ASM", "AAA", "1"], ["BAND", "DDD", "5"], ["GSM", "BBB", "2"], ["T2T", "CCC", "BE"]], "high"),
    Row("market", "Stages in Roman figures up to VI are read", "r = [x[2] for x in lists(reportASM=('SYMBOL,ASM STAGE\\n' + '\\n'.join(f'A{i},LTASM - Stage {s}' for i, s in enumerate(['I', 'II', 'III', 'IV', 'V', 'VI']))).encode()) if x[0] == 'ASM']", ["1", "2", "3", "4", "5", "6"], "high"),
    Row("market", "A stock listed twice keeps its highest stage", "r = lists(reportASM=b'SYMBOL,ASM STAGE\\nAAA,Stage III\\nAAA,Stage I\\n')[0]", ["ASM", "AAA", "3"]),
    Row("market", "A GSM stock whose stage does not read is still on the list", "r = lists(reportGSM=b'SYMBOL,GSM STAGE\\nBBB,-\\n')[2]", ["GSM", "BBB", "0"], "high"),
    Row("market", "A move to a normal series is no trade-for-trade", "r = [x for x in lists(series_change=b'Symbol,From Series,To Series\\nCCC,BE,EQ\\nDDD,EQ,BZ\\n') if x[0] == 'T2T']", [["T2T", "DDD", "BZ"]], "high"),
    Row("data", "A price band of 'No Band' or 'nan' is no band", "r = [x for x in lists(sec_list=b'Symbol,Series,Band\\nDDD,EQ,No Band\\nEEE,EQ,nan\\nFFF,EQ,20\\n') if x[0] == 'BAND']", [["BAND", "FFF", "20"]]),
    Row("chaos", "A page in place of one list fails the call and names that list", "r = lists(reportGSM=PAGE)", refused("failed: GSM"), "high"),
    Row("chaos", "Two lists that fail are both named", "r = lists(reportASM=SourceError('nse', 'HTTP 503', 503), sec_list=b'')", refused("ASM, BAND")),
    Row("chaos", "A list whose stage column has another name fails, naming the list", "r = lists(reportASM=b'SYMBOL,STAGE\\nAAA,I\\n')", refused("failed: ASM"), "high"),
    Row("data", "Today's lists are never given for an earlier day", "r = lists(day='2026-12-28')", refused("today's only"), "high"),
]

ACTIONS = [
    Row("market", "A dividend, a split and a bonus of one day are read", "r = acts([ca('Interim Dividend - Rs 2.50 Per Share'), ca('Bonus 1:1', symbol='BBB'), ca('Face Value Split (Sub-Division) - From Rs 10/- Per Share To Rs 2/- Per Share', symbol='CCC')])", [["AAA", DAY, "dividend", 2.5], ["BBB", DAY, "bonus", 2], ["CCC", DAY, "split", 5]], "high"),
    Row("market", "Two dividends on one day add up, the same line twice counts once", "r = acts([ca('Interim Dividend - Rs 2 Per Share'), ca('Special Dividend - Rs 3 Per Share'), ca('interim dividend -  rs 2 per share')])", [["AAA", DAY, "dividend", 5]], "high"),
    Row("market", "Actions of bonds, of other stocks and of days outside the range are left out", "r = acts([ca('Dividend - Rs 2 Per Share', series='N1'), ca('Dividend - Rs 2 Per Share', symbol='BBB'), ca('Dividend - Rs 2 Per Share', day='01-Jan-2027'), ca('Dividend - Rs 4 Per Share')], symbols=['AAA'])", [["AAA", DAY, "dividend", 4]]),
    Row("market", "An action whose ex-date is not set yet is left out", "r = acts([ca('Dividend - Rs 2 Per Share', day='-'), ca('Dividend - Rs 4 Per Share')])", [["AAA", DAY, "dividend", 4]]),
    Row("chaos", "An answer without its data is refused, not read as a day without actions", "r = acts({'message': 'maintenance'})", refused(""), "high"),
    Row("chaos", "An answer that is a text is refused, not read as a day without actions", "r = acts('no data')", refused(""), "high"),
    Row("chaos", "An answer whose data is null is the source's error, not a crash", "r = acts({'data': None})", refused("")),
    Row("chaos", "A list of texts is the source's error, not a crash", "r = acts(['AAA'])", refused("")),
    Row("chaos", "A page in place of the actions is the source's error", "r = acts(PAGE)", refused("not JSON"), "high"),
    Row("chaos", "When no ex-date reads the answer is refused, not read as a day without actions", "r = acts([ca('Bonus 1:1', day='2026-12-29'), ca('Bonus 1:1', day='2026-12-28', symbol='BBB')])", refused(""), "high"),
    Row("data", "An action without a stock's name never makes a stock called None", "r = acts([ca('Bonus 1:1', symbol=None), ca('Bonus 1:1')])", [["AAA", DAY, "bonus", 2]]),
    Row("data", "An empty list is a time without actions", "r = [acts([]), acts({'data': []})]", [[], []]),
]

SUBJECT = [
    Row("market", "A dividend of paise is read", "r = says('Dividend - Re 0.50 Per Share')", [["dividend", 0.5]], "high"),
    Row("market", "A dividend written Rs.1.80/- is read", "r = says('INT DIV/ Interim Dividend Rs.1.80/-')", [["dividend", 1.8]]),
    Row("market", "A dividend of more than a thousand rupees with a comma is read whole", "r = says('Dividend - Rs 1,100 Per Share')", [["dividend", 1100]], "high"),
    Row("market", "Two dividends in one line after a slash both count", "r = sum(x[1] for x in says('Dividend - Rs 5 Per Share/Special Dividend - Rs 10 Per Share'))", 15, "high"),
    Row("market", "Two dividends in one line joined by 'and' both count", "r = sum(x[1] for x in says('Final Dividend - Rs 5 Per Share And Special Dividend - Rs 10 Per Share'))", 15, "high"),
    Row("market", "Two dividends in one line written Rs.5/- both count", "r = sum(x[1] for x in says('Final Dividend Rs.5/- Special Dividend Rs.10/-'))", 15, "high"),
    Row("market", "A dividend in percent is of the face value", "r = [says('Dividend 50%', 10.0), says('Dividend 50 %', 2.0), says('Dividend 50%', None)]", [[["dividend", 5]], [["dividend", 1]], []]),
    Row("market", "A dividend in percent and in rupees is the rupees", "r = says('Dividend 250% (Rs 5 Per Share)', 10.0)", [["dividend", 5]]),
    Row("market", "A bonus of one for two makes one and a half", "r = [says('Bonus 1:2'), says('Bonus Issue 3 : 1')]", [[["bonus", 1.5]], [["bonus", 4]]], "high"),
    Row("market", "A split and a bonus in one line are both read", "r = sorted(says('Bonus 1:1/Face Value Split (Sub-Division) - From Rs 10/- Per Share To Re 1/- Per Share'))", [["bonus", 2], ["split", 10]], "high"),
    Row("market", "Shares put together have a ratio below one", "r = says('Consolidation Of Shares - From Re 1/- Per Share To Rs 10/- Per Share')", [["split", 0.1]], "high"),
    Row("market", "A split to the same face value is no split", "r = says('Face Value Split - From Rs 10/- To Rs 10/-')", []),
    Row("market", "A rights issue is no bonus and no split", "r = says('Rights 1:4 @ Premium Rs 100/-')", [], "high"),
    Row("market", "A dividend beside a rights issue is the dividend alone", "r = says('Rights 1:4 @ Premium Rs 100/Dividend - Rs 2 Per Share')", [["dividend", 2]], "high"),
    Row("market", "Bonus preference shares and debentures are no bonus", "r = [says('Bonus Ncrps 4:1'), says('Scheme Of Arrangement - Bonus Debentures 1:1')]", [[], []], "high"),
    Row("market", "A buyback and a yearly meeting move nothing", "r = says('Buy Back Of Shares') + says('Annual General Meeting')", []),
    Row("market", "A demerger is named without a size", "r = [says('Demerger'), says('Spin Off')]", [[["demerger", None]], [["demerger", None]]], "high"),
    Row("market", "A dividend of zero is none", "r = says('Dividend - Rs 0 Per Share')", []),
    Row("chaos", "A bonus with a zero in it is none", "r = says('Bonus 1:0') + says('Bonus 0:1')", []),
    Row("chaos", "A line of a million letters is read in seconds", "t = time.monotonic(); says('from ' * 200000); says('Dividend ' + '1 ' * 400000); r = time.monotonic() - t < 10", True),
]

for prefix, area, rows in (("S4-BHV", "bhavcopy", BHAV), ("S4-IDX", "index file", INDEX), ("S4-SYM", "symbol changes", CHANGES), ("S4-FIL", "NSE files", FILES),
                           ("S4-LST", "NSE list of stocks", STOCKS), ("S4-CAP", "market caps", CAPS), ("S4-HOL", "holidays", HOLIDAYS),
                           ("S4-SRV", "surveillance lists", SURV), ("S4-ACT", "corporate actions", ACTIONS), ("S4-SUB", "corporate action texts", SUBJECT)):
    table(prefix, 1, area, "marketdata", MD, rows)
