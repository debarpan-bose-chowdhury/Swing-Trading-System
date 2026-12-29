"""Yahoo Finance through yfinance: raw daily bars per stock, index bars (Sensex included), dividends and splits.

A port of the old ticker pipeline's fetcher (auto_adjust=False with actions, group_by ticker, no threads, the tidy step, the rate-limit detector on
yfinance's log), with raw (traded) prices in place of today's split-adjusted ones. Symbols map X -> X.NS; indices by name to ^NSEI, ^NSEBANK
and ^BSESN. yfinance is imported when a download runs, so marketdata imports without it.

yfinance opens its own connections, so this source paces itself: bucket.take(cost=batch size) before each download and bucket.done()
after it, so the 15 s gap counts from the end of each batch, as for every source, and the hourly budget counts requests. A breaker, if
given, hears every batch as HttpClient's would. A download that raises is a SourceError naming only the exception's type. yfinance
swallows network errors (it logs "N Failed download" and answers an empty frame), so a download that logged a failed ticker and
answered no rows is a SourceError too, and the router asks the next source; one that answered rows for some tickers keeps them. A
symbol missing from the answer, or one Yahoo logs as not served (possibly delisted), is simply absent (the router treats it as
missing). Yahoo also logs that for a stock it does serve, when it fails for a moment, so actions() names the stocks it gave no prices
for in unanswered: no action from one of those is no answer, not "it had none". recorded_download reports each
download to a CallRecord sink (build_sources passes it: the calls table, verify's requests).

Yahoo's prices and volumes are split-adjusted even with auto_adjust=False, so stock bars are made raw again: each download runs to
today (no end), so every later split is seen; a row's Open, High, Low and Close are multiplied by the product of the split ratios
(new shares per old; a consolidation's is below 1) whose ex-date is after the row's date, and its Volume divided by it (rounded to
whole shares, kept float like the module's adjusted volumes); then rows are cut to [start, end]. A stock row with a volume of 0 is
left out: Yahoo fills a session a stock didn't trade with a zero-volume row, mostly the last close but not always (SHERVANI 321.75
against 305.70 on 24 Dec 2026), and storing it would make up a price; the stock is then missing from Yahoo for that session, as it is
from NSE's file. Index bars are left as Yahoo gives them: an index has no splits, and its volume may be 0.

Yahoo's dividends are on today's split-adjusted share basis; actions() turns each one back to the share basis of its own ex-date (the
Action contract) by multiplying by every split on or after that day (Yahoo's figure is on the new basis on a split's own ex-date too:
BPCL 2012-07-13, 11 declared and a 1:1 bonus, is 5.5 in the new shares). Splits are read up to today for that, whatever end is asked.
"""

import logging
import re
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

import numpy as np
import pandas as pd

from marketdata.core.models import BAR_COLS, Action, SourceLimits, next_day
from marketdata.errors import Paused, RateLimited, SourceError
from marketdata.providers.http import CallRecord

if TYPE_CHECKING:
    from marketdata.services.ratelimit import Breaker, TokenBucket

NAME = "yahoo"
BATCH = 50
INDEX_CODES = {"NIFTY 50": "^NSEI", "NIFTY BANK": "^NSEBANK", "SENSEX": "^BSESN"}
PRICE = {"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"}
BLOCK = re.compile(r"\b429\b|\b999\b|too many requests|rate ?limit", re.I)


FAILED = re.compile(r"failed download", re.I)
FAILED_HEAD = re.compile(r"^\s*\d+ failed downloads?:?\s*$", re.I)
DETAIL = re.compile(r"^\s*\[([^\]]*)\]:")  # multi.py's "['A.NS', 'B.NS']: <error>", one record per distinct error
NOT_SERVED = re.compile(r"possibly delisted|no (?:price )?data found|no timezone found|PricesMissing|TzMissing", re.I)


class _Listen(logging.Handler):
    """yfinance logs rate limits and failed downloads instead of raising them; listen for them while a download runs. failed counts
    the tickers that failed (a network error, say), no_data those it doesn't serve (possibly delisted, no price data).

    yfinance 1.7.0 logs a failed download as records of its own (multi.py): each ticker's own error first (base.py, history.py),
    then the head "N Failed download(s):", then one record per distinct error listing its tickers. The head counts nothing; the
    tickers are counted from the detail lines' lists, and the other error records count only when no detail line came (a
    yfinance that logs another way is still heard)."""

    def __init__(self):
        super().__init__()
        self.blocked = False
        self._listed = {"failed": 0, "no_data": 0}  # from the detail lines
        self._loose = {"failed": 0, "no_data": 0}  # from any other error record

    def _count(self, kind: str) -> int:
        return self._listed[kind] if any(self._listed.values()) else self._loose[kind]

    @property
    def failed(self) -> int:
        return self._count("failed")

    @property
    def no_data(self) -> int:
        return self._count("no_data")

    def emit(self, record: logging.LogRecord) -> None:
        text = record.getMessage()
        if BLOCK.search(text):
            self.blocked = True
            return
        if record.levelno < logging.ERROR and not FAILED.search(text):
            return
        for line in text.splitlines():
            if not line.strip() or FAILED_HEAD.match(line):
                continue
            kind = "no_data" if NOT_SERVED.search(line) else "failed"
            listed = DETAIL.match(line)
            if listed:
                self._listed[kind] += max(1, len(re.findall(r"'([^']+)'", listed.group(1))))
            else:
                self._loose[kind] += 1


@contextmanager
def _listening() -> Iterator[_Listen]:
    handler, yf_log = _Listen(), logging.getLogger("yfinance")
    yf_log.addHandler(handler)
    try:
        yield handler
    finally:
        yf_log.removeHandler(handler)


def _no_rows(raw: object) -> bool:
    return raw is None or not len(raw)


def recorded_download(on_call: Callable[[CallRecord], None], download: Callable[..., pd.DataFrame] | None = None,
                      clock: Callable[[], float] | None = None) -> Callable[..., pd.DataFrame]:
    """yfinance.download (or download) wrapped so each download is reported to on_call as a CallRecord: this provider opens its own
    connections, so HttpClient never sees them (config.build_sources passes it, so they reach the run's calls table and verify's
    requests.csv). The outcome is rate_limited when yfinance logs or raises a block; error when it raises anything else (raised on) or
    logs a failed ticker; no_data when it logs only tickers it doesn't serve. The answer is returned as given: telling a failure from
    an empty answer is the provider's (Yahoo._fetch)."""

    def run(tickers: str | list[str], **kw: object) -> pd.DataFrame:
        fn = download
        if fn is None:
            import yfinance  # noqa: PLC0415 - optional at import time; resolved per call

            fn = yfinance.download
        tick = clock or time.perf_counter
        start, outcome = tick(), "ok"
        with _listening() as heard:
            try:
                return fn(tickers, **kw)
            except Exception as exc:
                outcome = "rate_limited" if BLOCK.search(f"{type(exc).__name__} {exc}") else "error"
                raise
            finally:
                if heard.blocked:
                    outcome = "rate_limited"
                elif outcome == "ok" and heard.failed:
                    outcome = "error"
                elif outcome == "ok" and heard.no_data:
                    outcome = "no_data"
                span = " ".join(f"{k}={kw[k]}" for k in ("start", "end", "period") if kw.get(k))
                n = len(tickers.split()) if isinstance(tickers, str) else len(tickers)
                on_call(CallRecord(NAME, f"yfinance download {n} ticker(s) {span}".strip(), None, 0, tick() - start, outcome))

    return run


class _NoBucket:
    def take(self, cost: int = 1) -> None:
        pass

    def done(self) -> None:
        pass


def _empty() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype=object if c in ("symbol", "date") else float) for c in BAR_COLS})


def _ratios(d: pd.DataFrame) -> np.ndarray:
    """Each row's split ratio (1 where there is none) from a ticker frame's Stock Splits column."""
    splits = pd.to_numeric(d.get("Stock Splits", pd.Series(0.0, index=d.index)), errors="coerce").fillna(0.0).to_numpy(np.float64)
    return np.where((splits > 0) & np.isfinite(splits), splits, 1.0)


def _unsplit(d: pd.DataFrame) -> pd.DataFrame:
    """A ticker frame (ISO date index) with Yahoo's split adjustment undone: OHLC x, Volume / the splits after each row's date."""
    d = d.sort_index()
    later = np.append(np.cumprod(_ratios(d)[::-1])[::-1][1:], 1.0)  # product of the ratios of the rows after each row
    out = d.copy()
    for col in ("Open", "High", "Low", "Close"):
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce").to_numpy(np.float64) * later
    if "Volume" in out.columns:
        out["Volume"] = np.round(pd.to_numeric(out["Volume"], errors="coerce").to_numpy(np.float64) / later)
    return out


def _traded(unsplit: pd.DataFrame, given: pd.DataFrame) -> pd.DataFrame:
    """unsplit without the sessions whose volume Yahoo gave as 0: a session the stock didn't trade, which Yahoo fills (not a bar).
    Dropped after _unsplit, so a split Yahoo records on such a row still applies to the rows before it; judged on Yahoo's own volume,
    so a tiny volume that rounds to 0 once unsplit stays."""
    if "Volume" not in given.columns:
        return unsplit
    idle = given.index[(pd.to_numeric(given["Volume"], errors="coerce") == 0).to_numpy()]
    return unsplit[~unsplit.index.isin(idle)]


class Yahoo:
    """DailyBars (per stock, 50 to a download), IndexBars and CorporateActions from Yahoo. download defaults to yfinance.download."""

    name = NAME
    credentials: tuple[str, ...] = ()
    whole_market = False

    def __init__(self, download: Callable[..., pd.DataFrame] | None = None, bucket: "TokenBucket | None" = None, breaker: "Breaker | None" = None,
                 *, limits: SourceLimits | None = None):
        self._download = download
        self.bucket = bucket or _NoBucket()
        self.breaker = breaker
        self.unanswered: list[str] = []  # the stocks the last actions() call got no price row for
        self.limits = limits or SourceLimits(calls_per_second=1 / 15, min_gap_seconds=15.0, hourly_budget=2000, symbols_per_call=BATCH)

    # --- DailyBars ------------------------------------------------------------------------------------------------
    def bars(self, day: str, symbols: list[str] | None) -> pd.DataFrame:
        if symbols is None:
            raise SourceError(NAME, "bars need a symbol list: Yahoo answers per stock")
        return _concat([self._bars({f"{s}.NS": s for s in symbols[i : i + BATCH]}, day, day) for i in range(0, len(symbols), BATCH)])

    def history(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        return self._bars({f"{symbol}.NS": symbol}, start, end)

    # --- IndexBars ------------------------------------------------------------------------------------------------
    def index_bars(self, name: str, start: str, end: str) -> pd.DataFrame:
        """NIFTY 50, NIFTY BANK or SENSEX (case and spacing ignored); an empty frame for any other name."""
        code = INDEX_CODES.get(" ".join(name.split()).upper())
        return _empty() if code is None else self._bars({code: name}, start, end, index=True)

    # --- CorporateActions -----------------------------------------------------------------------------------------
    def actions(self, start: str, end: str, symbols: list[str] | None) -> list[Action]:
        """Splits (Yahoo's ratio, new shares per old) and dividends on the share basis of their ex-date, start to end inclusive."""
        if symbols is None:
            raise SourceError(NAME, "actions need a symbol list: Yahoo answers per stock")
        out: list[Action] = []
        answered: set[str] = set()
        self.unanswered = list(symbols)  # stays so when a batch raises
        for i in range(0, len(symbols), BATCH):
            tickers = {f"{s}.NS": s for s in symbols[i : i + BATCH]}
            for symbol, d in _per_ticker(self._fetch(list(tickers), start=start), tickers):
                if "Close" in d.columns and d.Close.notna().any():
                    answered.add(symbol)
                out += _actions(symbol, d, start, end)
        self.unanswered = [s for s in symbols if s not in answered]
        return out

    # --- downloads ------------------------------------------------------------------------------------------------
    def _bars(self, tickers: dict[str, str], start: str, last: str, index: bool = False) -> pd.DataFrame:
        """BAR_COLS from start to last. Stocks are downloaded to today and made raw (_unsplit); indices to last, as given."""
        raw = self._fetch(list(tickers), start=start, end=next_day(last)) if index else self._fetch(list(tickers), start=start)
        frames = []
        for symbol, given in _per_ticker(raw, tickers):
            answer = given if index else _traded(_unsplit(given), given)
            prices = [c for c in PRICE if c != "Volume" and c in answer.columns]
            d = answer.dropna(how="all", subset=prices) if prices else answer.iloc[0:0]
            out = pd.DataFrame({"symbol": symbol, "date": d.index.to_numpy(dtype=object)})
            for src, col in PRICE.items():
                out[col] = pd.to_numeric(d[src], errors="coerce").to_numpy() if src in d.columns else float("nan")
            for col in ("prev_close", "value", "open_interest"):
                out[col] = float("nan")
            frames.append(out[(out.date >= start) & (out.date <= last)].drop_duplicates("date", keep="last"))
        return _concat(frames)

    def _fetch(self, tickers: list[str], **dates) -> pd.DataFrame | None:
        """One download through the bucket and breaker. yfinance's errors become SourceError (type name only) or RateLimited."""
        if self.breaker is not None and self.breaker.open:
            raise Paused(NAME, "paused: too many rate-limit refusals this run")
        download = self._download
        if download is None:
            import yfinance  # noqa: PLC0415 - optional at import time; resolved per call

            download = yfinance.download
        self.bucket.take(cost=len(tickers))
        if self.breaker is not None and self.breaker.open:  # it may have opened while this call waited for its turn
            raise Paused(NAME, "paused: too many rate-limit refusals this run")
        failure = None
        try:
            with _listening() as heard:
                raw = download(tickers, interval="1d", auto_adjust=False, actions=True, group_by="ticker", threads=False, progress=False, **dates)
        except Exception as exc:  # yfinance raises many types; only the type name is kept
            failure = (type(exc).__name__, bool(BLOCK.search(f"{type(exc).__name__} {exc}")))
        finally:
            self.bucket.done()
        if failure is None and heard.failed and not heard.blocked and _no_rows(raw):
            failure = (f"{heard.failed} ticker(s)", False)  # yfinance swallowed the error (a network failure): not an empty answer
        if failure is not None or heard.blocked:
            limited = heard.blocked or failure[1]
            if self.breaker is not None:
                self.breaker.record(ok=False, rate_limited=limited)
            if limited:
                raise RateLimited(NAME, f"download of {len(tickers)} ticker(s): rate limited")
            raise SourceError(NAME, f"download of {len(tickers)} ticker(s) failed: {failure[0]}")
        if self.breaker is not None:
            self.breaker.record(ok=True)
        return raw


def _per_ticker(raw: pd.DataFrame | None, tickers: dict[str, str]):
    """(symbol, that ticker's frame indexed by ISO date text) for each asked ticker present in a yfinance answer."""
    if raw is None or raw.empty:
        return
    if not isinstance(raw.columns, pd.MultiIndex):
        raw = pd.concat({next(iter(tickers)): raw}, axis=1)
    elif not set(raw.columns.get_level_values(0)) & set(tickers):
        raw = raw.swaplevel(0, 1, axis=1)  # (Price, Ticker) when not grouped by ticker
    present = set(raw.columns.get_level_values(0))
    for ticker, symbol in tickers.items():
        if ticker in present:
            d = raw[ticker].copy()
            d.index = pd.Index(pd.to_datetime(d.index).strftime("%Y-%m-%d"), dtype=object)
            yield symbol, d


def _actions(symbol: str, d: pd.DataFrame, start: str, end: str) -> list[Action]:
    dates = list(d.index)
    divs = pd.to_numeric(d.get("Dividends", pd.Series(0.0, index=d.index)), errors="coerce").fillna(0.0).to_numpy()
    split_at = [(day, float(r)) for day, r in zip(dates, _ratios(d), strict=True) if r != 1]
    out = []
    for day, ratio in split_at:
        if start <= day <= end and not 0.95 <= ratio <= 1.05:  # no real split: Yahoo writes a rights issue or a demerger this way
            out.append(Action(symbol, day, "split", ratio, None, NAME))
    for day, amount in zip(dates, divs, strict=True):
        if 0 < amount < np.inf and start <= day <= end:
            later = 1.0
            for ex, ratio in split_at:
                later *= ratio if ex >= day else 1.0  # its own ex-date's split too: the dividend is per share before it
            out.append(Action(symbol, day, "dividend", None, round(float(amount) * later, 6), NAME))
    return out


def _concat(frames: list[pd.DataFrame]) -> pd.DataFrame:
    frames = [f for f in frames if not f.empty]
    return pd.concat(frames, ignore_index=True)[list(BAR_COLS)] if frames else _empty()
