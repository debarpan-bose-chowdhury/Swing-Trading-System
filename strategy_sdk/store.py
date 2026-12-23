"""Each portfolio's strategy memory between daily runs (design 6.9): STRATEGY_HOME/_state/<portfolio>.json, one file per portfolio
the daily run keeps (live, shadow, and each paper entry). A backtest keeps its memory in its SessionRunner and saves nothing.

The file holds the memory (ctx.state) and the stops after the last saved day, and the same two as they were before that day's
session, so a rerun of that day (python -m app.live.run --force) starts from the memory the first run started from:

    {"schema": 1, "portfolio": "live", "strategy": "momentum_rotation", "version": "1.0.0", "day": "2026-12-23",
     "before": {...}, "after": {...}, "stopsBefore": {"TCS": 3800.0}, "stops": {"TCS": 3810.5}}

Loading for a day:
- no file: empty memory and no stops (the portfolio's first run);
- the file is another strategy's (the portfolio changed strategy at a go-live): empty memory and no stops, and a note
  (STATE_RESET:<old strategy>) the run reports, since the old strategy's memory means nothing to the new one;
- saved for the same day: the memory and stops from before that day;
- saved for an earlier day: the memory and stops after it;
- saved for a later day: refused (StateInvalid): a rerun of an earlier day would start from memory made after it.

A file that cannot be read or does not have this shape is refused (StateInvalid naming it): the strategy does not run on memory it
cannot trust. Writes go to a temporary file in the same folder and replace the old one in one step, so a crash never leaves half a
file. Standard library only."""

from __future__ import annotations

import json
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from strategy_sdk.core.errors import StateInvalid
from strategy_sdk.core.state import StrategyState

STATE_DIR = "_state"
SCHEMA = 1
ENCODING = "utf-8"
PORTFOLIO = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")  # a file name on every system: no separators, no leading dot
KEYS = {"schema", "portfolio", "strategy", "version", "day", "before", "after", "stopsBefore", "stops"}
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


@dataclass(frozen=True)
class Saved:
    """What a portfolio's strategy starts a day with: its memory, the stops it last sent, and a note when it starts fresh."""

    state: dict = field(default_factory=dict)
    stops: dict[str, float] = field(default_factory=dict)
    note: str = ""


class StateStore:
    """STRATEGY_HOME/_state: load a portfolio's memory for a day, save it after the day's signals are written."""

    def __init__(self, home: Path) -> None:
        self.folder = Path(home) / STATE_DIR

    def path(self, portfolio: str) -> Path:
        if not (isinstance(portfolio, str) and PORTFOLIO.fullmatch(portfolio)):
            raise StateInvalid(f"portfolio name {portfolio!r}: letters, digits, _ . - only, starting with a letter or digit")
        return self.folder / f"{portfolio}.json"

    def load(self, portfolio: str, strategy: str, day: str) -> Saved:
        """The memory portfolio's strategy starts day with (the module text's rules)."""
        path = self.path(portfolio)
        if not path.exists():
            return Saved()
        doc = self._read(path)
        if doc["portfolio"] != portfolio:
            raise StateInvalid(f"{path}: holds portfolio {doc['portfolio']!r}, not {portfolio!r}")
        if doc["strategy"] != strategy:
            return Saved(note=f"STATE_RESET:{doc['strategy']}")
        if doc["day"] == day:
            return Saved(doc["before"], doc["stopsBefore"])
        if doc["day"] < day:
            return Saved(doc["after"], doc["stops"])
        raise StateInvalid(f"{path}: {portfolio}'s memory was saved for {doc['day']}, after {day}; a run of {day} would start from "
                           "memory made later")

    def save(self, portfolio: str, strategy: str, version: str, day: str, before: Mapping, after: Mapping,
             stops_before: Mapping[str, float], stops: Mapping[str, float]) -> Path:
        """Writes the day's memory: before (what the day started from, as load gave it) and after (ctx.state after the session), with
        the stops before and after. Every value is checked as ctx.state checks it."""
        if not (isinstance(day, str) and DAY.fullmatch(day)):
            raise StateInvalid(f"day {day!r}: an ISO date (YYYY-MM-DD)")
        doc = {"schema": SCHEMA, "portfolio": portfolio, "strategy": strategy, "version": version, "day": day,
               "before": StrategyState(dict(before)).snapshot(), "after": StrategyState(dict(after)).snapshot(),
               "stopsBefore": _stops(stops_before, "stopsBefore"), "stops": _stops(stops, "stops")}
        path = self.path(portfolio)
        self.folder.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(doc, indent=1, sort_keys=True, allow_nan=False, ensure_ascii=False), encoding=ENCODING)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
        return path

    @staticmethod
    def _read(path: Path) -> dict:
        try:
            doc = json.loads(path.read_text(encoding=ENCODING))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
            raise StateInvalid(f"{path}: cannot be read ({type(e).__name__}: {e})") from None
        if not isinstance(doc, dict) or set(doc) != KEYS or doc["schema"] != SCHEMA:
            got = sorted(doc) if isinstance(doc, dict) else type(doc).__name__
            raise StateInvalid(f"{path}: not a saved strategy memory (schema {SCHEMA} with {', '.join(sorted(KEYS))}; got {got})")
        if not (isinstance(doc["day"], str) and DAY.fullmatch(doc["day"])) or not isinstance(doc["strategy"], str):
            raise StateInvalid(f"{path}: day must be an ISO date and strategy a name")
        for key in ("before", "after"):
            if not isinstance(doc[key], dict):
                raise StateInvalid(f"{path}: {key} must be an object")
        for key in ("stopsBefore", "stops"):
            try:
                doc[key] = _stops(doc[key], key)
            except StateInvalid as e:
                raise StateInvalid(f"{path}: {e}") from None
        return doc


def _stops(stops: object, what: str) -> dict[str, float]:
    """Ticker -> stop price, each a finite number above 0."""
    if not isinstance(stops, Mapping):
        raise StateInvalid(f"{what} must be an object of ticker -> price")
    out = {}
    for t, p in stops.items():
        if not (isinstance(t, str) and isinstance(p, int | float) and not isinstance(p, bool) and math.isfinite(p) and p > 0):
            raise StateInvalid(f"{what}: {t!r} -> {p!r} is not a ticker with a price above 0")
        out[t] = float(p)
    return dict(sorted(out.items()))
