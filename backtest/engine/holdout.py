"""The locked holdout: backtest/holdout.json (committed) pins the holdout start when it is first needed and records every opening per
strategy name; a later opening needs a reason. The verdict and the rolling windows are the Evaluator's (evaluator.api); this is
only the lock, which is the backtest's (Deba, 28 Dec 2026).
"""

import json
import os
from datetime import date, timedelta
from pathlib import Path

from backtest.files import read_json, write_text_atomic

HOLDOUT_DAYS = 730  # the holdout is the last 730 calendar days of data when the file's start is first set
ENTRY_KEYS = ("date", "version", "configHash", "reason", "result")


class HoldoutError(RuntimeError):
    """A holdout opening that the lock refuses."""


def _iso(v: object) -> bool:
    try:
        return isinstance(v, str) and date.fromisoformat(v).isoformat() == v
    except ValueError:
        return False


class Holdout:
    """backtest/holdout.json: {"start": ISO date or null, "strategies": {name: [opening, ...]}}.

    An opening is {"date", "version", "configHash", "reason", "result"}. The file is written human-readable (indent 2, strategy
    names sorted, opening keys in that order, trailing newline) and atomically (a temp file in the same folder, then replace).
    """

    def __init__(self, path: Path, days: int = HOLDOUT_DAYS) -> None:
        self.path, self.days = Path(path), days  # days: the holdout's length when its start is first set (evaluation.holdoutDays)

    def _load(self) -> dict:
        if not self.path.exists():
            return {"start": None, "strategies": {}}
        data = read_json(self.path)  # names the file on a parse error; a key named twice is refused
        start = data.get("start")
        if start is not None and not _iso(start):  # days are compared as text: "11-12-2024" is before every one of them
            raise ValueError(f"{self.path}: start must be a YYYY-MM-DD date or null, got {start!r}")
        return {"start": start, "strategies": data.get("strategies") or {}}

    def _save(self, data: dict) -> None:
        clean = {"start": data["start"],
                 "strategies": {name: [{k: o.get(k) for k in ENTRY_KEYS} for o in data["strategies"][name]]
                                for name in sorted(data["strategies"])}}
        write_text_atomic(self.path, json.dumps(clean, indent=2, ensure_ascii=False) + "\n")

    def peek_start(self, data_end: str) -> tuple[str, bool]:
        """(the holdout start, whether it is pinned in the file) without writing anything: the file's start, else what start()
        would pin for data_end."""
        pinned = self._load()["start"]
        return (pinned, True) if pinned is not None else ((date.fromisoformat(data_end) - timedelta(self.days)).isoformat(), False)

    def start(self, data_end: str) -> str:
        """The holdout start: set to data_end - `days` calendar days (730) the first time (creating the file if missing), then fixed."""
        start, pinned = self.peek_start(data_end)
        if not pinned:
            data = self._load()
            data["start"] = start
            self._save(data)
        return start

    def openings(self, strategy: str) -> int:
        """How many times the holdout has been opened for `strategy`."""
        return len(self._load()["strategies"].get(strategy, []))

    def check_open(self, strategy: str, reopen_reason: str | None) -> int:
        """The number this opening would be (1 for the first). Raises HoldoutError when the strategy has been opened before and
        no non-empty reason is given. Writes nothing."""
        n = self.openings(strategy)
        if n and not (reopen_reason or "").strip():
            raise HoldoutError(f"the holdout has already been opened {n} time(s) for strategy '{strategy}'; "
                               f"a new opening needs --reopen-holdout \"<reason>\"")
        return n + 1

    def record(self, strategy: str, version, config_hash, result, reason: str | None = None, today: date | None = None) -> int:
        """Append this opening for `strategy` and save; returns its number. Refuses (as check_open) a reopening without a reason."""
        n = self.check_open(strategy, reason)
        data = self._load()
        day = (today or date.today()).isoformat()
        data["strategies"].setdefault(strategy, []).append(
            {"date": day, "version": version, "configHash": config_hash, "reason": reason, "result": result})
        self._save(data)
        return n


def holdout_of(cfg: dict) -> Holdout:
    """The holdout at evaluation.holdoutFile, a path inside the working directory (the repository); one outside it is refused."""
    ev = cfg["evaluation"]
    here = os.path.realpath(os.getcwd())
    full = os.path.realpath(os.path.join(here, ev["holdoutFile"]))
    if not full.startswith(here + os.sep):
        raise ValueError(f"evaluation.holdoutFile: {ev['holdoutFile']!r} is outside the repository")
    return Holdout(Path(os.path.relpath(full, here)), ev["holdoutDays"])
