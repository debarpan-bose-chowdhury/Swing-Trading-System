"""Routing and failover: each data set's sources are asked in the configured order, each for what is still missing.

A source is skipped when it lacks the data set's port (checked with isinstance against the Protocol), when its breaker is open or it
raised Paused earlier in the run, or when its history_start is after the date asked. Any other SourceError moves on to the next
source and is returned as a "source_failed" warning; NoData (the source has nothing for that day) as a "source_no_data" warning, an
empty answer rather than a failure. Every source call goes through retry (NotPublished, NoData and Paused are not retried).
One Router serves one run.

Sources are asked one after another, with no worker pool, on purpose (architecture.md §4): the rate limiter spaces a source's calls
from the end of each call, so a pool would add nothing.

When a source's history_start falls inside [start, end], fetch returns only the part of the range that source has; backfill
splits the range at history_start.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Any, NamedTuple

import pandas as pd

from marketdata.core.calendar import Calendar
from marketdata.core.models import BAR_COLS, Action
from marketdata.core.ports import (
    ContractMaster,
    CorporateActions,
    DailyBars,
    Holidays,
    IndexBars,
    Instruments,
    MarketCaps,
    Surveillance,
    SymbolChanges,
    TotalReturn,
)
from marketdata.core.validate import DAY_SYMBOL, Rejection, check_bars, check_day, too_many_rejects
from marketdata.errors import NoData, NotPublished, Paused, SourceError
from marketdata.services import ratelimit
from marketdata.services.ratelimit import Breaker

ROW_COLS = (*BAR_COLS, "source")
MAX_FAILURES_IN_ROW = 5  # when quality has no maxFailuresInRow (the packaged config sets it)
# An empty answer fails over for these, not for actions or holidays.
EMPTY_FAILS_OVER = {"dailyBars", "indexBars", "totalReturn", "marketCaps", "surveillance", "instruments", "contractMaster", "contractBars"}
TAGGED = {"indexBars", "totalReturn", "contractBars"}  # frames fetch tags with source, besides dailyBars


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
    "symbolChanges": Port(SymbolChanges, "symbol_changes", lambda a: a[0]),  # (as_of,)
    "marketCaps": Port(MarketCaps, "caps", lambda a: a[0]),  # (day,)
    "holidays": Port(Holidays, "holidays", lambda a: f"{a[0]}-12-31"),  # (year,)
    "surveillance": Port(Surveillance, "lists", lambda a: a[0]),  # (day,)
    "totalReturn": Port(TotalReturn, "tri", lambda a: a[2]),  # (name, start, end)
    "contractMaster": Port(ContractMaster, "contracts", lambda a: a[0]),  # (as_of,)
    "contractBars": Port(DailyBars, "bars", lambda a: a[0]),  # (day, symbols): futures' and options' day bars, not the stock rules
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
    return Rejection(symbol, day, "source_no_data" if isinstance(error, NoData) else "source_failed", f"{source}: {error.reason}", "warn")


def _no_rows() -> pd.DataFrame:
    return pd.DataFrame(columns=list(ROW_COLS))


def _is_empty(data: Any) -> bool:
    return data is None or len(data) == 0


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
        retry: Callable = ratelimit.retry,
        sleep: Callable[[float], None] | None = None,
    ):
        unknown = sorted({name for names in order.values() for name in names} - set(registry))
        if unknown:
            raise ValueError(f"order names sources not in the registry: {', '.join(unknown)}")
        self.registry = registry
        self.order = order
        self.quality = quality
        self.breakers = breakers or {}
        self.calendar = calendar
        self._retry = retry
        self._sleep = sleep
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
        """(answer, None) or (None, the SourceError after retries), which is added to failures; Paused also pauses the source for the
        run. An error that isn't a SourceError propagates."""
        try:
            return self._retry(call, sleep=self._sleep), None
        except SourceError as error:
            if isinstance(error, Paused):
                self._paused.add(name)
            failures.append(_failed(name, error, symbol, day))
            return None, error

    def _ask(self, name: str, source: Any, day: str, symbols: list[str], failures: list) -> tuple[list[pd.DataFrame], list[SourceError]]:
        """One DailyBars source's answers for symbols on day, and its errors. A whole-market source is asked once for its whole file. A
        per-stock source is asked in chunks of limits.symbols_per_call, each answer cut to the chunk's symbols (an unasked symbol is
        ignored) and empty answers dropped; it is not asked again once paused, nor after quality maxFailuresInRow (default 5) failed
        chunks in a row with no success between (NotPublished and NoData not counted), which adds one source_failed warning."""
        if source.whole_market:
            frame, error = self._call(name, lambda: source.bars(day, None), failures, DAY_SYMBOL, day)
            return ([] if frame is None else [frame]), ([] if error is None else [error])
        size, most = source.limits.symbols_per_call, self.quality.get("maxFailuresInRow", MAX_FAILURES_IN_ROW)
        chunks = [symbols[i : i + size] for i in range(0, len(symbols), size)]
        frames, errors, in_row = [], [], 0
        for n, chunk in enumerate(chunks):
            if self._is_paused(name):
                break
            who = chunk[0] if len(chunk) == 1 else DAY_SYMBOL
            frame, error = self._call(name, lambda c=chunk: source.bars(day, list(c)), failures, who, day)
            if error is not None:
                errors.append(error)
                in_row += not isinstance(error, NotPublished | NoData)
                if in_row >= most and n + 1 < len(chunks):
                    left = sum(map(len, chunks[n + 1 :]))
                    detail = f"{name}: stopped after {in_row} failures in a row, {left} symbols not asked"
                    failures.append(Rejection(DAY_SYMBOL, day, "source_failed", detail, "warn"))
                    break
                continue
            in_row = 0
            if not _is_empty(frame):
                frames.append(frame[frame["symbol"].isin(chunk)] if "symbol" in frame else frame)
        return frames, errors

    def fetch_day_bars(self, day: str, symbols: Sequence[str], previous: pd.DataFrame | None = None, actions: Sequence[Action] = ()) -> DayBars:
        """One session's bars for symbols. A whole-market source is asked once for the whole file, cut to rows dated day and judged by
        check_day before any of it is taken (a short or stale file is reported only as SHORT_DAY, not row by row); a per-stock source in
        chunks of the symbols still missing (see _ask). Each answer goes through check_bars (previous and actions as check_bars takes
        them); rejected rows are not taken and their symbols are asked of the next source. A symbol no source gives gets a
        "missing_all_sources" rejection and no row. An empty answer for a symbol means the source lacks it, not a failure, so when no
        row was taken and every source failure was NotPublished, this raises NotPublished."""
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
            frames, found_errors = self._ask(name, source, day, missing, failures)
            errors += found_errors
            if not frames:
                continue
            kept, found = check_bars(pd.concat(frames, ignore_index=True), previous, actions, self.quality, self.calendar)
            kept = kept[kept.date == day]
            short = [replace(r, date=day) for r in check_day(kept, self.quality)] if source.whole_market else []
            if short:
                rejections += _named(name, short)
                continue
            rejections += _named(name, [r for r in found if r.symbol in wanted])
            kept = kept[kept.symbol.isin(wanted)]
            taken.append(kept.assign(source=name))
            used.update(dict.fromkeys(kept.symbol, name))
            missing = [s for s in missing if s not in used]
        if not used and errors and all(isinstance(e, NotPublished) for e in errors):
            raise NotPublished("router", f"{day}: not published by any source")
        rejections += failures
        rejections += [Rejection(s, day, "missing_all_sources", "no source in order gave a row", "reject") for s in missing]
        rows = pd.concat(taken, ignore_index=True) if taken else _no_rows()
        return DayBars(rows[list(ROW_COLS)], rejections, used)

    def sample(self, day: str, symbols: Sequence[str], used: dict[str, str]) -> pd.DataFrame:
        """The daily sample check's other side: each symbol's bar on day (ROW_COLS) from the first source after used[symbol] in the
        dailyBars order that fetch_day_bars would ask (same port, Paused/breaker and history_start skips, retries and chunks),
        validated. For agreement.compare only: these rows are never stored. A symbol not in used, or that the next source fails or
        lacks, is left out."""
        sources = self._sources("dailyBars", DailyBars, day)
        order = self.order.get("dailyBars", [])
        asks: dict[str, list[str]] = {}
        for symbol in dict.fromkeys(symbols):
            served = used.get(symbol)
            if served not in order:
                continue
            later = order[order.index(served) + 1 :]
            name = next((n for n, _ in sources if n in later), None)
            if name is not None:
                asks.setdefault(name, []).append(symbol)
        taken = []
        for name, source in sources:
            frames = self._ask(name, source, day, asks[name], [])[0] if name in asks else []
            if frames:
                kept, _ = check_bars(pd.concat(frames, ignore_index=True), None, (), self.quality, self.calendar)
                taken.append(kept[(kept.date == day) & kept.symbol.isin(asks[name])].assign(source=name))
        rows = pd.concat(taken, ignore_index=True) if taken else _no_rows()
        return rows[list(ROW_COLS)]

    def fetch(self, dataset: str, *args) -> Fetched:
        """Any data set's port method (see DATASETS for the arguments), asked in order until a source answers without a SourceError.
        For the data sets in EMPTY_FAILS_OVER an empty answer (None or nothing in it) is a "source_empty" warning and the next source
        is asked; when every answer is empty the last one is returned with its source. Corporate actions and holidays take an empty
        answer as an answer. dailyBars here is one symbol's history: validated, rolled back (next source) when too_many_rejects, rows
        tagged with source; indexBars, totalReturn and contractBars frames are tagged with source too (not validated here). Raises
        NotPublished when no source gave data and every source failure was NotPublished (an empty answer is not a failure)."""
        if dataset not in DATASETS:
            raise ValueError(f"unknown dataset {dataset!r}; one of {sorted(DATASETS)}")
        port = DATASETS[dataset]
        failures: list[Rejection] = []
        errors: list[SourceError] = []
        empty: Fetched | None = None
        for name, source in self._sources(dataset, port.protocol, port.newest(args)):
            data, error = self._call(name, lambda s=source: getattr(s, port.method)(*args), failures, DAY_SYMBOL, port.newest(args))
            if error is not None:
                errors.append(error)
                continue
            if dataset in EMPTY_FAILS_OVER and _is_empty(data):
                failures.append(Rejection(DAY_SYMBOL, port.newest(args), "source_empty", f"{name}: answered with nothing", "warn"))
                empty = Fetched(data, name, failures)
                continue
            if dataset == "dailyBars":
                kept, found = check_bars(data, None, (), self.quality, self.calendar)
                failures += _named(name, found)
                if too_many_rejects(sum(r.severity == "reject" for r in found), len(data), self.quality):
                    continue
                data = kept.assign(source=name)[list(ROW_COLS)]
            elif dataset in TAGGED:
                data = data.assign(source=name)  # not validated here (an index's volume can be null); the index step checks index bars
            return Fetched(data, name, failures)
        if errors and all(isinstance(e, NotPublished) for e in errors):
            raise NotPublished("router", f"{dataset}: not published by any source")
        return empty if empty is not None else Fetched(None, None, failures)
