"""Symbol links: a renamed company must not look like a death plus a birth (port of backtest/links.py's pure logic).

A link is old -> new. Sources, strongest first: a manual table, NSE's symbol-change file and the ISIN chain in the bars (the same
ISIN under a different symbol later). Early bhavcopy files (2007 to about 2010) carry no ISIN, so renames from those years need one of
the other two. Reading those files is the providers' job; this module only builds the ISIN links, combines tables and resolves chains.
"""

from collections.abc import Iterable

import pandas as pd

LINK_COLS = ("old", "new", "date", "source", "gap_days")
ISIN_SOURCE = "ISIN"


def _need(frame: pd.DataFrame, cols: Iterable[str], what: str) -> None:
    missing = [c for c in cols if c not in frame.columns]
    if missing:
        raise ValueError(f"{what} lacks columns {missing}")


def _empty() -> pd.DataFrame:
    return pd.DataFrame(columns=list(LINK_COLS))


def isin_links(rows: pd.DataFrame) -> pd.DataFrame:
    """rows: symbol, date (ISO text), isin (null or "" = none). A link old -> new wherever one ISIN moves to another symbol: the
    symbols on an ISIN are ordered by first date, and each is linked to the next when its last date precedes the next one's first.
    Columns LINK_COLS: date is the new symbol's first date, source "ISIN", gap_days the calendar days between the two."""
    _need(rows, ("symbol", "date", "isin"), "rows")
    r = rows[rows["isin"].notna() & (rows["isin"] != "")]
    if r.empty:
        return _empty()
    span = r.groupby(["isin", "symbol"]).date.agg(first="min", last="max").reset_index().sort_values(["isin", "first"])
    nxt = span.shift(-1)
    hit = (nxt["isin"] == span["isin"]) & (span["last"] < nxt["first"])  # symbol != next symbol: (isin, symbol) groups are unique
    a, b = span[hit], nxt[hit]
    if a.empty:
        return _empty()
    gap = (pd.to_datetime(b["first"], format="%Y-%m-%d") - pd.to_datetime(a["last"], format="%Y-%m-%d")).dt.days
    return pd.DataFrame(
        {"old": a.symbol.to_numpy(), "new": b.symbol.to_numpy(), "date": b["first"].to_numpy(), "source": ISIN_SOURCE, "gap_days": gap.to_numpy()},
        columns=list(LINK_COLS),
    )


def combine(*tables: pd.DataFrame) -> pd.DataFrame:
    """Stack link tables, strongest first (the first table to link an old symbol wins), and drop self-links and every link on a chain
    that returns to a symbol already on it (a cycle), so resolve never walks forever. Each table needs columns old and new."""
    for t in tables:
        _need(t, ("old", "new"), "a link table")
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


def resolve(links: pd.DataFrame) -> dict[str, str]:
    """old symbol -> the newest symbol of its chain (links: old, new; one row per old symbol, as combine gives)."""
    _need(links, ("old", "new"), "links")
    nxt = dict(zip(links.old, links.new, strict=True))
    out = {}
    for old in nxt:
        cur, seen = old, {old}
        while cur in nxt and nxt[cur] not in seen:
            cur = nxt[cur]
            seen.add(cur)
        out[old] = cur
    return out
