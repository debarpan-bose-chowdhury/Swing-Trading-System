"""Universes: who is LargeCap / MidCap / SmallCap. The rules are the caller's (thresholds passed in); this module only applies them.

live_buckets ports the old metadata pipeline's filter: listed long enough, bucketed by market cap, highest threshold first, the top N of each.

pit_membership ports the old point-in-time universe builder's ranking: on each rebalance date every name is ranked by its median traded value over
the last `window` sessions (at least `min_obs` of them present); the first sizes[0] usable names fill the first bucket, the next
sizes[1] the second, and so on. Only data up to the date is used, so a label on day t cannot depend on what happened later. A renamed
company is one name (links.resolve). A name with no usable series that day is skipped, so the bands stay full, and the slots it would
have taken are counted as holes. The old build's file reading, pricing and splicing are not ported: the store holds every series.
"""

import math
from bisect import bisect_right
from collections.abc import Callable, Iterable, Sequence
from datetime import date, timedelta

import numpy as np
import pandas as pd

from marketdata.core.calendar import rebalance_dates
from marketdata.core.models import check_iso, need_columns

MEMBER_COLS = ("date", "bucket", "symbol", "rank")
USABLE_GAP_DAYS = 5  # the old universe builder's usable(): a row within this many calendar days before the date (a halt is not a death)


def _check_iso(field: str, values: Iterable[object]) -> None:
    for v in values:
        check_iso(field, v, optional=False)  # a non-string is refused too


def _check_rules(rules: dict) -> tuple[float, list[dict]]:
    try:
        min_days = float(rules["minInceptionDays"])
        buckets = list(rules["capBuckets"])
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError(f"rules need minInceptionDays and capBuckets: {e!r}") from None
    if not buckets:
        raise ValueError("rules capBuckets is empty")
    for b in buckets:
        missing = [k for k in ("name", "minMarketCap", "topN") if k not in b]
        if missing:
            raise ValueError(f"a capBuckets entry lacks {missing}: {b}")
        if not isinstance(b["topN"], int) or b["topN"] < 0:
            raise ValueError(f"capBuckets topN must be an int >= 0: {b}")
        if not isinstance(b["minMarketCap"], int | float):
            raise ValueError(f"capBuckets minMarketCap must be a number: {b}")
    names = [b["name"] for b in buckets]
    if len(set(names)) != len(names):
        raise ValueError(f"capBuckets names repeat: {names}")
    return min_days, buckets


def check_live_rules(rules: object, where: str) -> list[str]:
    """The live cap buckets' names in the file's order (highest first), after checking the rules strictly (config liveBuckets: minInceptionDays a number of
    days of 0 or more, capBuckets a non-empty list of {name, minMarketCap, topN} with each name its own, minMarketCap rupees of 0 or more,
    topN an integer of 1 or more); ValueError naming `where` and the first faulty key. Moved from the Engine's cap_buckets."""
    def num(v: object) -> bool:
        return isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v) and v >= 0

    if not isinstance(rules, dict):
        raise ValueError(f"{where}: missing (an object of minInceptionDays and capBuckets)")
    if not num(rules.get("minInceptionDays")):
        raise ValueError(f"{where}.minInceptionDays={rules.get('minInceptionDays')!r}: must be a number of days of 0 or more")
    buckets = rules.get("capBuckets")
    if not isinstance(buckets, list) or not buckets:
        raise ValueError(f"{where}.capBuckets must be a list with at least one bucket")
    names: list[str] = []
    for i, b in enumerate(buckets):
        at = f"{where}.capBuckets[{i}]"
        if not isinstance(b, dict):
            raise ValueError(f"{at} must be an object of name, minMarketCap and topN")
        if not isinstance(b.get("name"), str) or not b["name"] or b["name"] in names:
            raise ValueError(f"{at}.name={b.get('name')!r}: must be text, and each bucket's its own")
        if not num(b.get("minMarketCap")):
            raise ValueError(f"{at}.minMarketCap={b.get('minMarketCap')!r}: must be a number of rupees of 0 or more")
        if b["minMarketCap"] in [other["minMarketCap"] for other in buckets[:i]]:
            raise ValueError(f"{at}.minMarketCap={b['minMarketCap']!r}: another bucket has the same floor, so one of them would stay empty")
        if not (isinstance(b.get("topN"), int) and not isinstance(b["topN"], bool) and b["topN"] >= 1):
            raise ValueError(f"{at}.topN={b.get('topN')!r}: must be an integer of 1 or more (leave the bucket out to hold none of it)")
        names.append(b["name"])
    return names


def live_buckets(caps: pd.DataFrame, instruments: pd.DataFrame, as_of: str, rules: dict) -> dict[str, list[str]]:
    """bucket name -> symbols, biggest market cap first (ties by symbol), buckets in order of threshold, highest first.

    caps: symbol, date (ISO), market_cap; the snapshot used is every row on the newest date on or before as_of (the day's market-cap
    file, as filter.py read it). instruments: symbol, listed (ISO, or null), one row per symbol. rules: the app's filter block,
    minInceptionDays and capBuckets of {name, minMarketCap, topN}. A symbol is eligible when it is in both frames, has a numeric cap
    and a listing date, and was listed at least minInceptionDays before as_of. Bucket b holds caps in [b.minMarketCap, the threshold
    of the bucket above) and keeps its top N; a name past the top N is dropped, not demoted. Rows filter.py skipped with a warning
    (no date, no cap) are skipped here silently."""
    _check_iso("as_of", [as_of])
    min_days, buckets = _check_rules(rules)
    need_columns(caps, ("symbol", "date", "market_cap"), "caps")
    need_columns(instruments, ("symbol", "listed"), "instruments")
    if instruments.symbol.duplicated().any():
        raise ValueError(f"instruments has duplicate symbols: {sorted(set(instruments.symbol[instruments.symbol.duplicated()]))[:5]}")
    on = caps.date[caps.date <= as_of]
    snap = caps[caps.date == on.max()] if len(on) else caps.iloc[:0]
    if snap.symbol.duplicated().any():
        raise ValueError(f"caps has duplicate symbols on {on.max()}: {sorted(set(snap.symbol[snap.symbol.duplicated()]))[:5]}")
    at = pd.Index(instruments.symbol).get_indexer(snap.symbol)  # -1: no instrument row (filter.py's join dropped it too)
    listed = pd.to_datetime(instruments.listed, format="%Y-%m-%d", errors="coerce").to_numpy()
    listed = listed[at] if len(listed) else np.full(len(at), np.datetime64("NaT", "ns"))
    cap = pd.to_numeric(snap.market_cap, errors="coerce").to_numpy(dtype="float64")
    age = (np.datetime64(as_of) - listed).astype("timedelta64[D]")
    ok = (at >= 0) & ~np.isnan(cap) & ~np.isnat(age) & (age.astype("int64") >= min_days)
    m = pd.DataFrame({"symbol": snap.symbol.to_numpy()[ok], "market_cap": cap[ok]}).sort_values(["market_cap", "symbol"], ascending=[False, True])
    sym, cap = m.symbol.to_numpy(), m.market_cap.to_numpy()
    out, upper = {}, float("inf")
    for b in sorted(buckets, key=lambda b: -b["minMarketCap"]):  # one sort above; a mask keeps its order
        out[b["name"]] = sym[(cap >= b["minMarketCap"]) & (cap < upper)][: b["topN"]].tolist()
        upper = b["minMarketCap"]
    return out


def value_panel(values: pd.DataFrame, final: dict[str, str] | None = None) -> pd.DataFrame:
    """Date-by-symbol traded value (float32, dates ascending), renamed symbols merged into their final symbol (the larger value when
    both trade on a day). values: symbol, date (ISO), value; final: old symbol -> newest (links.resolve)."""
    need_columns(values, ("symbol", "date", "value"), "values")
    sym = values.symbol
    if final:
        sym = sym.map(final).fillna(sym)
    return values.assign(symbol=sym).groupby(["date", "symbol"]).value.max().unstack().sort_index().astype("float32")


def trailing_median(panel: pd.DataFrame, dates: Sequence[str], window: int, min_obs: int) -> pd.DataFrame:
    """Median traded value over the last `window` panel rows ending at each date (NaN unless min_obs are present). Rows = dates."""
    pos = panel.index.searchsorted(dates, side="right")
    out = np.full((len(dates), panel.shape[1]), np.nan, dtype="float32")
    v = panel.to_numpy()
    for k, n in enumerate(pos):
        w = v[max(0, n - window) : n]
        enough = np.isfinite(w).sum(0) >= min_obs
        if enough.any():
            out[k, enough] = np.nanmedian(w[:, enough], axis=0)
    return pd.DataFrame(out, index=list(dates), columns=panel.columns)


def _month_ends(dates: list[str]) -> list[str]:
    s = pd.Series(dates, index=pd.DatetimeIndex(dates))
    return list(s.groupby([s.index.year, s.index.month]).max())


FUND_ISIN = "INF"  # an ISIN of a mutual fund or an exchange-traded fund starts so: its unit is no company's share


def _excluded(columns: pd.Index, exclude: str | None) -> np.ndarray:
    if not exclude or not len(columns):
        return np.zeros(len(columns), dtype=bool)
    return np.asarray(columns.str.contains(exclude, regex=True), dtype=bool)


def scope_symbols(panel: pd.DataFrame, top: int, window: int, min_obs: int, exclude: str | None) -> list[str]:
    """Symbols that were in the top `top` by trailing median traded value at any month end (exclude: a regex of symbols to leave out)."""
    med = trailing_median(panel, _month_ends(list(panel.index)), window, min_obs)
    med = med.loc[:, ~_excluded(med.columns, exclude)]
    keep: set[str] = set()
    for _, row in med.iterrows():
        keep |= set(row.dropna().nlargest(top).index)
    return sorted(keep)


class Membership:
    """bucket -> symbols for each rebalance date; at(as_of) is the newest membership on or before as_of.

    table: date, bucket, symbol, rank (rank counts across buckets: the first bucket holds 1..n). holes: date -> how many of the
    unrestricted top slots went to names with no usable series (the survivorship bias left in)."""

    def __init__(self, table: pd.DataFrame, names: list[str], holes: dict[str, int] | None = None):
        need_columns(table, MEMBER_COLS, "a membership table")
        self.names, self.table, self.holes = names, table, dict(holes or {})
        self.days, self._sets = [], []
        for day, g in table.groupby("date"):
            self.days.append(day)
            self._sets.append({b: set(g[g.bucket == b].symbol) for b in names})
        self.empty = {b: set() for b in names}

    def at(self, as_of: str) -> dict[str, set[str]]:
        i = bisect_right(self.days, as_of)
        return self._sets[i - 1] if i else self.empty

    def hash_bytes(self) -> bytes:
        """Bytes of the membership's content, the same as the old universe builder's Membership.hash_bytes for the same rows."""
        return pd.util.hash_pandas_object(self.table.sort_values(["date", "bucket", "symbol"]), index=False).to_numpy().tobytes()


def _recent_rows(values: pd.DataFrame, final: dict[str, str] | None, dates: Sequence[str], gap: int) -> Callable[[str, str], bool]:
    """usable(symbol, day): the symbol (after renames) has a values row on day or within `gap` calendar days before it."""
    sym = values.symbol.map(final).fillna(values.symbol) if final else values.symbol
    symbols = pd.Index(pd.unique(sym))
    days = pd.Index(np.sort(pd.unique(values.date)))
    present = np.zeros((len(days), len(symbols)), dtype=bool)  # one byte a cell: no int64 grid, no sentinel to overflow
    present[days.get_indexer(values.date), symbols.get_indexer(sym)] = True
    dates = list(dates)
    hi = days.searchsorted(dates, side="right")  # rows on or before each date
    lo = days.searchsorted([(date.fromisoformat(d) - timedelta(days=gap)).isoformat() for d in dates], side="left")
    ok = np.zeros((len(dates), len(symbols)), dtype=bool)
    for k, (a, b) in enumerate(zip(lo, hi, strict=True)):
        if b > a:
            ok[k] = present[a:b].any(axis=0)  # a row within gap calendar days on or before the date
    row, col = {d: i for i, d in enumerate(dates)}, {s: j for j, s in enumerate(symbols)}
    return lambda s, d: s in col and bool(ok[row[d], col[s]])


def _memberships(med: pd.DataFrame, usable: Callable[[str, str], bool], sizes: dict[str, int], exclude: str | None):
    """(table date, bucket, symbol, rank; holes per date) from the trailing medians at the rebalance dates. usable is asked in rank
    order only until the bands are full; every name in the unrestricted top N is asked, so holes is exact."""
    total, rows, holes = sum(sizes.values()), [], {}
    for day, row in med.loc[:, ~_excluded(med.columns, exclude)].iterrows():
        ranked = row.dropna().sort_values(ascending=False).index
        good, missed = [], 0
        for i, s in enumerate(ranked):
            if len(good) >= total:
                break
            if usable(s, day):
                good.append(s)
            elif i < total:
                missed += 1
        holes[day] = missed
        start = 0
        for b, n in sizes.items():
            for rank, s in enumerate(good[start : start + n], start + 1):
                rows.append((day, b, s, rank))
            start += n
    return pd.DataFrame(rows, columns=list(MEMBER_COLS)), holes


def pit_membership(
    values: pd.DataFrame,
    sizes: dict[str, int],
    window: int,
    min_obs: int,
    exclude: str | None,
    *,
    dates: Sequence[str] | None = None,
    final: dict[str, str] | None = None,
    usable: Callable[[str, str], bool] | None = None,
    scope_top: int | None = None,
) -> Membership:
    """Point-in-time membership by trailing median traded value (the old point-in-time universe builder's ranking).

    values: symbol, date (ISO), value: traded value, one row per traded day, dead names included. sizes: bucket -> how many names,
    highest tier first (the backtest's band sizes). window, min_obs: the median's sessions and the fewest present. exclude: a regex of
    symbols that are no company (rights entitlements). dates: the rebalance dates (default: the last Monday-Friday date of each ISO week
    in values, as build used for the index's trading days). final: old symbol -> newest (links.resolve). usable(symbol, date): whether
    a usable price series exists (default: a values row on the date or within 5 calendar days before it, the old usable() on the
    name's own rows). scope_top: rank only names that were in the top scope_top at some month end, as build did (default: everyone)."""
    need_columns(values, ("symbol", "date", "value"), "values")
    _check_iso("values date", pd.unique(values.date))
    if not sizes or any(not isinstance(n, int) or n < 0 for n in sizes.values()):
        raise ValueError(f"sizes must map bucket names to ints >= 0: {sizes}")
    if window < 1:
        raise ValueError(f"window must be >= 1, got {window}")
    if min_obs < 1:
        raise ValueError(f"min_obs must be >= 1, got {min_obs}")
    if scope_top is not None and scope_top < 1:
        raise ValueError(f"scope_top must be >= 1, got {scope_top}")
    panel = value_panel(values, final)
    if dates is None:
        dates = [str(d.date()) for d in rebalance_dates(pd.DatetimeIndex(pd.to_datetime(panel.index, format="%Y-%m-%d")))]
    else:
        dates = list(dates)
        _check_iso("dates", dates)
    if scope_top is not None:
        panel = panel[scope_symbols(panel, scope_top, window, min_obs, exclude)]
    med = trailing_median(panel, dates, window, min_obs)
    if usable is None:
        usable = _recent_rows(values, final, dates, USABLE_GAP_DAYS)
    table, holes = _memberships(med, usable, sizes, exclude)
    return Membership(table, list(sizes), holes)
