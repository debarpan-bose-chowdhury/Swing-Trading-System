"""The backtest's way into the market data store (marketdata's read API): the point-in-time data, the dividends and the Nifty 50
TRI a run reads, each cut before a day (a locked run's holdout start) when asked. Reads only: nothing under app/ or the store is
written, no network.

Prices: MarketData.frame_compat, today's COLS (Close split-adjusted, AdjClose split- and dividend-adjusted, Volume in split-adjusted
shares). Cut before a day (a locked run, an HPO study), they are adjusted with the actions the store knew on the day before it only
(frame_compat adjusted_as_of; the dividends' share basis moves with them), so a split or dividend on or after the cut changes no
in-sample price, fill or hash. This is a deliberate change from the old Yahoo files, which a later action rescaled whole. An action
the store learnt late (first seen after its ex-date) with its ex-date before the cut and first seen on or after it is left out of
the in-sample factors; a backfill that adds an older action changes in-sample data (a correction). Uncut (an opened run, the tools),
prices are adjusted with the actions the store knows on its newest day.

The index is the store's NIFTY 50 (Ticker ^NSEI). The universe: universe.mode "today" is today's live cap buckets (market data's liveBuckets
rules, from the newest market-cap snapshot); "pit" is the store's point-in-time liquidity membership with
the band sizes of those rules and backtest.json's rankWindow, rankMinObs, excludePattern and scopeTop. The membership is
ranked on the whole store, as the old point-in-time universe builder ranked the whole bhavcopy: with scopeTop the scope is chosen from every month end
the store holds, those after `before` included (a look-ahead inherited from that builder, kept for parity; an open question for Deba).
Until the scope is causal, a new month end can still move in-sample membership rows, and with them the HPO in-sample hash (rare).

Symbols: the store names each stock by the symbol it holds now, and a renamed company is one series under that name (symbol_links),
so the names the loader asks for (from the store itself) all resolve. A name the store does not know is never dropped silently: it
gets no series, PitData.missing() lists it, and a warning counts and names it. load_dividends takes the names load_pit keyed the
series by; a name that is not a stock the store holds now (an unknown or an older symbol) gets no dividends, and a warning counts it.

Two known shortcuts follow from naming by today's symbol (kept: the owner's decision). PitData.data_hash hashes each series under
its name now (key and Ticker column), so an NSE rename after a locked run's holdout start changes the in-sample dataHash, and HPO
refuses to resume a study begun before the rename (start a new one). universe.excludePattern is matched against the names held now
(marketdata's membership), so a company whose name began or stopped matching the pattern after a date is judged by its name now on
that date too.
"""

import logging
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from backtest import config
from backtest import errors as cli
from backtest.dividends import Dividends
from backtest.pit import INDEX_KEY, PitData
from marketdata.api import COMPAT_COLS, MarketData, live_bucket_rules, surveillance_lists

COLS = COMPAT_COLS  # the columns of a series
INDEX_NAME = "NIFTY 50"  # the store's name of the benchmark index and of its TRI
BENCHMARK_MAX_GAP = 5  # trading sessions a TRI may miss at either end of a run's span (backtest.run) and the clock's longest index gap
DIVIDEND_COLS = ["Ticker", "ExDate", "Amount"]
log = logging.getLogger(__name__)


class MissingInput(cli.Gate):
    """Upstream data the stage needs is not there yet (exit 3; a cli.Gate, so hpo/run.py and the stage runner treat it as one)."""


def open_market(home: Path | None = None) -> MarketData:
    """The market data store, read-only (MARKETDATA_HOME, else marketdata's config). No store there raises MissingInput naming its
    path and the backfill that makes it."""
    try:
        return MarketData.open(home)
    except FileNotFoundError as e:  # the config loaded: only the store file can be missing
        raise MissingInput(str(e)) from None


def day_before(d: str) -> str:
    return (date.fromisoformat(d) - timedelta(1)).isoformat()


def index_frame(md: MarketData, before: str | None = None) -> pd.DataFrame:
    """The benchmark index (NIFTY 50) in COLS with Ticker ^NSEI, ascending, rows dated before `before` (None: all)."""
    raw = md.index(INDEX_NAME, None)
    df = pd.DataFrame({"Ticker": "^" + INDEX_KEY, "Date": raw.date, "Open": raw.open, "High": raw.high, "Low": raw.low, "Close": raw.close,
                       "AdjClose": raw.close, "Volume": raw.volume.astype("int64")})  # fmt: skip
    df = df.dropna(subset=["Close"]).reset_index(drop=True)
    return df if before is None else df[df.Date < before].reset_index(drop=True)


def band_sizes() -> dict[str, int]:
    """bucket -> how many names it holds, highest tier first (market data's live cap buckets' topN, marketdata.api.live_bucket_rules)."""
    return {b["name"]: int(b["topN"]) for b in live_bucket_rules()["capBuckets"]}


def pit_rules(cfg: dict) -> dict:
    """The point-in-time membership rules (marketdata's PIT_RULES) from backtest.json's universe block and market data's band sizes."""
    u = cfg["universe"]
    return {"sizes": band_sizes(), "rankWindow": int(u["rankWindow"]), "rankMinObs": int(u["rankMinObs"]),
            "excludePattern": u["excludePattern"], "scopeTop": u["scopeTop"]}


def _series(md: MarketData, symbols: list[str], adjusted_as_of: str | None = None) -> tuple[dict[str, pd.DataFrame], list[str]]:
    """({name held now: compat frame}, the asked symbols the store does not know), adjusted as of adjusted_as_of (None: the store's
    newest day). A renamed symbol comes back under its newer name (one series a company); a second ask for the same company is read
    but not kept (the first frame stays)."""
    out, unknown = {}, []
    with md.reading():
        for s in dict.fromkeys(symbols):
            df = md.frame_compat(s, adjusted_as_of=adjusted_as_of)
            if df.empty:
                unknown.append(s)
                continue
            name = str(df.Ticker.iloc[0])
            if name != s:
                log.info("%s is %s in the market data store now: its history is that series", s, name)
            out.setdefault(name, df)
    return out, unknown


def _traded(md: MarketData, series: dict[str, pd.DataFrame], before: str | None) -> dict[str, np.ndarray]:
    """name -> its rupees traded a row (the day's own close x volume), for the names of series with a demerger before `before` (None:
    any): PitData's traded. A demerger on or after `before` is not in the prices either."""
    acts = md.actions(list(series), end=None if before is None else day_before(before))
    names = sorted(set(acts.symbol[acts.kind == "demerger"]) & set(series))
    if not names:
        return {}
    with md.reading():
        value = md.panel("close", names, adjust="raw") * md.panel("volume", names, adjust="raw")
    return {t: value[t].reindex(series[t].Date.to_numpy(str)).to_numpy(float) for t in names}


def load_pit(md: MarketData, cfg: dict, before: str | None) -> PitData:
    """The point-in-time data of cfg's universe (module text), every row, index row and membership row dated on or after `before`
    left out and the prices adjusted as of the day before it (None: all, adjusted as of the store's newest day). Raises MissingInput
    when the store holds no stock series or no NIFTY 50 rows."""
    names = config.bucket_names(cfg)
    index = index_frame(md)
    if cfg["universe"]["mode"] == "pit":
        membership = md.membership(pit_rules(cfg))  # the whole store, as the old universe builder ranked the whole bhavcopy (module text)
        wanted = sorted(set(membership.table.symbol))
        buckets: dict[str, list[str]] = {b: [] for b in membership.names}
    else:
        membership = None
        live = md.universe("live")
        buckets = {b: list(live.get(b, [])) for b in names}
        wanted = [s for b in buckets.values() for s in b]
    series, unknown = _series(md, wanted, None if before is None else day_before(before))
    if unknown:
        log.warning("%d symbol(s) of the universe are not in the market data store and get no series: %s", len(unknown),
                    ", ".join(unknown[:20]) + (" ..." if len(unknown) > 20 else ""))
    if not series or index.empty:
        raise MissingInput(f"no stored prices or no {INDEX_NAME} index in the market data store; run python -m marketdata backfill first")
    data = PitData(series, index, buckets, _traded(md, series, before))
    if membership is not None:
        data.add_pit({}, membership)
    return data if before is None else cut(data, before)


def cut(data: PitData, before: str) -> PitData:
    """data without anything dated on or after `before`: series rows (a series left empty is dropped), index rows and membership rows."""
    series = {t: df.iloc[:n] for t, df in data.series.items() if (n := int(data.dates[t].searchsorted(before, side="left")))}
    traded = {t: v[:len(series[t])] for t, v in data.traded.items() if t in series}
    out = PitData(series, data.index[data.index.Date < before].reset_index(drop=True), data.buckets, traded)
    m = data.membership
    if m is not None:
        out.add_pit({}, type(m)(m.table[m.table.date < before].reset_index(drop=True), m.names, {d: n for d, n in m.holes.items() if d < before}))
    return out


def load_dividends(md: MarketData, symbols, before: str | None) -> Dividends:
    """Cash dividends of the symbols (the names load_pit keyed the series by) dated before `before` (None: all), each amount on the
    split-adjusted share basis of load_pit's series with the same `before` (md.actions basis "splits", as of the day before it). found
    is False when there is none: the run's report then says no dividends were credited."""
    asked = list(dict.fromkeys(symbols))
    known = set(md.instruments().symbol)
    unknown = [s for s in asked if s not in known]
    if unknown:
        log.warning("%d symbol(s) are not stocks the market data store holds now and get no dividends: %s", len(unknown),
                    ", ".join(unknown[:20]) + (" ..." if len(unknown) > 20 else ""))
    at = None if before is None else day_before(before)
    acts = md.actions([s for s in asked if s in known], basis="splits", adjusted_as_of=at) if len(known) and len(asked) > len(unknown) else None
    if acts is None or acts.empty:
        return Dividends(pd.DataFrame(columns=DIVIDEND_COLS), found=False)
    div = acts[acts.kind == "dividend"]
    if before is not None:
        div = div[div.ex_date < before]
    table = pd.DataFrame({"Ticker": div.symbol.to_numpy(), "ExDate": div.ex_date.to_numpy(), "Amount": div.amount.to_numpy(float)})
    return Dividends(table, found=not table.empty)


def load_tri(md: MarketData, before: str | None) -> pd.DataFrame | None:
    """The NIFTY 50 TRI as Date (ISO, ascending) and Close, rows dated before `before` (None: all); None when the store holds none."""
    df = md.tri(INDEX_NAME)
    if df.empty:
        return None
    out = pd.DataFrame({"Date": df.date.astype(str).to_numpy(), "Close": df.value.to_numpy(float)})
    return out if before is None else out[out.Date < before].reset_index(drop=True)


def stored_lists(md: MarketData) -> dict[str, dict]:
    """Every day the store holds surveillance lists for -> that day's lists as the app reads them (marketdata.api.surveillance_lists), each
    stock named as it was on that day. Walked back from the newest day, one stored day a view: a stored day holds all four lists, so
    a list whose newest rows are older was empty that day."""
    out, view = {}, md
    with md.reading():
        while not (rows := view.surveillance()).empty:
            day = str(rows.date.max())
            out[day] = surveillance_lists(rows[rows.date == day], day)
            view = md.as_of((pd.Timestamp(day) - pd.Timedelta(days=1)).date().isoformat())
    return dict(sorted(out.items()))
