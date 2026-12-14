"""The state every view of one MarketData shares: the read-only store and its bounded caches (factor schedules, view states, PIT
memberships), and the catch-up that closes the reader, runs the update and reopens."""

import functools
import json
import logging
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from marketdata.core.calendar import rebalance_dates
from marketdata.core.models import Action
from marketdata.core.universe import Membership, pit_membership
from marketdata.errors import Busy
from marketdata.read.factors import FactorCache, Schedule, schedule, to_iso
from marketdata.read.view import Cut, build_cut
from marketdata.services.daypass import DORMANT_AFTER
from marketdata.storage.duckdb_store import Store

VIEWS_CACHED, MEMBERSHIPS_CACHED = 64, 8
log = logging.getLogger("marketdata.api")


class Shared:
    """One read-only store and the bounded caches every view of it shares: factor schedules, view states, PIT memberships."""

    def __init__(self, home: Path, cfg: dict, env: Mapping[str, str] | None, clock: Callable[[], datetime] | None, update: Callable | None):
        self.home, self.cfg, self.env, self.clock, self.update = home, cfg, env, clock, update
        self.store = self._open()
        self.factors = FactorCache(self._schedules)
        self._cuts = functools.lru_cache(maxsize=VIEWS_CACHED)(self._build_cut)
        self._members = functools.lru_cache(maxsize=MEMBERSHIPS_CACHED)(self._membership)

    def _open(self) -> Store:
        return Store.open(self.home, read_only=True, wait_seconds=float(self.cfg["lock"]["readerWaitSeconds"]))

    def cut(self, cut: str | None) -> Cut:
        return self._cuts(cut)

    def cut_info(self):
        return self._cuts.cache_info()

    def membership(self, cut: str | None, rules: dict) -> Membership:
        return self._members(cut, json.dumps(rules, sort_keys=True))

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
        rules = json.loads(rules_text)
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
        """Close the reader, run the update in a read-write store, reopen read-only and drop every cache (the data changed)."""
        self.store.close()
        try:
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
        finally:
            self.store = self._open()
            self.factors.clear()
            self._cuts.cache_clear()
            self._members.cache_clear()

    def _run_update(self, cfg: dict, now: datetime, store: Store) -> None:
        from marketdata.services.update import run_update  # the update's sources are needed only for a catch-up

        run_update(cfg, now, store=store, env=self.env)
