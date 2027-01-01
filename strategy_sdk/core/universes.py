"""Universe blocks (design S5): a universe the market data layer builds from its store, or a list supplied as a CSV file, then the
common filters (a row on the day, enough history, enough traded value). Every block returns a Universe with a reason for each stock
it left out, so the trail shows why a stock was never scored.

The CSV file: a `symbol` column, optional `group` (default All), and optional `from` / `to` columns (ISO days, both inclusive) for when
the stock was a member. A symbol may have several rows for separate spells. A list with no dates is today's list: a backtest over
earlier years then sees only stocks that survived to today, so a backtest warns SURVIVORSHIP_RISK. A symbol the market data layer
has never heard of is refused by name (a typo would otherwise drop the stock without a word)."""

from __future__ import annotations

import csv
import io
import math
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

from strategy_sdk.core.context import SessionContext
from strategy_sdk.core.errors import UniverseFileInvalid
from strategy_sdk.core.types import Universe

SYMBOL = re.compile(r"^[A-Z0-9][A-Z0-9&_.-]{0,31}$")
GROUP = re.compile(r"^[A-Za-z][A-Za-z0-9_ -]{0,39}$")
ISO_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
DEFAULT_GROUP = "All"
SURVIVORSHIP_RISK = "SURVIVORSHIP_RISK"


@dataclass(frozen=True)
class _Spell:
    symbol: str
    group: str
    start: str | None
    end: str | None


def from_store(ctx: SessionContext, kind: str, rules: Mapping[str, Any] | None = None, groups: Mapping[str, str] | None = None) -> Universe:
    """A universe the market data layer builds for the day. The callers build one kind, 'cap_buckets', with no rules: the daily run
    the market-cap size groups of config.json on the day, a backtest the size groups its backtest.json loads (point in time or
    today's). groups renames the layer's buckets (a bucket not named keeps its name); a stock in two buckets is refused."""
    members: dict[str, str] = {}
    for bucket, tickers in ctx.universe(kind, rules).items():
        group = (groups or {}).get(bucket, bucket)
        for t in tickers:
            if t in members and members[t] != group:
                raise ValueError(f"universe {kind}: {t} is in both {members[t]} and {group}")
            members[t] = group
    return Universe(members, source=f"store:{kind}")


def from_file(ctx: SessionContext, path: str | os.PathLike) -> Universe:
    """The stocks the file lists as members on the day; listed stocks that are not members then are left out with the reason."""
    p = Path(path)
    stat = p.stat()
    spells, dated = _read(str(p.resolve()), stat.st_mtime_ns, stat.st_size)
    unknown = ctx.unknown([s.symbol for s in spells])
    if unknown:
        raise UniverseFileInvalid(f"{p.name}: symbols the market data store does not know: {', '.join(unknown[:20])}"
                                  + (f" and {len(unknown) - 20} more" if len(unknown) > 20 else ""))
    if not dated and ctx.mode == "backtest":
        ctx.warn(f"{SURVIVORSHIP_RISK}: {p.name} has no from/to dates, so every past day sees today's list")
    members: dict[str, str] = {}
    spans: dict[str, list[str]] = {}
    for s in spells:
        if (s.start is None or s.start <= ctx.day) and (s.end is None or ctx.day <= s.end):
            members[s.symbol] = s.group
        spans.setdefault(s.symbol, []).append(f"{s.start or 'the start'} to {s.end or 'now'}")
    left_out = {t: f"NOT_MEMBER: listed {', '.join(v)}" for t, v in spans.items() if t not in members}
    return Universe(members, left_out, source=f"file:{p.name}")


@lru_cache(maxsize=32)
def _read(path: str, mtime_ns: int, size: int) -> tuple[tuple[_Spell, ...], bool]:
    """The file's spells and whether it has dates; cached per path, change time and size (a backtest reads it once per day)."""
    name = Path(path).name
    try:
        text = Path(path).read_bytes().decode("utf-8-sig")
    except UnicodeDecodeError:  # Excel's plain "CSV (Comma delimited)" writes the Windows code page
        raise UniverseFileInvalid(f"{name}: not UTF-8 text; in Excel use Save As > CSV UTF-8 (Comma delimited)") from None
    with io.StringIO(text, newline="") as f:
        reader = csv.reader(f)
        header = [h.strip().lower() for h in next(reader, [])]
        while header and not header[-1]:
            header.pop()  # a trailing comma names no column
        if "symbol" not in header:
            raise UniverseFileInvalid(f"{name}: no symbol column (got {', '.join(header) or 'nothing'})")
        unknown = sorted(set(header) - {"symbol", "group", "from", "to"})
        if unknown:
            raise UniverseFileInvalid(f"{name}: unknown columns {', '.join(map(repr, unknown))} (symbol, group, from, to)")
        if len(set(header)) != len(header):
            raise UniverseFileInvalid(f"{name}: a column is named twice ({', '.join(header)})")
        rows = []
        for raw in reader:
            cells = [c.strip() for c in raw]
            if not any(cells):
                continue  # a blank line
            extra = cells[len(header):]
            if any(extra):
                raise UniverseFileInvalid(f"{name} line {reader.line_num}: more cells than columns ({len(cells)} for {len(header)})")
            rows.append((reader.line_num, dict(zip(header, cells + [""] * (len(header) - len(cells)), strict=False))))
    if not rows:
        raise UniverseFileInvalid(f"{name}: no rows (a header and at least one symbol)")
    dated = any(row.get("from") or row.get("to") for _, row in rows)
    spells: list[_Spell] = []
    seen: set[_Spell] = set()
    for line, row in rows:
        symbol, group = row["symbol"].upper(), row.get("group") or DEFAULT_GROUP
        start, end = row.get("from") or None, row.get("to") or None
        if not SYMBOL.fullmatch(symbol):
            raise UniverseFileInvalid(f"{name} line {line}: symbol {row['symbol']!r} is not an NSE symbol")
        if not GROUP.fullmatch(group):
            raise UniverseFileInvalid(f"{name} line {line}: group {group!r} must start with a letter (letters, digits, space, _ or -)")
        for label, day in (("from", start), ("to", end)):
            if day is not None and not _is_day(day):
                raise UniverseFileInvalid(f"{name} line {line}: {label} {day!r} is not an ISO day (YYYY-MM-DD)")
        if start and end and end < start:
            raise UniverseFileInvalid(f"{name} line {line}: to {end} is before from {start}")
        spell = _Spell(symbol, group, start, end)
        if spell not in seen:  # the same row twice says nothing new
            seen.add(spell)
            spells.append(spell)
    _no_overlap(name, spells)
    return tuple(spells), dated


def _is_day(text: str) -> bool:
    from datetime import date

    if not ISO_DAY.fullmatch(text):
        return False
    try:
        date.fromisoformat(text)
    except ValueError:
        return False
    return True


def _no_overlap(name: str, spells: list[_Spell]) -> None:
    """A symbol's spells may not overlap (a stock is in one group at a time)."""
    by_symbol: dict[str, list[_Spell]] = {}
    for s in spells:
        by_symbol.setdefault(s.symbol, []).append(s)
    for symbol, rows in by_symbol.items():
        rows.sort(key=lambda s: s.start or "")
        for a, b in zip(rows, rows[1:], strict=False):
            if a.end is None or (b.start or "") <= a.end:
                raise UniverseFileInvalid(f"{name}: {symbol} has overlapping spells ({a.start or '-'}..{a.end or '-'} and {b.start or '-'}..{b.end or '-'})")


def require_history(ctx: SessionContext, universe: Universe, rows: int, field_name: str = "close") -> Universe:
    """Keep stocks with a row on the day and `rows` rows (no gaps filled) up to it; NO_ROW or SHORT_HISTORY for the others."""
    if not isinstance(rows, int) or isinstance(rows, bool) or rows < 1:
        raise ValueError(f"rows must be a whole number from 1 (got {rows!r})")
    tickers = sorted(universe.members)
    if not tickers:
        return universe
    frame = ctx.prices(field_name, tickers, days=rows)
    on_day = frame.iloc[-1] if len(frame) and _last_is(frame, ctx.day) else None
    counts = frame.notna().sum()
    left = dict(universe.left_out)
    for t in tickers:
        if t not in frame.columns or on_day is None or not _finite(on_day.get(t)):
            left[t] = f"NO_ROW: no {field_name} on {ctx.day}"
        elif counts[t] < rows:
            left[t] = f"SHORT_HISTORY: {int(counts[t])} of {rows} rows"
    return Universe({t: g for t, g in universe.members.items() if t not in left}, left, universe.source)


def require_liquidity(ctx: SessionContext, universe: Universe, min_value: float, days: int,
                      statistic: Literal["mean", "median"] = "median") -> Universe:
    """Keep stocks whose traded value (rupees) over the last `days` sessions has the statistic at least min_value and a value on
    every one of them; ILLIQUID for the others."""
    if not (isinstance(min_value, (int, float)) and math.isfinite(min_value) and min_value >= 0):
        raise ValueError(f"min_value must be rupees from 0 (got {min_value!r})")
    if statistic not in ("mean", "median"):
        raise ValueError(f"statistic must be mean or median (got {statistic!r})")
    tickers = sorted(universe.members)
    if not tickers:
        return universe
    value = ctx.prices("value", tickers, days=days)
    stat = getattr(value, statistic)()
    full = value.notna().sum() >= days
    left = dict(universe.left_out)
    for t in tickers:
        got = stat.get(t, math.nan)
        if not bool(full.get(t, False)) or not _finite(got) or got < min_value:
            left[t] = f"ILLIQUID: {statistic} traded value {_rupees(got)} over {days} days (needs {_rupees(min_value)})"
    return Universe({t: g for t, g in universe.members.items() if t not in left}, left, universe.source)


def _last_is(frame, day: str) -> bool:
    last = frame.index[-1]
    return (last if isinstance(last, str) else last.isoformat()[:10]) == day


def _finite(v: object) -> bool:
    """A real number of any numeric type (numpy's int64 and float32 included)."""
    try:
        return math.isfinite(float(v))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False


def _rupees(v: object) -> str:
    return f"Rs {v / 1e7:.2f} cr" if _finite(v) else "unknown"
