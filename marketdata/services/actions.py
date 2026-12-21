"""Corporate actions for the update and the backfill: fetched from the corporateActions sources, merged, and stored with their
first_seen. A per-stock source (Yahoo: one batch of 50 symbols every 15 s) is asked by the update only when no whole-market or site
source answered, and then only for the stocks that are alive (daypass.alive_symbols), so a normal day costs it nothing.
"""

from marketdata.core.models import Action
from marketdata.core.ports import CorporateActions
from marketdata.core.validate import Rejection
from marketdata.errors import NotPublished
from marketdata.services.daypass import alive_symbols
from marketdata.services.history import shift
from marketdata.services.run import Run, StepFailed
from marketdata.storage.duckdb_store import Writer

TAPE_WINDOW = 10  # adjust.tape_actions' default volumeWindow, when config nseFiles.tapeRules doesn't set one
TAPE_PAD = 3  # sessions more than the tape's window, so a split only the tape shows is still found
SHARES = "shares"  # store_actions' group of a day's splits and bonuses


def split_sources(run: Run) -> tuple[list[str], list[str]]:
    """The corporateActions order split into (whole-market and site sources, per-stock sources), each in order."""
    reg = run.sources.registry
    names = [n for n in run.order.get("corporateActions", []) if isinstance(reg[n], CorporateActions)]
    per = [n for n in names if getattr(reg[n], "whole_market", None) is False]
    return [n for n in names if n not in per], per


def fetch_actions(
    run: Run, start: str, end: str, symbols: list[str], *, names: list[str] | None = None, pad_from: str | None = None
) -> tuple[list[list[Action]], list[Rejection]]:
    """The corporateActions sources in order (names: a subset of them), start to end (a whole-market file source from TAPE_PAD + the
    tape's window sessions before pad_from, so a split only the tape shows is found); per-stock sources are given symbols. Returns
    (each source that answered: its actions, in order; rejections). store_actions merges them."""
    window = int((run.cfg["nseFiles"].get("tapeRules") or {}).get("volumeWindow", TAPE_WINDOW))
    batches: list[list[Action]] = []
    rejections: list[Rejection] = []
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
        if got.data is not None:
            batches.append(list(got.data))
    return batches, rejections


def _group(kind: str) -> str:
    """A day's splits and bonuses are one group (SHARES): their product is the day's share-count change."""
    return SHARES if kind in ("split", "bonus") else kind


def store_actions(run: Run, w: Writer, batches: list[list[Action]], first_seen: str | None, *, replace: bool = True) -> int:
    """Merge fetch_actions' batches and upsert them (first_seen given, else each action's ex_date); returns how many were stored. An
    action belongs to a group keyed (instrument, ex_date, dividend or SHARES), its symbol mapped as the writer maps it (an older symbol
    of a renamed stock finds its instrument). A day's splits and bonuses are one group, because sources tell one event differently
    (the NSE site's AHCL 24 Apr 2026 split 5 and bonus 2, NSE files' split 10 from prev_close; a bonus 1:1 the site calls a bonus,
    NSE files a split) and the adjustment multiplies every stored one. The first batch keeps all its groups (it may correct a stored
    one, which it then replaces whole: a stored split or bonus it doesn't give is dropped) when replace; any other adds only groups no
    earlier batch gave and the store doesn't hold, so a backup source never overwrites what the primary stored (Writer.upsert_actions).
    Within a batch the first action of each kind in a group is kept. Actions of symbols no instrument answers to get one issue."""
    unknown = w.unknown({a.symbol for batch in batches for a in batch})
    if unknown:
        run.issue(w, "unknown_symbol", f"actions of {len(unknown)} symbol(s) the store doesn't hold left out: {', '.join(unknown[:10])}")
    skip = set(unknown)
    batches = [[a for a in batch if a.symbol not in skip] for batch in batches]
    every = [a for batch in batches for a in batch]
    if not every:
        return 0
    ids = iter(w.ids([a.symbol for a in every], [a.ex_date for a in every]))
    held = run.store.action_frame(None, min(a.ex_date for a in every), max(a.ex_date for a in every))
    stored: dict[tuple, set[str]] = {}
    for iid, ex, kind in zip(held.instrument_id.astype(int), held.ex_date, held.kind, strict=True):
        stored.setdefault((iid, ex, _group(kind)), set()).add(kind)
    taken: dict[tuple, dict[str, Action]] = {}
    for n, batch in enumerate(batches):
        mine: dict[tuple, dict[str, Action]] = {}
        for a in batch:
            mine.setdefault((next(ids), a.ex_date, _group(a.kind)), {}).setdefault(a.kind, a)
        for key, group in mine.items():
            if key not in taken and ((replace and n == 0) or key not in stored):
                taken[key] = group
    w.drop_actions((key[0], key[1], kind) for key, group in taken.items() for kind in stored.get(key, ()) if kind not in group)
    actions = [a for group in taken.values() for a in group.values()]
    if first_seen is not None:
        w.upsert_actions(actions, first_seen)
        return len(actions)
    for ex in sorted({a.ex_date for a in actions}):
        w.upsert_actions([a for a in actions if a.ex_date == ex], ex)
    return len(actions)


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
    batches, rejections = fetch_actions(run, days[0], days[-1], [], names=bulk, pad_from=since)
    if not batches and per:
        alive = sorted(alive_symbols(run, run.store.instruments("equity"), through, through))
        batches, also = fetch_actions(run, days[0], days[-1], alive, names=per)
        rejections += also
        run.notes.append(f"corporateActions: no whole-market or site source answered; asked {', '.join(per)} for {len(alive)} alive stock(s)")
    stored = 0
    with run.write(through, data=bool(batches)) as w:
        run.log_rejections(w, rejections)
        if batches:
            stored = store_actions(run, w, batches, through)
            w.set_mark("corporateActions", through)
    if not batches:
        raise StepFailed(f"no source gave corporate actions for {days[0]} .. {days[-1]}")
    run.caught.setdefault("corporateActions", []).append(f"{days[0]} .. {days[-1]}: {stored} action(s)")
