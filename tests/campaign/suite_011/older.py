"""Files of another version: what an older version wrote is read and carried on by this one, and what a newer version wrote is refused and
left as it is. The older portfolio records are made by leaving out what those versions did not write (commits 03ec977, c8878a5, f791ea7)."""
# ruff: noqa: E501 - a row is one rule

from tests.campaign.suite_002.ask import table
from tests.campaign.suite_007.law import HOLD, law
from tests.campaign.suite_009.known import GROW
from tests.campaign.suite_009.record import RECORD
from tests.campaign.suite_010.locks import RISK

OLD = RECORD + '''
import io, os
from contextlib import redirect_stderr, redirect_stdout
from portfolio import cli
def by_old(h, parts, lacks, first=0):
    """These nights written by a version whose snapshots have no `lacks`."""
    real = Book.snapshot
    Book.snapshot = lambda b: {k: v for k, v in real(b).items() if k not in lacks and k != "layout"}
    try: return write(h, parts, first)
    finally: Book.snapshot = real
def told(h, *words):
    o, e = io.StringIO(), io.StringIO()
    with redirect_stdout(o), redirect_stderr(e): code = cli.main(list(words), env={"PORTFOLIO_HOME": str(h), "MARKETDATA_HOME": str(h / "none")})
    return code, o.getvalue() + e.getvalue()
def seen(x):
    """What the owner sees of a book: cash, shares and lots, sales, dividends (not the lists a version keeps for late news)."""
    return {k: v for k, v in x.items() if k not in ("splits", "moves", "oversold", "strategies")}
def count(h):
    with closing(sqlite3.connect(h / "portfolio.sqlite")) as c: return c.execute("SELECT count(*), max(seq) FROM events").fetchone()
def B(d, k, q=100, p=100.0, t="AAA"): return buy(t, q, p, D(d), "strategy", key=k)
def S(d, k, q=50, p=110.0, t="AAA"): return sell(t, q, p, D(d), "strategy", key=k)
def X(kind, d, k, t="AAA", **v): return act_on(t, kind, D(d), k, **v)
STORIES = {
    "splits": [[OPENED, B(1, "b1")], [X("Split", 3, "x1", ratio=2.0)], [B(5, "b2")]],
    "oversold": [[OPENED, B(1, "b1")], [S(3, "s1", 120)], [B(5, "b2")]],
    "moves": [[OPENED, B(1, "b1")], [ev("Move", D(3), "m1", part="strategy", ticker="AAA", qty=40, to="own", closeValue=4000.0)], [B(5, "b2")]],
    "strategies": [[OPENED, B(1, "b1")], [ev("GoLive", D(3), "g1", source="MANUAL", strategy="mom", version="1.0")], [B(5, "b2")]],
    "nothing": [[OPENED, B(1, "b1")], [S(3, "s1")], [B(5, "b2")]],
}
LATER = {"a late dividend": X("Dividend", 2, "z", perShare=2.0), "a late bonus": X("Bonus", 2, "z", ratio=2.0, close=50.0), "a sale": S(8, "z", 30), "a split": X("Split", 8, "z", ratio=5.0)}
'''
few = lambda *a, n=4, **k: law(*a, n=n, **k)
once = lambda *a, **k: law(*a, n=1, **k)
NAMES = {"splits": "a split", "oversold": "a sale of more than was held", "moves": "a move between the parts", "strategies": "a strategy's go-live", "nothing": "buys and sales only"}
rows = []
for key, name in NAMES.items():
    rows += [
        once("support", f"A record of an older version with {name} still verifies", f"h = home(); by_old(h, STORIES[{key!r}], [{key!r}])\nwith SqliteStore.open(h, readonly=True) as s: v = s.verify()\nreturn [v.ok, str(v)], [True, str(v)]"),
        once("architect", f"A record of an older version with {name} goes on as if this version had kept it all along", f"h = home(); n = STORIES[{key!r}]; by_old(h, n[:2], [{key!r}]); write(h, n[2:], 50); return seen(now(h)), seen(straight(sum(n, [])))"),
    ]
    if key != "nothing":
        rows += [once("market", f"After {name} kept by an older version, {late} is booked as the whole log gives it", f"h = home(); n = STORIES[{key!r}]; by_old(h, n, [{key!r}]); put(h, [LATER[{late!r}]], 60); k = home(); write(k, [*n, [LATER[{late!r}]]]); return seen(now(h)), seen(now(k))") for late in ("a late dividend", "a late bonus", "a sale")]
rows += [
    few("architect", "A random life, its first half kept by the first version: the second half ends at the same book", "ns = cut(g, tale(g)); k = len(ns) // 2; h = home(); by_old(h, ns[:k], ['splits', 'moves', 'oversold', 'strategies']); write(h, ns[k:], 50); return seen(now(h)), seen(straight(sum(ns, [])))", n=6),
    few("support", "A random life, its first half kept by the first version, verifies at its end", "ns = cut(g, tale(g)); k = len(ns) // 2; h = home(); by_old(h, ns[:k], ['splits', 'moves', 'oversold', 'strategies']); write(h, ns[k:], 50); return fine(h)", n=6),
]
for title, sql in {"of a later layout": "UPDATE meta SET value = '2' WHERE name = 'schema'", "whose layout number is no number": "UPDATE meta SET value = 'x' WHERE name = 'schema'", "without a layout number": "DELETE FROM meta WHERE name = 'schema'"}.items():
    rows.append(once("support", f"A record {title} is refused for reading and writing, in one line, and keeps its events", f"h = home(); write(h, STORIES['nothing']); sql(h, {sql!r}); n = lambda: count(h); a = n(); c, t = told(h, 'verify'); return no(now, h) and no(put, h, [B(9, 'new')], 90) and c == 1 and 'schema' in t and 'Traceback' not in t and n() == a"))
table("S11-OLD", 1, "portfolio", "portfolio", OLD, rows)

OLD_RISK = RISK + '''
import sqlite3
from contextlib import closing
def layout(*sql):
    h = risk_home()
    with closing(sqlite3.connect(h / "risk.sqlite")) as c:
        for (n,) in c.execute("SELECT name FROM sqlite_master WHERE type='trigger'").fetchall(): c.execute(f"DROP TRIGGER {n}")
        for x in sql: c.execute(x)
        c.commit()
    return h
def refused_whole(h):
    b = (h / "risk.sqlite").read_bytes()
    for ro in (True, False):
        try: RiskStore.open(h, readonly=ro).close(); return "opened"
        except Exception as e:
            if "schema" not in str(e): return str(e)
    return (h / "risk.sqlite").read_bytes() == b or "changed"
'''
rows = [once("support", f"A risk record {name} is refused by readers and writers and stays as it was", f"return refused_whole(layout({sql})) is True") for name, sql in {
    "of a later layout": "'UPDATE schema_version SET version = 2'", "of layout 0": "'UPDATE schema_version SET version = 0'", "with no layout number": "'DELETE FROM schema_version'", "with two layout numbers": "'INSERT INTO schema_version (version) VALUES (2)'"}.items()]
table("S11-OLD", 31, "risk", "risk", OLD_RISK, rows)

OLD_STORE = GROW + '''
import duckdb
from marketdata.storage import migrations
from marketdata.storage.duckdb_store import DB_NAME
LAST = max(migrations.MIGRATIONS)
def aged(w, v, at=20):
    """The same store as version v of the layout kept it: its tables made by the migrations up to v, its rows copied in."""
    w.fill(at); new = w.home / DB_NAME; old = w.home / "old.duckdb"
    with duckdb.connect(str(old)) as c:
        for n in range(1, v + 1): c.execute(migrations.MIGRATIONS[n].read_text(encoding="utf-8"))
        c.execute("INSERT INTO meta VALUES ('schema_version', ?)", [str(v)]); c.execute(f"ATTACH '{new}' AS n (READ_ONLY)")
        for (t,) in c.execute("SELECT table_name FROM duckdb_tables() WHERE database_name = 'old' AND table_name <> 'meta'").fetchall():
            cols = ", ".join(f'"{r[0]}"' for r in c.execute(f"SELECT column_name FROM duckdb_columns() WHERE database_name = 'old' AND table_name = '{t}'").fetchall())
            c.execute(f"INSERT INTO {t} ({cols}) SELECT {cols} FROM n.{t}")
        c.execute("DETACH n")
    new.unlink(); old.rename(new); return w
def rows(w, *tables):
    with duckdb.connect(str(w.home / DB_NAME), read_only=True) as c: return {t: sorted(map(str, c.execute(f"SELECT * FROM {t}").fetchall())) for t in tables or ("instruments", "bars", "actions", "symbol_links", "calendar", "tri", "market_caps")}
def layout(w):
    with duckdb.connect(str(w.home / DB_NAME), read_only=True) as c: return migrations.schema_version(c)
def number(w, n):
    with duckdb.connect(str(w.home / DB_NAME)) as c: c.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", [str(n)])
def opened(w, ro):
    try: Store.open(w.home, read_only=ro).close(); return "opened"
    except ValueError as e: return str(e)
def calm(g): return W(g, kinds=("split", "bonus", "dividend"))
'''
rows = []
for v in (1, 2, 3):
    rows += [
        once("architect", f"A store of layout {v} is brought to today's by the next writer and keeps every row", f"w = aged(calm(g), {v}); a = rows(w); Store.open(w.home, read_only=False).close(); return (layout(w), rows(w)), (LAST, a)"),
        once("support", f"A reader of a store of layout {v} is told to update, and the store stays as it was", f"w = aged(calm(g), {v}); b = (w.home / DB_NAME).read_bytes(); t = opened(w, True); return 'update' in t and f'schema {v}' in t and (w.home / DB_NAME).read_bytes() == b"),
        few("architect", f"A store that grew from layout {v} gives the prices of one that was always new", f"w = aged(calm(g), {v}); w.rest(20); k = g.getstate(); n = W.__new__(W); n.__dict__.update(w.__dict__); n.home = w.home.parent / (w.home.name + 'new'); n.run = itertools.count(1); n.fill(20); n.rest(20); return rows(w), rows(n)", n=2),
        once("chaos", f"The change from layout {v} stops in its middle: the store is whole at layout {v}, and the next try finishes", f"w = aged(calm(g), {v}); a = rows(w); m = dict(migrations.MIGRATIONS); bad = w.home / 'bad.sql'; bad.write_text('SELECT no_such_thing;'); migrations.MIGRATIONS[LAST] = bad\ntry: Store.open(w.home, read_only=False).close(); return 'not stopped'\nexcept duckdb.Error: pass\nfinally: migrations.MIGRATIONS.update(m)\nb = (layout(w), rows(w)); Store.open(w.home, read_only=False).close(); return (b, layout(w), rows(w)), (({v}, a), LAST, a)"),
        once("market", f"A store that came from layout {v} takes a demerger and adjusts the prices before it", f"w = aged(calm(g), {v}); w.acts = [(act('AAA', DAYS[25], 'demerger', 2.0), DAYS[25])]; w.write(lambda x: w.hear(x, w.acts)); return sum('demerger' in r for r in rows(w, 'actions')['actions']), 1"),
        once("support", f"A store of layout {v} opened by two writers in turn is changed once", f"w = aged(calm(g), {v}); Store.open(w.home, read_only=False).close(); a = rows(w, 'meta', 'runs', 'actions'); Store.open(w.home, read_only=False).close(); return rows(w, 'meta', 'runs', 'actions'), a"),
    ]
rows += [once("support", f"A store of layout {n} ({what}) is refused by a {'reader' if ro else 'writer'} and keeps its rows", f"w = calm(g).fill(10); number(w, {n}); a = rows(w); t = opened(w, {ro}); return ('update the code' in t, rows(w) == a, layout(w), t), (True, True, {n}, t)") for n, what in ((5, "one ahead"), (99, "far ahead")) for ro in (True, False)]
table("S11-OLD", 41, "marketdata", "marketdata", OLD_STORE, rows)

MEMO = HOLD + '''
import json, tempfile
from pathlib import Path
from strategy_sdk.store import StateStore
_T = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
def with_change(**k):
    s = StateStore(Path(tempfile.mkdtemp(dir=_T.name))); s.save("live", "mom", "mom.a", "1.0.0", "2026-12-01", {}, {"n": 1}, {}, {"AAA": 1.0}); f = s.path("live"); f.write_text(json.dumps(json.loads(f.read_text()) | k)); b = f.read_bytes()
    try: s.load("live", "mom", "mom.a", "1.0.0", "2026-12-02"); return "read"
    except Exception as e: return type(e).__name__ == "StateInvalid" and "live.json" in str(e) and f.read_bytes() == b
'''
table("S11-OLD", 63, "strategy_sdk", "strategy_sdk", MEMO, [once("support", f"A strategy memory with {name} is refused, named and left as it is", f"return with_change({code})") for name, code in {
    "layout 0": "schema=0", "layout 2": "schema=2", "its layout as text": "schema='1'", "its layout as true": "schema=True", "its layout as 1.0": "schema=1.0", "a part this version does not know": "extra={}"}.items()])
