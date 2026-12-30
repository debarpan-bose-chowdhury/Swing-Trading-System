"""Bar validation: row rules that drop bad bars, a jump rule that only warns, the whole-day stock count, and the rollback share.

Rules come from config.json's quality block: minStocksPerDay, maxJumpWithoutAction, rejectShareRollback. The row rules port
the old ticker pipeline's validator (SCHEMA, NULL_VALUE, OHLC, DUP_IN_BATCH, NON_TRADING_DAY) and add NON_POSITIVE; the first failing rule wins, so
a row gets at most one Rejection. JUMP is a warning, not a rejection: a demerger or a split no source reported would otherwise drop
the day, and every later day would then be checked against the stale close.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, get_args

import numpy as np
import pandas as pd

from marketdata.core.calendar import HALTED_SESSIONS, Calendar
from marketdata.core.models import BAR_COLS, Action

Severity = Literal["reject", "warn"]
NUMERIC = BAR_COLS[2:]
REQUIRED = ("open", "high", "low", "close", "volume")  # prev_close, value and open_interest may be null
PRICES = ("open", "high", "low", "close")  # a prev_close <= 0 is nulled, not rejected: prev_close is optional
DAY_SYMBOL = "*"  # a whole-day rejection names no one stock


@dataclass(frozen=True)
class Rejection:
    """A row (or, with symbol "*", a whole day) that failed a rule. "reject": the row is dropped; "warn": kept, the caller logs an issue."""

    symbol: str
    date: str
    rule: str
    detail: str
    severity: Severity

    def __post_init__(self):
        if self.severity not in get_args(Severity):
            raise ValueError(f"severity must be one of {get_args(Severity)}, got {self.severity!r}")


def _rule(rules: dict, key: str) -> float:
    if not isinstance(rules, dict) or key not in rules:
        raise ValueError(f"rules must carry {key!r} (config.json quality block)")
    value = rules[key]
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        raise ValueError(f"rule {key} must be a number >= 0, got {value!r}")
    return value


def _text(values: pd.Series) -> np.ndarray:
    """Values as text for a Rejection, "" where missing."""
    return np.where(values.isna().to_numpy(), "", values.astype(str).to_numpy())


def _empty() -> pd.DataFrame:
    out = pd.DataFrame({c: pd.Series(dtype=np.float64) for c in BAR_COLS})
    return out.astype({"symbol": object, "date": object, "volume": np.int64})


def check_bars(
    rows: pd.DataFrame, previous: pd.DataFrame | None, actions: Sequence[Action], rules: dict, calendar: Calendar | None = None
) -> tuple[pd.DataFrame, list[Rejection]]:
    """Return (kept rows in BAR_COLS, every Rejection). Rejected rows are dropped; JUMP warnings stay in the kept rows.

    previous holds the last stored row per symbol (BAR_COLS; None or empty when nothing is stored). Each kept row's close is compared
    with the close before it, the symbol's previous kept row in the batch or else its stored row, and a move above maxJumpWithoutAction
    with no split, bonus or demerger on the row's date warns; a dividend is first taken off the close before it, so it excuses only the
    fall it explains. Only a symbol's first row with nothing before it (a new listing's first
    bar) is not checked; a close that is not > 0 counts as nothing before it. A re-run of a day already stored is not checked against
    the stored row of that same date. A prev_close <= 0 is set to null in the kept rows. NON_TRADING_DAY is skipped when calendar is
    None."""
    max_jump = _rule(rules, "maxJumpWithoutAction")
    if not isinstance(rows, pd.DataFrame):
        raise ValueError(f"rows must be a DataFrame, got {type(rows).__name__}")
    if previous is not None and not isinstance(previous, pd.DataFrame):
        raise ValueError(f"previous must be a DataFrame or None, got {type(previous).__name__}")
    if previous is not None and not previous.empty and not {"symbol", "date", "close"} <= set(previous.columns):
        raise ValueError("previous must carry symbol, date and close (BAR_COLS)")
    df = rows.reset_index(drop=True)
    if df.empty:
        return _empty(), []
    n = len(df)
    reason = np.full(n, None, dtype=object)
    detail = np.full(n, None, dtype=object)

    def flag(code: str, mask: pd.Series | np.ndarray, text: str) -> None:
        hit = np.asarray(mask, dtype=bool) & pd.isna(reason)
        reason[hit] = code
        detail[hit] = text

    symbol = df["symbol"] if "symbol" in df else pd.Series(None, index=df.index, dtype=object)
    raw_date = df["date"] if "date" in df else pd.Series(None, index=df.index, dtype=object)
    day = pd.to_datetime(raw_date, format="%Y-%m-%d", errors="coerce")
    iso = pd.Series(np.where(day.notna(), day.dt.strftime("%Y-%m-%d"), _text(raw_date)), index=df.index, dtype=object)
    missing = [c for c in BAR_COLS if c not in df.columns]
    if missing:
        flag("SCHEMA", np.ones(n, bool), f"missing columns: {', '.join(missing)}")
        return _empty(), _rejections(_text(symbol), iso.to_numpy(), reason, detail)

    num = df[list(NUMERIC)].apply(pd.to_numeric, errors="coerce").astype(np.float64)
    present = df[list(NUMERIC)].notna()
    flag("SCHEMA", symbol.isna() | (symbol.astype(str).str.strip() == ""), "empty symbol")
    flag("SCHEMA", day.isna(), "date is not ISO YYYY-MM-DD")
    flag("SCHEMA", (present & ~np.isfinite(num)).any(axis=1), "a value is not a finite number")
    flag("SCHEMA", num.volume.notna() & (num.volume % 1 != 0), "volume is not a whole number")
    flag("NULL_VALUE", num[list(REQUIRED)].isna().any(axis=1), "open, high, low, close or volume is null")
    lo, hi = np.minimum(num.open, num.close), np.maximum(num.open, num.close)
    flag("OHLC", (num.low > lo) | (hi > num.high), "not low <= min(open, close) <= max(open, close) <= high")
    flag("OHLC", num.volume < 0, "volume < 0")
    flag("NON_POSITIVE", (num[list(PRICES)] <= 0).any(axis=1), "a price is <= 0")
    flag("DUP_IN_BATCH", pd.DataFrame({"s": symbol, "d": iso}).duplicated(keep=False), "symbol and date repeat in the batch")
    if calendar is not None:
        dates = iso[day.notna()].unique()
        closed = {d for d in dates if not calendar.is_trading_day(d)}
        flag("NON_TRADING_DAY", iso.isin(closed) & (num.volume == 0), "zero-volume bar on a non-trading day")
    num.loc[num.prev_close <= 0, "prev_close"] = np.nan

    ok = pd.isna(reason)
    rejections = _rejections(_text(symbol), iso.to_numpy(), reason, detail)
    kept = num[ok].assign(symbol=symbol[ok], date=iso[ok])[list(BAR_COLS)].reset_index(drop=True)
    kept = kept.astype({"volume": np.int64, "symbol": object, "date": object})
    return kept, rejections + _jumps(kept, previous, actions, max_jump)


def _rejections(symbol: np.ndarray, date: np.ndarray, reason: np.ndarray, detail: np.ndarray) -> list[Rejection]:
    hit = np.flatnonzero(~pd.isna(reason))
    return [Rejection(str(symbol[i]), str(date[i]), reason[i], detail[i], "reject") for i in hit]


def _jumps(kept: pd.DataFrame, previous: pd.DataFrame | None, actions: Sequence[Action], max_jump: float) -> list[Rejection]:
    """JUMP warnings for kept rows, each close against the close before it (the previous kept row, else the stored row).

    A row with no close > 0 before it is skipped. A stored row on the date of a kept row (a re-run of that day) is left out."""
    if kept.empty:
        return []
    if previous is None or previous.empty:
        stored = pd.DataFrame({"symbol": pd.Series(dtype=object), "date": pd.Series(dtype=object), "close": pd.Series(dtype=np.float64)})
    else:
        stored = pd.DataFrame(
            {
                "symbol": previous.symbol.to_numpy(),
                "date": pd.to_datetime(previous.date, format="%Y-%m-%d").dt.strftime("%Y-%m-%d").to_numpy(),
                "close": pd.to_numeric(previous.close, errors="coerce").to_numpy(np.float64),
            }
        )
        stored = stored.sort_values("date", kind="stable").groupby("symbol", sort=False).tail(1)
    rows = kept[["symbol", "date", "close"]]
    stored = stored[stored.symbol.isin(rows.symbol)]
    stored = stored[~pd.MultiIndex.from_frame(stored[["symbol", "date"]]).isin(pd.MultiIndex.from_frame(rows[["symbol", "date"]]))]
    chain = pd.concat([stored.assign(row=-1), rows.assign(row=rows.index)], ignore_index=True) if not stored.empty else rows.assign(row=rows.index)
    chain = chain.sort_values(["symbol", "date"], kind="stable")
    before = chain.groupby("symbol", sort=False).close.shift(1)
    chain = chain.assign(before=before.where(before > 0))  # a close that is not > 0 (or null) counts as nothing before it
    chain = chain[chain.row >= 0]
    chain = chain.assign(move=chain.close / chain.before - 1.0)
    key = pd.MultiIndex.from_frame(chain[["symbol", "date"]])
    excused = {(a.symbol, a.ex_date) for a in actions if a.kind != "dividend"}
    acted = key.isin(list(excused)) if excused else np.zeros(len(chain), bool)
    left = chain.before
    if paid := [(a.symbol, a.ex_date, a.amount) for a in actions if a.kind == "dividend"]:
        amount = pd.DataFrame(paid, columns=["symbol", "date", "amount"]).groupby(["symbol", "date"]).amount.max()  # one a day; compare passes each source's
        left = left - amount.reindex(key).fillna(0.0).to_numpy()
        left = left.where(left > 0, chain.before)  # a dividend of the whole price explains nothing
    hit = chain[((chain.close / left - 1.0).abs() > max_jump).to_numpy() & ~acted].sort_values("row")
    return [
        Rejection(str(s), d, "JUMP", f"close {c:g} against {b:g} before it ({m:+.1%}) with no split, bonus or dividend that explains it", "warn")
        for s, d, c, b, m in zip(hit.symbol, hit.date, hit.close, hit.before, hit.move, strict=True)
    ]


def check_day(rows: pd.DataFrame, rules: dict) -> list[Rejection]:
    """Whole-market file checks: fewer than minStocksPerDay distinct symbols rejects the whole day (the caller asks the next source),
    but not a session known to have been halted (HALTED_SESSIONS).

    rows are the kept rows (check_bars' first result), not the raw file, so a file with enough stocks but many bad rows can fall short."""
    least = _rule(rules, "minStocksPerDay")
    if not isinstance(rows, pd.DataFrame):
        raise ValueError(f"rows must be a DataFrame, got {type(rows).__name__}")
    count = rows.symbol.nunique() if "symbol" in rows else 0
    if count >= least:
        return []
    dates = pd.to_datetime(rows["date"], format="%Y-%m-%d", errors="coerce").dropna() if "date" in rows else pd.Series(dtype="datetime64[ns]")
    day = dates.mode().iloc[0].strftime("%Y-%m-%d") if not dates.empty else ""
    if day in HALTED_SESSIONS:
        return []
    return [Rejection(DAY_SYMBOL, day, "SHORT_DAY", f"{count} stocks, fewer than {least:g}", "reject")]


def too_many_rejects(rejected: int, returned: int, rules: dict) -> bool:
    """Roll back a per-symbol history fetch when rejected rows (warnings not counted) are over rejectShareRollback of those returned."""
    return returned > 0 and rejected / returned > _rule(rules, "rejectShareRollback")
