"""NSE archive files: the daily bhavcopy (every stock, one file a day), the daily index file and the symbol-change file.

Serves DailyBars (whole market), IndexBars, Instruments (symbol, series, ISIN from the day's file), SymbolChanges (NSE's list of
renames, the only source of renames before the day files carried ISINs, about 2011) and CorporateActions (splits
implied by prev_close, then confirmed and supplemented by the tape rules, because a real-data check found the bhavcopy's PREVCLOSE
not adjusted on split ex-dates, so the source must work either way until verify measures it). A port of the old bhavcopy downloader
(URLs, column maps, the 404 = no file rule) with the HttpClient doing every request; the router does the retries.

A day's file is read from local_dirs first (backtest/data/bhav/raw keeps `<ISO day>.csv`, and `<ISO day>.missing` for a day it got
a 404 for, which counts as a 404 here without a call), then cache_dir, then the network; a download that parses is written to
cache_dir under the same name (the index file under its own name), atomically. Set cache_dir for history() and backfills: without it
each day's file is downloaded again once it leaves the in-memory memo. A bhavcopy with fewer than min_cache_rows kept rows is returned
but not cached (a partial file would otherwise stick), and a cache write that fails only logs a warning.

The symbol-change file is one small file that grows, so symbol_changes() downloads it on every call (the update asks once a week) and
caches it in cache_dir once it parses; when the download fails or doesn't parse, the cached copy, else the first existing file of
symbol_change_copies (config nseFiles.symbolChangeCopy: the copy the old backtest saved), is read instead, with a warning.

actions() reads every file of its window, so ask for a year at a time. `notes` is a side channel of one instance (not thread-safe):
read it right after the actions() or symbol_changes() call it describes.
"""

import logging
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from marketdata.core.adjust import IMPLIED_SOURCE, TAPE_SOURCE, confirm, implied_actions, tape_actions
from marketdata.core.calendar import IST, Calendar
from marketdata.core.models import BAR_COLS, Action, Instrument, SourceLimits
from marketdata.errors import NoData, NotPublished, SourceError
from marketdata.files import write_bytes_atomic
from marketdata.providers import nse_bhav
from marketdata.providers.http import HttpClient
from marketdata.providers.nse_common import PUBLISHED_BY, UNREADABLE, not_published, unzip, utc_now

log = logging.getLogger(__name__)

IMPLIED_TOL = 0.005  # adjust.implied_actions' default, also confirm's ratio tolerance
MEMO_DAYS = 64  # parsed days kept in memory, so actions() over overlapping windows doesn't parse a file twice
MIN_CACHE_ROWS = 100  # a whole-market bhavcopy with fewer kept rows is a partial file: returned, never cached (real days have 1,500+)
# index name -> its older names in the daily index file, matched without regard to case or spacing. To be confirmed on Beast;
# config indexAliases can pass its own map, which replaces this one.
INDEX_ALIASES: dict[str, list[str]] = {
    "NIFTY 50": ["CNX NIFTY", "S&P CNX NIFTY", "NIFTY"],
    "NIFTY BANK": ["CNX BANK", "BANK NIFTY"],
    "NIFTY NEXT 50": ["CNX NIFTY JUNIOR", "NIFTY JUNIOR"],
    "NIFTY MIDCAP 100": ["CNX MIDCAP"],
    "NIFTY 500": ["CNX 500", "S&P CNX 500"],
}


class NseFiles:
    """The NSE archive files source. calendar decides trading days; now() is an aware clock read at call time."""

    name = "nse_files"
    credentials: tuple[str, ...] = ()
    whole_market = True
    action_sources = (IMPLIED_SOURCE, TAPE_SOURCE)  # its actions' source names; store_actions ranks them as nse_files

    def __init__(
        self,
        http: HttpClient,
        cache_dir: Path | None = None,
        local_dirs: list[Path] | tuple[Path, ...] = (),
        *,
        calendar: Calendar,
        now: Callable[[], datetime] | None = None,
        limits: SourceLimits | None = None,
        tape_rules: dict | None = None,
        index_aliases: Mapping[str, Sequence[str]] | None = None,
        min_cache_rows: int = MIN_CACHE_ROWS,
        symbol_change_copies: Sequence[Path] = (),
    ):
        self.http = http
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self.local_dirs = [Path(d) for d in local_dirs]
        self.calendar = calendar
        self.limits = limits or SourceLimits(calls_per_second=2.0)
        self.tape_rules = tape_rules
        self.index_aliases = {_norm(k): [_norm(a) for a in v] for k, v in (INDEX_ALIASES if index_aliases is None else index_aliases).items()}
        self.min_cache_rows = min_cache_rows
        self.symbol_change_copies = [Path(p) for p in symbol_change_copies]
        self.notes: list[str] = []  # the last actions() call's disagreements and unresolved breaks, or symbol_changes()' copy read
        self._now = now
        self._memo: OrderedDict[str, pd.DataFrame] = OrderedDict()

    # --- ports ---------------------------------------------------------------------------------------------------
    def bars(self, day: str, symbols: list[str] | None) -> pd.DataFrame:
        df = self._day(day)
        if symbols is not None:
            df = df[df.symbol.isin(symbols)]
        return df[list(BAR_COLS)].reset_index(drop=True)

    def history(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        """One symbol from every day's file, start to end. A day with no file (404, or not out yet) is skipped."""
        frames = [df[df.symbol == symbol] for df in self._days(self._sessions(start, end))]
        return self._concat(frames)

    def index_bars(self, name: str, start: str, end: str) -> pd.DataFrame:
        """One index from the daily index files, matched by name or one of its index_aliases (older names) without regard to case or
        spacing; symbol is the name asked. A file holding two of the names gives the earlier in that list."""
        names = [_norm(name), *self.index_aliases.get(_norm(name), [])]
        rank = {n: i for i, n in reversed(list(enumerate(names)))}
        frames = []
        for day in self._sessions(start, end):
            try:
                df = self._load(day, nse_bhav.index_url(day), nse_bhav.index_file_name(day), nse_bhav.parse_index, zipped=False)
            except SourceError as e:
                if not _skippable(e):
                    raise
                continue
            hit = df.assign(rank=df.symbol.map(lambda s: rank.get(_norm(s)))).dropna(subset=["rank"])
            frames.append(hit.sort_values("rank", kind="stable").head(1).assign(symbol=name))
        return self._concat(frames)

    def instruments(self, as_of: str) -> list[Instrument]:
        """Every kept-series stock in the file of the newest trading day on or before as_of."""
        day = date.fromisoformat(as_of)
        while not self.calendar.is_trading_day(day):
            day -= timedelta(days=1)
        df = self._day(day.isoformat())
        return [Instrument(symbol=r.symbol, kind="equity", segment="CM", isin=r.isin, series=r.series) for r in df.itertuples()]

    def actions(self, start: str, end: str, symbols: list[str] | None) -> list[Action]:
        """Splits from the files: implied by prev_close, then confirmed and supplemented by the tape (adjust.confirm with the tape's
        splits as the source side), so a split shows whether or not NSE adjusted prev_close on its ex-date. The files are read from
        the tape's volume window of sessions before start to as many after end (never past today); notes keeps the disagreements and
        unresolved breaks of this call.

        The tape needs sessions after an ex-date (minPost) before it can tell a split, so a split that prev_close does not show is
        returned only by a call made some sessions after it. Incremental callers must therefore ask from about (newest stored session
        - volume window - 3 sessions) to the newest session, not from the newest stored session alone; the store dedupes actions on
        (instrument, ex_date, kind), so the overlap is harmless."""
        pad = int((self.tape_rules or {}).get("volumeWindow", 10))
        today = self._clock().astimezone(IST).date().isoformat()
        days = self._sessions(self._shift(start, -pad), min(self._shift(end, pad), today))
        bars = self._concat(self._days(days))
        if symbols is not None:
            bars = bars[bars.symbol.isin(symbols)]
        bars = bars.sort_values(["symbol", "date"], ignore_index=True)
        implied = implied_actions(bars, IMPLIED_TOL)
        tape, notes = [], []
        for _, one in bars.groupby("symbol", sort=True):
            found, why = tape_actions(one, self.tape_rules)
            tape += found
            notes += why
        used, disagree = confirm(tape, implied, IMPLIED_TOL)
        shown = {(a.symbol, a.ex_date) for a in implied}  # NSE's own prev_close says so too: no guess from prices any more
        used = [replace(a, source=IMPLIED_SOURCE) if a.source == TAPE_SOURCE and (a.symbol, a.ex_date) in shown else a for a in used]
        self.notes = [n for n in [*disagree, *notes] if start <= n.split(" ")[1].rstrip(":") <= end]
        for note in self.notes:
            log.info("%s: %s", self.name, note)
        return sorted((a for a in used if start <= a.ex_date <= end), key=lambda a: (a.symbol, a.ex_date))

    def symbol_changes(self, as_of: str) -> pd.DataFrame:
        """old, new, date (ISO) of each rename in NSE's symbol-change file that applies on or before as_of (nse_bhav.parse_symbol_changes).
        Downloaded on every call and cached once it parses; a download that fails or doesn't parse falls back to the cached copy, else
        the first of symbol_change_copies that exists (notes says which copy was read). No copy: the download's SourceError."""
        self.notes = []
        name = nse_bhav.SYMBOL_CHANGE_NAME
        try:
            payload = self.http.get(nse_bhav.SYMBOL_CHANGE_URL)
            text = unzip(payload)
            df = nse_bhav.parse_symbol_changes(text)
        except (SourceError, *UNREADABLE) as e:
            error = e if isinstance(e, SourceError) else SourceError(self.name, f"{name}: unreadable ({type(e).__name__})")
            copies = [*([self.cache_dir / name] if self.cache_dir else []), *self.symbol_change_copies]
            copy = next((p for p in copies if p.is_file()), None)
            if copy is None:
                raise error from None
            try:
                df = nse_bhav.parse_symbol_changes(copy.read_bytes())
            except UNREADABLE as bad:
                raise SourceError(self.name, f"{name}: the download failed ({error.reason}) and the copy {copy} is unreadable ({type(bad).__name__})") from None
            saved = datetime.fromtimestamp(copy.stat().st_mtime, IST).date().isoformat()
            self.notes.append(f"symbolChanges: the download failed ({error.reason}); read the copy {copy} saved {saved} ({len(df)} renames)")
            log.warning("%s: %s", self.name, self.notes[-1])
        else:
            if self.cache_dir is not None:
                try:
                    write_bytes_atomic(self.cache_dir / name, text)
                except OSError as e:
                    log.warning("%s: could not cache %s: %s", self.name, name, e)
        return df[df.date <= as_of].reset_index(drop=True)

    # --- files ---------------------------------------------------------------------------------------------------
    def _day(self, day: str) -> pd.DataFrame:
        """BAR_COLS + series + isin for one day's bhavcopy (memoised)."""
        if day in self._memo:
            self._memo.move_to_end(day)
            return self._memo[day]
        marked = next((d for d in self.local_dirs if _final_marker(d / f"{day}.missing", day)), None)
        if marked is not None:
            raise self._no_file(SourceError(self.name, f"{day}: no file (marked missing in {marked})", 404), day)
        df = self._load(day, nse_bhav.bhav_url(day), f"{day}.csv", nse_bhav.parse_bhav, zipped=True, min_rows=self.min_cache_rows)
        self._memo[day] = df
        if len(self._memo) > MEMO_DAYS:
            self._memo.popitem(last=False)
        return df

    def _days(self, days: list[str]) -> list[pd.DataFrame]:
        """The files of these days; a day with no file (404 or not out yet) is skipped."""
        out = []
        for day in days:
            try:
                out.append(self._day(day))
            except SourceError as e:
                if not _skippable(e):
                    raise
                log.debug("%s: no file for %s (%s)", self.name, day, e.reason)
        return out

    def _load(self, day: str, url: str, name: str, parse: Callable[[bytes, str], pd.DataFrame], zipped: bool, min_rows: int = 0) -> pd.DataFrame:
        """One file parsed: from local_dirs, then cache_dir, then the network (written to cache_dir once it parses into at least
        min_rows rows). A 404 becomes NotPublished or NoData (_no_file); a file that can't be read
        (cut off, corrupt, wrong columns or day) is a SourceError and is not cached."""
        text = next(((f / name).read_bytes() for f in [*self.local_dirs, *([self.cache_dir] if self.cache_dir else [])] if (f / name).is_file()), None)
        fetched = text is None
        if fetched:
            try:
                payload = self.http.get(url)
            except SourceError as e:
                if e.status != 404 or isinstance(e, NotPublished):
                    raise
                raise self._no_file(e, day) from None
        try:
            if fetched:
                text = unzip(payload) if zipped else payload
            df = parse(text, day)
        except UNREADABLE as e:
            raise SourceError(self.name, f"{day} {name}: unreadable ({type(e).__name__}: {e})") from None
        if fetched and self.cache_dir is not None and len(df) >= min_rows:
            try:
                write_bytes_atomic(self.cache_dir / name, text)
            except OSError as e:
                log.warning("%s: could not cache %s: %s", self.name, name, e)
        return df

    # --- helpers -------------------------------------------------------------------------------------------------
    def _no_file(self, error: SourceError, day: str) -> SourceError:
        """A 404 (or a `.missing` marker) for day: NotPublished while the file may still come (nse_common.not_published), else NoData:
        no file that day (a holiday the calendar doesn't know, or before the archive starts), not a failure."""
        found = not_published(error, day, self.calendar, self._now)
        return found if isinstance(found, NotPublished) else NoData(found.source, found.reason, found.status)

    def _clock(self) -> datetime:
        return (self._now or utc_now)()

    def _sessions(self, start: str, end: str) -> list[str]:
        if end < start:
            return []
        return [d.isoformat() for d in self.calendar.days(date.fromisoformat(start), date.fromisoformat(end))]

    def _shift(self, day: str, sessions: int) -> str:
        """The trading day `sessions` sessions from day (negative: earlier)."""
        d, step, left = date.fromisoformat(day), (1 if sessions > 0 else -1), abs(sessions)
        while left:
            d += timedelta(days=step)
            left -= self.calendar.is_trading_day(d)
        return d.isoformat()

    @staticmethod
    def _concat(frames: list[pd.DataFrame]) -> pd.DataFrame:
        frames = [f[list(BAR_COLS)] for f in frames if len(f)]
        if not frames:
            return pd.DataFrame({c: pd.Series(dtype=object if c in ("symbol", "date") else "float64") for c in BAR_COLS})
        return pd.concat(frames, ignore_index=True)


def _norm(name: str) -> str:
    return " ".join(name.split()).upper()


def _skippable(error: SourceError) -> bool:
    """No file for the day: not out yet, or a 404 (a holiday the calendar doesn't know, or before the archive starts)."""
    return isinstance(error, NotPublished) or error.status == 404


def _final_marker(path: Path, day: str) -> bool:
    """A backtest `.missing` marker counts only if written after the day's files were due (22:00 IST that day).

    backtest writes a marker on any 404, including one hit before the file was out, so an earlier marker is ignored.
    """
    if not path.is_file():
        return False
    due = datetime.combine(date.fromisoformat(day), PUBLISHED_BY, tzinfo=IST)
    return datetime.fromtimestamp(path.stat().st_mtime, IST) >= due
