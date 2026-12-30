"""A fake market for the update and backfill tests: 40 stocks, 2 indices, a split, a dividend, a rename, a holiday and a special
Saturday, and fake sources that serve it through the ports, each with a call log and an injectable failure. No socket, no sleep.

Market.now decides what is published: a day after the newest final session as of now raises NotPublished, as NSE's files do, and
FakeFiles answers a published session with no rows (a holiday the calendar lacks) with NoData, as NseFiles answers a past day's 404.
"""

import logging
from datetime import date, datetime

import pandas as pd

from marketdata.core.calendar import IST, Calendar
from marketdata.core.models import BAR_COLS, Action, Instrument, SourceLimits
from marketdata.errors import NoData, NotPublished
from marketdata.storage.duckdb_store import Store

FIRST, LAST = "2026-05-04", "2026-12-14"
HOLIDAY, SPECIAL = "2026-11-24", "2026-11-07"  # a Tuesday holiday, a special Saturday session
SPLIT = ("S01", "2026-08-03", 2.0)
DIVIDEND = ("S02", "2026-07-01", 5.0)
OLD, NEW, RENAMED = "S03", "NEWCO", "2026-09-01"
INDICES = ("NIFTY 50", "NIFTY BANK")  # NIFTY BANK's volume is null, as NSE's index file gives it
STOCKS = 40
BRIEF = "BRIEF"  # Market(brief=...): a stock listed and delisted inside a span


def ist(day: str, hhmm: str = "21:00") -> datetime:
    return datetime.fromisoformat(f"{day}T{hhmm}").replace(tzinfo=IST)


def isin(n: int) -> str:
    return f"INE{n:03d}X01019"


class Market:
    """stocks: how many (S00 ..; fewer keeps a by-stock test short); brief: (first, last) sessions on which the stock BRIEF is listed
    and trades (listed and delisted inside them); halted: symbol -> the day from which it has no bars (still listed: dormant)."""

    def __init__(self, now: datetime, *, stocks: int = STOCKS, brief: tuple[str, str] | None = None, halted: dict[str, str] | None = None):
        self.now, self.brief, self.stocks = now, brief, stocks
        self.calendar = Calendar({HOLIDAY: "holiday", SPECIAL: "special"})
        self.sessions = [d.isoformat() for d in self.calendar.days(date.fromisoformat(FIRST), date.fromisoformat(LAST))]
        rows, last = [], {}
        for i, day in enumerate(self.sessions):
            for n in range(stocks):
                close = round((100 + 5 * n) * (1 + 0.001 * i) / (SPLIT[2] if n == 1 and day >= SPLIT[1] else 1), 2)
                prev = last.get(n)
                if prev is not None and n == 1 and day == SPLIT[1]:
                    prev = round(prev / SPLIT[2], 2)
                volume = 1000 * (n + 1) + i
                rows.append(
                    (
                        self.symbol(n, day),
                        day,
                        round(close * 0.995, 2),
                        round(close * 1.01, 2),
                        round(close * 0.985, 2),
                        close,
                        prev,
                        volume,
                        close * volume,
                        None,
                    )
                )
                last[n] = close
            if brief and brief[0] <= day <= brief[1]:
                c = round(50 * (1 + 0.001 * i), 2)
                rows.append((BRIEF, day, c, round(c * 1.01, 2), round(c * 0.99, 2), c, last.get(-1), 500 + i, c * (500 + i), None))
                last[-1] = c
        self.bars = pd.DataFrame(rows, columns=list(BAR_COLS))
        for symbol, since in (halted or {}).items():
            self.bars = self.bars[~((self.bars.symbol == symbol) & (self.bars.date >= since))].reset_index(drop=True)

    def newest(self) -> str:
        return self.calendar.last_final_session(self.now).isoformat()

    def published(self, day: str) -> bool:
        return day <= self.newest()

    @staticmethod
    def symbol(n: int, day: str) -> str:
        return NEW if n == 3 and day >= RENAMED else f"S{n:02d}"

    def day(self, day: str) -> pd.DataFrame:
        return self.bars[self.bars.date == day].reset_index(drop=True)

    def instruments(self, day: str) -> list[Instrument]:
        out = [Instrument(symbol=self.symbol(n, day), kind="equity", isin=isin(n), series="EQ") for n in range(self.stocks)]
        if self.brief and self.brief[0] <= day <= self.brief[1]:
            out.append(Instrument(symbol=BRIEF, kind="equity", isin=isin(99), series="EQ"))
        return out

    def index(self, name: str, start: str, end: str) -> pd.DataFrame:
        base = 20000.0 if name == INDICES[0] else 45000.0
        days = [d for d in self.sessions if start <= d <= end and self.published(d)]
        rows = []
        for d in days:
            c = round(base * (1 + 0.001 * self.sessions.index(d)), 2)
            rows.append((name, d, c * 0.995, c * 1.01, c * 0.985, c, None, None if name == INDICES[1] else 10**6, None, None))
        return pd.DataFrame(rows, columns=list(BAR_COLS))


class Fake:
    """A source's common parts: name, limits, credentials, the calls made (method, args) and fail(method, args), which may raise."""

    whole_market: bool | None = None

    def __init__(self, market: Market, name: str, *, history_start: str = "2007-09-17", symbols_per_call: int = 1, credentials=()):
        self.market, self.name, self.credentials = market, name, tuple(credentials)
        self.limits = SourceLimits(calls_per_second=1.0, history_start=history_start, symbols_per_call=symbols_per_call)
        self.calls: list[tuple] = []
        self.fail = None

    def _call(self, method: str, *args) -> None:
        self.calls.append((method, args))
        if self.fail is not None:
            self.fail(method, *args)

    def asked(self, method: str) -> list[tuple]:
        return [args for m, args in self.calls if m == method]


class FakeFiles(Fake):
    """The NSE archive files: whole market by day, index bars, the day's instruments (with ISINs) and the split."""

    whole_market = True

    def __init__(self, market: Market, name: str = "nse_files", **kw):
        super().__init__(market, name, **kw)
        self.bad_rows: dict[str, int] = {}  # day -> how many of its rows come broken (high below low)

    def _published(self, day: str) -> None:
        if not self.market.published(day):
            raise NotPublished(self.name, f"{day} not out yet")

    def bars(self, day: str, symbols: list[str] | None) -> pd.DataFrame:
        self._call("bars", day)
        self._published(day)
        df = self.market.day(day)
        if df.empty:
            raise NoData(self.name, f"{day}: no file", 404)
        if self.bad_rows.get(day):
            df = df.copy()
            df.loc[: self.bad_rows[day] - 1, "high"] = df.loc[: self.bad_rows[day] - 1, "low"] * 0.5
        return df if symbols is None else df[df.symbol.isin(symbols)].reset_index(drop=True)

    def history(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        self._call("history", symbol, start, end)
        b = self.market.bars
        return b[(b.symbol == symbol) & (b.date >= start) & (b.date <= min(end, self.market.newest()))].reset_index(drop=True)

    def index_bars(self, name: str, start: str, end: str) -> pd.DataFrame:
        self._call("index_bars", name, start, end)
        return self.market.index(name, start, end)

    def instruments(self, as_of: str) -> list[Instrument]:
        self._call("instruments", as_of)
        self._published(as_of)
        return self.market.instruments(as_of)

    def actions(self, start: str, end: str, symbols: list[str] | None) -> list[Action]:
        self._call("actions", start, end)
        sym, ex, ratio = SPLIT
        return [Action(sym, ex, "split", ratio, None, self.name)] if start <= ex <= end and self.market.published(ex) else []


class FakeSite(Fake):
    """The NSE web site: today's instrument list, the newest market caps and surveillance lists, holidays and the dividend."""

    def __init__(self, market: Market, name: str = "nse_site", **kw):
        super().__init__(market, name, **kw)

    def instruments(self, as_of: str) -> list[Instrument]:
        self._call("instruments", as_of)
        return self.market.instruments(self.market.newest())

    def _newest(self, day: str) -> None:
        if day != self.market.newest():
            raise NotPublished(self.name, f"only {self.market.newest()} is served")

    def caps(self, day: str) -> pd.DataFrame:
        self._call("caps", day)
        self._newest(day)
        df = self.market.day(day)
        return pd.DataFrame({"symbol": df.symbol, "date": day, "market_cap": df.close * 1e7})

    def lists(self, day: str) -> pd.DataFrame:
        self._call("lists", day)
        self._newest(day)
        return pd.DataFrame({"date": [day, day], "list": ["ASM", "GSM"], "symbol": ["S10", "S11"], "stage": ["I", "II"]})

    def holidays(self, year: int) -> dict[str, str]:
        self._call("holidays", year)
        return {d: s for d, s in ((HOLIDAY, "holiday"), (SPECIAL, "special")) if d.startswith(str(year))}

    def actions(self, start: str, end: str, symbols: list[str] | None) -> list[Action]:
        self._call("actions", start, end)
        sym, ex, amount = DIVIDEND
        return [Action(sym, ex, "dividend", None, amount, self.name)] if start <= ex <= end else []


class FakeStock(Fake):
    """A per-stock source (SmartAPI or Yahoo): bars by symbol. scale: symbol -> price factor (drift); hide: days it lacks; bad: symbols
    whose rows are broken (high below low); refused: as SmartApi's login latch sets it."""

    whole_market = False

    def __init__(self, market: Market, name: str = "smartapi", **kw):
        super().__init__(market, name, **kw)
        self.scale: dict[str, float] = {}
        self.hide: set[str] = set()
        self.bad: set[str] = set()
        self.refused: str | None = None

    def _rows(self, frame: pd.DataFrame) -> pd.DataFrame:
        df = frame[~frame.date.isin(self.hide) & (frame.date <= self.market.newest())].copy()
        for sym, factor in self.scale.items():
            hit = df.symbol == sym
            for col in ("open", "high", "low", "close", "prev_close"):
                df.loc[hit, col] = df.loc[hit, col] * factor
        broken = df.symbol.isin(self.bad)
        df.loc[broken, "high"] = df.loc[broken, "low"] * 0.5
        return df.reset_index(drop=True)

    def bars(self, day: str, symbols: list[str] | None) -> pd.DataFrame:
        self._call("bars", day, tuple(symbols or ()))
        df = self.market.day(day)
        return self._rows(df[df.symbol.isin(symbols or [])])

    def history(self, symbol: str, start: str, end: str) -> pd.DataFrame:
        self._call("history", symbol, start, end)
        b = self.market.bars
        first = max(start, self.limits.history_start)
        return self._rows(b[(b.symbol == symbol) & (b.date >= first) & (b.date <= end)])


class FakeYahoo(FakeStock):
    """Yahoo: a per-stock source that also gives dividends, in batches of `batch` symbols (one logged call per batch, as yfinance
    downloads them)."""

    def __init__(self, market: Market, name: str = "yahoo", *, batch: int = 50, **kw):
        super().__init__(market, name, **kw)
        self.batch = batch
        self.silent: list[set[str]] = []  # the stocks each next actions() call gives no answer for, one set a call
        self.unanswered: list[str] = []

    def actions(self, start: str, end: str, symbols: list[str] | None) -> list[Action]:
        asked = list(symbols or [])
        for i in range(0, len(asked), self.batch):
            self._call("actions", start, end, tuple(asked[i : i + self.batch]))
        silent = self.silent.pop(0) if self.silent else set()
        self.unanswered = [s for s in asked if s in silent]
        asked = [s for s in asked if s not in silent]
        sym, ex, amount = DIVIDEND
        return [Action(sym, ex, "dividend", None, amount, self.name)] if sym in asked and start <= ex <= end else []


class FakeTri(Fake):
    def __init__(self, market: Market, name: str = "niftyindices", **kw):
        super().__init__(market, name, **kw)

    def tri(self, name: str, start: str, end: str) -> pd.DataFrame:
        self._call("tri", name, start, end)
        idx = self.market.index(name, start, end)
        return pd.DataFrame({"index": name, "date": idx.date, "value": idx.close * 1.5})


def sources(market: Market) -> dict:
    return {
        "nse_files": FakeFiles(market),
        "nse_site": FakeSite(market),
        "smartapi": FakeStock(market, "smartapi"),
        "yahoo": FakeStock(market, "yahoo"),
        "niftyindices": FakeTri(market),
    }


def seed(store: Store, market: Market, through: str, *, backfilled: bool = True) -> None:
    """The store as an update run on through would leave it: calendar, instruments (the rename included), bars, index bars, the
    actions, and the day-only lists and TRI of through; backfilled: a backfill covered it from FIRST (mark backfillFrom)."""
    b = market.bars[market.bars.date <= through]
    with store.hold(), store.write(None, 1) as w:
        w.set_calendar({HOLIDAY: "holiday", SPECIAL: "special"})
        w.upsert_instruments(market.instruments(FIRST))
        w.upsert_bars(b[b.date < RENAMED].assign(source="nse_files"))
        if through >= RENAMED:
            w.upsert_instruments(market.instruments(through))
            w.add_links(pd.DataFrame({"old": [OLD], "new": [NEW], "date": [RENAMED], "source": ["ISIN"]}))
            w.upsert_bars(b[b.date >= RENAMED].assign(source="nse_files"))
        w.upsert_instruments([Instrument(symbol=n, kind="index") for n in INDICES])
        for name in INDICES:
            idx = market.index(name, FIRST, through)
            w.upsert_bars(idx.assign(volume=idx.volume.fillna(0).astype("int64"), source="nse_files"), kind="index")
        for sym, ex, kind, ratio, amount, src in (
            (*SPLIT[:2], "split", SPLIT[2], None, "nse_files"),
            (*DIVIDEND[:2], "dividend", None, DIVIDEND[2], "nse_site"),
        ):
            if ex <= through:
                w.upsert_actions([Action(sym, ex, kind, ratio, amount, src)], ex)
        day = b[b.date == through]
        w.upsert_caps(pd.DataFrame({"symbol": day.symbol, "date": through, "market_cap": day.close * 1e7}), "nse_site")
        w.upsert_surveillance(pd.DataFrame({"date": [through], "list": ["ASM"], "symbol": ["S10"], "stage": ["I"]}), "nse_site")
        tri = market.index(INDICES[0], FIRST, through)
        w.upsert_tri(pd.DataFrame({"index": INDICES[0], "date": tri.date, "value": tri.close * 1.5}), "niftyindices")
        w.set_mark("instruments", through)
        w.set_mark("corporateActions", through)
        if backfilled:
            w.set_mark("backfillFrom", FIRST)  # a backfill covered the market from its first day (tests set historyStart = FIRST)
    store.finish_run(1, "ok")


# ---------------------------------------------------------------------------------------------------- yfinance's failure log
NETWORK = "ConnectionError('Failed to resolve query1.finance.yahoo.com')"
UNSERVED = "possibly delisted; no price data found  (1d 2024-01-01 -> 2024-01-04)"
NO_TZ = "possibly delisted; no timezone found"


def log_failed_download(errors: dict[str, list[str]]) -> None:
    """Log a failed yfinance.download as yfinance 1.7.0 does: each ticker's own record first (base.py's "Failed to get ticker" for a
    network error, history.py's "$T: <reason>" for one Yahoo doesn't serve), then multi.py's head as a record of its own
    ("\nN Failed download(s):"), then one record per distinct error with the list of its tickers. errors: reason -> tickers."""
    log = logging.getLogger("yfinance")
    for reason, tickers in errors.items():
        for t in tickers:
            log.error(f"${t}: {reason}" if "possibly delisted" in reason else f"Failed to get ticker '{t}' reason: {reason}")
    n = sum(len(t) for t in errors.values())
    log.error("\n%.f Failed download%s:" % (n, "s" if n > 1 else ""))  # noqa: UP031 - yfinance's own formatting
    for reason, tickers in errors.items():
        log.error(f"{tickers}: " + reason)
