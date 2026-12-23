"""Synthetic market data stores and app trees in a temp working directory (config paths are relative to the cwd, like the app):
Market, a marketdata store written like a backfill; TreeCase, an empty tree with an empty store; World, the 900-session synthetic
world in a store, with its live replay; Engine, that world with a risk config and the new engine in compat. Each case points
MARKETDATA_HOME at its own store, so code that opens the default store reads it (never a real one)."""

import argparse
import contextlib
import copy
import hashlib
import io
import json
import logging
import os
import shutil
import tempfile
import unittest
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import duckdb
import numpy as np
import pandas as pd

from app.analyst import signals
from app.analyst.common import Report
from app.shared.clock import IST
from app.shared.market import COLS, INDEX_NAMES
from app.strategy import configs
from app.strategy.live_rules import LiveRules
from backtest import data as bt_data
from backtest import pit, surv_proxy
from backtest.engine import clock, loop, risk_facts
from backtest.engine.broker import Broker
from backtest.engine.execution import Models
from backtest.engine.feed import Feed
from backtest.parity import PICK_KEYS
from marketdata.api import MarketData
from marketdata.config import load_config as market_config
from marketdata.core.models import BAR_COLS, Action, Instrument
from marketdata.storage import migrations
from marketdata.storage.duckdb_store import Store as MarketStore
from portfolio.sim import SimLedger
from risk.core.account import Account, parse_account

REPO = Path(__file__).resolve().parents[2]
RISK_CFG, APP_CFG = configs.build(configs.default_values(LiveRules))  # live_rules' configs, read before the tests change the working directory
LIVE = json.loads((REPO / "app/config/live.json").read_text(encoding="utf-8"))
LIVE_SETTINGS = {"shadow": {"carryOverDays": LIVE["shadow"]["carryOverDays"]}, "evaluator": LIVE["evaluator"]}  # backtest.config.live_settings()
CARRY_OVER_DAYS = LIVE_SETTINGS["shadow"]["carryOverDays"]
META = (REPO / "app/config/config.json").read_text(encoding="utf-8")
LOG = logging.getLogger("test.world")
NOW = datetime(2026, 9, 25, 21, 30, tzinfo=IST)
BUCKETS = {"LargeCap": ["L1", "L2", "L3", "L4"], "MidCap": ["M1", "M2", "M3", "M4"], "SmallCap": ["S1", "S2", "S3", "S4", "S5"]}
CAPITAL = 700000.0
END = object()  # Engine.new: run to self.end (None runs to the data's last session)
LISTED = "2000-01-01"  # every stock Market writes is listed then (older than the live filter's minInceptionDays)
CAP_FLOOR = {"LargeCap": 3e12, "MidCap": 1e12, "SmallCap": 2e11}  # a market cap inside each live bucket of app/config/config.json
ACCOUNT_FILE = REPO / "backtest/config/accounts/default.json"  # the backtest's default account (Deba's numbers)
ACCOUNT_DOC = json.loads(ACCOUNT_FILE.read_text(encoding="utf-8"))


def account(**changes) -> Account:
    """The default backtest account with top-level keys replaced (camelCase, as in the file)."""
    return parse_account(json.dumps({**copy.deepcopy(ACCOUNT_DOC), **changes}))


LOOSE_MIN = {"newInr": 1, "adjustInr": 1, "newPctOfNav": 0.000001, "adjustPctOfNav": 0.000001}  # a minimum order of one rupee


def repo_config() -> dict:
    """The shipped backtest.json, read straight from the checkout (config.load() only reads inside the working directory, which the tests change),
    with today's names: the synthetic trees have no point-in-time layer, and the shipped default is the point-in-time universe."""
    from backtest import config
    cfg = json.loads((REPO / "backtest/config/backtest.json").read_text(encoding="utf-8"))
    cfg["tax"]["schedule"].append(config.current_tax_row(REPO / "app/config/live.json"))  # as config.load() does
    cfg["universe"]["mode"] = "today"
    cfg["account"] = str(REPO / cfg["account"])  # the tests run in a temp working directory
    config.validate(cfg)
    return cfg


class PitStore:
    """The engine's store before backtest.engine.feed.AsOfStore, kept as the oracle it is checked against: a drop-in for the Store
    that app.strategy.context.history reads, whose fresh tier is the whole history up to `asof` and whose archive is always empty."""

    def __init__(self, data: pit.PitData):
        self.data, self.asof = data, None

    def read_fresh(self, key: str) -> pd.DataFrame:
        if self.asof is None:
            raise RuntimeError("PitStore.asof is not set")
        df = self.data.series.get(key)
        return pd.DataFrame(columns=COLS) if df is None else df.iloc[:self.data.cut(key, self.asof)]

    def read_archive(self, key: str) -> pd.DataFrame:
        return pd.DataFrame(columns=COLS)

    def as_of(self, asof: str) -> "PitStore":
        """The store as known on asof, for app.shared.market.history (the shadow's Open read)."""
        self.asof = asof
        return self

    def frame_compat(self, ticker: str, since: str | None) -> pd.DataFrame:
        df = self.read_fresh(ticker)
        return (df if since is None else df[df.Date >= since]).reset_index(drop=True)

    def actions(self, tickers, start=None, end=None, basis="raw") -> pd.DataFrame:
        """No corporate actions: the synthetic series are unadjusted, so the shadow (portfolio.adapters.marketdata.StoreActions)
        books none."""
        return pd.DataFrame(columns=["ticker", "ex_date", "kind", "amount", "ratio"])


def digest(x) -> str:
    """SHA-256 of x's canonical JSON (sorted keys, numpy scalars as Python), as golden.json and old_core.json store signals and
    targets."""
    text = json.dumps(x, sort_keys=True, separators=(",", ":"), default=lambda o: o.item() if isinstance(o, np.generic) else str(o))
    return hashlib.sha256(text.encode()).hexdigest()


def stored(f: dict) -> pd.DataFrame:
    """A frame as golden.json and old_core.json hold it (columns, dtypes, rows)."""
    if not f["rows"]:
        return pd.DataFrame({c: pd.Series(dtype=t) for c, t in f["dtypes"].items()})
    return pd.DataFrame(f["rows"], columns=f["columns"]).astype(f["dtypes"])


def weekdays(start: str, n: int) -> list[str]:
    d, out = date.fromisoformat(start), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(1)
    return out


def bars(ticker: str, days: list[str], close=100.0, volume=1000, adj_factor=1.0) -> pd.DataFrame:
    c = pd.Series(close, index=range(len(days))) if not hasattr(close, "__len__") else pd.Series(close)
    f = pd.Series(adj_factor, index=range(len(days))) if not hasattr(adj_factor, "__len__") else pd.Series(adj_factor)
    return pd.DataFrame({"Ticker": ticker, "Date": days, "Open": c, "High": c + 1, "Low": c - 1, "Close": c, "AdjClose": c * f, "Volume": volume})


def store_bars(df: pd.DataFrame) -> pd.DataFrame:
    """COLS rows as the store's BAR_COLS (raw prices; AdjClose is dropped): prev_close the previous row's close, value close x volume."""
    df = df.sort_values(["Ticker", "Date"], kind="stable")
    close = df.Close.astype(float)
    return pd.DataFrame({"symbol": df.Ticker, "date": df.Date, "open": df.Open.astype(float), "high": df.High.astype(float),
                         "low": df.Low.astype(float), "close": close, "prev_close": close.groupby(df.Ticker).shift(),
                         "volume": df.Volume.astype("int64"), "value": close * df.Volume, "open_interest": np.nan})[list(BAR_COLS)]


def bucket_caps(buckets: dict[str, list[str]], day: str) -> pd.DataFrame:
    """A market-cap snapshot on day that puts each bucket's names in that live bucket, in their order (symbol, date, market_cap)."""
    rows = [(s, day, CAP_FLOOR[b] + 1e9 * (len(names) - i)) for b, names in buckets.items() for i, s in enumerate(names)]
    return pd.DataFrame(rows, columns=["symbol", "date", "market_cap"])


class Market:
    """A marketdata store in a folder, written like a backfill and the daily updates would leave it. frames: price rows in COLS, raw
    (AdjClose is not stored: the store adjusts on read from its actions); a Ticker that is an app index key (^NSEI) is that index.
    Every stock named is an instrument listed LISTED. A later write replaces the rows it repeats (a poisoned price, a new TRI value)."""

    def __init__(self, home: Path):
        self.home, self.runs = Path(home), 0

    def write(self, frames: Iterable[pd.DataFrame] | pd.DataFrame = (), *, holidays: Iterable[str] = (), special: Iterable[str] = (),
              caps: pd.DataFrame | None = None, actions: Iterable[Action] = (), tri: pd.DataFrame | None = None,
              links: pd.DataFrame | None = None, surveillance: pd.DataFrame | None = None) -> "Market":  # fmt: skip
        """Write one transaction. tri: Date, Close of the NIFTY 50 TRI. links: old, new, date (a rename). surveillance: date, list,
        symbol, stage (each date and list a snapshot, as the daily update stores them)."""
        frames = [frames] if isinstance(frames, pd.DataFrame) else list(frames)
        rows = pd.concat([f[COLS] for f in frames], ignore_index=True) if frames else pd.DataFrame(columns=COLS)
        rows = rows.astype({"Ticker": str, "Date": str})
        index, actions = rows.Ticker.isin(INDEX_NAMES), list(actions)
        stocks = sorted({*rows.Ticker[~index], *(caps.symbol if caps is not None else ()), *(a.symbol for a in actions),
                         *(surveillance.symbol if surveillance is not None else ())})
        self.runs += 1
        store = MarketStore.open(self.home, read_only=False)
        try:
            with store.hold(), store.write(None, self.runs) as w:
                days = {**dict.fromkeys(holidays, "holiday"), **dict.fromkeys(special, "special")}
                if days:
                    w.set_calendar(days)
                w.upsert_instruments([Instrument(symbol=s, kind="equity", listed=LISTED) for s in w.unknown(stocks)])
                w.upsert_instruments([Instrument(symbol=INDEX_NAMES[k], kind="index") for k in sorted(set(rows.Ticker[index]))])
                if links is not None:
                    w.add_links(links[["old", "new", "date"]], "test")
                w.upsert_bars(store_bars(rows[~index]), "test")
                w.upsert_bars(store_bars(rows[index].assign(Ticker=rows.Ticker[index].map(INDEX_NAMES))), "test", kind="index")
                for a in actions:
                    w.upsert_actions([a], a.ex_date)
                if caps is not None:
                    w.upsert_caps(caps[["symbol", "date", "market_cap"]], "test")
                if surveillance is not None:
                    w.upsert_surveillance(surveillance[["date", "list", "symbol", "stage"]], "test")
                if tri is not None:
                    w.upsert_tri(pd.DataFrame({"index": bt_data.INDEX_NAME, "date": tri.Date.astype(str), "value": tri.Close.astype(float)}), "test")
        finally:
            store.close()
        return self

    def clear(self, table: str) -> "Market":
        """Delete every row of one table ("tri", "calendar", "actions", "market_caps"), as a committed write (the store's generation
        moves on)."""
        if table not in ("tri", "calendar", "actions", "market_caps"):
            raise ValueError(f"not a table a test clears: {table}")
        return self._delete(f"DELETE FROM {table}")

    def drop_bars(self, ticker: str, days: Iterable[str]) -> int:
        """Delete the bars of one ticker (an app index key such as ^NSEI is that index) on these days, as a committed write; returns
        how many were deleted."""
        kind, symbol = ("index", INDEX_NAMES[ticker]) if ticker in INDEX_NAMES else ("equity", ticker)
        days = sorted(days)
        before = self._count(symbol, kind)
        marks = ", ".join("CAST(? AS DATE)" for _ in days)
        self._delete(f"DELETE FROM bars WHERE date IN ({marks}) AND instrument_id IN "
                     "(SELECT instrument_id FROM instruments WHERE symbol = ? AND kind = ?)", [*days, symbol, kind])
        return before - self._count(symbol, kind)

    def _count(self, symbol: str, kind: str) -> int:
        with duckdb.connect(str(self.home / "marketdata.duckdb"), read_only=True) as con:
            return con.execute("SELECT count(*) FROM bars JOIN instruments USING (instrument_id) WHERE symbol = ? AND kind = ?",
                               [symbol, kind]).fetchone()[0]

    def _delete(self, sql: str, params: list | None = None) -> "Market":
        with duckdb.connect(str(self.home / "marketdata.duckdb")) as con:
            con.execute("BEGIN TRANSACTION")
            con.execute(sql, params or [])
            migrations.bump_generation(con)
            con.execute("COMMIT")
        return self

    def open(self) -> MarketData:
        return MarketData.open(self.home, market_config(env={}))


def use_market(case: unittest.TestCase, home: Path) -> Market:
    """A store at home for the case, with MARKETDATA_HOME pointing at it until the case ends."""
    env = patch.dict(os.environ, {"MARKETDATA_HOME": str(home)})
    env.start()
    case.addCleanup(env.stop)
    return Market(home)


def bt_config(app_config: str = "app/config", mode: str = "today") -> dict:
    """The parts of a backtest config backtest.data.load_pit reads."""
    return {"universe": {"mode": mode, "rankWindow": 120, "rankMinObs": 60, "excludePattern": None, "scopeTop": None,
                         "groups": ["LargeCap", "MidCap", "SmallCap"]},
            "paths": {"appConfig": app_config}, "costs": {},
            "strategy": {"name": "momentum_rotation", "settings": "regime_weekly", "params": {}}}


class TreeCase(unittest.TestCase):
    """Temp cwd with app/config (the analyst and filter configs), backtest/data and an empty market data store (MARKETDATA_HOME)."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        Path("app/config").mkdir(parents=True)
        shutil.copy(REPO / "app/config/analyst.json", "app/config/analyst.json")  # the universe's buckets are the analyst composition
        Path("app/config/config.json").write_text(META, encoding="utf-8")  # the live bucket rules
        self.market = use_market(self, self.root / "marketdata")

    def bucket(self, name: str, symbols: list[str], day="2000-01-03") -> None:
        """The names in today's live bucket `name` (a market-cap snapshot on day)."""
        self.market.write(caps=bucket_caps({name: symbols}, day))

    def put(self, ticker: str, df: pd.DataFrame, index=False) -> None:
        self.market.write(df.assign(Ticker="^NSEI" if index else ticker))

    def load(self, mode: str = "today") -> pit.PitData:
        return bt_data.load_pit(self.market.open(), bt_config(mode=mode), None)


def walk(rng, n, drift, vol, start=100.0):
    return start * np.exp(np.cumsum(rng.normal(drift, vol, n)))


def frame(ticker, days, close, volume=1e7):
    c = pd.Series(close).round(2)
    return pd.DataFrame({"Ticker": ticker, "Date": days, "Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "AdjClose": c, "Volume": int(volume)})[COLS]


class Membership:
    """A point-in-time membership that always answers the static buckets (PitData.add_pit's interface)."""

    def __init__(self, buckets: dict[str, list[str]]):
        self.names, self._sets = list(buckets), {b: set(s) for b, s in buckets.items()}

    def at(self, _asof: str) -> dict[str, set]:
        return self._sets

    def hash_bytes(self) -> bytes:
        return b"static"


class World(unittest.TestCase):
    """Index with an up, down, up path (so BULL/BEAR/WEAK/TREND all occur) and 13 tickers with gaps, late starts, an early end and thin volume."""

    data_dir = "data"  # where the synthetic prices and bucket files go (the runner tests use app/data)

    @classmethod
    def setUpClass(cls):
        cls.days = [d.date().isoformat() for d in pd.bdate_range("2021-01-01", periods=900)]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        rng, days = np.random.default_rng(7), self.days
        index = np.r_[walk(rng, 450, 0.0015, 0.006, 10000), 0][:-1]
        index = np.r_[index, index[-1] * np.exp(np.cumsum(rng.normal(-0.003, 0.008, 150)))]
        index = np.r_[index, index[-1] * np.exp(np.cumsum(rng.normal(0.002, 0.007, 300)))]
        self.frames = {"^NSEI": frame("^NSEI", days, index)}  # what the store holds, by ticker (Runner.poison_from rewrites it)
        for symbols in BUCKETS.values():
            for i, s in enumerate(symbols):
                first, last = (250 if s == "M3" else 0), (700 if s == "S4" else 900)  # a late start, an early end
                close = walk(rng, last - first, 0.0008 + 0.0004 * (i % 3), 0.012 + 0.004 * (i % 2))
                df = frame(s, days[first:last], close, volume=1e3 if s == "L4" else 1e7)  # L4 is illiquid
                if s == "S2":
                    df = df.drop(df.index[[300, 301, 560]]).reset_index(drop=True)  # halted days
                self.frames[s] = df
        Path(self.data_dir).mkdir(parents=True)
        self.market = use_market(self, self.root / "marketdata").write(list(self.frames.values()), caps=bucket_caps(BUCKETS, days[0]))
        self.md = self.market.open()
        self.cfg = copy.deepcopy(APP_CFG)
        self.cfg["placeholders"] = False
        self.cfg["selector"].update(maxBucketFileAgeDays=10**6, maxMissingShare=1.0)
        self.cfg["paths"] = {k: str(self.root / v) for k, v in {
            "analyst": "data/analyst", "market": "data/market", "upstreamStorage": "data/storage",
            "metadataConfig": "config/config.json", "calendar": "config/cal.json", "seed": "config/seed.csv", "logs": "data/logs"}.items()}
        Path("config").mkdir()
        Path("config/config.json").write_text(META, encoding="utf-8")
        Path("config/cal.json").write_text(json.dumps({"holidays": [], "specialSessions": []}), encoding="utf-8")
        Path("app/config").mkdir(parents=True, exist_ok=True)
        shutil.copy(REPO / "app/config/analyst.json", "app/config/analyst.json")  # the universe's buckets are the analyst composition
        self.data = bt_data.load_pit(self.md, bt_config("config"), None)

    def live(self, as_of: str) -> dict:
        """The app's own targets for the date: `python -m app.analyst.signals --as-of` on the synthetic tree."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            signals.run(self.cfg, NOW, LOG, Report("signals"), argparse.Namespace(force=False, as_of=as_of, check=False), md=self.md)
        return json.loads(out.getvalue())

    def view(self, t: dict) -> dict:
        return {"regime": t["regime"], "composition": t["composition"],
                "buckets": {b: {"strategy": e["strategy"], "selected": [{k: p[k] for k in PICK_KEYS if k in p} for p in e["selected"]]}
                            for b, e in t["buckets"].items()}}


class Engine(World):
    """The synthetic world plus live_rules' risk config, and new(): the new engine with compat
    components (the per-bucket window unless single_path, SimLedger paise=False, every execution model off unless models, compat sessions)."""

    def setUp(self):
        super().setUp()
        self.risk = copy.deepcopy(RISK_CFG)
        configs.validate_risk(self.risk)
        self.account = account()
        self.start, self.end = self.days[400], self.days[560]  # the rising market turns down inside this window

    def loop_kw(self, acct: Account | None = None) -> dict:
        """loop.run's risk manager arguments: the case's account (or acct) and the analyst cost model."""
        return {"account": acct or self.account, "charges": risk_facts.Charges(self.risk["costs"])}

    def new(self, data: pit.PitData | None = None, *, single_path: bool = False, end=END, divs=None, haircut: float = 0.0,
            grace: int = 0, restart_after: int | None = None, keep_signals: bool = False, strategy=None, surveillance=None,
            acct: Account | None = None, models: Models | None = None) -> tuple[loop.Result, SimLedger]:
        data = data or self.data
        feed, cal = Feed(data), self.md.calendar()
        ledger = SimLedger(CAPITAL, paise=False)
        broker = Broker(CARRY_OVER_DAYS, models or Models(self.risk["costs"]))
        strategy = strategy or LiveRules(self.risk, self.cfg, single_path)
        sessions = clock.sessions(cal, feed, self.start, self.end if end is END else end, compat=True)
        r = loop.run(feed, strategy, broker, ledger, sessions, divs, surveillance or surv_proxy.no_surveillance, cal,
                     account=acct or self.account, charges=risk_facts.Charges(self.risk["costs"]), delist_grace=grace, haircut=haircut,
                     restart_after=restart_after, keep_signals=keep_signals)
        return r, ledger
