"""Suite 3, input files: the files Deba types or saves, as a real PC spoils them. Every layer's settings reader gets the same nine broken
files; the portfolio's lists and the total return index file get the rows suite 2 did not ask."""
# ruff: noqa: E501 - a row is one question and its answer

from __future__ import annotations

import json

from tests.campaign.bench import REPO
from tests.campaign.suite_002 import money, prices
from tests.campaign.suite_002.ask import Raises, Row, table

# layer -> (area, project, a good file, how its own reader reads one value of it, that value)
READERS = {
    "MD": ("marketdata", "marketdata", {"breaker": {"tripAfter": 4}}, "from marketdata.config import load_config\nr = load_config(f, {})['breaker']['tripAfter']", 4),
    "PF": ("portfolio", "portfolio", {"actionGraceDays": 4}, "from portfolio.config import load_config\nr = load_config(f, {})['actionGraceDays']", 4),
    "EV": ("evaluator", "evaluator", {"pass": {"windowYears": 4, "stepYears": 1, "windowPassShare": 0.6}}, "from evaluator import config\nr = config.load({'EVALUATOR_CONFIG': str(f)})['pass']['windowYears']", 4),
    "HL": ("health", "health", json.loads((REPO / "health/config.json").read_text(encoding="utf-8")), "from health import config\nr = len(config.load(f).layers) > 5", True),
    "HPO": ("hpo", "hpo", {"name": "suite_three", "strategy": "simple", "params": {"top_n": {}}, "tries": 4}, "from hpo.core.study import load_study\nr = load_study(f).tries", 4),
    "BT": ("backtest", "backtest", {"capital": {"inr": 400000}}, "os.chdir(sys.path[0])\nfrom backtest import config\nc = config.load(sections=())\nos.chdir(f.parent)\nr = config.apply_overlay(c, str(f))['capital']['inr']", 400000),
    "SDK": ("strategy", "strategy_sdk", {"strategy": "x", "params": {"n": 4}}, "from strategy_sdk.core.params import Param\nfrom strategy_sdk.loader import read_settings\nr = read_settings(f, type('X', (), {'name': 'x', 'params': {'n': Param.int(1, 9, default=1)}}))['n']", 4),
}
BAD = Raises("broken.json", "Exception")  # refused in words that name the file, whatever the layer's own error is called
SHAPES = [  # (title, the bytes made of the good text, None: it must read right, severity)
    ("an empty file", "b''", BAD, "medium"),
    ("a file cut short in the middle", "text[:-2].encode()", BAD, "high"),
    ("a file whose text ends and starts again", "(text + text).encode()", BAD, "medium"),
    ("a list where the settings belong", "b'[]'", BAD, "medium"),
    ("a key given twice", "('{' + text[1:-1] + ', ' + text[1:-1] + '}').encode()", BAD, "high"),
    ("ten thousand open brackets", "b'[' * 100000", BAD, "low"),
    ("a file saved by Notepad with a byte order mark", "b'\\xef\\xbb\\xbf' + text.encode()", None, "low"),
    ("a file in the Windows code page", "text.encode()[:-1] + b', \"_comment\": \"\\x96\"}'", BAD, "low"),
    ("a folder of that name", "None", BAD, "low"),
]
for key, (area, project, doc, read, value) in READERS.items():
    table(f"S3-{key}F", 1, area, project, f"import json, os, sys, tempfile\nfrom pathlib import Path\ntext = {json.dumps(doc)!r}\n" + '''
folder = tempfile.TemporaryDirectory()
f = Path(os.path.realpath(folder.name)) / "broken.json"
os.chdir(f.parent)
def spoil(raw):
    f.mkdir() if raw is None else f.write_bytes(raw)
import atexit
atexit.register(lambda: (os.chdir(sys.path[0]), folder.cleanup()))
''', [Row("chaos", f"{project}: {title} {'is read as written' if want is None else 'is refused by name'}", f"spoil({raw})\n{read}",
          value if want is None else want, severity) for title, raw, want, severity in SHAPES])

LISTS = money.PRELUDE + '''
def file_of(name, head, rows, raw, read):
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as folder:
        f = Path(folder) / name
        f.write_bytes(raw if raw is not None else "\\n".join([head, *rows, ""]).encode("utf-8"))
        return read(f)
class Shop:
    """The market data store as the seed asks it: AAA and BBB trade between 50 and 200, OLD no longer trades."""
    def is_trading_day(self, day): return True
    def trades(self, t, day): return t != "OLD"
    def price_range(self, t, a, b): return (50.0, 200.0)
def seed(*rows, head="ticker,qty,entry_date,entry_price,part", raw=None):
    from portfolio.services.inputs import read_seed
    got = file_of("seed_positions.csv", head, rows, raw, lambda f: read_seed(f, today="2026-01-31", known={"AAA", "BBB", "OLD"}, market=Shop()))
    return [[e.part, e.get("ticker"), e.get("qty"), e.get("price"), e.day] for e in got]
def moves(*rows, imported={}, close=110.0, keys=False):
    from portfolio.services.inputs import read_moves
    b = book(buy("AAA", 10, 100, "2026-01-05", "own"), buy("AAA", 6, 100, "2026-01-05"))
    got = file_of("moves.csv", "date,ticker,qty,to", rows, None, lambda f: read_moves(f, b, lambda t, d: close, imported, "2026-01-31"))
    return {e.key: e for e in got} if keys else [[e.part, e.get("to"), e.get("ticker"), e.get("qty"), e.get("closeValue")] for e in got]
def fixes(*rows, imported={}, keys=False):
    from portfolio.services.inputs import read_corrections
    b = book(buy("AAA", 10, 100, "2026-01-05"), sell("AAA", 10, 120, "2026-01-08", key="GONE", source="ESTIMATED"))
    got = file_of("corrections.csv", "trade_id,exit_price,exit_date", rows, None, lambda f: read_corrections(f, b, imported, "2026-01-31"))
    return {e.key: e for e in got} if keys else [[e.get("target"), e.get("price"), e.get("cashAdjust")] for e in got]
def notes(*rows, head="trade_id,notes,reason,tags"):
    from portfolio.services.inputs import read_notes
    return file_of("notes.csv", head, rows, None, read_notes)
'''


def ask(title: str, code: str, want: object, severity: str = "medium") -> Row:
    return Row("support", title, f"r = {code}", want, severity)


table("S3-PFL", 1, "portfolio", "portfolio", LISTS, [
    ask("Seed: a row is booked as written", "seed('AAA,10,2025-06-02,100.5,')", [["strategy", "AAA", 10, 100.5, "2025-06-02"]], "high"),
    ask("Seed: a share may be in both parts", "seed('AAA,10,2025-06-02,100,', 'AAA,5,2025-06-03,90,own')", [["strategy", "AAA", 10, 100.0, "2025-06-02"], ["own", "AAA", 5, 90.0, "2025-06-03"]], "high"),
    ask("Seed: a share twice in one part is refused", "seed('AAA,10,2025-06-02,100,', 'AAA,5,2025-06-03,90,strategy')", Raises("twice"), "high"),
    ask("Seed: half a share is refused", "seed('AAA,10.5,2025-06-02,100,')", Raises("qty"), "high"),
    ask("Seed: no share is refused", "seed('AAA,0,2025-06-02,100,')", Raises("qty")),
    ask("Seed: a negative holding is refused", "seed('AAA,-10,2025-06-02,100,')", Raises("qty"), "high"),
    ask("Seed: a quantity with commas is refused, not cut", "seed('AAA,\"1,00,000\",2025-06-02,100,')", Raises("qty"), "high"),
    ask("Seed: a quantity with commas and no quotes is refused, not shifted", "seed('AAA,1,000,2025-06-02,100,')", Raises("row 2"), "high"),
    ask("Seed: a price of nan is refused", "seed('AAA,10,2025-06-02,nan,')", Raises("entry_price"), "high"),
    ask("Seed: a price of 0 is refused", "seed('AAA,10,2025-06-02,0,')", Raises("entry_price"), "high"),
    ask("Seed: a price with a rupee sign is refused by its column", "seed('AAA,10,2025-06-02,₹100,')", Raises("entry_price")),
    ask("Seed: a price ten times too high is refused", "seed('AAA,10,2025-06-02,1000,')", Raises("entry_price"), "high"),
    ask("Seed: a date typed day first is refused", "seed('AAA,10,02-06-2025,100,')", Raises("entry_date"), "high"),
    ask("Seed: a date in the future is refused", "seed('AAA,10,2026-06-02,100,')", Raises("entry_date"), "high"),
    ask("Seed: a part that does not exist is refused", "seed('AAA,10,2025-06-02,100,mine')", Raises("part"), "high"),
    ask("Seed: a row without a share is refused", "seed(',10,2025-06-02,100,')", Raises("row 2"), "high"),
    ask("Seed: a share in small letters is refused with the right name", "seed('aaa,10,2025-06-02,100,own')", Raises("AAA"), "high"),
    ask("Seed: a strategy share that no longer trades is refused", "seed('OLD,10,2025-06-02,100,')", Raises("OLD"), "high"),
    ask("Seed: the columns may be in any order", "seed('100,AAA,2025-06-02,10', head='entry_price,ticker,entry_date,qty')", [["strategy", "AAA", 10, 100.0, "2025-06-02"]]),
    ask("Seed: a missing column is refused by name", "seed('AAA,10,2025-06-02', head='ticker,qty,entry_date')", Raises("entry_price")),
    ask("Seed: a column given twice is refused, not read from the last", "seed('AAA,10,99,2025-06-02,100', head='ticker,qty,qty,entry_date,entry_price')", Raises("qty"), "high"),
    ask("Seed: a file with semicolons is refused", "seed('AAA;10;2025-06-02;100', head='ticker;qty;entry_date;entry_price')", Raises("column")),
    ask("Moves: shares go to the strategy at the day's close", "moves('2026-01-20,AAA,4,strategy')", [["own", "strategy", "AAA", 4, 440.0]], "high"),
    ask("Moves: the part's name may start with a capital", "moves('2026-01-20,AAA,4,Own')", [["strategy", "own", "AAA", 4, 440.0]], "low"),
    ask("Moves: more than the part holds is refused", "moves('2026-01-20,AAA,11,strategy')", Raises("holds"), "high"),
    ask("Moves: two rows that together are more than the part holds are refused", "moves('2026-01-20,AAA,6,strategy', '2026-01-21,AAA,6,strategy')", Raises("row 3"), "high"),
    ask("Moves: the same row twice is refused, as in cash_flows.csv", "moves('2026-01-20,AAA,4,strategy', '2026-01-20,AAA,4,strategy')", Raises("row 3"), "high"),
    ask("Moves: a day before the shares were bought is refused", "moves('2026-01-02,AAA,4,strategy')", Raises("before"), "high"),
    ask("Moves: a day in the future is refused", "moves('2026-02-20,AAA,4,strategy')", Raises("future"), "high"),
    ask("Moves: a day without a close is refused", "moves('2026-01-20,AAA,4,strategy', close=None)", Raises("no close"), "high"),
    ask("Moves: a part that does not exist is refused", "moves('2026-01-20,AAA,4,wife')", Raises("wife")),
    ask("Moves: a row booked before gives nothing new", "moves('2026-01-20,AAA,4,strategy', imported=moves('2026-01-20,AAA,4,strategy', keys=True))", [], "high"),
    ask("Moves: a booked row changed later is refused", "moves('2026-01-20,AAA,5,strategy', imported=moves('2026-01-20,AAA,4,strategy', keys=True))", Raises("append-only"), "high"),
    ask("Corrections: the cash moves by the price difference times the shares", "fixes('GONE,125,2026-01-08')", [["GONE", 125.0, 50.0]], "high"),
    ask("Corrections: the journal's trade number is understood", "fixes('GONE#1,115,2026-01-08')", [["GONE", 115.0, -50.0]], "high"),
    ask("Corrections: a trade that was no estimate is refused", "fixes('OTHER,125,2026-01-08')", Raises("OTHER"), "high"),
    ask("Corrections: one sale corrected twice is refused", "fixes('GONE,125,2026-01-08', 'GONE#1,126,2026-01-08')", Raises("row 3"), "high"),
    ask("Corrections: a price of 0 for a share is refused", "fixes('GONE,0,2026-01-08')", Raises("exit_price"), "high"),
    ask("Corrections: a missing date is refused", "fixes('GONE,125,')", Raises("exit_date")),
    ask("Corrections: a booked row removed later is refused", "fixes(imported=fixes('GONE,125,2026-01-08', keys=True))", Raises("append-only"), "high"),
    ask("Notes: the last note of a trade counts", "notes('T1,first,,', 'T1,second,why,tag')", {"T1": {"notes": "second", "reason": "why", "tags": "tag"}}, "low"),
    ask("Notes: a comma without quotes is refused, not cut", "notes('T1,sold early, too early,why,tag')", Raises("row 2")),
])

TRI = prices.PRELUDE + '''
def tri(*rows, head="Date,Total Returns Index", raw=None, name="NIFTY 50"):
    import tempfile
    from pathlib import Path
    from marketdata.providers.niftyindices import import_tri_csv
    with tempfile.TemporaryDirectory() as folder:
        f = Path(folder) / "tri.csv"
        f.write_bytes(raw if raw is not None else "\\n".join([head, *rows, ""]).encode("utf-8"))
        d = import_tri_csv(f, name)
        return [[a, b] for a, b in zip(d.date, d.value)]
'''
table("S3-MDL", 1, "marketdata", "marketdata", TRI, [
    ask("Index file: rows come out oldest first", "tri('06 Jan 2026,38000.5', '05 Jan 2026,37900')", [["2026-01-05", 37900.0], ["2026-01-06", 38000.5]], "high"),
    ask("Index file: thousands with commas are read whole", "tri('05 Jan 2026,\"37,900.25\"')", [["2026-01-05", 37900.25]], "high"),
    ask("Index file: the same row twice counts once", "tri('05 Jan 2026,37900', '05 Jan 2026,37900')", [["2026-01-05", 37900.0]]),
    ask("Index file: two values for one day are refused", "tri('05 Jan 2026,37900', '05 Jan 2026,37901')", Raises("2026-01-05"), "high"),
    ask("Index file: a value below zero is refused", "tri('05 Jan 2026,-1')", Raises("2026-01-05"), "high"),
    ask("Index file: a missing value is refused", "tri('05 Jan 2026,-')", Raises("2026-01-05"), "high"),
    ask("Index file: the price index is refused", "tri('05 Jan 2026,1,2,0.5,1.5', head='Date,Open,High,Low,Close')", Raises("price index"), "high"),
    ask("Index file: another index is refused", "tri('NIFTY 500,05 Jan 2026,37900', head='Index Name,Date,Total Returns Index')", Raises("NIFTY 500"), "high"),
    ask("Index file: a header without rows is refused", "tri()", Raises("no rows")),
])
