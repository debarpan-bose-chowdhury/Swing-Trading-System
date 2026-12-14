"""Corporate actions for the update and the backfill: fetched from the corporateActions sources, merged, and stored with their
first_seen. A per-stock source (Yahoo: one batch of 50 symbols every 15 s) is asked by the update only when no whole-market or site
source answered, and then only for the stocks that are alive (daypass.alive_symbols), so a normal day costs it nothing.
"""

from marketdata.core.models import Action
from marketdata.core.ports import CorporateActions
from marketdata.core.validate import Rejection
from marketdata.errors import NotPublished
from marketdata.services.daypass import alive_symbols
from marketdata.services.run import Run, StepFailed
from marketdata.services.steps import shift
from marketdata.storage.duckdb_store import Writer

TAPE_WINDOW = 10  # adjust.tape_actions' default volumeWindow, when config nseFiles.tapeRules doesn't set one
TAPE_PAD = 3  # sessions more than the tape's window, so a split only the tape shows is still found (Task 10 ruling)


def split_sources(run: Run) -> tuple[list[str], list[str]]:
    """The corporateActions order split into (whole-market and site sources, per-stock sources), each in order."""
    reg = run.sources.registry
    names = [n for n in run.order.get("corporateActions", []) if isinstance(reg[n], CorporateActions)]
    per = [n for n in names if getattr(reg[n], "whole_market", None) is False]
    return [n for n in names if n not in per], per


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
    run) through the newest stored bars; first_seen is that newest session. The whole-market and site sources are asked first; the
    per-stock ones only when none of those answered, and only for the stocks alive at the newest stored session."""
    through = run.store.last_session("bars")
    since = run.store.mark("corporateActions") or prev
    if not run.order.get("corporateActions") or through is None or since is None or since >= through:
        return
    days = run.calendar.sessions_between(since, through)
    if not days:
        return
    bulk, per = split_sources(run)
    actions, rejections, answered = fetch_actions(run, days[0], days[-1], [], names=bulk, pad_from=since)
    if not answered and per:
        alive = sorted(alive_symbols(run, run.store.instruments("equity"), through, through))
        more, also, answered = fetch_actions(run, days[0], days[-1], alive, names=per)
        actions, rejections = actions + more, rejections + also
        run.notes.append(f"corporateActions: no whole-market or site source answered; asked {', '.join(per)} for {len(alive)} alive stock(s)")
    with run.write(through, data=answered > 0) as w:
        run.log_rejections(w, rejections)
        if answered:
            store_actions(run, w, actions, through)
            w.set_mark("corporateActions", through)
    if not answered:
        raise StepFailed(f"no source gave corporate actions for {days[0]} .. {days[-1]}")
    run.caught.setdefault("corporateActions", []).append(f"{days[0]} .. {days[-1]}: {len(actions)} action(s)")
