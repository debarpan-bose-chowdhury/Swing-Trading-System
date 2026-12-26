"""Helpers the update and backfill share: session arithmetic, storing a day's instrument list with its renames, and the index bars
step. Each step decides what to fetch from what the store holds (its newest dated row, the dates it lacks, or a run mark for a step
with no dated rows of its own), so a step that failed is simply done again by the next run.
"""

import numpy as np
import pandas as pd

from marketdata.core.links import ISIN_SOURCE, NSE_SOURCE
from marketdata.core.models import BAR_COLS, Instrument, day_before
from marketdata.core.validate import Rejection
from marketdata.errors import NotPublished
from marketdata.services.history import BENCHMARK, next_session
from marketdata.services.run import Run, StepFailed
from marketdata.storage.duckdb_store import Writer

BACKFILL_HINT = "nothing stored: run python -m marketdata backfill"


# ---------------------------------------------------------------------------------------------------- instruments and links


def store_instruments(run: Run, w: Writer, instruments: list[Instrument], day: str, before: dict[str, str] | None = None) -> tuple[set[str], set[str]]:
    """Upsert the instruments seen on day and link each stock whose ISIN moved to another symbol (source ISIN: the same ISIN under a
    different symbol later):
    - before (ISIN -> symbol on the session before day, never an earlier one, from a pass over days) has the ISIN under another symbol: renamed on day, seen on
      two consecutive sessions, so this link replaces every other ISIN link of the pair (Writer.keep_one_link) and the symbol-change
      file's link of the pair (Writer.drop_links; dated otherwise, it would be kept as the later exact link).
    - else the store holds the ISIN under another symbol. When the store knew that instrument after day (a bar dated after it, or, with
      no bar yet, first seen after it: a backfill filling an earlier span), day's symbol is an older one: linked old -> stored from the
      next session. Else the stock was renamed on day, or earlier (a pass starting after the rename). Both dates are inferred: the
      pair keeps its latest inferred link until a pass sees the rename across two sessions.
    Instruments the store refuses (ValueError, e.g. another security of a stored issuer under the same symbol) are left out with an
    issue. Returns (the symbols stored, the symbols refused)."""
    if not instruments:
        return set(), set()
    known = run.store.instruments("equity").dropna(subset=["isin"])
    holder = dict(zip(known["isin"], known["symbol"], strict=True))
    ids = dict(zip(known["isin"], known["instrument_id"], strict=True))
    before = before or {}
    moved = [
        (i.isin, i.symbol)
        for i in instruments
        if i.kind == "equity" and i.isin and (before.get(i.isin, i.symbol) != i.symbol or holder.get(i.isin, i.symbol) != i.symbol)
    ]
    later = run.store.known_after([int(ids[isin]) for isin, _ in moved if isin in ids], day) if moved else set()
    seen, renamed, older = [], [], []
    for isin, symbol in moved:
        if before.get(isin, symbol) != symbol:
            seen.append((before[isin], symbol, day))
        elif int(ids[isin]) in later:
            older.append((symbol, holder[isin], next_session(run.calendar, day)))
        else:
            renamed.append((holder[isin], symbol, day))
    if older:  # before the upsert, so the older symbol is known as one and doesn't rename the instrument back
        w.add_links(pd.DataFrame(older, columns=["old", "new", "date"]), ISIN_SOURCE, inferred=True)
    stored, refusals = upsert_apart(w, instruments, run.refused_before)
    run.refused_before = set(refusals)
    for inst, reason in refusals.items():
        run.issue(w, "instrument_refused", reason, symbol=inst.symbol, day=day)
    refused = {inst.symbol for inst in refusals}
    for links, inferred in ((seen, False), (renamed, True)):
        if links:
            w.add_links(pd.DataFrame(links, columns=["old", "new", "date"]), ISIN_SOURCE, inferred=inferred)
    if seen or renamed or older:
        w.keep_one_link([(o, n) for o, n, _ in seen + renamed + older], ISIN_SOURCE)
    if seen:
        w.drop_links([(o, n) for o, n, _ in seen], NSE_SOURCE)
    return stored, refused


def upsert_apart(w: Writer, instruments: list[Instrument], suspects: set[Instrument]) -> tuple[set[str], dict[Instrument, str]]:
    """Upsert instruments so that one the store refuses (ValueError) doesn't drop the others: the ones not refused last time (suspects:
    the previous call's refusals) go in one upsert, halved until each refusal stands alone, then each suspect on its own. Every
    upsert rebuilds the store's symbol index, so a day pass that went one at a time after a refusal spent minutes a session. A
    suspect accepted now comes after the rest, so a contract on it (an underlying refused last time) waits for the next call.
    Returns (the symbols stored, each instrument refused -> the reason)."""
    stored: set[str] = set()
    refused: dict[Instrument, str] = {}

    def halves(batch: list[Instrument]) -> None:
        if not batch:
            return
        try:
            stored.update(w.upsert_instruments(batch))
        except ValueError as exc:
            if len(batch) == 1:
                refused[batch[0]] = str(exc)
                return
            halves(batch[: len(batch) // 2])
            halves(batch[len(batch) // 2 :])

    halves([i for i in instruments if i not in suspects])
    for inst in instruments:
        if inst in suspects:
            halves([inst])
    return stored, refused


def ensure_indices(run: Run, names: list[str]) -> dict[str, int]:
    """Index name -> instrument_id, storing an index instrument for each name the store lacks."""
    have = run.store.instruments("index")
    missing = [n for n in names if n not in set(have.symbol)]
    if missing:
        with run.write(None, data=False) as w:
            w.upsert_instruments([Instrument(symbol=n, kind="index", segment="CM") for n in missing])
        have = run.store.instruments("index")
    ids = dict(zip(have.symbol, have.instrument_id, strict=True))
    return {n: int(ids[n]) for n in names}


# ---------------------------------------------------------------------------------------------------- index bars


def price_faults(rows: pd.DataFrame) -> tuple[pd.DataFrame, np.ndarray, np.ndarray]:
    """rows (index reset, the bar columns numeric) and, row by row, whether a price is <= 0 or null and whether the bar breaks low <=
    open, close <= high: the checks every bar gets, without the stock rules (check_index, contracts.check_contracts)."""
    df = rows.reset_index(drop=True).copy()
    for col in ("open", "high", "low", "close", "volume", "value", "open_interest", "prev_close"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    o, h, lo, c = (df[k].to_numpy(np.float64) for k in ("open", "high", "low", "close"))
    with np.errstate(invalid="ignore"):
        bad_price = ~((o > 0) & (h > 0) & (lo > 0) & (c > 0))
        bad_ohlc = ~((lo <= np.minimum(o, c)) & (np.maximum(o, c) <= h))
    return df, bad_price, bad_ohlc


def check_index(rows: pd.DataFrame, name: str, days: list[str]) -> tuple[pd.DataFrame, list[Rejection]]:
    """Index bars the router doesn't validate: kept rows are dated on one of days, once each, with prices > 0 and low <= open, close
    <= high. Volume may be null (stored as 0: bars.volume is NOT NULL); value and open_interest may be null."""
    df, bad_price, bad_ohlc = price_faults(rows)
    bad_day = ~df.date.isin(days).to_numpy() | df.duplicated("date", keep=False).to_numpy()
    bad = bad_price | bad_ohlc | bad_day
    out = [
        Rejection(name, str(d), "INDEX_BAR", "price <= 0 or null" if p else "not low <= open, close <= high" if q else "date not asked or repeated", "reject")
        for d, p, q in zip(df.date[bad], bad_price[bad], bad_ohlc[bad], strict=True)
    ]
    kept = df[~bad].assign(symbol=name, volume=df.volume[~bad].fillna(0).round().astype("int64"))
    return kept[[*BAR_COLS, "source"]], out


def index_step(run: Run, names: list[str], start: str | None = None, end: str | None = None) -> None:
    """Each index's sessions through end (default the newest final session): after its newest stored bar, or, from a backfill (start
    given), every session from start it lacks. One fetch over the sessions wanted, the sessions one source lacks asked of the next
    (_index_bars), and one write per index. An index with nothing stored needs a backfill (behind) unless start is given. A session no
    source gave is an index_missing issue, but the newest final session, which may not be out yet: the next run asks again, and for the
    benchmark that is "behind", for another index a note."""
    order = run.order.get("indexBars")
    if not names or not order:
        return
    end = end or run.newest
    ids = ensure_indices(run, names)
    failed = []
    for name in names:
        if start is None:
            last = run.store.newest_bar(ids[name])
            if last is None:
                run.behind.append(f"indexBars {name}: {BACKFILL_HINT}")
                continue
            wanted = run.calendar.sessions_between(last, end)
        else:
            have = run.store.bar_dates(start, end, [ids[name]])
            wanted = [d for d in run.calendar.sessions_between(day_before(start), end) if d not in have]
        if not wanted:
            continue
        try:
            kept, rejections = _index_bars(run, name, wanted)
        except NotPublished:
            _lag(run, name, f"{wanted[0]} .. {wanted[-1]} not published yet", run.newest in wanted)
            continue
        with run.write(None, data=kept is not None and not kept.empty) as w:
            run.log_rejections(w, rejections)
            if (kept is None or kept.empty) and wanted == [run.newest]:
                _lag(run, name, f"{run.newest} not out yet", True)  # only the newest wanted: a lag, not a failure
                continue
            if kept is None or kept.empty:
                failed.append(name)
                continue
            w.upsert_bars(kept, kind="index")
            for d in wanted:
                if d not in set(kept.date) and d != run.newest:
                    run.issue(w, "index_missing", f"{name}: no source gave {d}", symbol=name, day=d)
        got_days = sorted(set(kept.date))
        run.caught.setdefault("indexBars", []).append(f"{name} {got_days[0]}" + (f" .. {got_days[-1]}" if len(got_days) > 1 else ""))
        if run.newest in wanted and run.newest not in set(kept.date):
            _lag(run, name, f"{run.newest} not out yet", True)
    if failed:
        raise StepFailed(f"no source gave index bars for {', '.join(failed)}")


def _index_bars(run: Run, name: str, wanted: list[str]) -> tuple[pd.DataFrame | None, list[Rejection]]:
    """(wanted's checked bars, None when no source gave any row; the rejections). The first source to answer may lack some sessions, or
    give a bad bar for one: the sources after it in the order are asked for the span of those. Not for the newest session, which may
    not be out yet: the next run asks for it. NotPublished only when the first ask raises it."""
    order, router, missing = run.order["indexBars"], run.router, wanted
    frames, rejections = [], []
    while missing:
        try:
            got = router.fetch("indexBars", name, missing[0], missing[-1])
        except NotPublished:
            if not frames:
                raise
            break
        rejections += got.rejections
        if got.data is None or not len(got.data):
            break  # every source left was asked
        kept, bad = check_index(got.data, name, run.calendar.sessions_between(day_before(missing[0]), missing[-1]))
        rejections += bad
        frames.append(kept[kept.date.isin(missing)])
        missing = [d for d in missing if d not in set(kept.date) and d != run.newest]
        later = order[order.index(got.source) + 1 :]
        if not later:
            break
        router = run.router_for({"indexBars": later})
    full = [f for f in frames if not f.empty]
    return (pd.concat(full, ignore_index=True) if full else frames[0] if frames else None), rejections


def _lag(run: Run, name: str, what: str, newest: bool) -> None:
    """An index's bars not out yet: behind when the newest final session's bar of the benchmark is missing, else a note."""
    line = f"indexBars {name}: {what}; the next run fetches it"
    (run.behind if newest and name == BENCHMARK else run.notes).append(line)
