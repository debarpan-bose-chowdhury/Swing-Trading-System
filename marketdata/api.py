"""The read API (doc/marketdata/architecture.md section 7): what every consumer calls. MarketData.open() opens the store read-only and
never writes; as_of(t) is a view whose every method is cut at t, so nothing stored after t (a bar, an action first seen later, a
cap or list snapshot, a rename, an instrument's later attributes, a run, a source refusal) reaches it. Each instrument is named by
the symbol it held on the view's day.

Prices are adjusted on read from the stored actions known on the view's day: "raw", "splits" (the default; volume in split-adjusted
shares) or "total" (splits and dividends). adjusted_as_of=d (bars, frame_compat, panel, actions basis "splits") adjusts with the
actions known on d only (ex-date and first seen on or before d, and on or before the view's day) and changes nothing else: the rows
and the names stay the MarketData's, so a stock renamed after d is still found by its name now (an as_of(d) view would name it as on
d), and a row after d is on d's basis. A backtest cut before a day freezes its in-sample prices this way. Factor schedules are
cached per (instrument, factor day, mode) in one functools.lru_cache of 4,096 entries that every view of a MarketData shares.

Concurrency (architecture section 6, "One writer, many readers"): a MarketData holds no connection between calls. Each call opens
one read-only connection (one snapshot), waiting up to lock.readerWaitSeconds while the update writes, and closes it when it
returns (tens of milliseconds), so the daily update can write while a MarketData stays open for hours. reading() holds one
connection across a block of calls (seconds, not hours: the update waits for it). Every cache is dropped when a write has committed
since it was filled (the store's generation), so an open MarketData sees each new day. After close() every call raises. A
MarketData and its views are for one thread.

bars and panel read the stock market unless kind= names another kind ("index", "future", "option"; architecture section 9); a future's or an
option's rows carry open_interest too. frame_compat and actions are for stocks only.

A call the update holds past lock.readerWaitSeconds raises Busy, which this module exports so a consumer catches it without
importing marketdata's internals.

Unknown symbols are left out of bars, panel and frame_compat without a warning, and an older symbol comes back under the name it held
on the view's day (panel(["S03"]) has a column NEWCO): index by the returned names (the caller decides on a mapping).
"""

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from marketdata import config
from marketdata.config import load_config  # noqa: F401 - public: marketdata's checked config (a caller's --check)
from marketdata.core.adjust import Mode
from marketdata.core.calendar import IST, Calendar, rebalance_dates  # noqa: F401 - public: the calendar and its rebalance days
from marketdata.core.models import CONTRACT_KINDS  # their bars and panels carry open_interest
from marketdata.core.models import check_iso as _iso
from marketdata.core.models import check_kind as _kind
from marketdata.core.universe import Membership, live_buckets
from marketdata.errors import Busy, session_span  # noqa: F401 - public: what a read raises when the update holds the store, a session list in words
from marketdata.read.checks import earlier as _earlier
from marketdata.read.checks import mode as _mode
from marketdata.read.checks import pit_rules as _pit_rules
from marketdata.read.checks import reads as _reads
from marketdata.read.factors import to_days, to_iso
from marketdata.read.shared import Shared
from marketdata.read.status import Status, build_status
from marketdata.read.view import Cut

PRICES = ("open", "high", "low", "close")
PANEL_FIELDS = (*PRICES, "volume", "value")
LONG_COLS = ["symbol", "date", "open", "high", "low", "close", "volume", "value", "source"]
COMPAT_COLS = ["Ticker", "Date", "Open", "High", "Low", "Close", "AdjClose", "Volume"]  # today's COLS (the old ticker pipeline's and the old adjuster's)
ACTION_COLS = ["symbol", "ex_date", "kind", "ratio", "amount", "source"]


class MarketData:
    """The market data a consumer reads, whole (MarketData.open) or cut at a day (as_of)."""

    def __init__(self, shared: Shared, cut: str | None = None):
        self._shared, self.cut = shared, cut

    @classmethod
    def open(cls, home: Path | None = None, cfg: dict | None = None, *, env: Mapping[str, str] | None = None,
             clock: Callable[[], datetime] | None = None) -> "MarketData":  # fmt: skip
        """Open the store read-only (config.home(cfg) when home is None; config.load_config() when cfg is None), waiting up to
        lock.readerWaitSeconds while a writer holds it. clock (the status' now) is for tests."""
        cfg = config.load_config() if cfg is None else cfg
        return cls(Shared(Path(home) if home is not None else config.home(cfg, env), cfg, clock))

    def close(self) -> None:
        """End this MarketData and every view of it: later calls raise RuntimeError."""
        self._shared.close()

    @contextmanager
    def reading(self) -> Iterator["MarketData"]:
        """Make the calls in the block (on this MarketData or any view of it) share one read-only connection: one snapshot, and one
        open instead of one a call, for a loop of many small reads. Seconds, not hours: the daily update waits while it is held."""
        with self._shared.session():
            yield self

    def __enter__(self) -> "MarketData":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def as_of(self, t: str) -> "MarketData":
        """A view of the data as of day t (ISO): nothing dated or learnt after t. A view of a view can only move earlier."""
        _iso("as_of", t, optional=False)
        if self.cut is not None and t > self.cut:
            raise ValueError(f"as_of {t} is after this view's day {self.cut}")
        return MarketData(self._shared, t)

    @property
    def _c(self) -> Cut:
        return self._shared.cut(self.cut)

    @property
    @_reads
    def date(self) -> str | None:
        """The view's day: its cut, else the newest stored stock session."""
        return self._c.date

    @_reads
    def calendar(self) -> Calendar:
        """The trading calendar; a view keeps the day map through the end of its day's year (NSE publishes a year's holidays ahead, as
        a trader on that day knew them). Calendar rows carry no first-seen day, so a holiday NSE added later at short notice shows in
        earlier views too, and a view's status may show a stored calendar date after its day."""
        return self._c.calendar

    # ---------------------------------------------------------------- prices

    def _factor_cut(self, adjusted_as_of: str | None) -> str | None:
        """The day the factors are as of: adjusted_as_of (checked) or the view's day, whichever is earlier."""
        return _earlier(None if adjusted_as_of is None else _iso("adjusted_as_of", adjusted_as_of), self.cut)

    def _factor(self, iid: np.ndarray, days: np.ndarray, mode: str, cut: str | None) -> np.ndarray:
        """The factor of each row (rows grouped by instrument, as the store orders them), with the actions known on cut."""
        out = np.ones(len(days))
        if not len(days) or mode == "raw":
            return out
        scheds = self._shared.factors.many(pd.unique(iid).tolist(), cut, mode)
        starts = np.flatnonzero(np.r_[True, iid[1:] != iid[:-1]])
        for s, e in zip(starts, np.r_[starts[1:], len(iid)], strict=True):
            sched = scheds[int(iid[s])]
            if len(sched.ends):
                out[s:e] = sched.at(days[s:e])
        return out

    def _rows(self, symbols: str | Sequence[str] | None, kind: str, start: str | None, end: str | None) -> pd.DataFrame:
        pairs = self._c.resolve(symbols, kind)
        if not pairs:
            return pd.DataFrame(columns=["instrument_id", *LONG_COLS, "open_interest"])
        df = self._shared.store.bars([i for i, _ in pairs], start, _earlier(end, self.cut))
        return df.assign(symbol=df.instrument_id.map(dict(pairs)))

    @_reads
    def bars(self, symbols: str | Sequence[str] | None, start: str | None = None, end: str | None = None, adjust: Mode = "splits",
             adjusted_as_of: str | None = None, kind: str = "equity") -> pd.DataFrame:  # fmt: skip
        """Stock bars, long: symbol, date, open, high, low, close, volume, value, source, by symbol and date. symbols: a list (or one;
        None: every stock of the view); start, end inclusive (None: open). value stays raw (money); adjusted volume is float64.
        adjusted_as_of: adjust with the actions known on that day only (module text). kind: the instruments read (default the stocks);
        a future's or an option's bars add open_interest (float64) and, having no actions, are the same in every adjust mode."""
        _mode(adjust)
        cut = self._factor_cut(adjusted_as_of)
        df = self._rows(symbols, _kind(kind), start, end)
        if adjust != "raw" and len(df):
            iid, days = df.instrument_id.to_numpy(np.int64), to_days(df.date.to_numpy(str))
            price = self._factor(iid, days, adjust, cut)
            shares = self._factor(iid, days, "shares", cut)
            df = df.assign(**{c: df[c].to_numpy(np.float64) * price for c in PRICES}, volume=df.volume.to_numpy(np.float64) / shares)
        cols = [*LONG_COLS, "open_interest"] if kind in CONTRACT_KINDS else LONG_COLS
        return df[cols].sort_values(["symbol", "date"], kind="stable").reset_index(drop=True)

    @_reads
    def frame_compat(self, symbol: str, start: str | None = None, end: str | None = None, adjusted_as_of: str | None = None) -> pd.DataFrame:
        """One stock in today's COLS: Ticker, Date, Open/High/Low/Close split-adjusted, AdjClose total-adjusted, Volume split-adjusted
        and rounded to int64 (as the old adjuster wrote it). adjusted_as_of: adjust with the actions known on that day only."""
        cut = self._factor_cut(adjusted_as_of)
        df = self._rows([symbol], "equity", start, end)
        if df.empty:
            return pd.DataFrame(columns=COMPAT_COLS)
        iid, days = df.instrument_id.to_numpy(np.int64), to_days(df.date.to_numpy(str))
        split, total, shares = (self._factor(iid, days, mode, cut) for mode in ("splits", "total", "shares"))
        px = {c: df[c].to_numpy(np.float64) for c in PRICES}
        return pd.DataFrame({"Ticker": df.symbol.to_numpy(), "Date": df.date.to_numpy(), "Open": px["open"] * split, "High": px["high"] * split,
                             "Low": px["low"] * split, "Close": px["close"] * split, "AdjClose": px["close"] * total,
                             "Volume": np.rint(df.volume.to_numpy(np.float64) / shares).astype(np.int64)})  # fmt: skip

    @_reads
    def panel(self, field: str, symbols: str | Sequence[str] | None, start: str | None = None, end: str | None = None, adjust: Mode = "splits",
              adjusted_as_of: str | None = None, kind: str = "equity") -> pd.DataFrame:  # fmt: skip
        """Date x symbol (ISO dates ascending; symbols as asked, None: every stock by name) of one field: a price (adjusted), volume
        (in split-adjusted shares unless raw) or value (raw). NaN where a stock has no bar. adjusted_as_of: adjust with the actions
        known on that day only. kind: the instruments read (default the stocks); for a future or an option field may also be
        open_interest (raw)."""
        if field not in PANEL_FIELDS and not (field == "open_interest" and kind in CONTRACT_KINDS):
            raise ValueError(f"field must be one of {PANEL_FIELDS} (or open_interest for a future or option), got {field!r} for kind {kind!r}")
        _mode(adjust)
        cut = self._factor_cut(adjusted_as_of)
        pairs = self._c.resolve(symbols, _kind(kind))
        names = pd.Index([n for _, n in pairs], name="symbol")
        ids = np.array([i for i, _ in pairs], dtype=np.int64)
        arr = self._shared.store.bar_arrays(ids, start, _earlier(end, self.cut), [field]) if len(ids) else {"day": ids}
        if not len(arr["day"]):
            return pd.DataFrame(index=pd.Index([], name="date", dtype=str), columns=names, dtype=np.float64)
        day, d0 = arr["day"], int(arr["day"].min())
        has = np.zeros(int(day.max()) - d0 + 1, dtype=bool)
        has[day - d0] = True
        uniq = np.flatnonzero(has).astype(np.int32) + d0
        col = np.full(int(ids.max()) + 1, -1, dtype=np.int64)
        col[ids] = np.arange(len(ids))
        out = np.full((len(uniq), len(ids)), np.nan)
        out[(np.cumsum(has) - 1)[day - d0], col[arr["instrument_id"]]] = arr[field]
        if adjust != "raw" and field not in ("value", "open_interest"):
            scheds = self._shared.factors.many(ids.tolist(), cut, "shares" if field == "volume" else adjust)
            for c, iid in enumerate(ids.tolist()):
                if len(scheds[iid].ends):
                    f = scheds[iid].at(uniq)
                    out[:, c] = out[:, c] / f if field == "volume" else out[:, c] * f
        return pd.DataFrame(out, index=pd.Index(to_iso(uniq), name="date"), columns=names, copy=False)

    @_reads
    def index(self, name: str, start: str | None = None, end: str | None = None) -> pd.DataFrame:
        """An index's bars (long, as bars with adjust="raw")."""
        df = self._rows([name], "index", start, end)
        return df[LONG_COLS].reset_index(drop=True)

    @_reads
    def tri(self, name: str, start: str | None = None, end: str | None = None) -> pd.DataFrame:
        """A total return index: index, date, value, source."""
        return self._shared.store.tri(name, start, _earlier(end, self.cut))

    # ---------------------------------------------------------------- reference data

    @_reads
    def instruments(self, kind: str = "equity", underlying: str | None = None, expiry: str | None = None) -> pd.DataFrame:
        """The instruments of kind that exist on the view's day, by symbol: read.view.OUT_COLS (listed: the stored listing or the first
        bar, whichever is earlier; first_bar, last_bar on the day; active: a bar in the last quality.dormantAfterSessions sessions).
        underlying: the stored name, or the F&O source's name for it (config underlyingAliases: "NIFTY" finds "NIFTY 50")."""
        r = self._c.rows
        r = r[r.kind == _kind(kind)]
        if underlying is not None:
            r = r[r.underlying == config.underlying_aliases(self._shared.cfg).get(underlying, underlying)]
        if expiry is not None:
            r = r[r.expiry == _iso("expiry", expiry)]
        return r.drop(columns="instrument_id").reset_index(drop=True)

    @_reads
    def actions(self, symbols: str | Sequence[str] | None = None, start: str | None = None, end: str | None = None, basis: str = "raw",
                adjusted_as_of: str | None = None) -> pd.DataFrame:  # fmt: skip
        """Corporate actions known on the view's day (ex-date and first seen on or before it): symbol, ex_date, kind, ratio, amount,
        source. basis "splits" puts each dividend on the view's split-adjusted share basis (the backtest's holdings); with
        adjusted_as_of, on the basis of the splits known on that day only (the rows listed stay the view's)."""
        if basis not in ("raw", "splits"):
            raise ValueError(f"basis must be raw or splits, got {basis!r}")
        cut = self._factor_cut(adjusted_as_of)
        pairs = self._c.resolve(symbols, "equity")
        if not pairs:
            return pd.DataFrame(columns=ACTION_COLS)
        df = self._shared.store.action_frame([i for i, _ in pairs], start, end, as_of=self.cut)
        df = df.assign(symbol=df.instrument_id.map(dict(pairs)))
        div = (df.kind == "dividend").to_numpy()
        if basis == "splits" and div.any():
            amount = df.amount.to_numpy(np.float64).copy()
            amount[div] *= self._factor(df.instrument_id.to_numpy(np.int64)[div], to_days(df.ex_date.to_numpy(str)[div]), "splits", cut)
            known = self._shared.store.action_frame([i for i, _ in pairs], start, end, as_of=cut)  # the factor's own actions
            ratio = known[known.kind != "dividend"].groupby(["instrument_id", "ex_date"]).ratio.prod()  # a ratio not measured yet counts 1
            same_day = ratio.reindex(pd.MultiIndex.from_frame(df.loc[div, ["instrument_id", "ex_date"]])).fillna(1.0)
            amount[div] /= same_day.to_numpy(np.float64)  # the ex-date's factor is already past them, the dividend is per share before them
            df = df.assign(amount=amount)
        return df[ACTION_COLS].sort_values(["symbol", "ex_date", "kind"], kind="stable").reset_index(drop=True)

    @_reads
    def universe(self, kind: str, rules: dict | None = None) -> dict[str, list[str]]:
        """bucket -> symbols on the view's day. live: market-cap buckets (rules: default the config's liveBuckets) from the newest cap
        snapshot on or before the day; pit: the point-in-time liquidity membership (rules: PIT_RULES, see membership), symbols sorted."""
        c = self._c
        if kind == "live":
            rules = self._shared.cfg["liveBuckets"] if rules is None else rules
            if c.date is None:
                return {b["name"]: [] for b in rules["capBuckets"]}
            caps = self._shared.store.caps(c.date)
            names = c.names()
            caps = caps[caps.instrument_id.isin(names)].assign(symbol=lambda f: f.instrument_id.map(names))
            return live_buckets(caps[["symbol", "date", "market_cap"]], c.rows[c.rows.kind == "equity"][["symbol", "listed"]], c.date, rules)
        if kind == "pit":
            _pit_rules(rules)
            return {b: sorted(s) for b, s in self._shared.pit_at(self.cut, rules, c.date or "0000-01-01").items()}
        raise ValueError(f"kind must be live or pit, got {kind!r}")

    @_reads
    def membership(self, rules: dict) -> Membership:
        """The whole point-in-time membership up to the view's day (core.universe.pit_membership on the stored traded values, ranked on
        the calendar's weekly rebalance dates on or before the day). rules: sizes (bucket -> how many, highest tier first), rankWindow,
        rankMinObs, and optionally excludePattern and scopeTop. Without scopeTop it is computed once for the whole store (the ranking
        on a date reads only values up to it) and a view keeps its part up to its day, so in a loop over days as_of(day).universe("pit")
        is cheap. excludePattern is matched against the names held now. With scopeTop each view ranks its own scope (month ends up to its
        day): in a loop, use one membership(rules) and .at(day)."""
        return self._shared.membership(self.cut, _pit_rules(rules))

    @_reads
    def surveillance(self) -> pd.DataFrame:
        """Each surveillance list as last known on the view's day: date, list, symbol, stage, source."""
        df = self._shared.store.surveillance(self.cut)
        names = self._c.names()
        df = df[df.instrument_id.isin(names)].assign(symbol=lambda f: f.instrument_id.map(names))
        return df[["date", "list", "symbol", "stage", "source"]].reset_index(drop=True)

    # ---------------------------------------------------------------- freshness

    @_reads
    def status(self, now: datetime | None = None) -> Status:
        """How fresh the store is as of now (default: the clock) and the view's day: read.status.Status."""
        now = now or (self._shared.clock or (lambda: datetime.now(IST)))()
        rows = self._c.rows
        idx = rows[rows.kind == "index"]
        last = dict(zip(idx.symbol, idx.last_bar, strict=True))
        index_last = {n: (v if isinstance(v := last.get(n), str) else None) for n in self._shared.cfg.get("indices", [])}
        return build_status(self._shared.store, self._shared.cfg, self._c.calendar, now, self.cut, index_last)


def live_bucket_rules(cfg: dict | None = None) -> dict:
    """The live cap buckets' rules (config liveBuckets: minInceptionDays and capBuckets of {name, minMarketCap, topN}, highest first),
    checked when the config loads; a copy, so a caller can't change the config. cfg: a loaded config (default: load_config())."""
    rules = (load_config() if cfg is None else cfg)["liveBuckets"]
    return {"minInceptionDays": rules["minInceptionDays"], "capBuckets": [dict(b) for b in rules["capBuckets"]]}


def live_bucket_names(cfg: dict | None = None) -> list[str]:
    """The live cap buckets' names, highest first."""
    return [b["name"] for b in live_bucket_rules(cfg)["capBuckets"]]


def surveillance_lists(rows: pd.DataFrame, day: str) -> dict:
    """One day's stored surveillance rows (list, symbol, stage) as the risk rules read them: asm {LT: symbol -> stage, ST: {}} (the
    store keeps no ASM term, so every ASM name sits under LT), gsm symbol -> stage, t2t symbols, bandPct symbol -> band %. The daily
    run's lists and the backtest's snapshots, one implementation."""
    on = {name: rows[rows.list == name] for name in ("ASM", "GSM", "T2T", "BAND")}
    return {"asOf": day, "asm": {"LT": dict(zip(on["ASM"].symbol, on["ASM"].stage.astype(int), strict=True)), "ST": {}},
            "gsm": dict(zip(on["GSM"].symbol, on["GSM"].stage.astype(int), strict=True)), "t2t": sorted(on["T2T"].symbol),
            "bandPct": dict(zip(on["BAND"].symbol, on["BAND"].stage.astype(float), strict=True))}  # fmt: skip
