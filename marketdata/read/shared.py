"""The state every view of one MarketData shares: the store, opened read-only for each call only (Shared.session), and its bounded
caches (factor schedules, view states, PIT memberships), dropped whenever the store's generation shows a write committed since; and
the catch-up that runs the update."""

import functools
import json
import logging
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from marketdata.core.calendar import rebalance_dates
from marketdata.core.models import Action
from marketdata.core.universe import Membership, pit_membership
from marketdata.errors import Busy
from marketdata.read.factors import CACHE_SIZE, FactorCache, Schedule, schedule, to_iso
from marketdata.read.view import Cut, build_cut
from marketdata.services.history import DORMANT_AFTER
from marketdata.storage.duckdb_store import Store

VIEWS_CACHED, MEMBERSHIPS_CACHED = 64, 8
log = logging.getLogger("marketdata.api")


class Shared:
    """One store and the bounded caches every view of it shares: factor schedules, view states, PIT memberships. No connection is
    held between sessions, so the daily update can write while a MarketData is open."""

    def __init__(self, home: Path, cfg: dict, env: Mapping[str, str] | None, clock: Callable[[], datetime] | None, update: Callable | None,
                 *, factor_cache: int = CACHE_SIZE):  # fmt: skip
        self.home, self.cfg, self.env, self.clock, self.update = home, cfg, env, clock, update
        self.store = Store.open(home, read_only=True, wait_seconds=float(cfg["lock"]["readerWaitSeconds"]))  # it exists and opens
        try:
            self._generation = self.store.generation()
        finally:
            self.store.close()  # from here on each session opens and closes its own connection
        self.closed, self._depth = False, 0
        self.factors = FactorCache(self._schedules, factor_cache)
        self._cuts = functools.lru_cache(maxsize=VIEWS_CACHED)(self._build_cut)
        self._whole = functools.lru_cache(maxsize=MEMBERSHIPS_CACHED)(lambda text: self._compute(None, json.loads(text)))
        self._members = functools.lru_cache(maxsize=MEMBERSHIPS_CACHED)(self._membership)

    @contextmanager
    def session(self) -> Iterator[None]:
        """One read-only connection (one snapshot) for the block, opened with the bounded wait while a writer holds the file and closed
        at its end; nested blocks share it. On opening, every cache is dropped if a write has committed since they were filled."""
        if self.closed:
            raise RuntimeError("this MarketData is closed")
        if self._depth:
            self._depth += 1
            try:
                yield
            finally:
                self._depth -= 1
            return
        with self.store.session():
            generation = self.store.generation()
            if generation != self._generation:
                self.clear()
                self._generation = generation
            self._depth = 1
            try:
                yield
            finally:
                self._depth = 0

    def clear(self) -> None:
        """Drop every cache (the store changed)."""
        self.factors.clear()
        self._cuts.cache_clear()
        self._whole.cache_clear()
        self._members.cache_clear()

    def close(self) -> None:
        self.closed = True
        self.store.close()
        self.clear()

    def cut(self, cut: str | None) -> Cut:
        return self._cuts(cut)

    def cut_info(self):
        return self._cuts.cache_info()

    def membership(self, cut: str | None, rules: dict) -> Membership:
        return self._members(cut, json.dumps(rules, sort_keys=True))

    def pit_at(self, cut: str | None, rules: dict, day: str) -> dict[str, set[str]]:
        """The PIT membership on day (on or before cut), each name as held on cut: from the store-wide membership when it can be."""
        text = json.dumps(rules, sort_keys=True)
        if rules.get("scopeTop") is not None:
            return self._members(cut, text).at(day)
        rename = self._rename(cut)
        return {b: {rename[s] for s in members} for b, members in self._whole(text).at(day).items()}

    def _build_cut(self, cut: str | None) -> Cut:
        return build_cut(self.store, cut, int(self.cfg["quality"].get("dormantAfterSessions", DORMANT_AFTER)))

    def _schedules(self, iids: list[int], cut: str | None, mode: str) -> dict[int, Schedule]:
        rows = self.store.factor_rows(iids, cut)
        if rows.empty:
            return {}
        acts = self.store.action_frame(sorted(set(rows.instrument_id.tolist())), None, None, as_of=cut)
        by: dict[int, list[Action]] = {}
        for r in acts.itertuples(index=False):
            ratio, amount = (None if pd.isna(r.ratio) else float(r.ratio)), (None if pd.isna(r.amount) else float(r.amount))
            by.setdefault(int(r.instrument_id), []).append(Action(f"instrument {r.instrument_id}", r.ex_date, r.kind, ratio, amount, r.source))
        return {int(i): schedule(g.date.tolist(), g.close.to_numpy(np.float64), by.get(int(i), []), mode) for i, g in rows.groupby("instrument_id", sort=False)}

    def _membership(self, cut: str | None, rules_text: str) -> Membership:
        """Without a scope the ranking on a rebalance date reads only values up to it, so a view's membership is the store-wide one up to
        its day, each name as held on its day (excludePattern is matched against the names held now). A scope (scopeTop) is ranked on
        every month end the data reaches, so a view ranks its own, from the month ends up to its day."""
        rules = json.loads(rules_text)
        if rules.get("scopeTop") is not None:
            return self._compute(cut, rules)
        if cut is None:
            return self._whole(rules_text)
        whole, rename = self._whole(rules_text), self._rename(cut)
        table = whole.table[whole.table.date <= cut]
        table = table.assign(symbol=table.symbol.map(rename)).reset_index(drop=True)
        return Membership(table, whole.names, {d: n for d, n in whole.holes.items() if d <= cut})

    def _rename(self, cut: str | None) -> dict[str, str]:
        """A stock's name now -> its name on cut, for every stock that exists on cut."""
        on = self.cut(cut).names()
        return {name: on[iid] for (kind, name), iid in self.cut(None).ids.items() if kind == "equity" and iid in on}

    def _compute(self, cut: str | None, rules: dict) -> Membership:
        c = self.cut(cut)
        pairs = c.resolve(None, "equity")
        ids = np.array([i for i, _ in pairs], dtype=np.int64)
        arr = self.store.bar_arrays(ids, None, c.cut, ["value"]) if len(ids) else {"instrument_id": ids, "day": ids, "value": ids}
        names = np.empty(int(ids.max()) + 1 if len(ids) else 0, dtype=object)
        names[ids] = [n for _, n in pairs]
        values = pd.DataFrame({"symbol": names[arr["instrument_id"]], "date": to_iso(arr["day"]), "value": arr["value"]})
        dates = []
        if len(values) and c.date:
            day = date.fromisoformat(c.date)
            days = c.calendar.days(date.fromisoformat(values.date.min()), day + timedelta(days=4 - day.weekday() if day.weekday() < 5 else 0))
            dates = [d for d in (str(x.date()) for x in rebalance_dates(pd.DatetimeIndex(days))) if d <= c.date]  # a week ends on its last session
        return pit_membership(values, rules["sizes"], int(rules["rankWindow"]), int(rules["rankMinObs"]), rules.get("excludePattern"),
                              dates=dates, scope_top=rules.get("scopeTop"))  # fmt: skip

    def catch_up(self, now: datetime) -> None:
        """Run the update in a read-write store; the next session sees the new generation and drops every cache."""
        if self._depth:
            raise RuntimeError("require_fresh(catch_up=True) runs the update, which can't write while reading() holds the store: call it outside")
        lock = self.cfg["lock"]
        try:
            rw = Store.open(self.home, read_only=False, wait_seconds=float(lock["readerWaitSeconds"]), stale_after_hours=float(lock["staleAfterHours"]))
        except Busy as exc:
            log.warning("catch-up not run: %s", exc)
            return
        try:
            (self.update or self._run_update)(self.cfg, now, rw)
        finally:
            rw.close()

    def _run_update(self, cfg: dict, now: datetime, store: Store) -> None:
        from marketdata.services.update import run_update  # the update's sources are needed only for a catch-up

        run_update(cfg, now, store=store, env=self.env)
