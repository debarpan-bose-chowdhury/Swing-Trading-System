"""The update's steps other than the stock bars (spec 6.8): calendar, instruments, market caps, index bars, corporate actions,
surveillance lists and TRI, with helpers backfill shares. Each step decides what to fetch from what the store holds (its newest dated
row, or a run mark for a step with no dated rows of its own), so a step that failed is simply done again by the next run.
"""

from datetime import date, timedelta

import numpy as np
import pandas as pd

from marketdata.core.calendar import Calendar
from marketdata.core.links import isin_links
from marketdata.core.models import BAR_COLS, Action, Instrument
from marketdata.core.ports import CorporateActions
from marketdata.core.validate import Rejection
from marketdata.errors import NotPublished
from marketdata.services.run import Run, StepFailed
from marketdata.storage.duckdb_store import Writer

BACKFILL_HINT = "nothing stored: run python -m marketdata backfill"
TAPE_WINDOW = 10  # adjust.tape_actions' default volumeWindow, when config nseFiles.tapeRules doesn't set one
TAPE_PAD = 3  # sessions more than the tape's window, so a split only the tape shows is still found (Task 10 ruling)


def day_before(day: str) -> str:
    return (date.fromisoformat(day) - timedelta(days=1)).isoformat()


def shift(calendar: Calendar, day: str, sessions: int) -> str:
    """The trading day `sessions` sessions before day (sessions >= 0)."""
    d = date.fromisoformat(day)
    while sessions > 0:
        d -= timedelta(days=1)
        sessions -= calendar.is_trading_day(d)
    return d.isoformat()


# ---------------------------------------------------------------------------------------------------- instruments and links


def store_instruments(run: Run, w: Writer, instruments: list[Instrument], day: str) -> set[str]:
    """Upsert instruments seen on day and link every stock whose ISIN the store holds under another symbol (a rename: old -> new on
    day, core.links.isin_links). Instruments the store refuses (ValueError, e.g. another security of a stored issuer under the same
    symbol) are left out with an issue. Returns the symbols stored."""
    if not instruments:
        return set()
    known = run.store.instruments("equity")
    holder = dict(zip(known["isin"], known["symbol"], strict=True))
    seen = [(holder[i.isin], i.symbol, i.isin) for i in instruments if i.kind == "equity" and i.isin and holder.get(i.isin, i.symbol) != i.symbol]
    try:
        stored = set(w.upsert_instruments(instruments))
    except ValueError:
        stored = set()
        for inst in instruments:  # one at a time, so one refusal doesn't drop the day
            try:
                stored |= set(w.upsert_instruments([inst]))
            except ValueError as exc:
                run.issue(w, "instrument_refused", str(exc), symbol=inst.symbol, day=day)
    if seen:
        rows = [(old, day_before(day), isin) for old, _, isin in seen] + [(new, day, isin) for _, new, isin in seen]
        links = isin_links(pd.DataFrame(rows, columns=["symbol", "date", "isin"]))
        if not links.empty:
            w.add_links(links[["old", "new", "date", "source"]])
    return stored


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


def newest_bar(run: Run, instrument_id: int) -> str | None:
    rows = run.store.bars([instrument_id], None, None)
    return None if rows.empty else str(rows.date.max())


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
    """Each index's sessions after its newest stored bar, through end (default the newest final session); one write per index. An
    index with nothing stored needs a backfill (behind) unless start is given (backfill: fetch from start). A session no source gave
    is an index_missing issue, but the newest final session, which may not be out yet (a note; the next run asks again)."""
    order = run.order.get("indexBars")
    if not names or not order:
        return
    end = end or run.newest
    ids = ensure_indices(run, names)
    failed = []
    for name in names:
        last = newest_bar(run, ids[name])
        if last is None and start is None:
            run.behind.append(f"indexBars {name}: {BACKFILL_HINT}")
            continue
        days = run.calendar.sessions_between(last or day_before(start), end)
        if not days:
            continue
        try:
            got = run.router.fetch("indexBars", name, days[0], days[-1])
        except NotPublished:
            run.notes.append(f"indexBars {name}: {days[0]} .. {days[-1]} not published yet; the next run fetches it")
            continue
        kept, bad = check_index(got.data, name, days) if got.data is not None and len(got.data) else (None, [])
        with run.write(None, data=kept is not None and not kept.empty) as w:
            run.log_rejections(w, [*got.rejections, *bad])
            if kept is None or kept.empty:
                failed.append(name)
                continue
            w.upsert_bars(kept, kind="index")
            for d in days:
                if d not in set(kept.date) and d != run.newest:
                    run.issue(w, "index_missing", f"{name}: no source gave {d}", symbol=name, day=d)
        got_days = sorted(set(kept.date))
        run.caught.setdefault("indexBars", []).append(f"{name} {got_days[0]}" + (f" .. {got_days[-1]}" if len(got_days) > 1 else ""))
        if run.newest in days and run.newest not in set(kept.date):
            run.notes.append(f"indexBars {name}: {run.newest} not out yet; the next run fetches it")
    if failed:
        raise StepFailed(f"no source gave index bars for {', '.join(failed)}")


# ---------------------------------------------------------------------------------------------------- corporate actions


def fetch_actions(
    run: Run, start: str, end: str, symbols: list[str], *, names: list[str] | None = None, pad_from: str | None = None, replace: bool = True
) -> tuple[list[Action], list[Rejection], int]:
    """The corporateActions sources in order (names: a subset of them), start to end (a whole-market file source from TAPE_PAD + the
    tape's window sessions before pad_from, so a split only the tape shows is found); per-stock sources are given symbols. The first
    source that answers keeps all its actions (it may correct a stored one) when replace; any other adds only actions no earlier
    source gave and the store doesn't hold (keyed symbol, ex_date, kind). Returns (actions, rejections, sources that answered)."""
    window = int((run.cfg["nseFiles"].get("tapeRules") or {}).get("volumeWindow", TAPE_WINDOW))
    stored = {(a.symbol, a.ex_date, a.kind) for a in run.store.actions(None, start, end)}
    taken: dict[tuple, Action] = {}
    rejections: list[Rejection] = []
    answered = 0
    for name in run.order.get("corporateActions", []):
        if names is not None and name not in names:
            continue
        source = run.sources.registry[name]
        if not isinstance(source, CorporateActions):
            continue
        whole = getattr(source, "whole_market", None)
        first = shift(run.calendar, pad_from, window + TAPE_PAD) if whole and pad_from else start
        try:
            got = run.router_for({"corporateActions": [name]}).fetch("corporateActions", min(first, start), end, symbols if whole is False else None)
        except NotPublished:
            continue
        rejections += got.rejections
        if got.data is None:
            continue
        for a in got.data:
            key = (a.symbol, a.ex_date, a.kind)
            if key not in taken and ((replace and answered == 0) or key not in stored):
                taken[key] = a
        answered += 1
    return list(taken.values()), rejections, answered


def store_actions(run: Run, w: Writer, actions: list[Action], first_seen: str | None) -> None:
    """Upsert actions of stored stocks (first_seen given, else each action's ex_date); others get one issue."""
    known = set(run.store.instruments("equity").symbol)
    unknown = sorted({a.symbol for a in actions if a.symbol not in known})
    if unknown:
        run.issue(w, "unknown_symbol", f"actions of {len(unknown)} symbol(s) the store doesn't hold left out: {', '.join(unknown[:10])}")
    actions = [a for a in actions if a.symbol in known]
    if first_seen is not None:
        w.upsert_actions(actions, first_seen)
        return
    for ex in sorted({a.ex_date for a in actions}):
        w.upsert_actions([a for a in actions if a.ex_date == ex], ex)


def actions_step(run: Run, prev: str | None) -> None:
    """Actions for the sessions after the newest checked one (run mark corporateActions, else the newest stored bars before this
    run) through the newest stored bars; first_seen is that newest session."""
    through = run.store.last_session("bars")
    since = run.store.mark("corporateActions") or prev
    if not run.order.get("corporateActions") or through is None or since is None or since >= through:
        return
    days = run.calendar.sessions_between(since, through)
    if not days:
        return
    symbols = sorted(run.store.instruments("equity").symbol)
    actions, rejections, answered = fetch_actions(run, days[0], days[-1], symbols, pad_from=since)
    with run.write(through, data=answered > 0) as w:
        run.log_rejections(w, rejections)
        if answered:
            store_actions(run, w, actions, through)
            w.set_mark("corporateActions", through)
    if not answered:
        raise StepFailed(f"no source gave corporate actions for {days[0]} .. {days[-1]}")
    run.caught.setdefault("corporateActions", []).append(f"{days[0]} .. {days[-1]}: {len(actions)} action(s)")
