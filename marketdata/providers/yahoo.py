"""Yahoo Finance through yfinance: raw daily bars per stock, index bars (Sensex included), dividends and splits.

A port of app.market.fetcher (auto_adjust=False with actions, group_by ticker, no threads, the tidy step, the rate-limit detector on
yfinance's log), with the raw Close in place of today's split-adjusted use. Symbols map X -> X.NS; indices by name to ^NSEI, ^NSEBANK
and ^BSESN. yfinance is imported when a download runs, so marketdata imports without it.

yfinance opens its own connections, so this source paces itself: bucket.take(cost=batch size) before each download and bucket.done()
after it, so the 15 s gap counts from the end of each batch (the Task 8 ruling) and the hourly budget counts requests. A breaker, if
given, hears every batch as HttpClient's would. A download that raises is a SourceError naming only the exception's type; a symbol
missing from the answer is simply absent (the router treats it as missing).

Yahoo's dividends are on today's split-adjusted share basis; actions() turns each one back to the share basis of its own ex-date (the
Action contract) by multiplying by every split after it. Splits are read up to today for that, whatever end is asked.
"""

import logging
import re
from datetime import date, timedelta

import pandas as pd

from marketdata.core.models import BAR_COLS, Action, SourceLimits
from marketdata.errors import Paused, RateLimited, SourceError

NAME = "yahoo"
BATCH = 50
INDEX_CODES = {"NIFTY 50": "^NSEI", "NIFTY BANK": "^NSEBANK", "SENSEX": "^BSESN"}
PRICE = {"Open": "open", "High": "high", "Low": "low", "Close": "close", "Volume": "volume"}
BLOCK = re.compile(r"\b429\b|\b999\b|too many requests|rate ?limit", re.I)


class _Capture(logging.Handler):
    """yfinance logs per-ticker errors (rate limits included) instead of raising; listen for blocks there."""

    blocked = False

    def emit(self, record: logging.LogRecord) -> None:
        self.blocked = self.blocked or bool(BLOCK.search(record.getMessage()))


class _NoBucket:
    def take(self, cost: int = 1) -> None:
        pass

    def done(self) -> None:
        pass


def _empty() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype=object if c in ("symbol", "date") else float) for c in BAR_COLS})


def _next_day(day: str) -> str:
    return (date.fromisoformat(day) + timedelta(days=1)).isoformat()


class Yahoo:
    """DailyBars (per stock, 50 to a download), IndexBars and CorporateActions from Yahoo. download defaults to yfinance.download."""

    name = NAME
    credentials: tuple[str, ...] = ()
    whole_market = False

    def __init__(self, download=None, bucket=None, breaker=None, *, limits: SourceLimits | None = None):
        self._download = download
        self.bucket = bucket or _NoBucket()
        self.breaker = breaker
        self.limits = limits or SourceLimits(calls_per_second=1 / 15, min_gap_seconds=15.0, hourly_budget=2000, symbols_per_call=BATCH)

    # --- DailyBars ------------------------------------------------------------------------------------------------
    def bars(self, day: str, symbols: list[str] | None) -> pd.DataFrame:
        if symbols is None:
            raise SourceError(NAME, "bars need a symbol list: Yahoo answers per stock")
        frames = [self._bars({f"{s}.NS": s for s in symbols[i : i + BATCH]}, day, _next_day(day)) for i in range(0, len(symbols), BATCH)]
        return _concat(frames)

    def history(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        return self._bars({f"{symbol}.NS": symbol}, start, _next_day(end))

    # --- IndexBars ------------------------------------------------------------------------------------------------
    def index_bars(self, name: str, start: str, end: str) -> pd.DataFrame:
        """NIFTY 50, NIFTY BANK or SENSEX (case and spacing ignored); an empty frame for any other name."""
        code = INDEX_CODES.get(" ".join(name.split()).upper())
        return _empty() if code is None else self._bars({code: name}, start, _next_day(end))

    # --- CorporateActions -----------------------------------------------------------------------------------------
    def actions(self, start: str, end: str, symbols: list[str] | None) -> list[Action]:
        """Splits (Yahoo's ratio, new shares per old) and dividends on the share basis of their ex-date, start to end inclusive."""
        if symbols is None:
            raise SourceError(NAME, "actions need a symbol list: Yahoo answers per stock")
        out: list[Action] = []
        for i in range(0, len(symbols), BATCH):
            tickers = {f"{s}.NS": s for s in symbols[i : i + BATCH]}
            for symbol, d in _per_ticker(self._fetch(list(tickers), start=start), tickers):
                out += _actions(symbol, d, start, end)
        return out

    # --- downloads ------------------------------------------------------------------------------------------------
    def _bars(self, tickers: dict[str, str], start: str, end_exclusive: str) -> pd.DataFrame:
        last = (date.fromisoformat(end_exclusive) - timedelta(days=1)).isoformat()
        raw = self._fetch(list(tickers), start=start, end=end_exclusive)
        frames = []
        for symbol, answer in _per_ticker(raw, tickers):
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
        capture, yf_log = _Capture(), logging.getLogger("yfinance")
        yf_log.addHandler(capture)
        failure = None
        self.bucket.take(cost=len(tickers))
        try:
            raw = download(tickers, interval="1d", auto_adjust=False, actions=True, group_by="ticker", threads=False, progress=False, **dates)
        except Exception as exc:  # yfinance raises many types; only the type name is kept
            failure = (type(exc).__name__, bool(BLOCK.search(f"{type(exc).__name__} {exc}")))
        finally:
            self.bucket.done()
            yf_log.removeHandler(capture)
        if failure is not None or capture.blocked:
            limited = capture.blocked or failure[1]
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
    splits = pd.to_numeric(d.get("Stock Splits", pd.Series(0.0, index=d.index)), errors="coerce").fillna(0.0).to_numpy()
    split_at = [(day, float(r)) for day, r in zip(dates, splits, strict=True) if r > 0 and r != 1]
    out = []
    for day, ratio in split_at:
        if start <= day <= end:
            out.append(Action(symbol, day, "split", ratio, None, NAME))
    for day, amount in zip(dates, divs, strict=True):
        if amount > 0 and start <= day <= end:
            later = 1.0
            for ex, ratio in split_at:
                later *= ratio if ex > day else 1.0
            out.append(Action(symbol, day, "dividend", None, round(float(amount) * later, 6), NAME))
    return out


def _concat(frames: list[pd.DataFrame]) -> pd.DataFrame:
    frames = [f for f in frames if not f.empty]
    return pd.concat(frames, ignore_index=True)[list(BAR_COLS)] if frames else _empty()
