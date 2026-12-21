"""The in-memory event store: the backtest's and the tests'. Same contract as the SQLite store (one append is all or nothing,
an existing key is skipped, snapshots compared with a replay by verify) with no file, no hashing and no locks."""

import copy
import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace

from portfolio.core.events import Event, validate
from portfolio.core.ports import RunRecord, VerifyResult
from portfolio.store import replay


class MemoryStore:
    def __init__(self):
        self._events: list[tuple[int, Event]] = []
        self._keys: dict[tuple[str, str], Event] = {}
        self._last: dict[str, int] = {}  # portfolio -> its last seq
        self._runs: list[RunRecord] = []
        self._snapshots: dict[str, list[tuple[int, str, dict]]] = {}  # portfolio -> [(seq, day, state)]

    def append(self, events: Sequence[Event], run: RunRecord, snapshot: Mapping | None = None) -> list[Event]:
        stamped = [e if e.run_id else replace(e, run_id=run.id) for e in events]
        for e in stamped:
            validate(e)
        if any(r.id == run.id for r in self._runs):
            raise ValueError(f"run {run.id!r} is already recorded")
        if snapshot is not None:  # read before anything is kept, so a bad snapshot writes nothing
            day, portfolio, state = snapshot["day"], snapshot["state"]["portfolio"], json.loads(replay.state_text(snapshot["state"]))
        seq = self._events[-1][0] if self._events else 0
        added, rows, new = [], [], {}
        for e in stamped:
            k = (e.portfolio, e.key)
            known = self._keys.get(k) or new.get(k)
            if known is not None:
                replay.same_or_refuse(known, e)
                continue
            new[k] = e
            seq += 1
            rows.append((seq, e))
            added.append(e)
        before = (len(self._events), dict(self._last))
        self._events.extend(rows)
        for s, e in rows:
            self._last[e.portfolio] = s
        if snapshot is not None:
            try:
                replay.check_snapshot(self, portfolio, state)
            except ValueError:
                del self._events[before[0]:]
                self._last = before[1]
                raise
            last = self._last.get(portfolio, 0)
            kept = [x for x in self._snapshots.get(portfolio, []) if x[0] != last]
            self._snapshots[portfolio] = [*kept, (last, day, state)]
        self._keys.update(new)
        self._runs.append(run)
        return added

    def events(self, portfolio: str, after_seq: int = 0) -> Iterator[tuple[int, Event]]:
        return iter([(s, e) for s, e in self._events if e.portfolio == portfolio and s > after_seq])

    def latest_snapshot(self, portfolio: str) -> tuple[int, dict] | None:
        found = self._snapshots.get(portfolio)
        return (found[-1][0], copy.deepcopy(found[-1][2])) if found else None

    def runs(self, command: str | None = None) -> list[RunRecord]:
        return [r for r in self._runs if command is None or r.command == command]

    def verify(self) -> VerifyResult:
        n_snaps = sum(len(v) for v in self._snapshots.values())
        for portfolio, found in self._snapshots.items():
            mismatch = replay.first_mismatch(portfolio, self.events(portfolio), [(s, st) for s, _, st in found])
            if mismatch:
                return VerifyResult(False, len(self._events), n_snaps, *mismatch)
        return VerifyResult(True, len(self._events), n_snaps)
