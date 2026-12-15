"""The update's contracts step (spec 6.11): the futures and options listed each session and their day bars, from the sources in
config sources.contractMaster.order (the list, port ContractMaster) and sources.contractBars.order (the bars, port DailyBars). Both
orders are empty by default: the step then asks nothing and writes nothing.

Sessions: those after run mark contracts through the newest final session, oldest first, one write a session (its list and its
bars, or none). With no mark the step starts where this run's stock pass starts (after prev, the newest stock session stored before
the run; else the session before the newest) and marks that start at once, so a first run that fails is caught up from there by the
next. A session not published yet ends the step with a note: the next run asks again. Contract history before the first run is not
fetched (a derivatives backfill is future work).

Each contract's underlying is named as config underlyingAliases maps it (NSE's "NIFTY" -> the stored "NIFTY 50", so no second Nifty
is made); one the store refuses (an underlying it doesn't hold) is an instrument_refused issue and the others are stored. Bars get
check_contracts, the index bars' checks (prices, OHLC order, the day asked), not the stock rules (jump without an action, a minimum
count a day), and keep open_interest. A failure here fails this step only: the stock and index bars of the day are already committed.
"""

from dataclasses import replace

import pandas as pd

from marketdata.config import underlying_aliases
from marketdata.core.models import BAR_COLS
from marketdata.core.validate import Rejection
from marketdata.errors import NotPublished
from marketdata.services.history import shift
from marketdata.services.run import Run, StepFailed
from marketdata.services.steps import price_faults, store_instruments

MARK = "contracts"  # the newest session whose contract list (and bars) is stored, or where collecting started
CONTRACT_KINDS = ("future", "option")


def check_contracts(rows: pd.DataFrame, day: str, listed: set[str]) -> tuple[pd.DataFrame, list[Rejection]]:
    """Contract bars (BAR_COLS and source) the router doesn't validate. Rows of a symbol not in listed are dropped without a word (a
    whole F&O file holds every contract); the rest are kept when dated day, once each, with prices > 0 and low <= open, close <= high.
    Volume may be null (stored as 0); value and open_interest may be null."""
    df, bad_price, bad_ohlc = price_faults(rows[rows.symbol.isin(listed)])
    bad_day = (df.date != day).to_numpy() | df.duplicated("symbol", keep=False).to_numpy()
    bad = bad_price | bad_ohlc | bad_day
    why = lambda p, q: "price <= 0 or null" if p else "not low <= open, close <= high" if q else f"not one bar dated {day}"  # noqa: E731
    out = [
        Rejection(s, str(d), "CONTRACT_BAR", f"{src}: {why(p, q)}", "reject")
        for s, d, src, p, q in zip(df.symbol[bad], df.date[bad], df.source[bad], bad_price[bad], bad_ohlc[bad], strict=True)
    ]
    kept = df[~bad].assign(volume=df.volume[~bad].fillna(0).round().astype("int64"))
    return kept[[*BAR_COLS, "source"]], out


def contracts_step(run: Run, prev: str | None) -> None:
    """Each session's contract list and contract bars, as the module text says. No source for a session's list (or, with a
    contractBars order, its bars) fails the step; the sessions stored before it stay."""
    if not run.order.get("contractMaster"):
        return
    start = run.store.mark(MARK)
    if start is None:
        start = prev or shift(run.calendar, run.newest, 1)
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
    """One session's list and bars in one write; False when the session isn't published yet (a note)."""
    try:
        got = run.router.fetch("contractMaster", day)
        listed = [replace(i, underlying=aliases.get(i.underlying, i.underlying)) for i in got.data or [] if i.kind in CONTRACT_KINDS]
        bars = run.router.fetch("contractBars", day, sorted(i.symbol for i in listed)) if listed and run.order.get("contractBars") else None
    except NotPublished:
        run.notes.append(f"contractMaster: {day} not published yet; the next run fetches it")
        return False
    if not listed or (bars is not None and (bars.data is None or bars.data.empty)):
        with run.write(None, data=False) as w:
            run.log_rejections(w, [*got.rejections, *(bars.rejections if bars is not None else [])])
        raise StepFailed(f"no source gave the contract {'list' if not listed else 'bars'} for {day}")
    with run.write(day) as w:
        run.log_rejections(w, [*got.rejections, *(bars.rejections if bars is not None else [])])
        stored, _ = store_instruments(run, w, listed, day)
        if bars is not None:
            kept, bad = check_contracts(bars.data, day, stored)
            run.log_rejections(w, bad)
            kinds = kept.symbol.map({i.symbol: i.kind for i in listed})
            for kind in CONTRACT_KINDS:
                w.upsert_bars(kept[kinds == kind], kind=kind)
        w.set_mark(MARK, day)
    return True
