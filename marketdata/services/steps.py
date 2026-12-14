"""Helpers the update and backfill share: session arithmetic, storing a day's instrument list with its renames, and the index bars
step. Each step decides what to fetch from what the store holds (its newest dated row, the dates it lacks, or a run mark for a step
with no dated rows of its own), so a step that failed is simply done again by the next run.
"""

from datetime import date, timedelta

import numpy as np
import pandas as pd

from marketdata.core.calendar import Calendar
from marketdata.core.links import ISIN_SOURCE
from marketdata.core.models import BAR_COLS, Instrument
from marketdata.core.validate import Rejection
from marketdata.errors import NotPublished
from marketdata.services.run import Run, StepFailed
from marketdata.storage.duckdb_store import Writer

BACKFILL_HINT = "nothing stored: run python -m marketdata backfill"
BENCHMARK = "NIFTY 50"  # its newest bar missing is "behind" (live regime checks read it); another index's lag is a note


def day_before(day: str) -> str:
    return (date.fromisoformat(day) - timedelta(days=1)).isoformat()


def next_session(calendar: Calendar, day: str) -> str:
    """The first trading day after day."""
    d = date.fromisoformat(day) + timedelta(days=1)
    while not calendar.is_trading_day(d):
        d += timedelta(days=1)
    return d.isoformat()


def shift(calendar: Calendar, day: str, sessions: int) -> str:
    """The trading day `sessions` sessions before day (sessions >= 0)."""
    d = date.fromisoformat(day)
    while sessions > 0:
        d -= timedelta(days=1)
        sessions -= calendar.is_trading_day(d)
    return d.isoformat()


# ---------------------------------------------------------------------------------------------------- instruments and links


def store_instruments(run: Run, w: Writer, instruments: list[Instrument], day: str, before: dict[str, str] | None = None) -> tuple[set[str], set[str]]:
    """Upsert the instruments seen on day and link each stock whose ISIN moved to another symbol (source ISIN, as core.links.isin_links
    links a day file's ISIN chain):
    - before (ISIN -> symbol on the session before, from a pass over days) has the ISIN under another symbol: renamed on day, seen on
      two consecutive sessions, so this link replaces every other ISIN link of the pair (Writer.keep_one_link).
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
    stored, refused = set(), set()
    try:
        stored = set(w.upsert_instruments(instruments))
    except ValueError:
        for inst in instruments:  # one at a time, so one refusal doesn't drop the day
            try:
                stored |= set(w.upsert_instruments([inst]))
            except ValueError as exc:
                refused.add(inst.symbol)
                run.issue(w, "instrument_refused", str(exc), symbol=inst.symbol, day=day)
    for links, inferred in ((seen, False), (renamed, True)):
        if links:
            w.add_links(pd.DataFrame(links, columns=["old", "new", "date"]), ISIN_SOURCE, inferred=inferred)
    if seen or renamed or older:
        w.keep_one_link([(o, n) for o, n, _ in seen + renamed + older], ISIN_SOURCE)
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


def check_index(rows: pd.DataFrame, name: str, days: list[str]) -> tuple[pd.DataFrame, list[Rejection]]:
    """Index bars the router doesn't validate: kept rows are dated on one of days, once each, with prices > 0 and low <= open, close
    <= high. Volume may be null (stored as 0: bars.volume is NOT NULL); value and open_interest may be null."""
    df = rows.reset_index(drop=True).copy()
    for col in ("open", "high", "low", "close", "volume", "value", "open_interest", "prev_close"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    o, h, lo, c = (df[k].to_numpy(np.float64) for k in ("open", "high", "low", "close"))
    with np.errstate(invalid="ignore"):
        bad_price = ~((o > 0) & (h > 0) & (lo > 0) & (c > 0))
        bad_ohlc = ~((lo <= np.minimum(o, c)) & (np.maximum(o, c) <= h))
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
    given), every session from start it lacks. One fetch over the sessions wanted and one write per index. An index with nothing stored
    needs a backfill (behind) unless start is given. A session no source gave is an index_missing issue, but the newest final session,
    which may not be out yet: the next run asks again, and for the benchmark that is "behind", for another index a note."""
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
            got = run.router.fetch("indexBars", name, wanted[0], wanted[-1])
        except NotPublished:
            _lag(run, name, f"{wanted[0]} .. {wanted[-1]} not published yet", run.newest in wanted)
            continue
        kept, bad = (None, [])
        if got.data is not None and len(got.data):
            kept, bad = check_index(got.data, name, run.calendar.sessions_between(day_before(wanted[0]), wanted[-1]))
            kept = kept[kept.date.isin(wanted)]
        with run.write(None, data=kept is not None and not kept.empty) as w:
            run.log_rejections(w, [*got.rejections, *bad])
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


def _lag(run: Run, name: str, what: str, newest: bool) -> None:
    """An index's bars not out yet: behind when the newest final session's bar of the benchmark is missing, else a note."""
    line = f"indexBars {name}: {what}; the next run fetches it"
    (run.behind if newest and name == BENCHMARK else run.notes).append(line)
