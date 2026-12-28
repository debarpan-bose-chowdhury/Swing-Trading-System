"""Shared fixtures for the daily run's tests: a temp tree (the live stage's config files, the risk folder), a portfolio record at a temp home
(cash flows, the strategy part's book, fills and sync runs, rebuilt from what the test sets) and a temp market data store (prices,
market caps, surveillance lists, calendar) built from what the test sets, on first use after each change."""

import argparse
import copy
import json
import logging
import os
import tempfile
import unittest
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from unittest import mock

import numpy as np
import pandas as pd

from app.adapters import record
from app.adapters.market import COLS
from app.core.clock import IST
from app.files import read_json_or_none
from app.services import common as live_common
from app.services import run as live_run
from app.services.common import Report
from marketdata.api import MarketData
from marketdata.core.models import Action
from portfolio.core import charges as charge_model
from portfolio.core.events import Event
from portfolio.core.ports import RunRecord
from portfolio.store import sqlite as pstore
from risk.store.sqlite import RiskStore
from tests.app.store_helpers import make_store

LOG = logging.getLogger("test.risk")
ENGINE_HOME = str(Path(tempfile.gettempdir()).resolve() / "engine-home-of-the-tests")  # resolved only: each test points paths at its tree
CFG = live_common.load_config("run", {"ENGINE_HOME": ENGINE_HOME})  # read before the tests change the working directory; each test points its paths at its tree
META = Path("app/config/config.json").read_text(encoding="utf-8")
COSTS = Path("app/config/costs.json").read_text(encoding="utf-8")
ACCOUNT = {  # Deba's numbers (account.json schema v1), the test strategy tester live (tests/app/daily_helpers.py), no paper strategy unless a test adds one
    "version": 1,
    "live": {"strategy": "tester", "pin": "1.0.x", "values": "values/tester_daily.json", "since": None},
    "paper": [],
    "tradingState": "active",
    "capitalCapInr": None,
    "drawdown": {"kind": "cushion", "maxDrawdownPct": 0.30, "multiplier": 3.33, "restartFrom": None},
    "volatilityCap": {"targetPct": None, "windowDays": 60},
    "maxInvestedPct": 1.0,
    "heatCapPct": 0.12,
    "cashBufferPct": 0.02,
    "minOrder": {"newInr": 25000, "adjustInr": 10000, "newPctOfNav": 0.03, "adjustPctOfNav": 0.015},
    "maxOrderInr": None,
    "maxOrdersPerDay": None,
    "nameCapPct": {"LargeCap": 0.10, "MidCap": 0.08, "SmallCap": 0.06},
    "liquidity": {"advDays": 20, "maxParticipationPct": {"LargeCap": 0.01, "MidCap": 0.01, "SmallCap": 0.005}},
    "surveillance": {"blockEntryBandPct": 5, "exitOn": ["GSM", "T2T"], "maxListAgeDays": 3},
    "doNotTrade": [],
}
FRIDAY, THURSDAY = "2026-09-25", "2026-09-24"
NOW = datetime(2026, 9, 25, 21, 45, tzinfo=IST)
BOOK_COLS = ["ticker", "qty", "avg_price", "entry_date", "entry_source", "last_reconciled"]
CAPS = {"LargeCap": 3e12, "MidCap": 1e12, "SmallCap": 2e11}  # a market cap in each of config.json's buckets
FILLER = "ZZFILLER"  # a stock priced on the index's days when a test prices none: a store without stock bars is never fresh
NAME_CAP_PCT = {"LargeCap": 0.10, "MidCap": 0.08, "SmallCap": 0.06}  # Deba's account.json nameCapPct


@dataclass(frozen=True)
class Limits:
    """A stand-in for the risk manager's LimitsView (backtest.engine.strategy.LimitsLike), in rupees."""

    base_inr: float
    invested_cap_pct: float = 1.0
    name_cap_inr: Mapping[str, float] = field(default_factory=dict)
    heat_room_inr: float = float("inf")
    cash_room_inr: float = float("inf")
    min_new_inr: float = 0.0
    min_adjust_inr: float = 0.0
    blocked: frozenset[str] = frozenset()
    trading_state: str = "active"


def limits(nav: float, cash: float | None = None, *, invested: float = 1.0, heat_used: float = 0.0, min_new: float | None = None,
           min_adjust: float | None = None) -> Limits:
    """The limits of Deba's account.json for an untouched book of nav (cash defaults to nav): name caps 10/8/6%, heat 12%, cash
    buffer 2%, minimum orders the lower of Rs 25,000 / 10,000 and 3% / 1.5% of NAV; heat_used is the book's heat already in use."""
    cash = nav if cash is None else cash
    return Limits(nav, invested, {b: p * nav for b, p in NAME_CAP_PCT.items()}, 0.12 * nav - heat_used, cash - 0.02 * nav,
                  min(25000.0, 0.03 * nav) if min_new is None else min_new, min(10000.0, 0.015 * nav) if min_adjust is None else min_adjust)


def bars(ticker: str, days, closes=None, rng: float = 9.0, base: float = 250.0, volume: float = 1e7, adj=None, opens=None) -> pd.DataFrame:
    """Constant-range bars: High-Low = rng, so ATR20 = rng while closes stay flat."""
    c = np.full(len(days), base) if closes is None else np.asarray(closes, float)
    return pd.DataFrame({"Ticker": ticker, "Date": list(days), "Open": c if opens is None else opens, "High": c + rng / 2, "Low": c - rng / 2,
                         "Close": c, "AdjClose": c if adj is None else np.asarray(adj, float), "Volume": int(volume)})[COLS]


class Env(unittest.TestCase):
    asof = FRIDAY

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        previous = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, previous)
        self.cfg = copy.deepcopy(CFG)
        self.cfg["paths"] = {k: str(self.root / v) for k, v in {
            "risk": "data/risk", "metadataConfig": "config/config.json", "costs": "config/costs.json", "logs": "data/risk/logs"}.items()}
        (self.root / "config").mkdir()
        self.home = self.root / "data" / "portfolio"
        (self.root / "config/portfolio.json").write_text(json.dumps({"cashFlowsFile": str(self.root / "config/cash_flows.csv"),
                                                                     "seedFile": str(self.root / "config/seed_positions.csv")}), encoding="utf-8")
        self.risk_home = self.root / "riskhome"
        env = mock.patch.dict(os.environ, {"PORTFOLIO_HOME": str(self.home), "PORTFOLIO_CONFIG": str(self.root / "config/portfolio.json"),
                                           "RISK_HOME": str(self.risk_home),
                                           "ENGINE_HOME": self.cfg["paths"]["risk"]})
        env.start()
        self.addCleanup(env.stop)
        self._flow_rows, self._book_rows, self._fill_rows, self._sync = [], [], [], ("ok", FRIDAY, ())
        (self.root / "config/config.json").write_text(META, encoding="utf-8")
        (self.root / "config/costs.json").write_text(COSTS, encoding="utf-8")
        self.risk = self.root / "data" / "risk"
        self.prices: dict[str, pd.DataFrame] = {}  # ticker (^NSEI for the benchmark) -> its bars in COLS
        self.cap_days: dict[str, dict[str, str]] = {}  # caps day -> symbol -> bucket
        self.surv_rows: list[tuple] = []  # surveillance rows: date, list, symbol, stage
        self.surv_gaps: list[str] = []
        self.store_actions: list[Action] = []  # corporate actions, first seen on their ex-date (the store adjusts on read)
        self.running: datetime | None = None  # an update still writing, its last write then (make_store's running)
        self._md: MarketData | None = None
        self.set_calendar(["2026-10-02"])
        self.days = [d.date().isoformat() for d in pd.bdate_range(end=FRIDAY, periods=400)]
        self.cfg["mail"] = {"smtpHost": "<set at deployment>", "smtpPort": 587, "sender": "<set at deployment>", "recipients": ["<set at deployment>"]}
        self.index()
        self.ledger_status()
        self.flows([("2026-01-01", "OPENING", 700000)])
        self.buckets(SmallCap=[], MidCap=[], LargeCap=[])
        self.book([])
        self.account()

    # --- the risk manager's home ---
    def values_of(self, strategy: str) -> dict:
        """A strategy's settings file: its defaults (no params set)."""
        return {"strategy": strategy, "params": {}}

    def account(self, accept: bool = True, values: dict | None = None, **changes) -> dict:
        """Write RISK_HOME's account.json (ACCOUNT with top-level keys replaced) and the values files it names (each strategy's
        settings, or values: path -> object), and accept them as `python -m risk accept` would (accept False: leave them unaccepted)."""
        doc = copy.deepcopy(ACCOUNT) | changes
        self._doc = doc
        (self.risk_home / "values").mkdir(parents=True, exist_ok=True)
        (self.risk_home / "account.json").write_text(json.dumps(doc, indent=2), encoding="utf-8")
        texts = {}
        for ref in [doc["live"], *doc["paper"]]:
            body = (values or {}).get(ref["values"]) or self.values_of(ref["strategy"])
            texts[ref["values"]] = json.dumps(body, indent=2)
            (self.risk_home / ref["values"]).write_text(texts[ref["values"]], encoding="utf-8")
        if accept:
            with RiskStore.open(self.risk_home, readonly=False) as store:
                last = store.accepted()
                store.accept((self.risk_home / "account.json").read_text(encoding="utf-8"), texts, datetime.now(IST),
                             expected_version=None if last is None else last.version_no)
        return doc

    # --- the market data store ---
    @property
    def md(self) -> MarketData:
        """The temp store holding what the test has set so far (rebuilt after a change)."""
        if self._md is None:
            frames = dict(self.prices)
            if all(t.startswith("^") for t in frames):
                frames[FILLER] = bars(FILLER, frames["^NSEI"].Date if "^NSEI" in frames else self.days)
            caps = pd.DataFrame([(s, day, CAPS[b]) for day, by in self.cap_days.items() for s, b in by.items()], columns=["symbol", "date", "market_cap"])
            lists = pd.DataFrame(self.surv_rows, columns=["date", "list", "symbol", "stage"])
            self._md = make_store(self.root, list(frames.values()), holidays=self.holidays, special=self.special, caps=caps, lists=lists,
                                  actions=self.store_actions, gaps=self.surv_gaps, running=self.running)  # fmt: skip
            self.addCleanup(self._md.close)
        return self._md

    def changed(self) -> None:
        self._md = None

    # --- inputs ---
    def set_calendar(self, holidays=(), special=()):
        self.holidays, self.special = list(holidays), list(special)
        self.changed()

    def index(self, closes=None, days=None):
        self.prices["^NSEI"] = bars("^NSEI", days or self.days, closes, rng=0.0, base=20000.0)
        self.changed()

    def ledger_status(self, status="ok", good=FRIDAY, untracked=()):
        """The newest portfolio sync: its status and day (and a good one on good), and Deba's own holdings (shown as untracked)."""
        self._sync = (status, good, tuple(untracked))
        self.write_record()

    def flows(self, rows):
        pd.DataFrame(rows, columns=["date", "type", "amount_inr"]).assign(note="").to_csv("config/cash_flows.csv", index=False)
        self._flow_rows = list(rows)
        self.write_record()

    def write_record(self):
        """Rebuild the live record from the fixtures: cash flows, the fills (with the cost model's charges per ticker, day and side), a
        cash-neutral buy topping each book row up to its quantity, own holdings and the sync runs. The Intents and NAV rows the risk
        runs recorded are kept, so a run on a later day reads them as before."""
        kept = []  # (run row, its events): every run but the syncs, with the shadow's and paper portfolios' events, the live
        # Intents and NAV rows and its go-live
        if (self.home / pstore.FILE).exists():
            with pstore.SqliteStore.open(self.home, readonly=True) as old:
                names = [r[0] for r in old._con.execute("SELECT DISTINCT portfolio FROM events")]
                mine = [e for name in names for _, e in old.events(name)
                        if e.portfolio != "live" or e.kind in ("Intent", "Valued", "Reverse", "GoLive")]
                kept = [(r, [e for e in mine if e.run_id == r.id]) for r in old.runs() if r.command != "sync"]
        for f in self.home.glob(f"{pstore.FILE}*"):
            f.unlink()
        events = [Event("live", "strategy", d, "CashFlow", f"CF-{i}", {"type": t, "amount": float(a)}, "MANUAL")
                  for i, (d, t, a) in enumerate(self._flow_rows)]
        held: dict[str, int] = {}
        groups: dict[tuple, list] = {}
        for r in self._fill_rows:
            groups.setdefault((r[1], r[0], r[2]), []).append(r)
        for (t, d, side), rows in sorted(groups.items(), key=lambda kv: (kv[0][1], kv[0][2] != "BUY")):
            n = sum(r[3] * r[4] for r in rows)
            charges = charge_model.sell_charges(self.cfg["costs"], n) if side == "SELL" else charge_model.buy_charges(self.cfg["costs"], n)
            for j, r in enumerate(rows):
                kind = r[5] if len(r) > 5 else "FILL"
                share = charges * (r[3] * r[4]) / n if n and kind != "SEED" else 0.0
                delta = 0.0 if kind == "SEED" else -(r[3] * r[4] + share) if side == "BUY" else r[3] * r[4] - share
                events.append(Event("live", "strategy", d, side.title(), f"F-{t}-{d}-{side}-{j}", {"ticker": t, "qty": int(r[3]), "price": float(r[4]),
                                    "charges": share, "cashDelta": delta}, kind))
                held[t] = held.get(t, 0) + (r[3] if side == "BUY" else -r[3])
        for t, qty, avg, entry, source in self._book_rows:
            extra = int(qty) - held.get(t, 0)
            if extra > 0:
                src = {"FILLS": "FILL", "UNKNOWN": "UNKNOWN", "SEED": "SEED", "BROKER_AVG": "BROKER_AVG"}[source]
                events.append(Event("live", "strategy", entry if entry != "UNKNOWN" else "2026-01-01", "Buy", f"BOOK-{t}",
                                    {"ticker": t, "qty": extra, "price": float(avg), "charges": 0.0, "cashDelta": 0.0}, src))
        status, good, own = self._sync
        events += [Event("live", "own", "2026-01-01", "Buy", f"OWN-{t}", {"ticker": t, "qty": 1, "price": 1.0, "charges": 0.0, "cashDelta": 0.0},
                         "UNKNOWN") for t in own]
        events.sort(key=lambda e: e.day)
        with pstore.SqliteStore.open(self.home) as store:
            store.append(events, RunRecord("sync-good", "sync", good, good, "ok", {"day": good, "reconciled": True}))
            if status != "ok":
                store.append([], RunRecord("sync-last", "sync", self.asof, self.asof, status, {"day": self.asof, "reconciled": True}))
            for run, kept_events in kept:
                store.append(kept_events, run)

    def buckets(self, day="2026-09-21", **symbols):
        """The market caps of day put each symbol in its bucket (a bucket not named keeps its symbols of that day)."""
        by = {s: b for s, b in self.cap_days.get(day, {}).items() if b not in symbols}
        self.cap_days[day] = by | {s: b for b, syms in symbols.items() for s in syms}
        self.changed()

    def price(self, ticker, closes=None, **kw):
        days = kw.pop("days", self.days)
        self.prices[ticker] = bars(ticker, days, closes, **kw)  # a price call always replaces the history
        self.changed()

    def book(self, rows):
        """rows: (ticker, qty, avg_price, entry_date[, entry_source]): the strategy part's open positions in the record."""
        self._book_rows = [(r[0], r[1], r[2], r[3], r[4] if len(r) > 4 else ("UNKNOWN" if r[3] == "UNKNOWN" else "FILLS")) for r in rows]
        self.write_record()

    def fills(self, rows):
        """rows: (trade_date, ticker, side, qty, price[, kind]): fills of the strategy part (they move cash; book rows top up)."""
        self._fill_rows = list(rows)
        self.write_record()

    def surveillance(self, day=FRIDAY, gsm=(), t2t=(), asm=None, bands=None):
        """The day's lists in the store, as marketdata's update stores them (GSM stage 1, T2T series BE)."""
        self.surv_rows = [r for r in self.surv_rows if r[0] != day] + [
            *((day, "ASM", s, str(v)) for s, v in (asm or {}).items()), *((day, "GSM", s, "1") for s in gsm),
            *((day, "T2T", s, "BE") for s in t2t), *((day, "BAND", s, f"{v:g}") for s, v in (bands or {}).items())]
        if not any(r[0] == day for r in self.surv_rows):  # a stored day always holds the price-band list
            self.surv_rows.append((day, "BAND", "ZZBAND", "20"))
        self.changed()

    def no_surveillance(self, day=FRIDAY):
        """The store holds no lists for day."""
        self.surv_rows = [r for r in self.surv_rows if r[0] != day]
        self.changed()

    # --- helpers ---
    def set_day(self, asof):
        """Make asof the run day: the ledger status and the run time (21:45 IST) point at it."""
        self.asof = asof
        self.ledger_status(good=asof)
        return datetime.fromisoformat(f"{asof}T21:45:00+05:30")

    def days_to(self, asof):
        return [d for d in self.days if d <= asof]

    def run_risk(self, now=NOW, force=False):
        """The live run on now."""
        self.mark_nav_history()
        report = Report("run")
        live_run.run(self.cfg, now, LOG, report, argparse.Namespace(force=force, check=False), self.md)
        return report

    def mark_nav_history(self):
        """A NAV history a test wrote as the old file (nav_actual.csv, nav_shadow.csv) becomes the record's own: a Valued event
        per row, and the file goes (the run reads the record's history only)."""
        for name, file in (("live", "nav_actual.csv"), ("shadow", "nav_shadow.csv")):
            path = self.risk / "nav" / file
            if not path.exists():
                continue
            rows = pd.read_csv(path, dtype=str)
            with pstore.SqliteStore.open(self.home) as store:
                have = {e.day for _, e in store.events(name) if e.kind == "Valued"}
                events = [Event(name, "strategy", r.date, "Valued", f"VAL-{r.date}-test", {
                    "closes": {}, "positionsValue": float(r.positions_value), "nav": float(r.nav), "flow": float(r.flow),
                    "twrIndex": float(r.twr_index), "cash": float(r.cash), "benchClose": float(r.bench_close),
                    "activeRegime": str(r.active_regime), "rung": int(float(r.rung))}, "MANUAL") for r in rows.itertuples() if r.date not in have]
                if events:
                    store.append(events, RunRecord(f"test-nav-{name}-{events[-1].day}", "risk", events[-1].day, events[-1].day, "ok",
                                                   {"day": events[-1].day}))
            path.unlink()

    def nav_rows(self, name="live") -> pd.DataFrame:
        """The record's NAV history of the live or the shadow portfolio."""
        with record.open_record(name) as r:
            return record.nav_history(r.book())

    def signals(self, day=None):
        return read_json_or_none(self.risk / "signals" / f"signals_{day or self.asof}.json")

    def actions(self, day=None):
        return {a["ticker"]: a for a in self.signals(day)["actions"]}
