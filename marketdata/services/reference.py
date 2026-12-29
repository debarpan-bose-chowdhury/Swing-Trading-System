"""The update's reference-data steps: calendar, instruments, the day-only lists (market caps, surveillance) and the TRI."""

import pandas as pd

from marketdata.core.calendar import SPECIAL_SESSIONS, Calendar
from marketdata.core.models import day_before
from marketdata.errors import NotPublished
from marketdata.services.history import shift
from marketdata.services.run import Run, StepFailed
from marketdata.services.steps import BACKFILL_HINT, store_instruments
from marketdata.storage.duckdb_store import Writer


def calendar_step(run: Run, years: list[int] | None = None, *, strict: bool = True) -> None:
    """Holidays and special sessions of the years asked (default: this IST year, and last year too while the store has none of
    it, at most once a day: run mark calendar = the IST date of the last fetch); in December next year's too, a note while NSE has not
    listed them, so January's first run has its holidays. Then the run's calendar is the stored one. A year
    no source gives fails the step when strict, else it is a note (backfill: the holiday master may not reach back to 2007)."""
    if run.order.get("holidays") and (years is not None or run.store.mark("calendar") != run.today()):
        this = int(run.today()[:4])
        stored = run.store.calendar()
        wanted = years or ([this] if any(d.startswith(f"{this - 1}-") for d in stored) else [this - 1, this])
        days, missing = {}, []
        for year in wanted:
            got = run.router.fetch("holidays", year)
            if got.data is None:
                missing.append(str(year))
            else:
                days.update(got.data)
        if years is None and run.today()[5:7] == "12":
            try:
                ahead = run.router.fetch("holidays", this + 1).data or {}
            except NotPublished:
                ahead = {}
            days.update(ahead)
            if not ahead and not any(d.startswith(f"{this + 1}-") for d in stored):
                run.notes.append(f"holidays: no source lists {this + 1} yet; asked again tomorrow")
        if days:
            with run.write(None) as w:
                w.set_calendar(days)
                if not missing:
                    w.set_mark("calendar", run.today())
            run.calendar.current = Calendar(run.store.calendar())
        if missing and strict:
            raise StepFailed(f"no source gave the holidays of {', '.join(missing)}")
        if missing:
            run.notes.append(f"holidays: no source gave {', '.join(missing)}; weekdays count as sessions there")
    run.calendar.current = Calendar(run.store.calendar())


def special_sessions_step(run: Run, start: str, end: str) -> None:
    """Add SPECIAL_SESSIONS from start to end to the calendar. Only a backfill does this, as it then fetches their prices: added by the
    update, a past session with no bars would be a hole in the history and stop every reader until a backfill ran."""
    days = {d: "special" for d in SPECIAL_SESSIONS if start <= d <= end and not run.calendar.is_special_day(d)}
    if days:
        with run.write(None) as w:
            w.set_calendar(days)
        run.calendar.current = Calendar(run.store.calendar())


HOLIDAY_LISTS_FROM = 2011  # the first year NSE's holiday master lists; before it a weekday holiday is told from the files


def inferred_holidays_step(run: Run, through: str | None = None) -> None:
    """Holidays of the years before HOLIDAY_LISTS_FROM, which no source lists, told from the files: a weekday no day file had any
    stock bar for while the next session had (issue day_missing) and no index file had a bar for either. Stored as holidays, so later
    runs don't ask for it or count it as a hole. A year with a calendar day from a source is left alone (a special session is no list:
    special_sessions_step stores those itself), and a year from HOLIDAY_LISTS_FROM on never gets one this way: its holiday list may only
    have failed to download this run. through: only the days up to it (the index pass calls this after each year it has stored)."""
    missing = run.store.issues(None, kinds=["day_missing"])
    sourced = {d for d, status in run.store.calendar().items() if status != "special"}
    listed = {d[:4] for d in sourced - set(missing.date)}  # a year this step filled in part goes on being filled
    candidates = {d for d in missing.date if int(d[:4]) < HOLIDAY_LISTS_FROM and d[:4] not in listed and d <= (through or d)}
    if not candidates:
        return
    indices = [int(i) for i in run.store.instruments("index").instrument_id]
    traded = run.store.bar_dates(min(candidates), max(candidates), indices) if indices else set()
    days = dict.fromkeys(sorted(candidates - traded), "holiday")
    if not days:
        return
    with run.write(None, data=False) as w:
        w.set_calendar(days)
    run.calendar.current = Calendar(run.store.calendar())
    years = sorted({d[:4] for d in days})
    run.notes.append(f"holidays: {len(days)} inferred from the day files for {', '.join(years)} (no source lists them)")


def instruments_step(run: Run) -> None:
    """The instrument list as of the newest final session, once per session (run mark instruments; the day pass sets it when it
    stores that session's list). It waits while a whole-market day pass hasn't stored the sessions before the newest: stored first,
    today's list would date a rename inside the gap on today, and the pass would then see the old symbol as the newer one.

    A run whose newest session is before the newest final one (a backfill --to a past day) asks only the sources that serve a past
    day's list (whole_market: the day files); a today-only list (EQUITY_L, the scrip master) is stored only as of the newest final
    session, never on a past date, where it would rename stored stocks before their time."""
    if not run.order.get("instruments") or run.store.mark("instruments") == run.newest:
        return
    reg = run.sources.registry
    stored = run.store.last_session("bars")
    whole = any(getattr(reg[n], "whole_market", False) for n in run.order.get("dailyBars", []))
    if whole and stored is not None and stored < shift(run.calendar, run.newest, 1):
        run.notes.append(f"instruments: the {run.newest} list waits until the stock bars are caught up (stored through {stored})")
        return
    router = run.router
    if run.newest < run.calendar.last_final_session(run.now, run.cfg["session"]["finalAfterIST"]).isoformat():
        past = [n for n in run.order["instruments"] if getattr(reg[n], "whole_market", False)]
        if not past:
            run.notes.append(f"instruments: no source serves the {run.newest} list (today's list is stored only as of the newest session)")
            return
        router = run.router_for({"instruments": past})
    got = router.fetch("instruments", run.newest)
    if not got.data:
        with run.write(None, data=False) as w:
            run.log_rejections(w, got.rejections)
        raise StepFailed("no source gave the instrument list")
    with run.write(run.newest) as w:
        run.log_rejections(w, got.rejections)
        store_instruments(run, w, got.data, run.newest)
        w.set_mark("instruments", run.newest)
    run.caught.setdefault("instruments", []).append(f"{run.newest}: {len(got.data)} from {got.source}")


def _known(run: Run, frame: pd.DataFrame, what: str, w: Writer) -> pd.DataFrame:
    """frame's rows of stored stocks; the others get one issue."""
    known = set(run.store.instruments("equity").symbol)
    unknown = sorted(set(frame.symbol) - known)
    if unknown:
        run.issue(w, "unknown_symbol", f"{what}: {len(unknown)} symbol(s) the store doesn't hold left out: {', '.join(unknown[:10])}", day=run.newest)
    return frame[frame.symbol.isin(known)]


def day_only_step(run: Run, dataset: str, stored_as: str) -> None:
    """A list NSE serves for the newest session only (marketCaps, surveillance): fetch that session's; each session missed since the
    newest stored one is an issues row of kind gap (the last known list stays in use) and a line in the run's gaps."""
    if not run.order.get(dataset):
        return
    last = run.store.last_session(stored_as)
    if last is not None and last >= run.newest:
        return
    missed = run.calendar.sessions_between(last, run.newest)[:-1] if last is not None else []
    try:
        got = run.router.fetch(dataset, run.newest)
    except NotPublished:
        run.notes.append(f"{dataset}: the {run.newest} list is not out yet; the next run fetches it")
        return
    if got.data is None or got.data.empty:
        with run.write(None, data=False) as w:
            run.log_rejections(w, got.rejections)
        raise StepFailed(f"no source gave the {dataset} list for {run.newest}")
    with run.write(run.newest) as w:
        run.log_rejections(w, got.rejections)
        rows = _known(run, got.data.assign(source=got.source), dataset, w)
        (w.upsert_caps if dataset == "marketCaps" else w.upsert_surveillance)(rows)
        for day in missed:
            detail = f"{dataset}: the list for {day} can't be recovered (NSE serves the newest only); the last known list stays in use"
            run.issue(w, "gap", detail, day=day, source=got.source)
            run.gaps.append(f"{dataset} {day}")
    run.caught.setdefault(dataset, []).append(run.newest)


def tri_step(run: Run, start: str | None = None, end: str | None = None) -> None:
    """Each config tri index's values through end (default the newest final session): after its newest stored one, or, from a
    backfill (start given), every session from start it lacks. Nothing stored needs a backfill (or python -m marketdata import-tri),
    unless start is given."""
    if not run.order.get("totalReturn"):
        return
    end = end or run.newest
    failed = []
    for name in run.cfg["tri"]:
        if start is None:
            stored = run.store.tri(name, None, None)
            last = None if stored.empty else str(stored.date.max())
            if last is None:
                run.behind.append(f"totalReturn {name}: {BACKFILL_HINT}")
                continue
            wanted = run.calendar.sessions_between(last, end)
        else:
            have = set(run.store.tri(name, start, end).date)
            wanted = [d for d in run.calendar.sessions_between(day_before(start), end) if d not in have]
        if not wanted:
            continue
        try:
            got = run.router.fetch("totalReturn", name, wanted[0], wanted[-1])
        except NotPublished:
            run.notes.append(f"totalReturn {name}: not published yet; the next run fetches it")
            continue
        data = None if got.data is None else got.data[got.data.date.isin(wanted)]
        with run.write(None, data=data is not None and not data.empty) as w:
            run.log_rejections(w, got.rejections)
            if data is not None and not data.empty:
                w.upsert_tri(data)
        if data is None or data.empty:
            if got.data is None:
                failed.append(name)
            else:
                run.notes.append(f"totalReturn {name}: nothing for {wanted[0]} .. {wanted[-1]} yet; the next run asks again")
            continue
        run.caught.setdefault("totalReturn", []).append(f"{name} {data.date.min()} .. {data.date.max()}")
    if failed:
        raise StepFailed(f"no source gave the TRI of {', '.join(failed)}")
