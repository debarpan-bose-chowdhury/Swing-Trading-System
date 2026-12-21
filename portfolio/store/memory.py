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
        self._keys: set[tuple[str, str]] = set()
        self._runs: list[RunRecord] = []
        self._snapshots: dict[str, list[tuple[int, str, dict]]] = {}  # portfolio -> [(seq, day, state)]

    def append(self, events: Sequence[Event], run: RunRecord, snapshot: Mapping | None = None) -> list[Event]:
        stamped = [e if e.run_id else replace(e, run_id=run.id) for e in events]
        for e in stamped:
            validate(e)
        if any(r.id == run.id for r in self._runs):
            raise ValueError(f"run {run.id!r} is already recorded")
        state = None
        if snapshot is not None:  # checked before anything is kept, so a bad snapshot writes nothing
            state = replay.state_text(snapshot["state"])
        seq = self._events[-1][0] if self._events else 0
        added, rows, keys = [], [], set()
        for e in stamped:
            k = (e.portfolio, e.key)
            if k in self._keys or k in keys:
                continue
            keys.add(k)
            seq += 1
            rows.append((seq, e))
            added.append(e)
        self._events.extend(rows)
        self._keys |= keys
        self._runs.append(run)
        if state is not None:
            portfolio = snapshot["state"]["portfolio"]
            last = max((s for s, e in self._events if e.portfolio == portfolio), default=0)
            kept = [s for s in self._snapshots.get(portfolio, []) if s[0] != last]
            self._snapshots[portfolio] = [*kept, (last, snapshot["day"], json.loads(state))]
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
