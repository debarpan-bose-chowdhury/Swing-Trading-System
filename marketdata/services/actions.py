"""Corporate actions for the update and the backfill: fetched from the corporateActions sources, merged, and stored with their
first_seen. A per-stock source (Yahoo: one batch of 50 symbols every 15 s) is asked by the update only when no whole-market or site
source answered, and then only for the stocks that are alive (daypass.alive_symbols), so a normal day costs it nothing.

A split only the price series shows (source tape) is a guess: a 33% crash looks like a 1.5 split, and booking it hides the loss. vet()
keeps one only when a source lists it, the news confirms it, or it is large (SURE) and nobody calls it a crash; explain_moves() asks
the news about a large move on the day it happens, so a demerger is booked before a stop reads it as a crash.
"""

import dataclasses
import math
from collections.abc import Iterable, Mapping
from datetime import date, timedelta
from typing import NamedTuple

from marketdata.config import orders
from marketdata.core.adjust import NICE_RATIOS, TAPE_RULES, TAPE_SOURCE, clash_text, first_per_kind
from marketdata.core.models import Action
from marketdata.core.ports import CorporateActions
from marketdata.core.validate import Rejection
from marketdata.errors import NotPublished
from marketdata.services.daypass import alive_symbols
from marketdata.services.history import shift
from marketdata.services.run import Run, StepFailed
from marketdata.storage.duckdb_store import Store, Writer
from news.api import Claim, Verdict

TAPE_WINDOW = 10  # adjust.tape_actions' default volumeWindow, when config nseFiles.tapeRules doesn't set one
TAPE_PAD = 3  # sessions more than the tape's window, so a split only the tape shows is still found
SHARES = "shares"  # store_actions' group of a day's splits and bonuses
# A guess this large that nobody calls a crash stays a split. Crashes this large happen (Satyam 4.5, 2009) but none on record had a usual
# split's factor and volume too; the store's guesses of this size, 2007 to 2026, are nearly all fund unit splits, which NSE's list lacks.
SURE = 2.5
NEAR_DAYS = 5  # calendar days a listed action may lie from the price break it explains
TWIN_DAYS = 15  # calendar days between two sources' dates of one event; a company's own equal dividends come a quarter apart
LIQUID_INR = 1e7  # a day's traded value from which a move is asked about when there are thousands (backfill, recheck)
MIN_DEMERGER = 1.03  # a price fall below this on the ex-date is the day's own move: the scheme took no value out
NEWS_SOURCE, OWNER_SOURCE = "news", "owner"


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
    rank = {OWNER_SOURCE: -1} | {name: i for i, name in enumerate(order)}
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
    pad = TWIN_DAYS
    held = run.store.action_frame(None, _off(min(a.ex_date for a in every), -pad), _off(max(a.ex_date for a in every), pad), with_seen=True)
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
            iid = next(ids)
            if a.kind == "demerger" and a.ratio is None:
                if (ratio := measured(run.store, iid, a.ex_date)) is None:
                    text = f"{a.source} lists a demerger, but the price did not fall on the day"
                    run.issue(w, "demerger_unmeasured", text, symbol=a.symbol, day=a.ex_date, source=a.source)
                    continue
                a = dataclasses.replace(a, ratio=ratio)  # noqa: PLW2901 - the measured action takes the listed one's place
            mine.setdefault((iid, a.ex_date, _group(a.kind)), {}).setdefault(a.kind, a)
        mine_rank = rank.get(batch.source, len(order))
        for key, group in mine.items():
            if key not in taken and (key not in stored or (replace and mine_rank <= best[key])):
                taken[key], by[key] = group, batch.source
    given = {key: _size({k: (a.ratio or a.amount, a.source) for k, a in group.items()}) for key, group in taken.items()}
    sizes = {key: _size(group) for key, group in stored.items()} | given
    ranks = {key: rank.get(by[key], len(order)) for key in taken} | dict.fromkeys(stored, -2)  # what is stored stays: the portfolio has it by its date
    for key, other in twins(run.store, sizes, ranks):
        if key in taken:
            a = next(iter(taken.pop(key).values()))
            run.notes.append(f"corporateActions: {a.symbol} {key[1]} {a.kind} from {by[key]} left out: the same event is dated {other[1]}")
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


def _off(day: str, days: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def _size(group: Mapping[str, tuple[float, str]]) -> float:
    """A group's size: the product of a day's split and bonus ratios, or the dividend's or demerger's own figure."""
    return math.prod(size for size, _ in group.values())


def twins(store: Store, sizes: Mapping[tuple, float], ranks: Mapping[tuple, int]) -> list[tuple[tuple, tuple]]:
    """(group to leave out, group that stays) for each pair of groups that are one event two sources date differently. keys:
    (instrument_id, ex_date, group). Two equal splits, or two equal dividends, within NEAR_DAYS are one. Up to TWIN_DAYS, splits are
    one when the share did not trade between the dates (NSE's list gives the official date, the price check the next traded one), and
    dividends when two sources gave them (their ranks differ). The better
    (lower) rank stays, then the earlier date."""
    out, gone = [], set()
    by: dict[tuple, list[str]] = {}
    for iid, day, group in sizes:
        if group in (SHARES, "dividend"):
            by.setdefault((iid, group), []).append(day)
    for (iid, group), days in by.items():
        days.sort()
        for i, one in enumerate(days):
            for two in days[i + 1 :]:
                a, b = (iid, one, group), (iid, two, group)
                if two > _off(one, TWIN_DAYS):
                    break
                if a in gone or b in gone or abs(sizes[a] / sizes[b] - 1) > 0.03:
                    continue
                if two > _off(one, NEAR_DAYS) and (store.bar_dates(one, _off(two, -1), [iid]) if group == SHARES else ranks[a] == ranks[b]):
                    continue
                lose, stay = (b, a) if ranks[a] <= ranks[b] else (a, b)
                gone.add(lose)
                out.append((lose, stay))
    return out


def measured(store: Store, iid: int, day: str) -> float | None:
    """A demerger's ratio: the last close before day over day's open, which NSE sets in a price-discovery session without the business
    that left. Where the fall came only after the open (no such session: ADANIENT 2015-06-03), over the close. None when the price
    fell by less than MIN_DEMERGER, or a bar is missing."""
    bars = store.bars([iid], _off(day, -30), day)
    if len(bars) < 2 or bars.date.iloc[-1] != day:
        return None
    before, now = float(bars.close.iloc[-2]), bars.iloc[-1]
    after = float(now.close) if now.close < 0.7 * now.open else float(now.open)
    ratio = before / after if after > 0 else 0.0
    return round(ratio, 6) if ratio >= MIN_DEMERGER else None


def decide(a: Action, verdict: Verdict | None) -> tuple[Action | None, str]:
    """(the action to store in place of a tape split, or None to leave it out; why). verdict None: the news was not asked. Unconfirmed,
    a split of SURE or more stays only when nobody calls the move a crash (or, for a consolidation, a rally): one paper is enough."""
    said = verdict.line() if verdict else "news: not asked (thinly traded)"
    if verdict and verdict.confirmed:
        if verdict.kind == "demerger":
            return Action(a.symbol, a.ex_date, "demerger", None, None, NEWS_SOURCE), said
        return (a if verdict.kind in ("split", "bonus") else None), said
    called = verdict is not None and verdict.kind in ("crash", "rally")
    return (a if max(a.ratio, 1 / a.ratio) >= SURE and not called else None), said


def vet(run: Run, batches: list[Batch], *, least_value: float = 0.0) -> tuple[list[Batch], list[tuple[Action, str]]]:
    """batches with each tape split checked (see the module docstring), and (split, what became of it) for the issues list. One within
    NEAR_DAYS of an action a source lists, or the store holds from one, is that action seen in the prices, and is left out. least_value:
    ask the news only about shares that traded that much on the day."""
    guesses = [a for b in batches for a in b.actions if a.source == TAPE_SOURCE]
    if not guesses:
        return batches, []
    days = [a.ex_date for a in guesses]
    listed: dict[str, list[str]] = {}
    for a in [*(a for b in batches for a in b.actions), *run.store.actions(None, _off(min(days), -NEAR_DAYS), _off(max(days), NEAR_DAYS))]:
        if a.kind != "dividend" and a.source != TAPE_SOURCE:
            listed.setdefault(a.symbol, []).append(a.ex_date)
    ids = _instruments(run.store)
    out, told = [], []
    for batch in batches:
        kept = []
        for a in batch.actions:
            if a.source != TAPE_SOURCE:
                kept.append(a)
            elif not any(abs((date.fromisoformat(d) - date.fromisoformat(a.ex_date)).days) <= NEAR_DAYS for d in listed.get(a.symbol, ())):
                iid, name = ids.get(a.symbol, (None, None))
                ask = not least_value or (iid is not None and _value(run.store, iid, a.ex_date) >= least_value)
                new, why = decide(a, run.news(Claim(a.symbol, name, a.ex_date, a.ratio)) if ask else None)
                kept += [new] if new else []
                done = "stored" if new is a else "stored as a demerger" if new else "left out"
                told.append((a, f"split {a.ratio:g} seen in the prices only, {done}: {why}"))
        out.append(Batch(batch.source, kept))
    return out, told


def _instruments(store: Store) -> dict[str, tuple[int, str | None]]:
    """symbol -> (instrument_id, company name or None) of the stocks."""
    stocks = store.instruments("equity")
    return {s: (int(i), n if isinstance(n, str) else None) for s, i, n in zip(stocks.symbol, stocks.instrument_id, stocks.name, strict=True)}


def _value(store: Store, iid: int, day: str) -> float:
    bars = store.bars([iid], day, day)
    return float(bars.value.iloc[0]) if len(bars) and bars.value.notna().iloc[0] else 0.0


def explain_moves(run: Run, since: str, through: str, batches: list[Batch]) -> list[Action]:
    """The demergers, splits and bonuses the news confirms behind the large moves (TAPE_RULES minMove) of liquid shares after since,
    through through, that no batch and no stored action explains; every move asked about is a note, crashes included."""
    bars = run.store.bars(None, since, through).sort_values(["instrument_id", "date"])
    before = bars.groupby("instrument_id").close.shift(1)
    k = before / bars.close
    limit = 1 / (1 - TAPE_RULES["minMove"])
    big = bars.assign(before=before, k=k)[((k > limit) | (k < 1 / limit)) & (bars.value >= LIQUID_INR)]
    if big.empty:
        return []
    known = {(a.symbol, a.ex_date) for a in [*(a for b in batches for a in b.actions), *run.store.actions(None, since, through)] if a.kind != "dividend"}
    names, out = _instruments(run.store), []
    for r in big.itertuples(index=False):
        if (r.symbol, r.date) in known:
            continue
        verdict = run.news(Claim(r.symbol, names.get(r.symbol, (None, None))[1], r.date, float(r.k)))
        run.notes.append(f"large move: {r.symbol} {r.date} close x{1 / r.k:.2f}; {verdict.line()}")
        if verdict.confirmed and verdict.kind == "demerger":
            out.append(Action(r.symbol, r.date, "demerger", None, None, NEWS_SOURCE))
        elif verdict.confirmed and verdict.kind in ("split", "bonus"):
            opened = r.before / r.open if r.open > 0 else r.k  # the open is nearer the bare ratio than the close
            nice = min((x for n in NICE_RATIOS for x in (n, 1 / n)), key=lambda n: abs(opened / n - 1))
            if abs(opened / nice - 1) <= TAPE_RULES["niceTolerance"]:
                out.append(Action(r.symbol, r.date, verdict.kind, nice, None, NEWS_SOURCE))
    return out


def log_vetted(run: Run, w: Writer, told: Iterable[tuple[Action, str]]) -> None:
    """One issue for each split vet() judged, and a note for each it left out."""
    for a, text in told:
        run.issue(w, "split_checked", text, symbol=a.symbol, day=a.ex_date, source=TAPE_SOURCE)
        if "left out" in text:
            run.notes.append(f"corporateActions: {a.symbol} {a.ex_date} {text}; if it is a real split, python -m marketdata add-action")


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
    batches, told = vet(run, batches)
    if batches and (found := explain_moves(run, since, through, batches)):
        batches.append(Batch(NEWS_SOURCE, found))
    stored = 0
    with run.write(through, data=bool(batches)) as w:
        run.log_rejections(w, rejections)
        log_vetted(run, w, told)
        if batches:
            stored = store_actions(run, w, batches, through)
            w.set_mark("corporateActions", through)
    if not batches:
        raise StepFailed(f"no source gave corporate actions for {days[0]} .. {days[-1]}")
    run.caught.setdefault("corporateActions", []).append(f"{days[0]} .. {days[-1]}: {stored} action(s)")
