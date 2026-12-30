"""Each portfolio's strategy memory between daily runs (design 6.9): STRATEGY_HOME/_state/<portfolio>.json, one file per portfolio
the daily run keeps (live, shadow, and each paper entry). A backtest keeps its memory in its SessionRunner and saves nothing.

The file holds the memory (ctx.state) and the stops after the last saved day, and the same two as they were before that day's
session, so a rerun of that day (python -m app.services.run --force) starts from the memory the first run started from:

    {"schema": 1, "portfolio": "live", "strategy": "momentum_rotation", "label": "momentum_rotation.regime_weekly",
     "version": "1.0.0", "day": "2026-12-23", "before": {...}, "after": {...}, "stopsBefore": {"TCS": 3800.0},
     "stops": {"TCS": 3810.5}}

label is the account entry's (strategy and settings file). Loading for a day:
- no file: empty memory and no stops, and the note STATE_NEW (the portfolio's first run, or a memory that was lost: the run
  reports it, so holdings that start without their memory never pass unseen);
- the file is another strategy's or another entry's (the portfolio changed strategy or settings file at a go-live): empty memory
  and no stops, and the note STATE_RESET:<old label>, since memory built under other settings is not this entry's;
- the same entry at another version: its memory, and the note STATE_CARRIED:<old version> (a new version reads its old memory);
- saved for the same day: the memory and stops from before that day;
- saved for an earlier day: the memory and stops after it;
- saved for a later day: refused (StateInvalid): a rerun of an earlier day would start from memory made after it.

A file that cannot be read or does not have this shape is refused (StateInvalid naming it): the strategy does not run on memory it
cannot trust. Writes go to a temporary file in the same folder and replace the old one in one step, so a crash never leaves half a
file. Standard library only."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from strategy_sdk.core.errors import StateInvalid
from strategy_sdk.core.state import StrategyState
from strategy_sdk.files import write_text_atomic

STATE_DIR = "_state"
SCHEMA = 1
ENCODING = "utf-8"
PORTFOLIO = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")  # a file name on every system: no separators, no leading dot
KEYS = {"schema", "portfolio", "strategy", "label", "version", "day", "before", "after", "stopsBefore", "stops"}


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
        other = next((p for p in self.folder.glob("*.json") if p.stem != portfolio and p.stem.lower() == portfolio.lower()), None)
        if other is not None:  # Windows keeps one file for both, so each would overwrite the other's memory
            raise StateInvalid(f"portfolio name {portfolio!r}: {other} is the memory of {other.stem!r}, which differs only in capitals")
        return self.folder / f"{portfolio}.json"

    def load(self, portfolio: str, strategy: str, label: str, version: str, day: str) -> Saved:
        """The memory portfolio's strategy (its account entry label, at version) starts day with (the module text's rules)."""
        _iso(day)
        path = self.path(portfolio)
        if not path.exists():
            return Saved(note="STATE_NEW")
        doc = self._read(path)
        if doc["portfolio"] != portfolio:
            raise StateInvalid(f"{path}: holds portfolio {doc['portfolio']!r}, not {portfolio!r}")
        if doc["strategy"] != strategy or doc["label"] != label:
            return Saved(note=f"STATE_RESET:{doc['label']}")
        if doc["day"] > day:
            raise StateInvalid(f"{path}: {portfolio}'s memory was saved for {doc['day']}, after {day}; a run of {day} would start from "
                               "memory made later")
        note = f"STATE_CARRIED:{doc['version']}" if doc["version"] != version else ""
        if doc["day"] == day:
            return Saved(doc["before"], doc["stopsBefore"], note)
        return Saved(doc["after"], doc["stops"], note)

    def save(self, portfolio: str, strategy: str, label: str, version: str, day: str, before: Mapping, after: Mapping,
             stops_before: Mapping[str, float], stops: Mapping[str, float]) -> Path:
        """Writes the day's memory: before (what the day started from, as load gave it) and after (ctx.state after the session), with
        the stops before and after. Every value is checked as ctx.state checks it."""
        _iso(day)
        doc = {"schema": SCHEMA, "portfolio": portfolio, "strategy": strategy, "label": label, "version": version, "day": day,
               "before": StrategyState(dict(before)).snapshot(), "after": StrategyState(dict(after)).snapshot(),
               "stopsBefore": _stops(stops_before, "stopsBefore"), "stops": _stops(stops, "stops")}
        path = self.path(portfolio)
        return write_text_atomic(path, json.dumps(doc, indent=1, sort_keys=True, allow_nan=False, ensure_ascii=False), ENCODING)

    @staticmethod
    def _read(path: Path) -> dict:
        try:
            doc = json.loads(path.read_text(encoding=ENCODING))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
            raise StateInvalid(f"{path}: cannot be read ({type(e).__name__}: {e})") from None
        except RecursionError:
            raise StateInvalid(f"{path}: cannot be read (nested too deeply)") from None
        if not isinstance(doc, dict) or set(doc) != KEYS or type(doc["schema"]) is not int or doc["schema"] != SCHEMA:
            got = sorted(doc) if isinstance(doc, dict) else type(doc).__name__
            raise StateInvalid(f"{path}: not a saved strategy memory (schema {SCHEMA} with {', '.join(sorted(KEYS))}; got {got})")
        if not _is_iso(doc["day"]) or not all(isinstance(doc[k], str) for k in ("strategy", "label", "version")):
            raise StateInvalid(f"{path}: day must be an ISO date, and strategy, label and version text")
        for key in ("before", "after"):
            if not isinstance(doc[key], dict):
                raise StateInvalid(f"{path}: {key} must be an object")
        for key in ("stopsBefore", "stops"):
            try:
                doc[key] = _stops(doc[key], key)
            except StateInvalid as e:
                raise StateInvalid(f"{path}: {e}") from None
        return doc


def _is_iso(day: object) -> bool:
    try:
        return isinstance(day, str) and date.fromisoformat(day).isoformat() == day
    except ValueError:
        return False


def _iso(day: object) -> None:
    if not _is_iso(day):
        raise StateInvalid(f"day {day!r}: an ISO date (YYYY-MM-DD)")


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
