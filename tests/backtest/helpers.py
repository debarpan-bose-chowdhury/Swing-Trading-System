"""Synthetic app/data trees in a temp working directory (config paths are relative to the cwd, like the app): TreeCase, an empty
tree; World, the 900-session synthetic world with its live replay; Engine, that world with a risk config and the new engine in compat."""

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
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from app.analyst import common, signals
from app.analyst.common import Report
from app.market import registry
from app.market.common import COLS, IST
from app.market.store import Store
from app.market.tradingcal import Calendar
from app.risk import common as risk_common
from app.risk import shadow
from app.strategy.live_rules import LiveRules
from backtest import pit, surv_proxy
from backtest.engine import clock, loop
from backtest.engine.broker import Broker
from backtest.engine.execution import Models
from backtest.engine.feed import Feed
from backtest.engine.ledger import Ledger
from backtest.parity import PICK_KEYS

CUTOFF = "2025-01-01"
REPO = Path(__file__).resolve().parents[2]
APP_CFG = common.load_config()  # read before the tests change the working directory
RISK_CFG = risk_common.load_config("run")
META = (REPO / "app/config/config.json").read_text(encoding="utf-8")
LOG = logging.getLogger("test.world")
NOW = datetime(2026, 9, 25, 21, 30, tzinfo=IST)
BUCKETS = {"LargeCap": ["L1", "L2", "L3", "L4"], "MidCap": ["M1", "M2", "M3", "M4"], "SmallCap": ["S1", "S2", "S3", "S4", "S5"]}
CAPITAL = 700000.0
END = object()  # Engine.new: run to self.end (None runs to the data's last session)


def repo_config() -> dict:
    """The shipped backtest.json, read straight from the checkout (config.load() only reads inside the working directory, which the tests change),
    with today's names: the synthetic trees have no point-in-time layer, and the shipped default is the point-in-time universe."""
    from backtest import config
    cfg = json.loads((REPO / "backtest/config/backtest.json").read_text(encoding="utf-8"))
    cfg["universe"]["mode"] = "today"
    config.validate(cfg)
    return cfg


class PitStore:
    """The engine's store before backtest.engine.feed.AsOfStore, kept as the oracle it is checked against: a drop-in for the Store
    that app.risk.common.history reads, whose fresh tier is the whole history up to `asof` and whose archive is always empty."""

    def __init__(self, data: pit.PitData):
        self.data, self.asof = data, None

    def read_fresh(self, key: str) -> pd.DataFrame:
        if self.asof is None:
            raise RuntimeError("PitStore.asof is not set")
        df = self.data.series.get(key)
        return pd.DataFrame(columns=COLS) if df is None else df.iloc[:self.data.cut(key, self.asof)]

    def read_archive(self, key: str) -> pd.DataFrame:
        return pd.DataFrame(columns=COLS)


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


class TreeCase(unittest.TestCase):
    """Temp cwd with app/data/{market,storage}, app/config/nse_calendar.json and backtest/data."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        self.market, self.storage = Path("app/data/market"), Path("app/data/storage")
        self.storage.mkdir(parents=True)
        Path("app/config").mkdir(parents=True)
        Path("app/config/nse_calendar.json").write_text(json.dumps({"holidays": [], "specialSessions": []}))
        shutil.copy(REPO / "app/config/analyst.json", "app/config/analyst.json")  # the universe's buckets are the analyst composition
        self.eq, self.idx = Store(self.market, CUTOFF), Store(self.market / "indices", CUTOFF)

    def bucket(self, name: str, symbols: list[str], day="2026-09-01") -> None:
        pd.DataFrame({"Symbol": symbols}).to_csv(self.storage / f"{name}_{day}.csv", index=False)

    def put(self, ticker: str, df: pd.DataFrame, index=False) -> None:
        (self.idx if index else self.eq).rebuild(ticker.lstrip("^"), df)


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
        market, storage = Path(self.data_dir) / "market", Path(self.data_dir) / "storage"
        storage.mkdir(parents=True)
        eq, idx = Store(market, cutoff=""), Store(market / "indices", cutoff="")
        idx.upsert("NSEI", frame("^NSEI", days, index))
        reg = registry.load(market / "registry.csv")
        registry.refresh(reg, {s: days[-1] for ss in BUCKETS.values() for s in ss})
        registry.save(reg, market / "registry.csv")
        for b, symbols in BUCKETS.items():
            pd.DataFrame({"Symbol": symbols}).to_csv(storage / f"{b}_{days[0]}.csv", index=False)
            for i, s in enumerate(symbols):
                first, last = (250 if s == "M3" else 0), (700 if s == "S4" else 900)  # a late start, an early end
                close = walk(rng, last - first, 0.0008 + 0.0004 * (i % 3), 0.012 + 0.004 * (i % 2))
                df = frame(s, days[first:last], close, volume=1e3 if s == "L4" else 1e7)  # L4 is illiquid
                if s == "S2":
                    df = df.drop(df.index[[300, 301, 560]]).reset_index(drop=True)  # halted days
                eq.upsert(s, df)
        self.cfg = copy.deepcopy(APP_CFG)
        self.cfg["placeholders"] = False
        self.cfg["selector"].update(maxBucketFileAgeDays=10**6, maxMissingShare=1.0)
        self.cfg["paths"] = {k: str(self.root / v) for k, v in {
            "analyst": "data/analyst", "market": "data/market", "upstreamStorage": "data/storage",
            "metadataConfig": "config/config.json", "calendar": "config/cal.json", "seed": "config/seed.csv", "logs": "data/logs"}.items()}
        Path("config").mkdir()
        Path("config/config.json").write_text(META, encoding="utf-8")
        Path("config/cal.json").write_text(json.dumps({"holidays": [], "specialSessions": []}), encoding="utf-8")
        self.data = pit.PitData.load(self.data_dir, list(BUCKETS))

    def live(self, as_of: str) -> dict:
        """The app's own targets for the date: `python -m app.analyst.signals --as-of` on the synthetic tree."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            signals.run(self.cfg, NOW, LOG, Report("signals"), argparse.Namespace(force=False, as_of=as_of, check=False))
        return json.loads(out.getvalue())

    def view(self, t: dict) -> dict:
        return {"regime": t["regime"], "composition": t["composition"],
                "buckets": {b: {"strategy": e["strategy"], "selected": [{k: p[k] for k in PICK_KEYS if k in p} for p in e["selected"]]}
                            for b, e in t["buckets"].items()}}


class Engine(World):
    """The synthetic world plus a risk config whose files live in the temp working directory, and new(): the new engine with compat
    components (the per-bucket window unless single_path, Ledger paise=False, every execution model off, compat sessions)."""

    def setUp(self):
        super().setUp()
        Path("config/analyst.json").write_text(json.dumps(self.cfg), encoding="utf-8")
        Path("config/indices.json").write_text(json.dumps({"indices": ["^NSEI"]}), encoding="utf-8")
        self.risk = copy.deepcopy(RISK_CFG)
        self.risk["paths"].update(risk="data/risk", analystConfig="config/analyst.json", metadataConfig="config/config.json",
                                  calendar="config/cal.json", indices="config/indices.json")
        risk_common.validate(self.risk, "run")
        self.start, self.end = self.days[400], self.days[560]  # the rising market turns down inside this window

    def new(self, data: pit.PitData | None = None, *, single_path: bool = False, end=END, divs=None, haircut: float = 0.0,
            grace: int = 0, restart_after: int | None = None, keep_signals: bool = False, strategy=None) -> tuple[loop.Result, Ledger]:
        data = data or self.data
        feed, cal = Feed(data), Calendar(self.risk["paths"]["calendar"])
        ledger = Ledger(CAPITAL, paise=False)
        broker = Broker(shadow.carry_over_days(self.risk), Models(self.risk["costs"]))
        strategy = strategy or LiveRules(self.risk, self.cfg, restart_after, single_path)
        sessions = clock.sessions(cal, feed, self.start, self.end if end is END else end, compat=True)
        r = loop.run(feed, strategy, broker, ledger, sessions, divs, surv_proxy.no_surveillance, cal, delist_grace=grace, haircut=haircut,
                     keep_signals=keep_signals)
        return r, ledger
