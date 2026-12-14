"""The update's reference-data steps: calendar, instruments, the day-only lists (market caps, surveillance) and the TRI."""

import pandas as pd

from marketdata.core.calendar import Calendar
from marketdata.errors import NotPublished
from marketdata.services.run import Run, StepFailed
from marketdata.services.steps import BACKFILL_HINT, day_before, store_instruments


def calendar_step(run: Run, years: list[int] | None = None, *, strict: bool = True) -> None:
    """Holidays and special sessions of the years asked (default: this IST year, and last year too while the store has none of
    it, at most once a day: run mark calendar = the IST date of the last fetch); then the run's calendar is the stored one. A year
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


def instruments_step(run: Run) -> None:
    """The instrument list as of the newest final session, once per session (run mark instruments)."""
    if not run.order.get("instruments") or run.store.mark("instruments") == run.newest:
        return
    got = run.router.fetch("instruments", run.newest)
    if not got.data:
        with run.write(None, data=False) as w:
            run.log_rejections(w, got.rejections)
        raise StepFailed("no source gave the instrument list")
    with run.write(run.newest) as w:
        run.log_rejections(w, got.rejections)
        store_instruments(run, w, got.data, run.newest)
        w.set_mark("instruments", run.newest)
    run.caught.setdefault("instruments", []).append(f"{run.newest}: {len(got.data)} from {got.source}")


def _known(run: Run, frame: pd.DataFrame, what: str, w) -> pd.DataFrame:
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
    """Each config tri index's values after its newest stored one, through end (default the newest final session). Nothing stored
    needs a backfill (or python -m marketdata import-tri), unless start is given."""
    if not run.order.get("totalReturn"):
        return
    end = end or run.newest
    failed = []
    for name in run.cfg["tri"]:
        stored = run.store.tri(name, None, None)
        last = None if stored.empty else str(stored.date.max())
        if last is None and start is None:
            run.behind.append(f"totalReturn {name}: {BACKFILL_HINT}")
            continue
        days = run.calendar.sessions_between(last or day_before(start), end)
        if not days:
            continue
        try:
            got = run.router.fetch("totalReturn", name, days[0], days[-1])
        except NotPublished:
            run.notes.append(f"totalReturn {name}: not published yet; the next run fetches it")
            continue
        data = None if got.data is None else got.data[(got.data.date >= days[0]) & (got.data.date <= days[-1])]
        with run.write(None, data=data is not None and not data.empty) as w:
            run.log_rejections(w, got.rejections)
            if data is not None and not data.empty:
                w.upsert_tri(data)
        if data is None or data.empty:
            if got.data is None:
                failed.append(name)
            else:
                run.notes.append(f"totalReturn {name}: nothing after {last} yet; the next run asks again")
            continue
        run.caught.setdefault("totalReturn", []).append(f"{name} {data.date.min()} .. {data.date.max()}")
    if failed:
        raise StepFailed(f"no source gave the TRI of {', '.join(failed)}")
