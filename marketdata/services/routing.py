"""Routing and failover: each data set's sources are asked in the configured order, each for what is still missing.

A source is skipped when it lacks the data set's port (checked with isinstance against the Protocol), when its breaker is open or it
raised Paused earlier in the run, or when its history_start is after the date asked. Any other SourceError moves on to the next
source and is returned as a "source_failed" warning. One Router serves one run.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, NamedTuple

import pandas as pd

from marketdata.core.calendar import Calendar
from marketdata.core.models import BAR_COLS, Action
from marketdata.core.ports import CorporateActions, DailyBars, Holidays, IndexBars, Instruments, MarketCaps, Surveillance, TotalReturn
from marketdata.core.validate import DAY_SYMBOL, Rejection, check_bars, check_day, too_many_rejects
from marketdata.errors import NotPublished, Paused, SourceError
from marketdata.services.ratelimit import Breaker

ROW_COLS = (*BAR_COLS, "source")


@dataclass(frozen=True)
class Port:
    """How fetch() asks for a data set: the Protocol a source must satisfy, its method, and the newest date a call needs (from the
    call's arguments) for the history_start check."""

    protocol: type
    method: str
    newest: Callable[[tuple], str]


DATASETS = {
    "dailyBars": Port(DailyBars, "history", lambda a: a[2]),  # (symbol, start, end); a day for every stock is fetch_day_bars
    "indexBars": Port(IndexBars, "index_bars", lambda a: a[2]),  # (name, start, end)
    "corporateActions": Port(CorporateActions, "actions", lambda a: a[1]),  # (start, end, symbols)
    "instruments": Port(Instruments, "instruments", lambda a: a[0]),  # (as_of,)
    "marketCaps": Port(MarketCaps, "caps", lambda a: a[0]),  # (day,)
    "holidays": Port(Holidays, "holidays", lambda a: f"{a[0]}-12-31"),  # (year,)
    "surveillance": Port(Surveillance, "lists", lambda a: a[0]),  # (day,)
    "totalReturn": Port(TotalReturn, "tri", lambda a: a[2]),  # (name, start, end)
}


class DayBars(NamedTuple):
    """fetch_day_bars' answer: rows (ROW_COLS) taken, every rejection and source failure, and symbol -> source used."""

    rows: pd.DataFrame
    rejections: list[Rejection]
    used: dict[str, str]


class Fetched(NamedTuple):
    """fetch's answer: the first source's data (None when no source answered), its name, and the failures (and, for dailyBars,
    the validation rejections) met on the way."""

    data: Any
    source: str | None
    rejections: list[Rejection]


def _named(source: str, rejections: list[Rejection]) -> list[Rejection]:
    """The Rejection type has no source field, so the source is named at the start of the detail."""
    return [replace(r, detail=f"{source}: {r.detail}") for r in rejections]


def _failed(source: str, error: SourceError, symbol: str, day: str) -> Rejection:
    return Rejection(symbol, day, "source_failed", f"{source}: {error.reason}", "warn")


class Router:
    """Asks sources in order(dataset) and fails over. registry: source name -> provider; order: data set -> source names, from config
    sources.<dataset>.order; quality: config's quality block (validate's rules); breakers: source name -> its Breaker (the providers'
    HttpClient records into it; the router only reads it)."""

    def __init__(
        self,
        registry: dict[str, object],
        order: dict[str, list[str]],
        *,
        quality: dict,
        breakers: dict[str, Breaker] | None = None,
        calendar: Calendar | None = None,
    ):
        unknown = sorted({name for names in order.values() for name in names} - set(registry))
        if unknown:
            raise ValueError(f"order names sources not in the registry: {', '.join(unknown)}")
        self.registry = registry
        self.order = order
        self.quality = quality
        self.breakers = breakers or {}
        self.calendar = calendar
        self._paused: set[str] = set()

    def _sources(self, dataset: str, protocol: type, newest: str) -> list[tuple[str, Any]]:
        """The sources to ask, in order: those with the port, not paused, and whose history reaches `newest`."""
        out = []
        for name in self.order.get(dataset, []):
            source = self.registry[name]
            if not isinstance(source, protocol) or self._is_paused(name) or source.limits.history_start > newest:
                continue
            out.append((name, source))
        return out

    def _is_paused(self, name: str) -> bool:
        breaker = self.breakers.get(name)
        return name in self._paused or (breaker is not None and breaker.open)

    def _call(self, name: str, call: Callable[[], Any], failures: list, symbol: str, day: str) -> tuple[Any, SourceError | None]:
        """(answer, None) or (None, the SourceError), which is added to failures; Paused also pauses the source for the run."""
        try:
            return call(), None
        except SourceError as error:
            if isinstance(error, Paused):
                self._paused.add(name)
            failures.append(_failed(name, error, symbol, day))
            return None, error

    def fetch_day_bars(self, day: str, symbols: Sequence[str], previous: pd.DataFrame | None = None, actions: Sequence[Action] = ()) -> DayBars:
        """One session's bars for symbols. A whole-market source is asked once for the whole file (judged by check_day before any of it
        is taken); a per-stock source once per symbol still missing. Each answer goes through check_bars (previous and actions as
        check_bars takes them); rejected rows are not taken and their symbols are asked of the next source. A symbol no source gives
        gets a "missing_all_sources" rejection and no row. Raises NotPublished when no row was taken and every source failure was
        NotPublished."""
        missing = list(dict.fromkeys(symbols))
        taken: list[pd.DataFrame] = []
        rejections: list[Rejection] = []
        failures: list[Rejection] = []
        errors: list[SourceError] = []
        used: dict[str, str] = {}
        for name, source in self._sources("dailyBars", DailyBars, day):
            if not missing:
                break
            wanted = set(missing)
            if source.whole_market:
                answers = [self._call(name, lambda s=source: s.bars(day, None), failures, DAY_SYMBOL, day)]
            else:
                answers = []
                for symbol in missing:
                    if self._is_paused(name):
                        break
                    answers.append(self._call(name, lambda s=source, x=symbol: s.bars(day, [x]), failures, symbol, day))
            errors += [error for _, error in answers if error is not None]
            batch = [frame for frame, _ in answers if frame is not None]
            if not batch:
                continue
            kept, found = check_bars(pd.concat(batch, ignore_index=True), previous, actions, self.quality, self.calendar)
            short = check_day(kept, self.quality) if source.whole_market else []
            rejections += _named(name, short + [r for r in found if r.symbol in wanted])
            if short:
                continue
            kept = kept[kept.symbol.isin(wanted) & (kept.date == day)]
            taken.append(kept.assign(source=name))
            used.update(dict.fromkeys(kept.symbol, name))
            missing = [s for s in missing if s not in used]
        if not used and errors and all(isinstance(e, NotPublished) for e in errors):
            raise NotPublished("router", f"{day}: not published by any source")
        rejections += failures
        rejections += [Rejection(s, day, "missing_all_sources", "no source in order gave a row", "reject") for s in missing]
        rows = pd.concat(taken, ignore_index=True) if taken else pd.DataFrame(columns=list(ROW_COLS))
        return DayBars(rows[list(ROW_COLS)], rejections, used)

    def fetch(self, dataset: str, *args) -> Fetched:
        """Any data set's port method (see DATASETS for the arguments), asked in order until a source answers without a SourceError.
        dailyBars here is one symbol's history: validated, rolled back (next source) when too_many_rejects, rows tagged with source.
        Raises NotPublished when every source asked raised it."""
        if dataset not in DATASETS:
            raise ValueError(f"unknown dataset {dataset!r}; one of {sorted(DATASETS)}")
        port = DATASETS[dataset]
        failures: list[Rejection] = []
        errors: list[SourceError] = []
        for name, source in self._sources(dataset, port.protocol, port.newest(args)):
            data, error = self._call(name, lambda s=source: getattr(s, port.method)(*args), failures, DAY_SYMBOL, port.newest(args))
            if error is not None:
                errors.append(error)
                continue
            if dataset == "dailyBars":
                kept, found = check_bars(data, None, (), self.quality, self.calendar)
                failures += _named(name, found)
                if too_many_rejects(sum(r.severity == "reject" for r in found), len(data), self.quality):
                    continue
                data = kept.assign(source=name)[list(ROW_COLS)]
            return Fetched(data, name, failures)
        if errors and all(isinstance(e, NotPublished) for e in errors):
            raise NotPublished("router", f"{dataset}: not published by any source")
        return Fetched(None, None, failures)
