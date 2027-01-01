"""Symbol links: a renamed company must not look like a death plus a birth (port of backtest/links.py's pure logic).

A link is old -> new. Sources: the ISIN chain in the bars (the same ISIN under a different symbol later; services.steps links it as
each day is stored), NSE's symbol-change file (source NSE_SOURCE) and a manual map (config symbolMap, source MANUAL_SOURCE). Early
bhavcopy files (2007 to about 2010) carry no ISIN, so renames from those years need one of the other two. Reading those files is the
providers' and services.symbols' job; this module picks the symbol-change rows the store lacks (new_links), combines tables and
resolves chains.
"""

import pandas as pd

from marketdata.core.models import need_columns

LINK_COLS = ("old", "new", "date", "source")
ISIN_SOURCE = "ISIN"
NSE_SOURCE = "nse_symbolchange"  # NSE's symbol-change file: exact links, dated on the day the new symbol applies from
MANUAL_SOURCE = "manual"  # config symbolMap: exact links for renames the NSE file lacks


def _empty() -> pd.DataFrame:
    return pd.DataFrame(columns=list(LINK_COLS))


def combine(*tables: pd.DataFrame) -> pd.DataFrame:
    """Stack link tables, strongest first (the first table to link an old symbol wins), and drop self-links and every link on a chain
    that returns to a symbol already on it (a cycle), so resolve never walks forever. Each table needs columns old and new."""
    for t in tables:
        need_columns(t, ("old", "new"), "a link table")
    used = [t for t in tables if len(t)]
    t = pd.concat(used, ignore_index=True) if used else _empty()
    t = t[t.old != t.new].drop_duplicates("old", keep="first").reset_index(drop=True)
    nxt = dict(zip(t.old, t.new, strict=True))
    keep = []
    for old in t.old:
        seen, cur = {old}, nxt[old]
        while cur in nxt and cur not in seen:
            seen.add(cur)
            cur = nxt[cur]
        keep.append(cur not in seen or cur not in nxt)  # a chain that returns to a symbol already on it is a cycle
    return t.loc[keep].reset_index(drop=True)  # .loc: an empty list keeps the columns (backtest.links returned none)


def taken_back(links: pd.DataFrame) -> pd.DataFrame:
    """links (old, new, date; one row per old symbol) without the first step of each loop: a company that went from A to B and back
    to A is A again, so the name its newest rename gave leads nowhere further. A loop with two renames on its newest day stays,
    and combine drops it."""
    nxt, day = dict(zip(links.old, links.new, strict=True)), dict(zip(links.old, links.date, strict=True))
    drop, done = set(), set()
    for old in nxt:
        path, cur = [], old
        while cur in nxt and cur not in done:
            done.add(cur)
            path.append(cur)
            cur = nxt[cur]
        if cur in path:  # a loop, from cur on
            loop = path[path.index(cur):]
            newest = max(day[o] for o in loop)
            last = [o for o in loop if day[o] == newest]
            if len(last) == 1:
                drop.add(nxt[last[0]])
    return links[~links.old.isin(drop)].reset_index(drop=True) if drop else links


def resolve(links: pd.DataFrame) -> dict[str, str]:
    """old symbol -> the newest symbol of its chain (links: old, new; one row per old symbol, as combine gives)."""
    need_columns(links, ("old", "new"), "links")
    nxt = dict(zip(links.old, links.new, strict=True))
    out = {}
    for old in nxt:
        cur, seen = old, {old}
        while cur in nxt and nxt[cur] not in seen:
            cur = nxt[cur]
            seen.add(cur)
        out[old] = cur
    return out


def new_links(stored: pd.DataFrame, manual: pd.DataFrame, nse: pd.DataFrame, first: str, last: str) -> pd.DataFrame:
    """The exact links to add (old, new, date, source): the manual map's rows (MANUAL_SOURCE), then the NSE file's (NSE_SOURCE) but
    those of an old symbol the map names (the map wins, as the old backtest's manual table did), each dated first .. last (before
    the history there is nothing to link; after the newest session the rename hasn't happened yet). A pair (old, new) is added once,
    at the map's date, else the NSE file's latest. A pair the store already holds exact (seen on consecutive sessions by the ISIN
    chain, or added from either file) or refused is left out, as is a row whose (old, new, date) is stored at all, so a re-run adds
    nothing. stored: Store.links() (old, new, date, source, refused, inferred); manual and nse: old, new, date."""
    need_columns(stored, ("old", "new", "date", "refused", "inferred"), "stored links")
    for frame, what in ((manual, "the manual map"), (nse, "the symbol-change rows")):
        need_columns(frame, ("old", "new", "date"), what)
    nse = nse[~nse.old.isin(set(manual.old))].sort_values("date", ascending=False, kind="stable")
    rows = pd.concat([manual[["old", "new", "date"]].assign(source=MANUAL_SOURCE), nse[["old", "new", "date"]].assign(source=NSE_SOURCE)], ignore_index=True)
    rows = rows[(rows.old != rows.new) & (rows.date >= first) & (rows.date <= last)].drop_duplicates(["old", "new"], keep="first")
    held = stored[~stored.inferred.astype(bool) | stored.refused.astype(bool)]
    pairs = set(zip(held.old, held.new, strict=True))
    keys = set(zip(stored.old, stored.new, stored.date.astype(str), strict=True))
    keep = [(o, n) not in pairs and (o, n, d) not in keys for o, n, d in zip(rows.old, rows.new, rows.date, strict=True)]
    return rows.loc[keep, ["old", "new", "date", "source"]].reset_index(drop=True)
