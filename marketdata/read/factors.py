"""Adjustment factors as compact schedules, cached per (instrument, as-of, mode) in one bounded LRU.

core.adjust.factors gives a factor per row; it is constant between actions, so a schedule keeps only where it changes: ends (the last
day of each run, ascending) and vals (each run's factor, then 1.0 after the last end, the newest basis). A day with no row of its own
takes the factor of the next row on or after it. The factors depend only on a few rows (reduced_rows: the first and last, and the rows
before and on or after each ex-date; Store.factor_rows applies the same rule in SQL), so a schedule is computed from those, not from
the whole series.
"""

import functools
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

import numpy as np

from marketdata.core.adjust import Mode, factors
from marketdata.core.models import Action

CACHE_SIZE = 4096


def to_days(dates: Iterable[str]) -> np.ndarray:
    """ISO dates -> int32 days since 1970-01-01."""
    return np.asarray(list(dates) if not isinstance(dates, np.ndarray) else dates, dtype="datetime64[D]").astype(np.int32)


def to_iso(days: np.ndarray) -> np.ndarray:
    """int days since 1970-01-01 -> ISO date text."""
    return np.asarray(days, dtype=np.int64).astype("datetime64[D]").astype(str)


@dataclass(frozen=True)
class Schedule:
    """ends: int32 days, the last day of each run of one factor; vals: float64, len(ends) + 1, the factor of each run then 1.0."""

    ends: np.ndarray
    vals: np.ndarray

    def at(self, days: np.ndarray) -> np.ndarray:
        """The factor on each day (int days)."""
        return self.vals[np.searchsorted(self.ends, days, side="left")]


IDENTITY = Schedule(np.empty(0, dtype=np.int32), np.ones(1))


def reduced_rows(days: np.ndarray, ex_days: np.ndarray) -> np.ndarray:
    """Positions of the rows factors depend on (days ascending): the first and last, and for each ex-date the row before it and the
    first row on or after it."""
    n = len(days)
    if n == 0:
        return np.empty(0, dtype=np.int64)
    pos = np.searchsorted(days, ex_days, side="left")
    keep = np.concatenate([[0, n - 1], pos[pos > 0] - 1, pos[pos < n]])
    return np.unique(keep)


def schedule(dates: Sequence[str], closes: np.ndarray, actions: list[Action], mode: Mode) -> Schedule:
    """The schedule of core.adjust.factors over rows (dates ascending ISO, raw closes): the whole series or its reduced_rows."""
    f = factors(dates, closes, actions, mode)
    change = np.flatnonzero(f[1:] != f[:-1])  # a run ends on row i when row i + 1 has another factor
    if not len(change):
        return IDENTITY
    return Schedule(to_days(np.asarray(dates)[change]), np.append(f[change], 1.0))


class FactorCache:
    """Schedules by (instrument_id, cut, mode) in a functools.lru_cache of CACHE_SIZE entries, shared by a MarketData and all its
    as-of views (so it is bounded however many views are made). load(iids, cut, mode) -> {iid: Schedule} computes misses; many()
    asks it once for the first miss and every instrument after it in the request (an instrument it leaves out has no actions)."""

    def __init__(self, load: Callable[[list[int], str | None, str], dict[int, Schedule]], maxsize: int = CACHE_SIZE):
        self._load = load
        self._batch: list[int] = []
        self._at = 0
        self._pending: dict[tuple, Schedule] = {}
        self._get = functools.lru_cache(maxsize=maxsize)(self._miss)

    def _miss(self, iid: int, cut: str | None, mode: str) -> Schedule:
        if (iid, cut, mode) not in self._pending:
            rest = self._batch[self._at :] or [iid]
            got = self._load(rest, cut, mode)
            self._pending.update({(i, cut, mode): got.get(i, IDENTITY) for i in rest})
        return self._pending.pop((iid, cut, mode))

    def many(self, iids: Iterable[int], cut: str | None, mode: str) -> dict[int, Schedule]:
        self._batch = [int(i) for i in iids]
        try:
            out = {}
            for n, iid in enumerate(self._batch):
                self._at = n
                out[iid] = self._get(iid, cut, mode)
            return out
        finally:
            self._batch, self._at = [], 0
            self._pending.clear()

    def clear(self) -> None:
        self._get.cache_clear()

    def info(self) -> functools._CacheInfo:
        """The cache's hits, misses and size (functools.lru_cache's cache_info)."""
        return self._get.cache_info()
