"""NSE archive files: the daily bhavcopy (every stock, one file a day) and the daily index file.

Serves DailyBars (whole market), IndexBars, Instruments (symbol, series, ISIN from the day's file) and CorporateActions (splits
implied by prev_close, then confirmed and supplemented by the tape rules, per the plan's Task 4 amendment). Ported from backtest.bhav
(URLs, column maps, the 404 = no file rule) with the HttpClient doing every request; the router does the retries.

A day's file is read from local_dirs first (backtest/data/bhav/raw keeps `<ISO day>.csv`), then cache_dir, then the network; a
download that parses is written to cache_dir under the same name (the index file under its own name), atomically.
"""

import logging
from collections import OrderedDict
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from marketdata.core.adjust import confirm, implied_actions, tape_actions
from marketdata.core.calendar import IST, Calendar
from marketdata.core.models import BAR_COLS, Action, Instrument, SourceLimits
from marketdata.errors import NotPublished, SourceError
from marketdata.providers import nse_bhav
from marketdata.providers.nse_common import atomic_write, not_published, unzip, utc_now

log = logging.getLogger(__name__)

IMPLIED_TOL = 0.005  # adjust.implied_actions' default, also confirm's ratio tolerance
MEMO_DAYS = 64  # parsed days kept in memory, so actions() over overlapping windows doesn't parse a file twice


class NseFiles:
    """The NSE archive files source. calendar decides trading days (default: weekdays); now() is an aware clock read at call time."""

    name = "nse_files"
    credentials: tuple[str, ...] = ()
    whole_market = True

    def __init__(
        self,
        http,
        cache_dir: Path | None = None,
        local_dirs: list[Path] | tuple[Path, ...] = (),
        *,
        calendar: Calendar | None = None,
        now: Callable[[], datetime] | None = None,
        limits: SourceLimits | None = None,
        tape_rules: dict | None = None,
    ):
        self.http = http
        self.cache_dir = Path(cache_dir) if cache_dir is not None else None
        self.local_dirs = [Path(d) for d in local_dirs]
        self.calendar = calendar or Calendar({})
        self.limits = limits or SourceLimits(calls_per_second=2.0)
        self.tape_rules = tape_rules
        self.notes: list[str] = []  # the last actions() call's disagreements and unresolved breaks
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
        """One index from the daily index files, matched by name without regard to case or spacing; symbol is the name asked."""
        want = " ".join(name.split()).upper()
        frames = []
        for day in self._sessions(start, end):
            try:
                df = self._load(day, nse_bhav.index_url(day), nse_bhav.index_file_name(day), nse_bhav.parse_index, zipped=False)
            except SourceError as e:
                if not _skippable(e):
                    raise
                continue
            hit = df[df.symbol.map(lambda s: " ".join(s.split()).upper()) == want]
            frames.append(hit.assign(symbol=name))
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
        unresolved breaks of this call."""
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
        self.notes = [n for n in [*disagree, *notes] if start <= n.split(" ")[1].rstrip(":") <= end]
        for note in self.notes:
            log.info("%s: %s", self.name, note)
        return sorted((a for a in used if start <= a.ex_date <= end), key=lambda a: (a.symbol, a.ex_date))

    # --- files ---------------------------------------------------------------------------------------------------
    def _day(self, day: str) -> pd.DataFrame:
        """BAR_COLS + series + isin for one day's bhavcopy (memoised)."""
        if day in self._memo:
            self._memo.move_to_end(day)
            return self._memo[day]
        df = self._load(day, nse_bhav.bhav_url(day), f"{day}.csv", nse_bhav.parse_bhav, zipped=True)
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

    def _load(self, day: str, url: str, name: str, parse: Callable[[bytes, str], pd.DataFrame], zipped: bool) -> pd.DataFrame:
        """One file parsed: from local_dirs, then cache_dir, then the network (written to cache_dir once it parses). A 404 becomes
        NotPublished or stays a SourceError (see nse_common.not_published); a file that can't be read is a SourceError."""
        text = next(((f / name).read_bytes() for f in [*self.local_dirs, *([self.cache_dir] if self.cache_dir else [])] if (f / name).is_file()), None)
        fetched = text is None
        if fetched:
            try:
                payload = self.http.get(url)
            except SourceError as e:
                if e.status != 404 or isinstance(e, NotPublished):
                    raise
                raise not_published(e, day, self.calendar, self._now) from None
        try:
            if fetched:
                text = unzip(payload) if zipped else payload
            df = parse(text, day)
        except (ValueError, KeyError, UnicodeDecodeError) as e:
            raise SourceError(self.name, f"{day} {name}: {e}") from None
        if fetched and self.cache_dir is not None:
            atomic_write(self.cache_dir / name, text)
        return df

    # --- helpers -------------------------------------------------------------------------------------------------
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


def _skippable(error: SourceError) -> bool:
    """No file for the day: not out yet, or a 404 (a holiday the calendar doesn't know, or before the archive starts)."""
    return isinstance(error, NotPublished) or error.status == 404
