"""Corporate actions for the update and the backfill: fetched from the corporateActions sources, merged, and stored with their
first_seen. A per-stock source (Yahoo: one batch of 50 symbols every 15 s) is asked by the update only when no whole-market or site
source answered, and then only for the stocks that are alive (daypass.alive_symbols), so a normal day costs it nothing.
"""

from typing import NamedTuple

from marketdata.config import orders
from marketdata.core.adjust import clash_text, first_per_kind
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


class Batch(NamedTuple):
    """One corporateActions source's answer: its name in the order and its actions."""

    source: str
    actions: list[Action]


def split_sources(run: Run) -> tuple[list[str], list[str]]:
    """The corporateActions order split into (whole-market and site sources, per-stock sources), each in order."""
    reg = run.sources.registry
    names = [n for n in run.order.get("corporateActions", []) if isinstance(reg[n], CorporateActions)]
    per = [n for n in names if getattr(reg[n], "whole_market", None) is False]
    return [n for n in names if n not in per], per


def fetch_actions(
    run: Run, start: str, end: str, symbols: list[str], *, names: list[str] | None = None, pad_from: str | None = None
) -> tuple[list[Batch], list[Rejection]]:
    """The corporateActions sources in order (names: a subset of them), start to end (a whole-market file source from TAPE_PAD + the
    tape's window sessions before pad_from, so a split only the tape shows is found); per-stock sources are given symbols. Returns
    (each source that answered: its Batch, in order; rejections). store_actions merges them."""
    window = int((run.cfg["nseFiles"].get("tapeRules") or {}).get("volumeWindow", TAPE_WINDOW))
    batches: list[Batch] = []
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
            batches.append(Batch(name, list(got.data)))
    return batches, rejections


def _group(kind: str) -> str:
    """A day's splits and bonuses are one group (SHARES): their product is the day's share-count change."""
    return SHARES if kind in ("split", "bonus") else kind


def store_actions(run: Run, w: Writer, batches: list[Batch], first_seen: str | None, *, replace: bool = True) -> int:
    """Merge fetch_actions' batches and upsert them (first_seen given, else each action's ex_date); returns how many were stored. An
    action belongs to a group keyed (instrument, ex_date, dividend or SHARES), its symbol mapped as the writer maps it (an older symbol
    of a renamed stock finds its instrument). A day's splits and bonuses are one group, because sources tell one event differently
    (the NSE site's AHCL 24 Apr 2026 split 5 and bonus 2, NSE files' split 10 from prev_close; a bonus 1:1 the site calls a bonus,
    NSE files a split) and the adjustment multiplies every stored one.

    The batches come in the corporateActions order, and the first that gives a group takes it. A group the store lacks is added. A
    stored group is replaced whole (a stored split or bonus the new group lacks is dropped, and named in the run's notes) only when
    replace and the batch's source ranks at or above the stored group's best source in the configured order (an action's source ranks
    as the source whose action_sources name it; a source not in the order ranks last); otherwise it stays, so a backup source
    answering while the primary is down never overwrites what the primary stored (Writer.upsert_actions). A replaced group's new
    members take its earliest stored first_seen. Within a batch the first action of each kind on a stock-day is kept
    (core.adjust.first_per_kind, as verify reads it), and a later one with another ratio or amount is an action_conflict issue.
    Actions of symbols no instrument answers to get one issue."""
    order = orders(run.cfg).get("corporateActions", [])  # as configured: a source left out of this run still keeps its rank
    rank = {name: i for i, name in enumerate(order)}
    for name, i in list(rank.items()):  # a source's actions may carry other names (NSE files: nse_prev_close, tape)
        for alias in getattr(run.sources.registry.get(name), "action_sources", ()):
            rank.setdefault(alias, i)
    unknown = w.unknown({a.symbol for batch in batches for a in batch.actions})
    if unknown:
        run.issue(w, "unknown_symbol", f"actions of {len(unknown)} symbol(s) the store doesn't hold left out: {', '.join(unknown[:10])}")
    skip = set(unknown)
    batches = [Batch(b.source, [a for a in b.actions if a.symbol not in skip]) for b in batches]
    for i, batch in enumerate(batches):
        kept, clashes = first_per_kind(batch.actions)
        for one, other in clashes:
            run.issue(w, "action_conflict", f"{batch.source} gave two of one kind: {clash_text(one, other)}", symbol=one.symbol, day=one.ex_date,
                      source=batch.source)  # fmt: skip
        batches[i] = Batch(batch.source, kept)
    every = [a for batch in batches for a in batch.actions]
    if not every:
        return 0
    ids = iter(w.ids([a.symbol for a in every], [a.ex_date for a in every]))
    held = run.store.action_frame(None, min(a.ex_date for a in every), max(a.ex_date for a in every), with_seen=True)
    stored: dict[tuple, dict[str, tuple[float, str]]] = {}
    best: dict[tuple, int] = {}
    seen: dict[tuple, str] = {}
    for r in held.itertuples(index=False):
        key = (int(r.instrument_id), r.ex_date, _group(r.kind))
        stored.setdefault(key, {})[r.kind] = (r.amount if r.kind == "dividend" else r.ratio, r.source)
        best[key] = min(best.get(key, len(order)), rank.get(r.source, len(order)))
        seen[key] = min(seen.get(key, r.first_seen), r.first_seen)
    taken: dict[tuple, dict[str, Action]] = {}
    by: dict[tuple, str] = {}
    for batch in batches:
        mine: dict[tuple, dict[str, Action]] = {}
        for a in batch.actions:
            mine.setdefault((next(ids), a.ex_date, _group(a.kind)), {}).setdefault(a.kind, a)
        mine_rank = rank.get(batch.source, len(order))
        for key, group in mine.items():
            if key not in taken and (key not in stored or (replace and mine_rank <= best[key])):
                taken[key], by[key] = group, batch.source
    drops = [(key, kind) for key, group in taken.items() for kind in stored.get(key, {}) if kind not in group]
    if w.drop_actions((key[0], key[1], kind) for key, kind in drops):
        for key, kind in drops:
            size, old = stored[key][kind]
            symbol = next(iter(taken[key].values())).symbol
            run.notes.append(f"corporateActions: dropped {symbol} {key[1]} {kind} {size:g} from {old} ({by[key]} gave the day's splits and bonuses)")
    for key, group in taken.items():  # a kept kind whose ratio the replacing source changes is noted too
        for kind, a in group.items():
            if kind in stored.get(key, {}) and a.ratio is not None and abs(a.ratio - stored[key][kind][0]) > 1e-9:
                size, old = stored[key][kind]
                run.notes.append(f"corporateActions: replaced {a.symbol} {key[1]} {kind} {size:g} from {old} with {a.ratio:g} from {by[key]}")
    # A replaced group's members are one event: the new ones take the group's earliest first_seen, so no as-of read sees half of it.
    on: dict[str, list[Action]] = {}
    for key, group in taken.items():
        for a in group.values():
            day = first_seen or a.ex_date
            on.setdefault(min(day, seen[key]) if key in seen else day, []).append(a)
    for day in sorted(on):
        w.upsert_actions(on[day], day)
    return sum(len(group) for group in taken.values())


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
