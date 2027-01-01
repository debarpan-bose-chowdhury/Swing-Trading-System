"""Symbols as of a day. The store keeps one instrument per company under its current symbol and the renames as links old -> new on
the day new was first used, so a reader cut at day t must name each instrument by the symbol it held on t: walk its renames dated after
t back from the current symbol. Older symbols (renamed away on or before t) resolve forward to the symbol held on t.

The links used are those that resolve symbols in the store: not refused, and per old symbol the one an exact link (seen on two
consecutive sessions, inferred False) gives before an inferred one, then the latest.
"""

import pandas as pd

from marketdata.core.links import combine, resolve, taken_back


def kept_links(links: pd.DataFrame) -> pd.DataFrame:
    """old, new, date: the links that resolve symbols (columns old, new, date, inferred, refused): not refused; per old symbol the
    exact link before an inferred one, then the latest."""
    t = links[~links.refused.astype(bool)].assign(inferred=links.inferred.astype(bool))
    t = t.sort_values(["inferred", "date", "new"], ascending=[True, False, True], kind="stable").drop_duplicates("old")
    return t[["old", "new", "date"]].reset_index(drop=True)


def names_at(instruments: pd.DataFrame, links: pd.DataFrame, cut: str | None) -> dict[int, str]:
    """instrument_id -> the symbol it held on cut (None: its current symbol). instruments: instrument_id, symbol (current), first (its
    first bar, ISO); links: kept_links. Walking back from the current symbol, each step takes the newest link into the symbol dated
    after cut, before the previous step's date and after the instrument's first bar (a rename before it existed was another
    company's)."""
    into: dict[str, list[tuple[str, str]]] = {}
    if cut is not None:
        for old, new, day in links[links.date > cut][["old", "new", "date"]].itertuples(index=False):
            into.setdefault(new, []).append((day, old))
    out = {}
    for iid, symbol, first in instruments[["instrument_id", "symbol", "first"]].itertuples(index=False):
        cur, bound = symbol, "9999-12-31"
        while True:
            steps = [(d, old) for d, old in into.get(cur, ()) if d < bound and (first is None or d > first)]
            if not steps:
                break
            bound, cur = max(steps)
        out[int(iid)] = cur
    return out


def older_names(links: pd.DataFrame, cut: str | None) -> dict[str, str]:
    """old symbol -> the newest symbol its chain reaches through the links (kept_links) dated on or before cut (None: all)."""
    t = links if cut is None else links[links.date <= cut]
    return resolve(combine(taken_back(t)[["old", "new"]]))
