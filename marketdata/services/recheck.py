"""Recheck the stored corporate actions (python -m marketdata recheck-actions): the rules of services.actions, applied to a store filled
before they existed. It plans the changes and writes them only when told to.

- Each split only the prices showed (source tape) goes through decide(): dropped when it is a crash or nothing confirms it, stored as a
  demerger when it was one. The news is asked only about shares that traded LIQUID_INR on the day.
- NSE's list is read again: a split or bonus it names replaces what a lower source stored for the day, and a demerger the store never
  kept is added, measured from the stored bars.
- One event stored under two dates (twins), and Yahoo's split factors near 1, are dropped.
- A guess the news said nothing about while a source could not be asked is kept as it is and listed as unchecked: dropping it on no
  answer would turn a real split into a fall. Run the recheck again once the news answers. (One dated twice is still dropped as a twin.)

An action the portfolio has already recorded is not changed there: run the portfolio's verify and reconcile after it.
"""

import logging
from collections.abc import Callable, Mapping
from datetime import date, datetime
from typing import NamedTuple

import pandas as pd

from marketdata.config import CalendarRef, orders
from marketdata.core.adjust import TAPE_SOURCE
from marketdata.core.calendar import Calendar
from marketdata.core.models import OWNER_SOURCE, Action
from marketdata.core.ports import CorporateActions
from marketdata.services.actions import LIQUID_INR, NEAR_DAYS, _group, _instruments, _size, _value, decide, measured, twins
from marketdata.services.backfill import chunks
from marketdata.services.owner import check_day, check_shown, check_size, wrong_entries
from marketdata.services.run import CallLog, next_run_id
from marketdata.services.update import open_store, sources_for
from marketdata.storage.duckdb_store import Store
from news.api import Claim, Verdict, verify

log = logging.getLogger("marketdata.recheck")


class Plan(NamedTuple):
    """drops: (instrument_id, ex_date, kind); adds: actions; lines: one a change, for the owner to read; unchecked: one a guess kept
    because the news could not be asked about it."""

    drops: list[tuple[int, str, str]]
    adds: list[Action]
    lines: list[str]
    unchecked: list[str]


def plan(store: Store, listed: list[Action], order: list[str], ask: Callable[[Claim], Verdict]) -> Plan:
    """What to change (see the module docstring). listed: the splits, bonuses and demergers NSE lists; order: the corporateActions sources, best first."""
    drops, adds, lines, gone = [], [], [], set()  # gone: drops as a set
    unchecked: dict[tuple[int, str, str], str] = {}
    names = _instruments(store)
    symbol = {iid: s for s, (iid, _) in names.items()}
    rows = store.action_frame(None, None, None)
    rows = rows[rows.instrument_id.isin(symbol)]
    held = {(int(r.instrument_id), r.ex_date, r.kind): (float(r.amount if r.kind == "dividend" else r.ratio), r.source) for r in rows.itertuples(index=False)}
    events: dict[int, list[str]] = {}  # the days of the splits, bonuses and demergers a source lists
    for iid, day, kind in held:
        if kind != "dividend" and held[iid, day, kind][1] != TAPE_SOURCE:
            events.setdefault(iid, []).append(day)

    def drop(key: tuple[int, str, str], why: str) -> None:
        drops.append(key)
        gone.add(key)
        lines.append(f"drop  {symbol[key[0]]} {key[1]} {key[2]} {held[key][0]:g} ({held[key][1]}): {why}")

    def add(a: Action, why: str) -> None:
        adds.append(a)
        lines.append(f"add   {a.symbol} {a.ex_date} {a.kind} {a.ratio:g} ({why})")

    rank = {OWNER_SOURCE: -1} | {name: i for i, name in enumerate(order)}
    for a in listed:
        iid = names.get(a.symbol, (None, None))[0]
        if iid is None or (iid, a.ex_date, a.kind) in held and held[iid, a.ex_date, a.kind][1] in (a.source, OWNER_SOURCE):
            continue
        on_day = [k for k in ("split", "bonus", "demerger") if (iid, a.ex_date, k) in held and _group(k) == _group(a.kind)]
        if any(rank.get(held[iid, a.ex_date, k][1], len(order)) < rank.get(a.source, len(order)) for k in on_day):
            continue  # a better source's
        if (ratio := a.ratio or measured(store, iid, a.ex_date)) is None:
            continue
        for k in on_day:
            if held[iid, a.ex_date, k][1] != a.source and (iid, a.ex_date, k) not in gone:
                drop((iid, a.ex_date, k), f"{a.source} lists the day's {a.kind}")
        add(Action(a.symbol, a.ex_date, a.kind, ratio, None, a.source), a.source)
        events.setdefault(iid, []).append(a.ex_date)

    for key, (size, source) in held.items():
        if key in gone:
            continue
        iid, day, kind = key
        if source == "yahoo" and kind == "split" and 0.95 <= size <= 1.05:
            drop(key, "a factor this near 1 is no split")
        if source != TAPE_SOURCE:
            continue
        if any(abs((date.fromisoformat(d) - date.fromisoformat(day)).days) <= NEAR_DAYS for d in events.get(iid, ())):
            drop(key, "the prices of an action a source lists")
            continue
        a = Action(symbol[iid], day, kind, size, None, source)
        verdict = ask(Claim(a.symbol, names[a.symbol][1], day, size)) if _value(store, iid, day) >= LIQUID_INR else None
        if verdict is not None and verdict.kind is None and verdict.failed:
            unchecked[key] = f"keep  {a.symbol} {day} {kind} {size:g} ({source}): {verdict.line()}"
            continue
        new, why = decide(a, verdict)
        if new is a:
            continue
        drop(key, why)
        if new and (ratio := measured(store, iid, day)):
            add(Action(a.symbol, day, "demerger", ratio, None, new.source), why)
    groups: dict[tuple, dict[str, tuple[float, str]]] = {}
    for key, value in held.items():
        if key not in gone:
            groups.setdefault((key[0], key[1], _group(key[2])), {})[key[2]] = value
    for a in adds:
        groups.setdefault((names[a.symbol][0], a.ex_date, _group(a.kind)), {})[a.kind] = (a.ratio, a.source)
    ranks = {key: min(rank.get(source, len(order)) for _, source in group.values()) for key, group in groups.items()}
    for lose, stay in twins(store, {key: _size(group) for key, group in groups.items()}, ranks):
        why = f"the same event is dated {stay[1]}"
        for kind in groups[lose]:
            if (lose[0], lose[1], kind) in held and (lose[0], lose[1], kind) not in gone:
                drop((lose[0], lose[1], kind), why)
        for a in [a for a in adds if (names[a.symbol][0], a.ex_date, _group(a.kind)) == lose]:
            adds.remove(a)
            lines.remove(next(x for x in lines if x.startswith(f"add   {a.symbol} {a.ex_date} {a.kind} ")))
    return Plan(drops, adds, lines, [line for key, line in unchecked.items() if key not in gone])


def run_recheck(cfg: dict, env: Mapping[str, str], now: datetime, *, apply: bool, sources: object = None,
                ask: Callable[[Claim], Verdict] = verify) -> Plan:  # fmt: skip
    """Plan the changes and, with apply, write them in one transaction. sources and ask are for tests."""
    store = open_store(cfg, env)
    try:
        with store.hold():
            calendar = CalendarRef(Calendar(store.calendar()))
            built, close = sources_for(cfg, env, sources, calendar, now, CallLog())
            order, listed = orders(cfg).get("corporateActions", []), []
            try:
                last = store.last_session("bars")
                site = built.registry.get("nse_site")
                for start, end in chunks(cfg["historyStart"], last) if last and isinstance(site, CorporateActions) else []:
                    listed += [a for a in site.actions(start, end, None) if a.kind != "dividend"]
            finally:
                if close:
                    built.close()
            found = plan(store, listed, order, ask)
            if apply and (found.drops or found.adds):
                with store.write(None, next_run_id(store), kind="maintenance") as w:
                    w.drop_actions(found.drops)
                    for a in found.adds:
                        w.upsert_actions([a], a.ex_date)
            return found
    finally:
        store.close()


def add_action(cfg: dict, env: Mapping[str, str], symbol: str, day: str, kind: str, size: float | None, *,
               confirmed: bool = False) -> Action:  # fmt: skip
    """Store an action the owner knows of (source owner: no source replaces it). size: a split's or bonus's ratio, a dividend's amount, a
    demerger's price ratio (None: measured from the bars). A stored split or bonus of the day goes, and so
    does an earlier owner entry of the stock that these rules refuse (stored before there were any). ValueError, and nothing written, when
    it can't be stored: a day or a size that can't be right (services.owner) would rewrite the price history unchallenged, and so would a
    split, bonus or demerger the stored prices don't show, unless confirmed."""
    store = open_store(cfg, env)
    try:
        with store.hold():
            iid, closes = check_day(store, symbol, day)
            if kind == "demerger" and size is None and (size := measured(store, iid, day)) is None:
                raise ValueError(f"{symbol} {day}: the stored prices show no fall to measure the demerger from; give its ratio")
            if size is None:
                raise ValueError(f"a {kind} needs its size")
            a = Action(symbol, day, kind, *((None, size) if kind == "dividend" else (size, None)), OWNER_SOURCE)
            check_size(a, closes)
            if not confirmed:
                check_shown(store, a, closes)
            rows: pd.DataFrame = store.action_frame([iid], day, day)
            wrong = [e for e in wrong_entries(store, [iid]) if (e.day, e.kind) != (day, kind)]
            with store.write(None, next_run_id(store), kind="maintenance") as w:
                if w.ids([symbol], [day]) != [iid]:  # two companies under one symbol whose listing days the store doesn't know
                    raise ValueError(f"{symbol} {day}: the store can't tell which of the stocks named {symbol} this is")
                if kind != "dividend":
                    w.drop_actions((iid, day, k) for k in rows.kind if k != "dividend")
                w.drop_actions((iid, e.day, e.kind) for e in wrong)
                w.upsert_actions([a], day)
            for e in wrong:
                log.warning("dropped the owner's earlier entry %s", e.text)
            return a
    finally:
        store.close()
