"""The update's contracts step (architecture.md §9): the futures and options listed each session and their day bars, from the sources in
config sources.contractMaster.order (the list, port ContractMaster) and sources.contractBars.order (the bars, port DailyBars). The
step runs only when both orders name a source of the run (by default neither has a block): with one alone it asks nothing, writes
nothing and sets no mark, so a session is never stored with its list but without its bars. It runs last in the update.

Sessions: those after run mark contracts through the newest final session, oldest first, one write a session (its list and its
bars, or none). With no mark the step starts where this run's stock pass starts (after prev, the newest stock session stored before
the run), but never after the session before the newest, so switching it on when the stocks are current still collects the newest
session; it marks that start at once, so a first run that fails is caught up from there by the next. A session not published yet
ends the step with a note: the next run asks again. Contract history before the first run is not fetched (a derivatives backfill is
future work).

Each contract's underlying is named as config underlyingAliases maps it (NSE's "NIFTY" -> the stored "NIFTY 50", so no second Nifty
is made); one the store refuses (an underlying it doesn't hold) is an instrument_refused issue and the others are stored. Bars get
check_contracts, the index bars' checks (prices, OHLC order, the day asked), not the stock rules (jump without an action, a minimum
count a day), and keep open_interest. A bars answer with no row for any listed contract fails the step (the session is asked again)
rather than being stored as a session without bars. A failure here fails this step only: the stock and index bars of the day are
already committed.
"""

from dataclasses import replace

import pandas as pd

from marketdata.config import underlying_aliases
from marketdata.core.models import BAR_COLS, CONTRACT_KINDS
from marketdata.core.validate import Rejection
from marketdata.errors import NotPublished
from marketdata.services.history import shift
from marketdata.services.run import Run, StepFailed
from marketdata.services.steps import price_faults, store_instruments

MARK = "contracts"  # the newest session whose contract list and bars are stored, or where collecting started


def check_contracts(rows: pd.DataFrame, day: str, listed: set[str]) -> tuple[pd.DataFrame, list[Rejection]]:
    """Contract bars (BAR_COLS and source) the router doesn't validate. Rows of a symbol not in listed are dropped without a word (a
    whole F&O file holds every contract); the rest are kept when dated day, once each, with prices > 0 and low <= open, close <= high.
    Volume may be null (stored as 0); value and open_interest may be null."""
    df, bad_price, bad_ohlc = price_faults(rows[rows.symbol.isin(listed)])
    bad_day = (df.date != day).to_numpy() | df.duplicated("symbol", keep=False).to_numpy()
    bad = bad_price | bad_ohlc | bad_day
    why = lambda p, q: "price <= 0 or null" if p else "not low <= open, close <= high" if q else f"not one bar dated {day}"
    out = [
        Rejection(s, str(d), "CONTRACT_BAR", f"{src}: {why(p, q)}", "reject")
        for s, d, src, p, q in zip(df.symbol[bad], df.date[bad], df.source[bad], bad_price[bad], bad_ohlc[bad], strict=True)
    ]
    kept = df[~bad].assign(volume=df.volume[~bad].fillna(0).round().astype("int64"))
    return kept[[*BAR_COLS, "source"]], out


def contracts_step(run: Run, prev: str | None) -> None:
    """Each session's contract list and contract bars, as the module text says. No source for a session's list or its bars fails the
    step; the sessions stored before it stay."""
    if not (run.order.get("contractMaster") and run.order.get("contractBars")):
        return
    start = run.store.mark(MARK)
    if start is None:
        before_newest = shift(run.calendar, run.newest, 1)
        start = min(prev, before_newest) if prev else before_newest
        with run.write(None, data=False) as w:
            w.set_mark(MARK, start)
    aliases, done = underlying_aliases(run.cfg), []
    try:
        for day in run.calendar.sessions_between(start, run.newest):
            if not _session(run, day, aliases):
                return
            done.append(day)
    finally:
        if done:
            run.caught.setdefault("contractMaster", []).append(f"{done[0]} .. {done[-1]}" if len(done) > 1 else done[0])


def _session(run: Run, day: str, aliases: dict[str, str]) -> bool:
    """One session's list and bars in one write; False when the session isn't published yet (a note). No list, no bars, or bars of
    none of the listed contracts (the sources name them differently, or one ignores the symbols asked) fail the step before the write,
    and a list the store refuses whole (an underlying no alias maps) fails it inside the write, which rolls back: either way the
    session is asked again by the next run."""
    try:
        got = run.router.fetch("contractMaster", day)
        listed = [replace(i, underlying=aliases.get(i.underlying, i.underlying)) for i in got.data or [] if i.kind in CONTRACT_KINDS]
        bars = run.router.fetch("contractBars", day, sorted(i.symbol for i in listed)) if listed else None
    except NotPublished:
        run.notes.append(f"contractMaster: {day} not published yet; the next run fetches it")
        return False
    rejections = [*got.rejections, *(bars.rejections if bars is not None else [])]
    if bars is None or bars.data is None or bars.data.empty:
        why = f"no source gave the contract {'list' if bars is None else 'bars'} for {day}"
    elif not bars.data.symbol.isin({i.symbol for i in listed}).any():
        why = f"no bars for the listed contracts on {day} from {bars.source} ({len(bars.data)} rows, none of the {len(listed)} listed)"
    else:
        why = None
    if why:
        with run.write(None, data=False) as w:
            run.log_rejections(w, rejections)
        raise StepFailed(why)
    with run.write(day) as w:
        run.log_rejections(w, rejections)
        stored, _ = store_instruments(run, w, listed, day)
        if not stored:  # rolls the write back (its refusal issues stay), so the session stays to fetch
            raise StepFailed(f"the store took none of the {len(listed)} listed contracts on {day} (see the instrument_refused issues)")
        kept, bad = check_contracts(bars.data, day, stored)
        run.log_rejections(w, bad)
        kinds = kept.symbol.map({i.symbol: i.kind for i in listed})
        for kind in CONTRACT_KINDS:
            w.upsert_bars(kept[kinds == kind], kind=kind)
        w.set_mark(MARK, day)
    return True
