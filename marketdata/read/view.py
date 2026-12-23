"""What a view cut at a day sees of the store's instruments: which exist on the cut, the name each held then, its bar span, and the
calendar. Listed-as-of comes from the stored bars (instruments.delisted is never set): an instrument exists on the cut from its first
bar (one with no bars from its listing), and is active while it has a bar in the last quality.dormantAfterSessions sessions.

Names: each instrument is named by the symbol it held on the cut (core.names). Two instruments of one kind holding one name on the cut
(a retired symbol NSE gave to another company) are both kept, so a dead company's history is never mixed into the new one's: the one
with the newer bar keeps the name, each other is named "<symbol>~<its last bar on the cut>".
"""

from collections.abc import Sequence
from dataclasses import dataclass

import pandas as pd

from marketdata.core.calendar import Calendar
from marketdata.core.names import kept_links, names_at, older_names
from marketdata.read.status import year_end
from marketdata.services.history import shift
from marketdata.storage.duckdb_store import Store

LATER_ATTRS = ("isin", "name", "series", "lot_size", "tick_size")  # may have been learnt after the cut: hidden where the store knew more
OUT_COLS = ("symbol", "kind", "segment", "isin", "series", "name", "listed", "first_bar", "last_bar", "active", "underlying", "expiry",
            "strike", "option_type", "lot_size", "tick_size")  # fmt: skip


@dataclass
class Cut:
    """cut: the view's cut (None: the whole store); date: the cut, else the newest stored stock session; rows: instrument_id and
    OUT_COLS of each instrument that exists on the cut, by symbol; ids: (kind, name) -> instrument_id; older: an older stock symbol ->
    its name on the cut."""

    cut: str | None
    date: str | None
    rows: pd.DataFrame
    ids: dict[tuple[str, str], int]
    older: dict[str, str]
    calendar: Calendar

    def names(self) -> dict[int, str]:
        return dict(zip(self.rows.instrument_id, self.rows.symbol, strict=True))

    def resolve(self, symbols: str | Sequence[str] | None, kind: str) -> list[tuple[int, str]]:
        """(instrument_id, name) for each symbol known on the cut, in the order asked (None: every instrument of kind, by name); a symbol
        renamed away on or before the cut leads to its newer name; an unknown one is left out."""
        if symbols is None:
            r = self.rows[self.rows.kind == kind]
            return list(zip(r.instrument_id.tolist(), r.symbol.tolist(), strict=True))
        out, seen = [], set()
        for s in [symbols] if isinstance(symbols, str) else symbols:
            name = s if (kind, s) in self.ids else self.older.get(s) if kind == "equity" else None
            iid = self.ids.get((kind, name)) if name else None
            if iid is not None and iid not in seen:
                seen.add(iid)
                out.append((iid, name))
        return out


def build_cut(store: Store, cut: str | None, dormant: int) -> Cut:
    inst = store.instruments()
    spans = store.bar_spans(cut)[["instrument_id", "first", "last", "newest"]]
    rows = inst.merge(spans, on="instrument_id", how="left")
    if cut is not None:
        has = rows["first"].notna()
        rows = rows[(has & (rows["first"].fillna("9999") <= cut)) | (~has & (rows.listed.fillna("9999") <= cut))]
    rows = rows.reset_index(drop=True)
    start = rows["first"].where(rows["first"].notna(), rows.listed)
    links = kept_links(store.links())
    named = names_at(rows.assign(first=start.astype(object).where(start.notna(), None)), links, cut)
    rows["symbol"] = rows.instrument_id.map(named)
    rows = _unique(rows)
    calendar = Calendar({d: s for d, s in store.calendar().items() if cut is None or d <= year_end(cut)})
    day = cut or store.last_session("bars")
    fresh = shift(calendar, day, max(dormant - 1, 0)) if day else None
    by_id = dict(zip(rows.instrument_id, rows.symbol, strict=True))
    later = rows.newest.notna() & (rows.newest > cut) if cut is not None else pd.Series(False, index=rows.index)
    out = rows.assign(
        listed=[_earliest(a, b) for a, b in zip(rows.listed, rows["first"], strict=True)],
        first_bar=rows["first"],
        last_bar=rows["last"],
        active=rows["last"].notna() & (rows["last"] >= fresh) if fresh else False,
        underlying=rows.underlying_id.map(by_id),
    )
    for col in LATER_ATTRS:
        out[col] = out[col].astype(object).where(~later & out[col].notna(), None)
    out = out[["instrument_id", *OUT_COLS]].sort_values(["kind", "symbol"], kind="stable").reset_index(drop=True)
    ids = {(k, s): int(i) for k, s, i in zip(out.kind, out.symbol, out.instrument_id, strict=True)}
    older = {old: new for old, new in older_names(links, cut).items() if ("equity", old) not in ids and ("equity", new) in ids}
    return Cut(cut, day, out, ids, older, calendar)


def _earliest(listed: object, first: object) -> str | None:
    known = [d for d in (listed, first) if isinstance(d, str)]
    return min(known) if known else None


def _unique(rows: pd.DataFrame) -> pd.DataFrame:
    """Rename all but the newest of the instruments of one kind sharing a name: "<symbol>~<last bar>"."""
    order = rows.assign(_last=rows["last"].fillna("")).sort_values(["kind", "symbol", "_last", "instrument_id"], ascending=[True, True, False, False])
    clash = order.duplicated(["kind", "symbol"], keep="first")
    if clash.any():
        rows = rows.copy()
        old = order[clash]
        rows.loc[old.index, "symbol"] = [f"{s}~{d}" for s, d in zip(old.symbol, old["_last"], strict=True)]
    return rows
