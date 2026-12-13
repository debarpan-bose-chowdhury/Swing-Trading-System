"""Evaluation of a finished run: rolling windows against a taxed benchmark, the locked holdout, and the verdict.

Rolling windows are cut from one continuous post-tax equity curve (the walk-forward view of one run): each window starts with
whatever the strategy held. Window anchors are the curve's first date + k * step years (k = 0, 1, ...); a window runs from the
first date on or after its anchor to the last date on or before anchor + years, and only windows whose anchor + years is on or
before the curve's last date are kept (a 10-year curve gives 8 three-year windows stepped 1 year).

In each window the benchmark is a buy-and-hold of its pre-tax total-return curve over the window, bought with the strategy's
post-tax value at the window start and taxed on exit at the window end (backtest.tax.buy_and_hold_after_tax), so both sides
start with the same money, both pay tax, and the long-term exemption is on the run's scale. CAGR and maxDrawdown follow the
analyzer's conventions (backtest.engine.analyzer), so the window table agrees with the report.

The holdout file (backtest/holdout.json, committed) pins the holdout start when it is first needed and records every opening
per strategy name; a later opening needs a reason. The verdict passes only when the strategy beats the benchmark in at least
`share` of the windows AND on the holdout.
"""

import json
import os
import tempfile
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from app.risk import evaluator
from app.risk.evaluator import num
from backtest.engine.analyzer import cagr, date_series
from backtest.tax import buy_and_hold_after_tax

HOLDOUT_DAYS = 730  # the holdout is the last 730 calendar days of data when the file's start is first set
WINDOW_COLS = ["start", "end", "cagr", "maxDrawdown", "benchCagr", "excess", "won"]
ENTRY_KEYS = ("date", "version", "configHash", "reason", "result")


def _plus_years(d: date, years: int) -> date:
    """d + years calendar years; 29 February falls back to 28 February in a non-leap year."""
    try:
        return d.replace(year=d.year + years)
    except ValueError:
        return d.replace(year=d.year + years, day=28)


def _spans(first: date, last: date, years: int, step: int) -> list[tuple[date, date]]:
    """(anchor, anchor + years) for anchors first + k * step years, k = 0, 1, ..., while anchor + years is on or before last."""
    if years < 1 or step < 1:
        raise ValueError(f"window years and step must be at least 1 (got {years}, {step})")
    out, k = [], 0
    while (stop := _plus_years(anchor := _plus_years(first, k * step), years)) <= last:
        out.append((anchor, stop))
        k += 1
    return out


def _max_drawdown(curve: pd.Series, days: int) -> float | None:
    """The analyzer's maxDrawdown (evaluator.perf on the daily returns: the running peak starts at the second value)."""
    return evaluator.perf(curve.pct_change().dropna(), 0.0, days=days).get("maxDrawdown")


def windows(post_tax: pd.Series, bench_curve: pd.Series, schedule: list[dict], years: int = 3, step: int = 1, *,
            days: int = evaluator.DAYS) -> pd.DataFrame:
    """Rolling windows of the post-tax curve against the taxed buy-and-hold benchmark (see the module text).

    post_tax: the strategy's post-tax NAV indexed by date (ISO text or DatetimeIndex). bench_curve: the benchmark's PRE-tax
    total-return curve indexed by date. schedule: the tax schedule (backtest.json tax.schedule). days: trading days per year for
    the CAGR, as the analyzer. Columns: start, end (ISO dates), cagr, maxDrawdown (a negative fraction), benchCagr,
    excess (cagr - benchCagr), won (excess > 0). Values rounded to 6 decimals like the analyzer; a figure that cannot be
    computed (a window with fewer than two values) is None and such a window is not won. Raises ValueError when the benchmark
    has no value in a window (from buy_and_hold_after_tax).
    """
    curve, bench = date_series(post_tax), date_series(bench_curve)
    rows = []
    if len(curve):
        first, last = date.fromisoformat(curve.index[0]), date.fromisoformat(curve.index[-1])
        for anchor, stop in _spans(first, last, years, step):
            w = curve[(curve.index >= anchor.isoformat()) & (curve.index <= stop.isoformat())]
            if w.empty:
                continue
            start, end = w.index[0], w.index[-1]
            b = buy_and_hold_after_tax(bench, start, end, schedule, capital=float(w.iloc[0]))
            cs, cb = cagr(w, days), cagr(b, days)
            excess = num(cs - cb) if cs is not None and cb is not None else None
            rows.append({"start": start, "end": end, "cagr": num(cs) if cs is not None else None, "maxDrawdown": _max_drawdown(w, days),
                         "benchCagr": num(cb) if cb is not None else None, "excess": excess, "won": excess is not None and excess > 0})
    return pd.DataFrame(rows, columns=WINDOW_COLS)


class HoldoutError(RuntimeError):
    """A holdout opening that the lock refuses."""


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
        data = json.loads(self.path.read_text(encoding="utf-8"))
        return {"start": data.get("start"), "strategies": data.get("strategies") or {}}

    def _save(self, data: dict) -> None:
        clean = {"start": data["start"],
                 "strategies": {name: [{k: o.get(k) for k in ENTRY_KEYS} for o in data["strategies"][name]]
                                for name in sorted(data["strategies"])}}
        text = json.dumps(clean, indent=2, ensure_ascii=False) + "\n"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{self.path.name}.", suffix=".tmp", dir=self.path.parent)
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                f.write(text)
                f.flush()
                os.fsync(f.fileno())  # on disk before the replace, so a crash leaves the old file or the new one
            os.chmod(tmp, 0o644)  # mkstemp creates it readable by the owner only; the file is committed and shared
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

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


def verdict(windows_df: pd.DataFrame, holdout_excess: float | None, share: float) -> dict:
    """{"windows": "passed"|"failed", "windowShare": won / windows or None, "holdout": "passed"|"failed"|"not opened", "pass": bool}.

    Windows pass when windowShare >= share; with no windows windowShare is None and windows fail. The holdout passes when its
    excess over the taxed benchmark is > 0, and reads "not opened" when holdout_excess is None. pass needs both.
    """
    n = len(windows_df)
    window_share = int(windows_df["won"].astype(bool).sum()) / n if n else None
    win = "passed" if window_share is not None and window_share >= share else "failed"
    hold = "not opened" if holdout_excess is None else ("passed" if holdout_excess > 0 else "failed")
    return {"windows": win, "windowShare": num(window_share) if window_share is not None else None, "holdout": hold,
            "pass": win == "passed" and hold == "passed"}
