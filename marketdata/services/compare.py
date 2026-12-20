"""verify: the source test inside the module (guide.md §8).

run_compare asks the sources through the real providers (config.build_sources, so what is measured is what the module uses) for the
same stocks and sessions, and writes under out (default <home>/verify/<YYYYMMDD-HHMMSS>):

  summary.md      the numbers to read, ending with a suggested source order per data set and the numbers behind it (config is never
                  changed: the order is Deba's to accept or change)
  results.json    every number
  requests.csv    one row per request a source sent (HttpClient's call records, one row per yfinance download), tagged with its phase
  mismatches.csv  each value two sources disagree on (agreement.compare), stock bars and index bars

Phases: setup (holidays for the calendar, the stock list) -> daily (the newest final session for every stock) -> backfill (every
session of the `years` window from the whole-market sources; the whole window's history of SAMPLE stocks spread over the list from the
per-stock ones, which ask one stock a call) -> index (config indices and SENSEX) -> actions (each source's splits and dividends, and
the splits NSE's prev_close implies) -> depth (the earliest session each source serves) -> stress (stress=True only). The numbers
(quality by the validation rules, coverage, agreement, actions agreement, raw or adjusted prices at each split) are worked out after.

The NSE files come from the network, never from the backtest's bhavcopy cache or the store's cache, so their speed is the network's;
they are cached for the run in out/.cache (so the actions and index phases don't download a day twice), removed at the end. Each
call is retried as the router retries (ratelimit.retry) and its retries and rate-limit refusals are counted; a source that pauses
(breaker open, refused login) is not asked again, and one that fails quality.maxFailuresInRow asks in a row is not asked again in that
phase. Sessions no whole-market source has a file for are listed (a holiday the calendar lacks shows there).

stress steps each source's call rate up through STRESS_SHARES of its declared limit (config limits: max(1 / callsPerSecond,
minGapSeconds) between calls) and never above it, so it can't exceed a documented limit; it stops at the first rate-limit refusal and
waits BACKOFF_SECONDS. The source's own token bucket paces it too.

Read-only: SmartAPI is asked only for login, candles, the scrip master and logout (the provider has no other endpoint). No secret
value is written: HttpClient redacts the URLs, error texts carry codes, the login body (the MPIN's only place) is not recorded, and
every text verify writes is scrubbed of the secret values in env of SCRUB_MIN characters or more (never a shorter one: see scrubber).

verify holds the store's writer lock for the whole run (Busy, exit 2, when an update or backfill holds it), so it never shares the
sources' limits, or SmartAPI's breaker, with a running update. A source paused (breaker open, refused login) or stopped in a phase
is reported per phase (results.json states and paused, the summary's skipped column and its list of sources not fully measured)
and is not ranked in the suggested order of a data set it wasn't fully measured for; a data set is marked chosen in the block to
paste only when every source config names for it was measured.
"""

import copy
import csv
import io
import itertools
import json
import logging
import math
import re
import shutil
import statistics
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from marketdata import config
from marketdata.config import CalendarRef, SourceSet, orders
from marketdata.core.adjust import implied_actions
from marketdata.core.calendar import IST, Calendar
from marketdata.core.models import BAR_COLS, Action, Instrument
from marketdata.core.ports import CorporateActions, DailyBars, IndexBars
from marketdata.core.validate import check_bars
from marketdata.credentials import CREDENTIALS, unset
from marketdata.errors import Busy, NoData, NotPublished, Paused, RateLimited, SourceError
from marketdata.files import write_text_atomic
from marketdata.providers.http import CallRecord
from marketdata.providers.yahoo import BLOCK
from marketdata.services import ratelimit
from marketdata.services.agreement import compare
from marketdata.services.routing import Router
from marketdata.storage.duckdb_store import inside_repo
from marketdata.storage.lock import WriterLock

if TYPE_CHECKING:
    import requests

SERIES = ("EQ", "BE", "BZ")
SENSEX = "SENSEX"
SAMPLE = 50  # stocks whose whole history a per-stock source is asked for (one call a stock: Yahoo's is 15 s)
DEPTH_SYMBOLS = ("RELIANCE", "TCS", "INFY", "HDFCBANK", "ITC")
DEPTH_PROBES = ("2000-01-03", "2005-01-03", "2007-09-17", "2010-01-04", "2015-01-05")
DEPTH_SPAN = 30  # days a per-stock depth probe asks for
STRESS_SHARES = (0.25, 0.5, 0.75, 1.0)  # of the declared rate; never above 1
STRESS_LEVEL_SECONDS = 20.0  # about how long a level runs
STRESS_CALLS = (3, 20)  # the fewest and most calls a level makes
STRESS_DAYS = 80  # sessions before the window a whole-market source is stressed on (not in its memo or the run's cache)
BACKOFF_SECONDS = 60.0
MAX_IN_ROW = 5  # when config quality has no maxFailuresInRow
ACTION_TOL = 0.01  # two split ratios or dividend amounts agree within this share
PHASES = ("daily", "backfill", "index", "actions", "depth", "stress")
PRICE_COLS = ("open", "high", "low", "close", "volume")
KEY = ["symbol", "date"]
CACHE = ".cache"
REQUEST_COLS = ("at", "source", "phase", "url", "status", "bytes", "seconds", "outcome")
MISMATCH_COLS = ("pair", "symbol", "date", "column", "a", "b", "rel_diff")
MEASURED = ("dailyBars", "indexBars", "corporateActions")
NEEDS = {"dailyBars": ("daily", "backfill"), "indexBars": ("index",), "corporateActions": ("actions",)}  # the phases each is measured in
SCRUB_MIN = 8  # secret values at least this long are scrubbed from every text verify writes; shorter ones never are (see scrubber)

log = logging.getLogger("marketdata.verify")


# ---------------------------------------------------------------------------------------------------------------------------------
# Recording
# ---------------------------------------------------------------------------------------------------------------------------------
def scrubber(env: Mapping[str, str]) -> Callable[[object], str]:
    """A function that turns a value into text with every secret value in env (config.SECRET_NAMES) of SCRUB_MIN characters or more
    replaced, as a second guard behind the providers, which never echo a secret. A shorter value (the 4-digit MPIN) is never replaced:
    as a substring it sits in dates and numbers, and the places it was cut from would give it away. It never reaches an output: it
    travels only in SmartAPI's login body, which is not recorded."""
    values = sorted({env[n].strip() for n in config.SECRET_NAMES if not unset(env.get(n))}, key=len, reverse=True)
    values = [v for v in values if len(v) >= SCRUB_MIN]

    def scrub(text: object) -> str:
        out = str(text)
        for value in values:
            out = out.replace(value, "redacted")
        return out

    return scrub


class Recorder:
    """HttpClient's on_call: each CallRecord becomes a requests.csv row, tagged with the phase running and its URL scrubbed."""

    def __init__(self, scrub: Callable[[object], str] = str):
        self.phase = "setup"
        self.rows: list[dict] = []
        self._scrub = scrub

    def __call__(self, record: CallRecord) -> None:
        self.rows.append(
            {
                "at": datetime.now(IST).isoformat(timespec="seconds"),
                "source": record.source,
                "phase": self.phase,
                "url": self._scrub(record.url),
                "status": "" if record.status is None else record.status,
                "bytes": record.bytes,
                "seconds": round(record.seconds, 3),
                "outcome": record.outcome,
            }
        )

    def of(self, source: str, phase: str) -> list[dict]:
        return [r for r in self.rows if r["source"] == source and r["phase"] == phase]


FAILED = re.compile(r"failed download", re.I)
FAILED_HEAD = re.compile(r"^\s*\d+ failed downloads?:?\s*$", re.I)
NOT_SERVED = re.compile(r"possibly delisted|no (?:price )?data found|no timezone found|PricesMissing|TzMissing", re.I)


class FailedDownload(Exception):
    """A yfinance download that logged a failure (not a block, not a ticker it doesn't serve) and returned no rows."""


class _Blocked(logging.Handler):
    """yfinance logs rate limits and failed downloads instead of raising them; listen for them while a download runs. failed counts
    the tickers that failed (a network error, say), no_data those it doesn't serve (possibly delisted, no price data)."""

    def __init__(self):
        super().__init__()
        self.blocked = False
        self.failed = 0
        self.no_data = 0

    def emit(self, record: logging.LogRecord) -> None:
        text = record.getMessage()
        if BLOCK.search(text):
            self.blocked = True
            return
        if record.levelno < logging.ERROR and not FAILED.search(text):
            return
        lines = [line for line in text.splitlines() if line.strip() and not FAILED_HEAD.match(line)] or [text]
        for line in lines:
            if NOT_SERVED.search(line):
                self.no_data += 1
            else:
                self.failed += 1


def recorded_download(on_call: Callable[[CallRecord], None], download: Callable[..., pd.DataFrame] | None = None,
                      clock: Callable[[], float] | None = None) -> Callable[..., pd.DataFrame]:
    """yfinance.download (or download) wrapped so each download is reported to on_call as a CallRecord: Yahoo's provider opens its own
    connections, so HttpClient never sees them. The outcome is rate_limited when yfinance logs or raises a block; error when it raises
    anything else (which is raised on) or logs a failed ticker; no_data when it logs only tickers it doesn't serve. A download that
    logged a failure and returned no rows raises FailedDownload, so the provider reports it as a SourceError instead of a clean empty
    answer (yfinance swallows network errors); one that returned rows for some tickers is kept, its failure recorded."""

    def run(tickers: str | list[str], **kw: object) -> pd.DataFrame:
        fn = download
        if fn is None:
            import yfinance  # noqa: PLC0415 - optional at import time, as in the provider

            fn = yfinance.download
        handler, yf_log = _Blocked(), logging.getLogger("yfinance")
        tick = clock or time.perf_counter
        start, outcome = tick(), "ok"
        yf_log.addHandler(handler)
        try:
            got = fn(tickers, **kw)
            if handler.failed and not handler.blocked and (got is None or not len(got)):
                raise FailedDownload(f"{handler.failed} ticker(s) failed")
            return got
        except Exception as exc:
            outcome = "rate_limited" if BLOCK.search(f"{type(exc).__name__} {exc}") else "error"
            raise
        finally:
            yf_log.removeHandler(handler)
            if handler.blocked:
                outcome = "rate_limited"
            elif outcome == "ok" and handler.failed:
                outcome = "error"
            elif outcome == "ok" and handler.no_data:
                outcome = "no_data"
            span = " ".join(f"{k}={kw[k]}" for k in ("start", "end", "period") if kw.get(k))
            n = len(tickers.split()) if isinstance(tickers, str) else len(tickers)
            on_call(CallRecord("yahoo", f"yfinance download {n} ticker(s) {span}".strip(), None, 0, tick() - start, outcome))

    return run


@dataclass
class Meter:
    """One source's asks in one phase: port calls, rows served, asks answered with an empty frame, seconds, retries, rate-limit
    refusals (each try), failed asks (after retries), asks answered with no data (NoData, NotPublished), and asks not made (source
    paused or stopped)."""

    asks: int = 0
    rows: int = 0
    empty: int = 0
    seconds: float = 0.0
    retries: int = 0
    limit_hits: int = 0
    errors: int = 0
    no_data: int = 0
    skipped: int = 0


class Verify:
    """Asks sources and keeps the score: a Meter per (source, phase), each phase's wall time per source, the errors (scrubbed) and the
    sources paused for the run. clock (seconds, monotonic) and sleep are for tests; None resolves time.perf_counter / time.sleep."""

    def __init__(self, recorder: Recorder, *, clock: Callable[[], float] | None = None, sleep: Callable[[float], None] | None = None,
                 scrub: Callable[[object], str] = str, max_in_row: int = MAX_IN_ROW):
        self.recorder = recorder
        self.clock = clock
        self.sleep = sleep
        self.scrub = scrub
        self.max_in_row = max_in_row
        self.meters: dict[tuple[str, str], Meter] = {}
        self.walls: dict[tuple[str, str], float] = {}
        self.errors: list[str] = []
        self.paused: dict[str, str] = {}
        self.paused_in: dict[str, str] = {}  # the phase each paused source paused in
        self.last = ""  # the outcome of the last ask: ok, no_data, error or skipped
        self._in_row: Counter = Counter()
        self._stopped: set[tuple[str, str]] = set()

    def now(self) -> float:
        return (self.clock or time.perf_counter)()

    def pause(self, seconds: float) -> None:
        (self.sleep or time.sleep)(seconds)

    def meter(self, name: str) -> Meter:
        return self.meters.setdefault((name, self.recorder.phase), Meter())

    def note(self, text: str) -> None:
        line = self.scrub(text)
        log.warning("verify: %s", line)
        self.errors.append(line)

    @contextmanager
    def timing(self, name: str) -> Iterator[None]:
        start = self.now()
        try:
            yield
        finally:
            key = (name, self.recorder.phase)
            self.walls[key] = self.walls.get(key, 0.0) + self.now() - start

    def ask(self, name: str, label: str, fn: Callable[[], object]) -> object | None:
        """fn()'s answer, retried as the router retries; None when it failed, answered no data, or was not made."""
        phase, m = self.recorder.phase, self.meter(name)
        if name in self.paused or (name, phase) in self._stopped:
            m.skipped += 1
            self.last = "skipped"
            return None
        tries = 0

        def once():
            nonlocal tries
            tries += 1
            try:
                return fn()
            except RateLimited:
                m.limit_hits += 1
                raise

        start, error = self.now(), None
        try:
            data = ratelimit.retry(once, sleep=self.sleep)
        except Exception as exc:  # a measurement run carries on past any single failure
            data, error = None, exc
        m.asks += 1
        m.seconds += self.now() - start
        m.retries += max(0, tries - 1)
        if error is None:
            m.rows += len(data) if isinstance(data, pd.DataFrame | list | dict) else 0
            m.empty += int(isinstance(data, pd.DataFrame) and data.empty)
            self._in_row[(name, phase)] = 0
            self.last = "ok"
            return data
        self._failed(name, phase, label, m, error)
        return None

    def _failed(self, name: str, phase: str, label: str, m: Meter, error: Exception) -> None:
        if isinstance(error, NoData | NotPublished):
            m.no_data += 1
            self.last = "no_data"
            return
        m.errors += 1
        self.last = "error"
        # a SourceError's text holds codes and redacted URLs; anything else keeps only its type (its message may hold a URL)
        self.note(f"{name} {phase} {label}: {type(error).__name__}" + (f": {error}" if isinstance(error, SourceError) else ""))
        if isinstance(error, Paused):
            self.paused[name] = self.scrub(error.reason)
            self.paused_in[name] = phase
            return
        self._in_row[(name, phase)] += 1
        if self._in_row[(name, phase)] >= self.max_in_row:
            self._stopped.add((name, phase))
            self.note(f"{name} {phase}: stopped after {self.max_in_row} failures in a row; not asked again in this phase")

    def state(self, name: str, phase: str) -> dict:
        """How fully a source was measured in a phase: measured; paused (in this phase: asked, then not asked again); skipped (paused
        in an earlier phase: not asked); stopped (failures in a row); not asked. reason says why for all but measured."""
        m = self.meters.get((name, phase), Meter())
        if (name, phase) in self._stopped:
            return {"state": "stopped", "reason": f"stopped in {phase} after {self.max_in_row} failure(s) in a row"}
        if name in self.paused and (self.paused_in[name] == phase or m.skipped):
            where = self.paused_in[name]
            return {"state": "paused" if where == phase else "skipped", "reason": f"paused in {where}: {self.paused[name]}"}
        if not m.asks:
            return {"state": "not asked", "reason": f"not asked in {phase}"}
        return {"state": "measured", "reason": ""}


# ---------------------------------------------------------------------------------------------------------------------------------
# Window, stocks and the sources verify builds
# ---------------------------------------------------------------------------------------------------------------------------------
def window(calendar: Calendar | CalendarRef, now: datetime, years: int, final_after: str = "20:00") -> tuple[str, str, list[str]]:
    """(first session, newest final session, every session between): the `years` before the newest final session as of now."""
    end = calendar.last_final_session(now, final_after)
    days = [d.isoformat() for d in calendar.days(end - timedelta(days=round(365.25 * years)), end)]
    return days[0], end.isoformat(), days


def stock_list(instruments: Iterable[Instrument], limit: int | None = None) -> list[str]:
    """The stocks (series EQ, BE, BZ) of an instrument list, sorted, the first `limit` of them."""
    out = sorted({i.symbol for i in instruments if i.kind == "equity" and (i.series is None or i.series in SERIES)})
    return out[:limit] if limit else out


def sample_of(symbols: list[str], n: int) -> list[str]:
    """n symbols spread evenly over the list (all of them when it is no longer)."""
    if len(symbols) <= n:
        return list(symbols)
    return [symbols[i * len(symbols) // n] for i in range(n)]


def verify_config(cfg: dict, cache: Path) -> dict:
    """A copy of cfg whose NSE files come from the network: no local bhavcopy folders, and a cache of this run's own."""
    out = copy.deepcopy(cfg)
    out["nseFiles"]["localDirs"] = []
    out["nseFiles"]["cacheDir"] = str(cache)
    return out


def default_sources(cfg: dict) -> list[str]:
    """Every source config names for a data set verify measures (MEASURED), in config.SOURCE_NAMES order."""
    named = {n for d in MEASURED for n in orders(cfg).get(d, [])}
    return [n for n in config.SOURCE_NAMES if n in named]


def _builder(now: datetime, download: Callable[..., pd.DataFrame] | None, clock: Callable[[], float] | None, sleep: Callable[[float], None] | None,
             session: "requests.Session | None" = None) -> Callable[[dict, Mapping[str, str], CalendarRef, Recorder], SourceSet]:
    def build(cfg: dict, env: Mapping[str, str], calendar: CalendarRef, on_call: Recorder) -> SourceSet:
        return config.build_sources(
            cfg,
            env,
            calendar=calendar,
            now=lambda: now,
            on_call=on_call,
            session=session,
            download=recorded_download(on_call, download, clock),
            clock=clock,
            sleep=sleep,
        )

    return build


# ---------------------------------------------------------------------------------------------------------------------------------
# Measures
# ---------------------------------------------------------------------------------------------------------------------------------
def _bars() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype=object if c in ("symbol", "date") else float) for c in BAR_COLS})


def _concat(frames: list[pd.DataFrame | None]) -> pd.DataFrame:
    frames = [f[list(BAR_COLS)] for f in frames if f is not None and len(f)]
    return pd.concat(frames, ignore_index=True) if frames else _bars()


def _cut(df: pd.DataFrame | None, symbols: set[str]) -> pd.DataFrame | None:
    return None if df is None or not len(df) else df[df.symbol.isin(symbols)]


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, max(0, math.ceil(q * len(s)) - 1))]


def speed(meter: Meter, requests: list[dict], wall: float | None) -> dict:
    """One source's speed in one phase, from its Meter, its requests.csv rows and the phase's wall seconds."""
    lat = [float(r["seconds"]) for r in requests]
    return {
        "wall_seconds": None if wall is None else round(wall, 1),
        "asks": meter.asks,
        "rows": meter.rows,
        "empty": meter.empty,
        "rows_per_second": round(meter.rows / wall, 1) if wall else None,
        "requests": len(requests),
        "failed_requests": sum(r["outcome"] not in ("ok", "warm_up", "no_data") for r in requests),
        "rate_limited_requests": sum(r["outcome"] == "rate_limited" for r in requests),
        "limit_hits": meter.limit_hits,
        "retries": meter.retries,
        "errors": meter.errors,
        "no_data": meter.no_data,
        "skipped": meter.skipped,
        "latency_p50": round(statistics.median(lat), 3) if lat else None,
        "latency_p95": round(_pct(lat, 0.95), 3) if lat else None,
        "megabytes": round(sum(int(r.get("bytes") or 0) for r in requests) / 1e6, 2),
    }


def _quality(frame: pd.DataFrame | None, asked: list[str], sessions: list[str], rules: dict, calendar: Calendar | CalendarRef,
             actions: Iterable[Action] = ()) -> tuple[dict, pd.DataFrame]:
    raw = frame if frame is not None and len(frame) else _bars()
    kept, found = check_bars(raw, None, list(actions), rules, calendar) if len(raw) else (_bars(), [])
    rejected = Counter(r.rule for r in found if r.severity == "reject")
    expected = set(sessions)
    missing: dict[str, int] = {}
    for symbol, g in kept.groupby("symbol"):
        have = set(g.date)
        miss = len({d for d in expected if d >= min(have)} - have)  # the sessions after the stock's first row
        if miss:
            missing[str(symbol)] = miss
    out = {
        "stocks_asked": len(asked),
        "stocks_returned": int(kept.symbol.nunique()),
        "rows": len(raw),
        "kept": len(kept),
        "rejected": dict(sorted(rejected.items())),
        "rejected_rows": sum(rejected.values()),
        "jump_warnings": sum(r.rule == "JUMP" for r in found),
        "missing_stock_days": sum(missing.values()),
        "worst_missing": dict(sorted(missing.items(), key=lambda kv: (-kv[1], kv[0]))[:5]),
        "rows_on_non_trading_days": int((~kept.date.isin(expected)).sum()),
        "latest": kept.date.max() if len(kept) else None,
    }
    return out, kept


def quality(frame: pd.DataFrame | None, asked: list[str], sessions: list[str], rules: dict, calendar: Calendar | CalendarRef,
            actions: Iterable[Action] = ()) -> dict:
    """One source's bars judged by the validation rules (core.validate.check_bars: rejections by rule, JUMP warnings with the actions
    excusing a move), with the stock-days missing after each stock's first row and the rows dated on no session."""
    return _quality(frame, asked, sessions, rules, calendar, actions)[0]


def coverage(kept: pd.DataFrame | None, symbols: list[str], sessions: list[str]) -> float:
    """The share of symbols x sessions with a row."""
    if kept is None or not len(kept) or not symbols or not sessions:
        return 0.0
    rows = kept[kept.symbol.isin(symbols) & kept.date.isin(sessions)].drop_duplicates(KEY)
    return round(len(rows) / (len(symbols) * len(sessions)), 6)


def agreement(frames: Mapping[str, pd.DataFrame | None], price_tol: float, volume_tol: float) -> tuple[dict, pd.DataFrame]:
    """Each pair of sources (names sorted) compared on their common stock-days (agreement.compare): matched, agreeing, the share,
    each column's share within tolerance; and the mismatching values (MISMATCH_COLS) of every pair."""
    named = {n: f for n, f in frames.items() if f is not None and len(f)}
    out, bad = {}, []
    for a, b in itertools.combinations(sorted(named), 2):
        rep = compare(named[a], named[b], price_tol, volume_tol)
        cols = [c for c in PRICE_COLS if c in named[a].columns and c in named[b].columns]
        mism = rep.mismatches
        share = None if not rep.matched else round(rep.share, 4)
        columns = {c: round(1 - len(mism[mism.column == c][KEY].drop_duplicates()) / rep.matched, 4) if rep.matched else None for c in cols}
        pair = f"{a} vs {b}"
        out[pair] = {
            "matched": rep.matched,
            "agreeing": rep.agreeing,
            "share": share,
            "columns": columns,
            "mismatch_stocks": int(mism.symbol.nunique()),
            "max_rel_diff": round(float(mism.rel_diff.max()), 4) if len(mism) else 0.0,
        }
        if len(mism):
            bad.append(mism.assign(pair=pair))
    mismatches = pd.concat(bad, ignore_index=True)[list(MISMATCH_COLS)] if bad else pd.DataFrame(columns=list(MISMATCH_COLS))
    return out, mismatches


def _splits(actions: Iterable[Action], symbols: set[str]) -> dict[tuple[str, str], float]:
    return {(a.symbol, a.ex_date): a.ratio for a in actions if a.kind in ("split", "bonus") and a.symbol in symbols}


def _dividends(actions: Iterable[Action], symbols: set[str]) -> dict[tuple[str, str], float]:
    return {(a.symbol, a.ex_date): a.amount for a in actions if a.kind == "dividend" and a.symbol in symbols}


def _close(x: float, y: float, tol: float = ACTION_TOL) -> bool:
    return abs(x / y - 1) <= tol if y else x == y


def actions_agreement(
    found: Mapping[str, list[Action]],
    covered: Mapping[str, set[str]],
    implied: list[Action],
    universe: set[str],
    sample: set[str],
    *,
    own_prev_close: Iterable[str] = (),
) -> dict:
    """Corporate actions per source (splits and bonuses, dividends, and both on the sample's stocks, which every source was asked
    for), each pair of sources on the stocks both were asked for (sorted names), and how many of each source's splits NSE's
    prev_close shows (implied, on the same ex-date with the same ratio).

    Per source, of its actions on the sample's stocks: confirmed, those another source gives on the same ex-date with the same ratio
    or amount (within ACTION_TOL), or for a split NSE's prev_close shows, except for own_prev_close (the sources whose bars the
    prev_close came from: their splits are built from it, so it can't confirm them); differs, those another source gives on the same
    ex-date with another ratio or amount, and nobody confirms."""
    shown, own = _splits(implied, universe), set(own_prev_close)
    out = {"sources": {}, "pairs": {}, "prev_close": {}}
    for name, acts in found.items():
        sp, dv = _splits(acts, covered[name]), _dividends(acts, covered[name])
        on = sample & covered[name]
        mine_s, mine_d = _splits(acts, on), _dividends(acts, on)
        others = [o for o in found if o != name]
        theirs_s = [_splits(found[o], on & covered[o]) for o in others] + ([] if name in own else [shown])
        theirs_d = [_dividends(found[o], on & covered[o]) for o in others]
        confirmed = differs = 0
        for mine, theirs in ((mine_s, theirs_s), (mine_d, theirs_d)):
            for key, value in mine.items():
                given = [t[key] for t in theirs if key in t]
                agrees = any(_close(value, g) for g in given)
                confirmed += int(agrees)
                differs += int(bool(given) and not agrees)
        out["sources"][name] = {
            "stocks": len(covered[name]),
            "splits": len(sp),
            "dividends": len(dv),
            "found_on_sample": len(mine_s) + len(mine_d),
            "confirmed": confirmed,
            "differs": differs,
        }
        if implied:
            mine = {k: r for k, r in sp.items() if k[0] in universe}
            shows = sum(k in shown and _close(r, shown[k]) for k, r in mine.items())
            out["prev_close"][name] = {"splits": len(mine), "shown": shows, "own": name in own}
    for a, b in itertools.combinations(sorted(found), 2):
        common = covered[a] & covered[b]
        sa, sb = _splits(found[a], common), _splits(found[b], common)
        da, db = _dividends(found[a], common), _dividends(found[b], common)
        both_s, both_d = set(sa) & set(sb), set(da) & set(db)
        out["pairs"][f"{a} vs {b}"] = {
            "stocks": len(common),
            "splits_a": len(sa),
            "splits_b": len(sb),
            "splits_both": len(both_s),
            "split_ratio_differs": sum(not _close(sa[k], sb[k]) for k in both_s),
            "dividends_a": len(da),
            "dividends_b": len(db),
            "dividends_both": len(both_d),
            "dividend_amount_differs": sum(not _close(da[k], db[k]) for k in both_d),
        }
    return out


def split_check(splits: Iterable[Action], frames: Mapping[str, pd.DataFrame | None]) -> list[dict]:
    """For each split or bonus (one row per symbol and ex-date; found_by names who reported it): does each source's bars show the
    raw jump on the ex-date (close the session before over open on it, within 25% of the ratio: "unadjusted") or a smooth series
    ("adjusted")? The module expects raw prices from every source."""
    rows: dict[tuple[str, str], dict] = {}
    for a in splits:
        if a.kind not in ("split", "bonus"):
            continue
        row = rows.setdefault((a.symbol, a.ex_date), {"symbol": a.symbol, "date": a.ex_date, "ratio": a.ratio, "found_by": []})
        if a.source not in row["found_by"]:
            row["found_by"].append(a.source)
    for row in rows.values():
        for name, df in frames.items():
            g = df[df.symbol == row["symbol"]].sort_values("date") if df is not None and len(df) else _bars()
            before, on = g[g.date < row["date"]].tail(1), g[g.date == row["date"]]
            if before.empty or on.empty or not float(on.open.iloc[0]):
                row[name] = "no data"
                continue
            jump = float(before.close.iloc[0]) / float(on.open.iloc[0])
            row[name] = f"jump x{jump:.2f} ({'unadjusted' if abs(jump / row['ratio'] - 1) < 0.25 else 'adjusted'})"
    return list(rows.values())


def depth_probe(v: Verify, name: str, source: DailyBars) -> dict:
    """How far back a DailyBars source goes: DEPTH_PROBES asked oldest first (a whole-market source for its file, a per-stock one for
    DEPTH_SPAN days of DEPTH_SYMBOLS[0]), stopping at the first served; earliest is that answer's first date."""
    out = {"declared_start": source.limits.history_start, "earliest": None, "probes": {}}
    for probe in DEPTH_PROBES:
        if getattr(source, "whole_market", False) is True:
            df = v.ask(name, f"bars {probe}", lambda p=probe: source.bars(p, None))
            hit = 0 if df is None else int(df.symbol.isin(DEPTH_SYMBOLS).sum())
            text = f"{len(df)} stock(s), {hit} of {len(DEPTH_SYMBOLS)} probe stocks" if df is not None and len(df) else None
        else:
            stop = (date.fromisoformat(probe) + timedelta(days=DEPTH_SPAN)).isoformat()
            df = v.ask(name, f"history {DEPTH_SYMBOLS[0]} {probe}", lambda p=probe, s=stop: source.history(DEPTH_SYMBOLS[0], p, s))
            text = f"{len(df)} row(s) from {df.date.min()}" if df is not None and len(df) else None
        if text is None:
            out["probes"][probe] = "no data" if v.last in ("ok", "no_data") else v.last
            continue
        out["probes"][probe] = text
        out["earliest"] = str(df.date.min())
        break
    return out


def stress_source(v: Verify, name: str, source: DailyBars | IndexBars | CorporateActions, asks: Iterator[tuple[str, Callable[[], object]]],
                  shares: tuple[float, ...] = STRESS_SHARES) -> dict:
    """Call a source at rising shares of its declared rate (each share <= 1: the gap between the end of one call and the start of the
    next is never below max(1 / calls_per_second, min_gap_seconds)), STRESS_LEVEL_SECONDS a level, no retries. Stops at the first
    rate-limit refusal (or pause) and waits BACKOFF_SECONDS; stops when asks runs out. A no-data answer counts as ok (served)."""
    if name in v.paused:
        return {"skipped": v.paused[name]}
    declared = max(1.0 / source.limits.calls_per_second, source.limits.min_gap_seconds)
    out = {"declared_gap_seconds": round(declared, 3), "levels": [], "highest_clean_share": None, "first_limited_share": None}
    m, last = v.meter(name), None
    for asked in shares:
        share = min(asked, 1.0)
        gap = declared / share
        n = int(min(STRESS_CALLS[1], max(STRESS_CALLS[0], round(STRESS_LEVEL_SECONDS / gap))))
        level = {"share": share, "gap_seconds": round(gap, 3), "calls": 0, "ok": 0, "rate_limited": 0, "errors": 0}
        start, stop, ran_out = v.now(), False, False
        for _ in range(n):
            label, call = next(asks, (None, None))
            if call is None:
                ran_out = True
                break
            if last is not None and (wait := last + gap - v.now()) > 0:
                v.pause(wait)
            level["calls"] += 1
            m.asks += 1
            try:
                call()
                level["ok"] += 1
            except (NoData, NotPublished):  # answered without a refusal: no file that day
                level["ok"] += 1
            except (RateLimited, Paused) as exc:
                level["rate_limited"] += 1
                m.limit_hits += 1
                v.note(f"{name} stress {label}: {type(exc).__name__}: {exc}")
                stop = True
            except Exception as exc:  # anything else is counted, and the level goes on
                level["errors"] += 1
                m.errors += 1
                v.note(f"{name} stress {label}: {type(exc).__name__}" + (f": {exc}" if isinstance(exc, SourceError) else ""))
            finally:
                last = v.now()
            if stop:
                break
        level["seconds"] = round(v.now() - start, 1)
        out["levels"].append(level)
        if stop:
            out["first_limited_share"] = share
            v.pause(BACKOFF_SECONDS)
            out["backed_off_seconds"] = BACKOFF_SECONDS
            break
        if level["ok"]:
            out["highest_clean_share"] = share
        if ran_out:
            break
    return out


# ---------------------------------------------------------------------------------------------------------------------------------
# The run
# ---------------------------------------------------------------------------------------------------------------------------------
def _checked(sources: Iterable[str], years: object, limit: object, sample: object) -> list[str]:
    names = list(dict.fromkeys(s.strip() for s in sources if s and s.strip()))
    unknown = [n for n in names if n not in config.SOURCE_NAMES]
    if not names or unknown:
        raise ValueError(f"verify needs sources from {', '.join(config.SOURCE_NAMES)}; got {', '.join(unknown) or 'none'}")
    if not isinstance(years, int) or isinstance(years, bool) or years < 1:
        raise ValueError(f"years must be a whole number >= 1, got {years!r}")
    for what, value in (("limit", limit), ("sample", sample)):
        if value is not None and (not isinstance(value, int) or value < 1):
            raise ValueError(f"{what} must be a whole number >= 1, got {value!r}")
    return names


class _Study:
    """The state of one verify run, phase by phase."""

    def __init__(self, cfg: dict, names: list[str], registry: Mapping[str, object], v: Verify, calendar: CalendarRef, env: Mapping[str, str],
                 now: datetime, years: int, symbols: list[str] | None, limit: int | None, sample: int, sleep: Callable[[float], None] | None,
                 keep: Callable[[], None] | None = None):
        self.cfg, self.names, self.registry, self.v, self.calendar = cfg, names, registry, v, calendar
        self.env, self.now, self.years, self.limit, self.sample_size, self.sleep = env, now, years, limit, sample, sleep
        self.given = symbols
        self.keep = keep  # called at each phase: the writer lock's refresh (still ours; its age is the time since the last phase)
        self.res: dict = {
            "run": {},
            "left_out": {},
            "states": {},
            "paused": {},
            "speed": {},
            "quality": {},
            "coverage": {},
            "agreement": {},
            "index": {},
            "sensex": {},
            "actions": {},
            "splits": [],
            "depth": {},
            "stress": {},
            "suggested": {},
            "errors": v.errors,
        }
        self.daily: dict[str, list] = {}
        self.backfill: dict[str, list] = {}
        self.no_files: dict[str, set[str]] = {}
        self.index: dict[str, dict[str, pd.DataFrame | None]] = {}
        self.found: dict[str, list[Action]] = {}
        self.covered: dict[str, set[str]] = {}
        self.mismatches: list[pd.DataFrame] = []

    def has(self, port: type) -> list[str]:
        return [n for n in self.names if n in self.registry and isinstance(self.registry[n], port)]

    def router(self, dataset: str) -> Router:
        order = [n for n in orders(self.cfg).get(dataset, []) if n in self.registry]
        return Router(self.registry, {dataset: order}, quality=self.cfg["quality"], sleep=self.sleep)

    # --- setup ------------------------------------------------------------------------------------------------------------------
    def setup(self, calendar_given: bool) -> None:
        run = self.res["run"]
        for name in self.names:
            if name not in self.registry:
                need = [c for c in CREDENTIALS if unset(self.env.get(c))] if name == "smartapi" else []
                self.res["left_out"][name] = f"left out: {', '.join(need)} not set" if need else "left out: not built"
                self.v.note(f"{name} {self.res['left_out'][name]}")
        self.names = [n for n in self.names if n in self.registry]
        run["calendar"] = "given" if calendar_given else self._calendar()
        run["start"], run["end"], run["sessions"] = window(self.calendar, self.now, self.years, self.cfg["session"]["finalAfterIST"])
        if self.given is not None:
            universe, run["universe_from"] = sorted(set(self.given))[: self.limit], "given"
        else:
            universe, run["universe_from"] = self._universe(run["end"])
        run["universe"], run["sample"] = universe, sample_of(universe, self.sample_size)
        run["sources"] = list(self.names)
        log.info("verify: %d stocks, %s .. %s (%d sessions), sources %s", len(universe), run["start"], run["end"], len(run["sessions"]), self.names)

    def _calendar(self) -> str:
        first = (self.now.astimezone(IST).date() - timedelta(days=round(365.25 * self.years) + 10)).year
        days, gave, missing = {}, set(), []
        router = self.router("holidays")
        for year in range(first, self.now.astimezone(IST).year + 1):
            try:
                got = router.fetch("holidays", year)
            except SourceError:
                got = None
            if got is None or got.data is None:
                missing.append(str(year))
                continue
            days.update(got.data)
            gave.add(got.source)
        if missing:
            self.v.note(f"setup holidays: no source gave {', '.join(missing)}; weekdays count as sessions there")
        self.calendar.current = Calendar(days)
        return f"holidays from {', '.join(sorted(gave))}" if gave else "weekdays only (no source gave the holidays)"

    def _universe(self, end: str) -> tuple[list[str], str | None]:
        try:
            got = self.router("instruments").fetch("instruments", end)
        except SourceError as exc:
            self.v.note(f"setup instruments: {exc}")
            got = None
        found = stock_list(got.data if got is not None and got.data else [], self.limit)
        if found:
            return found, got.source
        self.v.note(f"setup instruments: no source gave a stock list; using {', '.join(DEPTH_SYMBOLS)}")
        return list(DEPTH_SYMBOLS)[: self.limit], None

    # --- fetching phases --------------------------------------------------------------------------------------------------------
    def phase(self, name: str) -> None:
        if self.keep is not None:
            self.keep()
        self.v.recorder.phase = name
        log.info("verify: %s", name)

    def fetch_daily(self) -> None:
        self.phase("daily")
        run, v = self.res["run"], self.v
        end, universe = run["end"], run["universe"]
        for name in self.has(DailyBars):
            src, frames = self.registry[name], self.daily.setdefault(name, [])
            with v.timing(name):
                if getattr(src, "whole_market", False) is True:
                    frames.append(_cut(v.ask(name, f"bars {end}", lambda s=src: s.bars(end, None)), set(universe)))
                    continue
                size = src.limits.symbols_per_call
                for chunk in (universe[i : i + size] for i in range(0, len(universe), size)):
                    got = v.ask(name, f"bars {end} {len(chunk)} stock(s)", lambda s=src, c=chunk: s.bars(end, list(c)))
                    frames.append(_cut(got, set(chunk)))

    def fetch_backfill(self) -> None:
        self.phase("backfill")
        run, v = self.res["run"], self.v
        start, end, universe = run["start"], run["end"], set(run["universe"])
        for name in self.has(DailyBars):
            src, frames = self.registry[name], self.backfill.setdefault(name, [])
            with v.timing(name):
                if getattr(src, "whole_market", False) is True:
                    nodata = self.no_files.setdefault(name, set())
                    for day in run["sessions"]:
                        frames.append(_cut(v.ask(name, f"bars {day}", lambda s=src, d=day: s.bars(d, None)), universe))
                        if v.last == "no_data":
                            nodata.add(day)
                    continue
                for symbol in run["sample"]:
                    frames.append(v.ask(name, f"history {symbol}", lambda s=src, y=symbol: s.history(y, start, end)))

    def fetch_index(self) -> None:
        self.phase("index")
        run, v = self.res["run"], self.v
        names = list(dict.fromkeys([*self.cfg.get("indices", []), SENSEX]))
        for name in self.has(IndexBars):
            src = self.registry[name]
            with v.timing(name):
                for idx in names:
                    got = v.ask(name, f"index {idx}", lambda s=src, i=idx: s.index_bars(i, run["start"], run["end"]))
                    self.index.setdefault(idx, {})[name] = got

    def fetch_actions(self) -> None:
        self.phase("actions")
        run, v = self.res["run"], self.v
        for name in self.has(CorporateActions):
            src = self.registry[name]
            per_stock = getattr(src, "whole_market", None) is False
            self.covered[name] = set(run["sample"] if per_stock else run["universe"])
            with v.timing(name):
                got = v.ask(name, "actions", lambda s=src, p=per_stock: s.actions(run["start"], run["end"], list(run["sample"]) if p else None))
            self.found[name] = [a for a in got or [] if run["start"] <= a.ex_date <= run["end"]]

    def fetch_depth(self) -> None:
        self.phase("depth")
        for name in self.has(DailyBars):
            with self.v.timing(name):
                self.res["depth"][name] = depth_probe(self.v, name, self.registry[name])

    def fetch_stress(self) -> None:
        self.phase("stress")
        for name in self.has(DailyBars):
            with self.v.timing(name):
                self.res["stress"][name] = stress_source(self.v, name, self.registry[name], self._stress_asks(name))

    def _stress_asks(self, name: str) -> Iterator[tuple[str, Callable[[], object]]]:
        run, src = self.res["run"], self.registry[name]
        if getattr(src, "whole_market", False) is True:
            day, days = date.fromisoformat(run["start"]), []
            while len(days) < STRESS_DAYS and day.year > 1990:
                day -= timedelta(days=1)
                if self.calendar.is_trading_day(day):
                    days.append(day.isoformat())
            return ((f"bars {d}", lambda d=d: src.bars(d, None)) for d in days)
        recent = run["sessions"][-min(5, len(run["sessions"]))]
        return ((f"history {s}", lambda s=s: src.history(s, recent, run["end"])) for s in itertools.cycle(run["sample"] or list(DEPTH_SYMBOLS)))

    # --- measures ---------------------------------------------------------------------------------------------------------------
    def measure(self) -> None:
        run, res, cfg = self.res["run"], self.res, self.cfg
        whole = [n for n in self.has(DailyBars) if getattr(self.registry[n], "whole_market", False) is True]
        # sessions no whole-market source had a file for: a holiday the calendar lacks, or before the source's history; reported only
        run["no_file_sessions"] = sorted(set.intersection(*(self.no_files.get(n, set()) for n in whole))) if whole else []
        expected = run["sessions"]
        tol = cfg.get("sampleCheck", {})
        price_tol, volume_tol = float(tol.get("priceTol", 0.005)), float(tol.get("volumeTol", 0.05))
        universe = set(run["universe"])
        implied, own = [], set()
        for name in whole:
            raw = _concat(self.backfill.get(name, []))
            if len(raw) and raw.prev_close.notna().any():
                implied += [a for a in implied_actions(raw) if run["start"] <= a.ex_date <= run["end"]]
                own.add(name)
        actions_all = [a for acts in self.found.values() for a in acts] + implied
        kept: dict[str, pd.DataFrame] = {}
        for name in self.has(DailyBars):
            per_stock = getattr(self.registry[name], "whole_market", False) is not True
            asked = run["sample"] if per_stock else run["universe"]
            res["quality"][name], kept[name] = _quality(_concat(self.backfill.get(name, [])), asked, expected, cfg["quality"], self.calendar, actions_all)
            res["coverage"][name] = coverage(kept[name], run["sample"], expected)
        merged = {n: pd.concat([*([_concat(self.daily.get(n, []))] if n in self.daily else []), kept[n]], ignore_index=True) for n in kept}
        merged = {n: check_bars(f.drop_duplicates(KEY), None, actions_all, cfg["quality"], self.calendar)[0] for n, f in merged.items()}
        res["agreement"], mism = agreement(merged, price_tol, volume_tol)
        self.mismatches.append(mism)
        self._index_measures(expected, price_tol)
        if self.found or implied:
            res["actions"] = actions_agreement(self.found, self.covered, implied, universe, set(run["sample"]), own_prev_close=own)
            prev = {f"{n} prev_close" for n in whole}
            tagged = [a for a in actions_all if a.source != "nse_prev_close"] + [
                Action(a.symbol, a.ex_date, a.kind, a.ratio, a.amount, next(iter(sorted(prev)), a.source)) for a in implied
            ]
            res["splits"] = split_check(tagged, kept)
        for name in self.names:
            res["speed"][name] = {
                p: speed(self.v.meters[(name, p)], self.v.recorder.of(name, p), self.v.walls.get((name, p))) for p in PHASES if (name, p) in self.v.meters
            }
            res["states"][name] = {p: self.v.state(name, p) for p in PHASES if (name, p) in self.v.meters}
            for p in ("daily", "backfill", "index"):  # depth probes before a source's history begin are empty by design
                m = self.v.meters.get((name, p))
                if m is not None and m.asks and m.empty == m.asks:
                    self.v.note(f"{name} {p}: every answer was empty ({m.asks} ask(s))")
        res["paused"] = {n: {"phase": self.v.paused_in[n], "reason": r} for n, r in self.v.paused.items()}
        res["suggested"] = suggest(res, cfg, self.registry)

    def _index_measures(self, expected: list[str], price_tol: float) -> None:
        bars, agree = {}, {}
        for idx, by in self.index.items():
            bars[idx] = {}
            for name, df in by.items():
                d = df[df.date.isin(self.res["run"]["sessions"])] if df is not None and len(df) else _bars()
                have = set(d.date)
                bars[idx][name] = {
                    "rows": len(d),
                    "first": d.date.min() if len(d) else None,
                    "last": d.date.max() if len(d) else None,
                    "missing_sessions": len(set(expected) - have),
                    "failed": df is None,
                }
            frames = {n: (df.drop(columns=["volume"]) if df is not None and len(df) else None) for n, df in by.items()}
            agree[idx], mism = agreement(frames, price_tol, 1.0)
            self.mismatches.append(mism.assign(pair=mism.pair + f" ({idx})") if len(mism) else mism)
        self.res["index"] = {"bars": bars, "agreement": agree}
        self.res["sensex"] = bars.get(SENSEX, {})


# ---------------------------------------------------------------------------------------------------------------------------------
# The suggested order
# ---------------------------------------------------------------------------------------------------------------------------------
def _mean(values: list[float]) -> float | None:
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values), 4) if values else None


def _total(res: dict, name: str, key: str) -> int:
    return sum(sp.get(key) or 0 for sp in res["speed"].get(name, {}).values())


def _wall(res: dict, name: str, phase: str) -> float | None:
    return res["speed"].get(name, {}).get(phase, {}).get("wall_seconds")


def _unmeasured(res: dict, dataset: str, name: str) -> str | None:
    """Why a source was not fully measured for a data set (None when it was): not asked for, left out, or not measured in one of the
    data set's phases (NEEDS: paused, skipped after a pause, stopped, not asked)."""
    if name not in res["run"].get("asked", []):
        return "not in --sources"
    if name in res.get("left_out", {}):
        return res["left_out"][name]
    states = res.get("states", {}).get(name, {})
    for phase in NEEDS[dataset]:
        state = states.get(phase, {"state": "not asked", "reason": f"not asked in {phase}"})
        if state["state"] != "measured":
            return state["reason"]
    return None


def _asks(res: dict, name: str, phases: Iterable[str]) -> tuple[int, int]:
    """(asks, empty answers) of a source over phases."""
    sp = res["speed"].get(name, {})
    return sum(sp.get(p, {}).get("asks") or 0 for p in phases), sum(sp.get(p, {}).get("empty") or 0 for p in phases)


def suggest(res: dict, cfg: dict, registry: Mapping[str, object]) -> dict:
    """A suggested order per measured data set (MEASURED), the numbers behind it and the rule it was ranked by. Only sources fully
    measured for the data set are ranked; the rest of config's order and any source not fully measured follow, "not measured" with
    the reason (_unmeasured). Config is not changed."""
    run, current = res["run"], orders(cfg)
    out = {}
    bars = {}
    for name in res["quality"]:
        per_stock = getattr(registry.get(name), "whole_market", False) is not True
        backfill = _wall(res, name, "backfill")
        projected = backfill * len(run["universe"]) / max(1, len(run["sample"])) if per_stock and backfill is not None else backfill
        served = res["quality"][name]["rows"]
        asks, empty = _asks(res, name, NEEDS["dailyBars"])
        bars[name] = {
            "rows": res["quality"][name]["kept"],
            "coverage": res["coverage"].get(name),
            "agreement": _mean([p["share"] for pair, p in res["agreement"].items() if name in pair.split(" vs ")]),
            "rejected_per_1000": round(1000 * res["quality"][name]["rejected_rows"] / served, 1) if served else None,
            "empty_answers": empty,
            "asks": asks,
            "limit_hits": _total(res, name, "limit_hits"),
            "errors": _total(res, name, "errors"),
            "daily_seconds": _wall(res, name, "daily"),
            "full_backfill_seconds": None if projected is None else round(projected, 1),
            "earliest": res["depth"].get(name, {}).get("earliest"),
        }
    out["dailyBars"] = _ranked(res, "dailyBars", bars, current.get("dailyBars", []), _bars_key, BARS_BASIS)
    index = {}
    idx_bars, idx_agree = res["index"].get("bars", {}), res["index"].get("agreement", {})
    sessions = len(run["sessions"])
    for name in {n for by in idx_bars.values() for n in by}:
        rows = [by[name]["rows"] for by in idx_bars.values() if name in by]
        index[name] = {
            "coverage": round(sum(rows) / (len(idx_bars) * sessions), 4) if sessions and idx_bars else 0.0,
            "served": sorted(i for i, by in idx_bars.items() if by.get(name, {}).get("rows")),
            "agreement": _mean([p["share"] for pairs in idx_agree.values() for pair, p in pairs.items() if name in pair.split(" vs ")]),
            "limit_hits": _total(res, name, "limit_hits"),
            "seconds": _wall(res, name, "index"),
        }
    out["indexBars"] = _ranked(res, "indexBars", index, current.get("indexBars", []), _index_key, INDEX_BASIS)
    acts = {}
    for name, s in res["actions"].get("sources", {}).items():
        acts[name] = {
            "confirmed": s["confirmed"],
            "differs": s["differs"],
            "found_on_sample": s["found_on_sample"],
            "splits": s["splits"],
            "dividends": s["dividends"],
            "stocks": s["stocks"],
            "prev_close_shows": _shows(res["actions"], name),
            "errors": _total(res, name, "errors"),
        }
    out["corporateActions"] = _ranked(res, "corporateActions", acts, current.get("corporateActions", []), _actions_key, ACTIONS_BASIS)
    return out


BARS_BASIS = (
    "rows kept (none ranks last), then coverage of the sample's stock-days, agreement with the other sources, the fewest empty answers "
    "per ask, no rate-limit refusals, the daily update's seconds"
)
INDEX_BASIS = "coverage of every index's sessions (Sensex included), then agreement, no rate-limit refusals, seconds"
ACTIONS_BASIS = (
    "actions on the sample's stocks that another source confirms (same ex-date, same ratio or amount; or NSE's prev_close for a split, "
    "except for the source built from it), then the fewest another source gives otherwise, then the most found, then errors"
)


def _bars_key(r: dict) -> tuple:
    empty = r["empty_answers"] / r["asks"] if r["asks"] else 0.0
    seconds = r["daily_seconds"] or math.inf
    return r["rows"] == 0, -round(r["coverage"] or 0, 3), -round(r["agreement"] or 0, 3), round(empty, 3), r["limit_hits"] > 0, seconds


def _index_key(r: dict) -> tuple:
    return -r["coverage"], -round(r["agreement"] or 0, 3), r["limit_hits"] > 0, r["seconds"] or math.inf


def _actions_key(r: dict) -> tuple:
    return -r["confirmed"], r["differs"], -(r["found_on_sample"] or 0), r["errors"]


def _ranked(res: dict, dataset: str, rows: dict[str, dict], current: list[str], key: Callable[[dict], tuple], basis: str) -> dict:
    """order: the fully measured sources ranked by key (config order, then name, breaks ties), then the others, config's first, in
    order; ranked: the ranked part; not_measured: source -> why; rows: every source's numbers, measured or not."""
    position = {n: i for i, n in enumerate(current)}
    names = [*current, *sorted(n for n in rows if n not in position)]
    not_measured = {}
    for name in names:
        why = _unmeasured(res, dataset, name) or (None if name in rows else "no numbers")
        if why:
            not_measured[name] = why
    ranked = sorted((n for n in rows if n not in not_measured), key=lambda n: (*key(rows[n]), position.get(n, len(position)), n))
    return {"order": ranked + list(not_measured), "ranked": ranked, "not_measured": not_measured, "rows": rows, "basis": basis}


# ---------------------------------------------------------------------------------------------------------------------------------
# The report
# ---------------------------------------------------------------------------------------------------------------------------------
def _f(value: object) -> str:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return "-"
    return str(value)


def _table(head: list[str], rows: list[list]) -> list[str]:
    return ["| " + " | ".join(head) + " |", "|" + "---|" * len(head), *("| " + " | ".join(_f(c) for c in r) + " |" for r in rows)]


PHASE_TITLES = {
    "daily": "the newest session, every stock",
    "backfill": "the window: whole-market by session, per-stock the sample",
    "index": "index bars",
    "actions": "corporate actions",
    "depth": "history depth probes",
    "stress": "rate-limit steps",
}
MAX_ERRORS_SHOWN = 50
SPEED_HEAD = (
    "source",
    "seconds",
    "asks",
    "requests",
    "failed requests",
    "rows",
    "empty",
    "rows/s",
    "rate-limit hits",
    "retries",
    "errors",
    "no data",
    "skipped",
)
SPEED_KEYS = (
    "wall_seconds",
    "asks",
    "requests",
    "failed_requests",
    "rows",
    "empty",
    "rows_per_second",
    "limit_hits",
    "retries",
    "errors",
    "no_data",
    "skipped",
)
QUALITY_HEAD = [
    "source",
    "stocks",
    "rows",
    "coverage (sample)",
    "missing stock-days",
    "rejected rows",
    "rejected per 1000",
    "jump warnings",
    "rows on no session",
    "latest",
]
BARS_HEAD = (
    "rows",
    "coverage",
    "agreement",
    "rejected_per_1000",
    "empty_answers",
    "asks",
    "limit_hits",
    "errors",
    "daily_seconds",
    "full_backfill_seconds",
    "earliest",
)
AGREEMENT_HEAD = ["pair", "common", "agreeing", "share", "open", "high", "low", "close", "volume", "mismatch stocks"]


def summary_md(res: dict) -> str:
    run = res.get("run", {})
    lines = [
        f"# Source test ({_f(run.get('finished'))}): {len(run.get('universe', []))} stocks ({len(run.get('sample', []))} for the per-stock "
        f"histories), {_f(run.get('start'))} to {_f(run.get('end'))}, {len(run.get('sessions', []))} sessions",
        "",
        f"Sources: {', '.join(run.get('sources', [])) or 'none'}. Calendar: {_f(run.get('calendar'))}. Stock list: {_f(run.get('universe_from'))}.",
        "",
    ]
    if nofile := run.get("no_file_sessions"):
        shown = ", ".join(nofile[:10]) + (f" ... {nofile[-1]}" if len(nofile) > 10 else "")
        lines += [f"Sessions no whole-market source had a file for ({len(nofile)}; a holiday the calendar lacks shows here): {shown}.", ""]
    lines += _not_measured_md(res)
    for phase, what in PHASE_TITLES.items():
        rows = [[name, *(sp[phase].get(k) for k in SPEED_KEYS)] for name, sp in res.get("speed", {}).items() if phase in sp]
        if rows:
            lines += [f"## Speed: {phase} ({what})", "", *_table(list(SPEED_HEAD), rows), ""]
    if res.get("quality"):
        rows = []
        for name, q in res["quality"].items():
            rejected = ", ".join(f"{k} {v}" for k, v in q["rejected"].items()) or "0"
            rows.append(
                [
                    name,
                    f"{q['stocks_returned']}/{q['stocks_asked']}",
                    q["rows"],
                    res["coverage"].get(name),
                    q["missing_stock_days"],
                    rejected,
                    round(1000 * q["rejected_rows"] / q["rows"], 1) if q["rows"] else None,
                    q["jump_warnings"],
                    q["rows_on_non_trading_days"],
                    q["latest"],
                ]
            )
        lines += ["## Data quality (backfill window, by the validation rules)", "", *_table(QUALITY_HEAD, rows), ""]
    if res.get("agreement"):
        rows = [
            [pair, a["matched"], a["agreeing"], a["share"], *(a["columns"].get(c) for c in PRICE_COLS), a["mismatch_stocks"]]
            for pair, a in res["agreement"].items()
        ]
        lines += ["## Agreement (stock-days within the sample check's tolerances; mismatches.csv has each value)", "", *_table(AGREEMENT_HEAD, rows), ""]
    if res.get("index", {}).get("bars"):
        rows = [[idx, name, b["rows"], b["first"], b["last"], b["missing_sessions"]] for idx, by in res["index"]["bars"].items() for name, b in by.items()]
        lines += ["## Index bars", "", *_table(["index", "source", "rows", "first", "last", "missing sessions"], rows), ""]
        rows = [[f"{idx}: {pair}", a["matched"], a["share"]] for idx, pairs in res["index"]["agreement"].items() for pair, a in pairs.items()]
        if rows:
            lines += [*_table(["index pair (prices only)", "common", "share"], rows), ""]
    if res.get("sensex") is not None and res.get("index", {}).get("bars"):
        rows = [
            [n, b["rows"], b["first"], b["last"], b["missing_sessions"]] if b["rows"] else [n, 0, "no answer" if b["failed"] else "not served", "-", "-"]
            for n, b in res["sensex"].items()
        ]  # no answer: the ask failed or was not made (see Errors and the sources not fully measured)
        lines += ["## Sensex", "", *_table(["source", "rows", "first", "last", "missing sessions"], rows), ""]
    acts = res.get("actions") or {}
    if acts.get("sources"):
        rows = [[n, s["stocks"], s["splits"], s["dividends"], _shows(acts, n)] for n, s in acts["sources"].items()]
        lines += ["## Corporate actions", "", *_table(["source", "stocks asked", "splits", "dividends", "splits NSE's prev_close shows"], rows), ""]
        rows = [
            [
                pair,
                p["stocks"],
                p["splits_both"],
                f"{p['splits_a']} / {p['splits_b']}",
                p["split_ratio_differs"],
                p["dividends_both"],
                f"{p['dividends_a']} / {p['dividends_b']}",
                p["dividend_amount_differs"],
            ]
            for pair, p in acts["pairs"].items()
        ]
        if rows:
            head = ["pair", "common stocks", "splits in both", "splits a / b", "ratio differs", "dividends in both", "dividends a / b", "amount differs"]
            lines += [*_table(head, rows), ""]
    if res.get("splits"):
        lines += ["## Splits in the window (raw jump on the ex-date: the module expects raw prices)", ""]
        for r in res["splits"]:
            seen = ", ".join(f"{k} {v}" for k, v in r.items() if k not in ("symbol", "date", "ratio", "found_by"))
            lines.append(f"- {r['symbol']} {r['date']} ratio {r['ratio']} (from {', '.join(r['found_by'])}): {seen}")
        lines.append("")
    if res.get("depth"):
        rows = [[n, d["declared_start"], d["earliest"], "; ".join(f"{k}: {v}" for k, v in d["probes"].items())] for n, d in res["depth"].items()]
        lines += ["## History depth", "", *_table(["source", "declared start", "earliest served", "probes"], rows), ""]
    if res.get("stress"):
        rows = []
        for n, s in res["stress"].items():
            if "skipped" in s:
                rows.append([n, "-", "skipped", s["skipped"], "-", "-", "-", "-"])
                continue
            for lv in s["levels"]:
                rows.append([n, s["declared_gap_seconds"], lv["share"], lv["gap_seconds"], lv["calls"], lv["ok"], lv["rate_limited"], lv["seconds"]])
        head = ["source", "declared gap s", "share of declared rate", "gap s", "calls", "ok", "rate-limited", "seconds"]
        lines += ["## Rate-limit steps (never above the declared rate; stopped at the first refusal)", "", *_table(head, rows), ""]
    errors = res.get("errors") or []
    if errors:
        cut = max(0, len(errors) - MAX_ERRORS_SHOWN)
        lines += [f"## Errors ({len(errors)})", "", *(f"- {e}" for e in errors[:MAX_ERRORS_SHOWN])]
        lines += ([f"- ... {cut} more not shown here; results.json has all {len(errors)}"] if cut else []) + [""]
    lines += _suggestion_md(res)
    return "\n".join(lines).rstrip() + "\n"


def _not_measured_md(res: dict) -> list[str]:
    """The sources asked for that were left out, or paused, stopped or skipped in some phase (results.json: left_out, states)."""
    lines = [f"- {n}: {why}" for n, why in res.get("left_out", {}).items()]
    for name, states in res.get("states", {}).items():
        reasons = list(dict.fromkeys(s["reason"] for s in states.values() if s["state"] not in ("measured", "skipped")))
        skipped = [p for p, s in states.items() if s["state"] == "skipped"]
        if skipped:
            reasons.append(f"not asked in {', '.join(skipped)}")
        if reasons:
            lines.append(f"- {name}: " + "; ".join(reasons))
    if not lines:
        return []
    return ["## Sources not fully measured (their numbers cover only what they answered; the suggested order doesn't rank them)", "", *lines, ""]


def _shows(acts: dict, name: str) -> str:
    prev = acts.get("prev_close", {}).get(name)
    if not prev:
        return "-"
    return f"{prev['shown']} of {prev['splits']}" + (" (its own prev_close)" if prev.get("own") else "")


def _suggestion_md(res: dict) -> list[str]:
    sug = res.get("suggested") or {}
    lines = ["## Suggested source order (for you to accept or change; verify does not change config)", ""]
    heads = {
        "dailyBars": BARS_HEAD,
        "indexBars": ("coverage", "served", "agreement", "limit_hits", "seconds"),
        "corporateActions": ("confirmed", "differs", "found_on_sample", "splits", "dividends", "stocks", "prev_close_shows", "errors"),
    }
    chosen = {}
    for dataset in MEASURED:
        s = sug.get(dataset)
        if not s or not s["rows"]:
            continue
        missing = s["not_measured"]
        chosen[dataset] = {"order": s["order"], "chosen": not missing}
        if missing:
            chosen[dataset]["_comment"] = "not chosen: " + "; ".join(f"{n} {why}" for n, why in missing.items()) + ". Measure every source first."
        lines += [f"### {dataset}: {', '.join(s['order'])}", "", f"Ranked by {s['basis']}.", ""]
        keys = heads[dataset]
        rows = [[n, *(", ".join(r[k]) if isinstance(r[k], list) else r[k] for k in keys)] for n, r in ((n, s["rows"][n]) for n in s["ranked"])]
        lines += _table(["source", *(k.replace("_", " ") for k in keys)], rows)
        if missing:
            lines.append("\nNot measured in this run (kept at the end, not ranked; chosen stays false until they are measured):")
            lines += [f"- {n}: {why}" for n, why in missing.items()]
        lines.append("")
    current = res.get("run", {}).get("config_orders", {})
    rest = [d for d in current if d not in chosen]
    if rest:
        lines += ["Data sets verify does not measure (not measured; keep their order): " + "; ".join(f"{d}: {', '.join(current[d])}" for d in rest) + ".", ""]
    lines += [
        "To accept, put this in the config file MARKETDATA_CONFIG names (or change the order first):",
        "",
        "```json",
        json.dumps({"sources": chosen}, indent=2),
        "```",
    ]
    return lines


# ---------------------------------------------------------------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------------------------------------------------------------
def _plain(value: object) -> object:
    """results.json: NaN and infinities as null, numpy scalars as Python, sets as sorted lists, tuples as lists."""
    if isinstance(value, dict):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_plain(v) for v in value]
    if isinstance(value, set):
        return sorted(_plain(v) for v in value)
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _write(out: Path, res: dict, recorder: Recorder, mismatches: list[pd.DataFrame]) -> None:
    """The run's four files, each written atomically (marketdata.files)."""
    requests = io.StringIO(newline="")
    w = csv.DictWriter(requests, fieldnames=list(REQUEST_COLS))
    w.writeheader()
    w.writerows(recorder.rows)
    write_text_atomic(out / "requests.csv", requests.getvalue())
    frames = [m for m in mismatches if len(m)]
    table = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=list(MISMATCH_COLS))
    write_text_atomic(out / "mismatches.csv", table.to_csv(index=False))
    write_text_atomic(out / "results.json", json.dumps(_plain(res), indent=2, default=str))
    write_text_atomic(out / "summary.md", summary_md(res))


def _close_sources(built: SourceSet | Mapping[str, object]) -> None:
    if isinstance(built, SourceSet):
        built.close()
        return
    for source in dict(built).values():
        closer = getattr(source, "close", None)
        if callable(closer):
            closer()


@contextmanager
def _writer_lock(cfg: dict, env: Mapping[str, str]) -> Iterator[WriterLock]:
    """The store's writer lock for the run (Busy when an update, a backfill or another verify holds it)."""
    lock = WriterLock(config.home(cfg, env), float(cfg["lock"]["staleAfterHours"]))
    try:
        lock.__enter__()
    except Busy as exc:
        raise Busy(f"{exc}; an update or backfill is running: run verify after it") from None
    try:
        yield lock
    finally:
        lock.__exit__(None, None, None)


def run_compare(
    cfg: dict,
    sources: list[str] | None = None,
    years: int = 2,
    limit: int | None = None,
    stress: bool = False,
    out: Path | None = None,
    *,
    env: Mapping[str, str] | None = None,
    now: datetime | None = None,
    build: Callable | None = None,
    download: Callable[..., pd.DataFrame] | None = None,
    calendar: Calendar | None = None,
    symbols: list[str] | None = None,
    sample: int = SAMPLE,
    clock: Callable[[], float] | None = None,
    sleep: Callable[[float], None] | None = None,
    session: "requests.Session | None" = None,
) -> Path:
    """The source test (see the module docstring); returns the folder it wrote. sources: names from config.SOURCE_NAMES (None:
    default_sources); years: the window before the newest final session; limit: only the first N stocks of the list; stress: also the
    rate-limit steps. The store's writer lock is held for the run: Busy, before anything is built or written, when another writer
    holds it.

    env (default config.load_env()), now (aware), build(cfg, env, calendar, on_call) -> SourceSet or name -> provider (default
    config.build_sources with the run's recorder), download (yfinance.download), session (requests' for the HTTP sources), calendar
    (default: holidays from the holidays sources), symbols (default: the instruments sources' list as of the newest final session),
    sample, clock and sleep are for tests. Bad arguments raise ValueError before anything is built or written; an out inside the
    repository is refused."""
    names = _checked(default_sources(cfg) if sources is None else sources, years, limit, sample)
    env = config.load_env() if env is None else env
    now = datetime.now(IST) if now is None else now
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("now must be timezone aware")
    out = Path(out).expanduser() if out is not None else config.home(cfg, env) / "verify" / now.astimezone(IST).strftime("%Y%m%d-%H%M%S")
    if inside_repo(out):
        raise ValueError(f"verify writes outside the repository {config.REPO}; set MARKETDATA_HOME elsewhere: {out}")
    with _writer_lock(cfg, env) as lock:
        out.mkdir(parents=True, exist_ok=True)
        cache, scrub = out / CACHE, scrubber(env)
        recorder = Recorder(scrub)
        cal = CalendarRef(calendar if calendar is not None else Calendar({}))
        try:
            built = (build or _builder(now, download, clock, sleep, session))(verify_config(cfg, cache), env, cal, recorder)
        except Exception:
            shutil.rmtree(cache, ignore_errors=True)
            if not any(out.iterdir()):
                out.rmdir()
            raise
        registry = built.registry if isinstance(built, SourceSet) else dict(built)
        v = Verify(recorder, clock=clock, sleep=sleep, scrub=scrub, max_in_row=int(cfg["quality"].get("maxFailuresInRow", MAX_IN_ROW)))
        study = _Study(cfg, names, registry, v, cal, env, now, years, symbols, limit, sample, sleep, keep=lock.refresh)
        study.res["run"].update({"started": now.isoformat(timespec="seconds"), "asked": names, "years": years, "limit": limit, "stress": stress})
        try:
            study.setup(calendar is not None)
            study.fetch_daily()
            study.fetch_backfill()
            study.fetch_index()
            study.fetch_actions()
            study.fetch_depth()
            if stress:
                study.fetch_stress()
            study.measure()
        finally:
            try:
                _close_sources(built)
            finally:
                study.res["run"]["finished"] = datetime.now(IST).isoformat(timespec="seconds")
                study.res["run"]["config_orders"] = orders(cfg)
                _write(out, study.res, recorder, study.mismatches)
                shutil.rmtree(cache, ignore_errors=True)
        log.info("verify: wrote %s", out)
        return out
