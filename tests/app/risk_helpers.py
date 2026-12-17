"""Shared fixtures for the Risk Manager tests: a synthetic data tree (ledger, targets, status files) and a temp market data store (prices,
market caps, surveillance lists, calendar) built from what the test sets, on first use after each change."""

import argparse
import copy
import json
import logging
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from app.risk import run as risk_run
from app.risk import surveillance as risk_surveillance
from app.risk.common import Context, Portfolio, Report, load_config
from app.shared import market
from app.shared.clock import IST
from app.shared.files import read_json_or_none
from app.shared.market import COLS
from marketdata.api import MarketData
from marketdata.core.models import Action
from tests.app.store_helpers import make_store

LOG = logging.getLogger("test.risk")
CFG = load_config("run")  # read before the tests change the working directory
META = Path("app/config/config.json").read_text(encoding="utf-8")
ANALYST = Path("app/config/analyst.json").read_text(encoding="utf-8")
FRIDAY, THURSDAY = "2026-09-25", "2026-09-24"
NOW = datetime(2026, 9, 25, 21, 45, tzinfo=IST)
BOOK_COLS = ["ticker", "qty", "avg_price", "entry_date", "entry_source", "last_reconciled"]
CAPS = {"LargeCap": 3e12, "MidCap": 1e12, "SmallCap": 2e11}  # a market cap in each of config.json's buckets
FILLER = "ZZFILLER"  # a stock priced on the index's days when a test prices none: a store without stock bars is never fresh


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
            "risk": "data/risk", "analyst": "data/analyst", "metadataConfig": "config/config.json", "analystConfig": "config/analyst.json",
            "logs": "data/logs"}.items()}
        self.cfg["capital"]["cashFlowsFile"] = "config/cash_flows.csv"
        (self.root / "config").mkdir()
        (self.root / "config/config.json").write_text(META, encoding="utf-8")
        (self.root / "config/analyst.json").write_text(ANALYST, encoding="utf-8")
        self.analyst, self.risk = (self.root / "data" / n for n in ("analyst", "risk"))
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
        self.regimes([(FRIDAY, "BULL", "BULL")])
        self.book([])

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
        self.analyst.mkdir(parents=True, exist_ok=True)
        (self.analyst / "analyst_status.json").write_text(json.dumps({"ledger": {"status": status, "lastGoodRunDate": good, "untracked": list(untracked)}}))

    def flows(self, rows):
        pd.DataFrame(rows, columns=["date", "type", "amount_inr"]).assign(note="").to_csv("config/cash_flows.csv", index=False)

    def buckets(self, day="2026-09-21", **symbols):
        """The market caps of day put each symbol in its bucket (a bucket not named keeps its symbols of that day)."""
        by = {s: b for s, b in self.cap_days.get(day, {}).items() if b not in symbols}
        self.cap_days[day] = by | {s: b for b, syms in symbols.items() for s in syms}
        self.changed()

    def regimes(self, rows):
        (self.analyst / "regime").mkdir(parents=True, exist_ok=True)
        pd.DataFrame(rows, columns=["date", "raw_regime", "active_regime"]).assign(pending_regime="", pending_remaining_days=0).to_csv(
            self.analyst / "regime/regime_history.csv", index=False)

    def price(self, ticker, closes=None, **kw):
        days = kw.pop("days", self.days)
        self.prices[ticker] = bars(ticker, days, closes, **kw)  # a price call always replaces the history
        self.changed()

    def book(self, rows):
        """rows: (ticker, qty, avg_price, entry_date[, entry_source])."""
        (self.analyst / "ledger").mkdir(parents=True, exist_ok=True)
        df = pd.DataFrame(
            [(r[0], r[1], r[2], r[3], r[4] if len(r) > 4 else ("UNKNOWN" if r[3] == "UNKNOWN" else "FILLS"), "") for r in rows], columns=BOOK_COLS
        )
        df.to_csv(self.analyst / "ledger/book.csv", index=False)

    def fills(self, rows):
        """rows: (trade_date, ticker, side, qty, price[, kind])."""
        cols = ["fill_key", "trade_date", "ticker", "broker_symbol", "side", "qty", "price", "fill_time", "order_id", "run_id", "kind"]
        df = pd.DataFrame(
            [(f"k{i}", r[0], r[1], r[1], r[2], r[3], r[4], "", "", "r", r[5] if len(r) > 5 else "FILL") for i, r in enumerate(rows)], columns=cols
        )
        (self.analyst / "ledger").mkdir(parents=True, exist_ok=True)
        df.to_csv(self.analyst / "ledger/fills.csv", index=False)

    def targets(self, selected=None, regime=("BULL", "BULL"), comp=None, day=FRIDAY, top_n=2, ma=150, status="ok", schema=1, strategy=True):
        """selected: {bucket: [tickers]}; the Analyst's target-file shape (only the fields the Risk Manager reads)."""
        comp = comp or {"LargeCap": 0, "MidCap": 0, "SmallCap": 1}
        selected = selected or {}
        buckets = {b: {"strategy": {"top_n": top_n, "lookback": 126, "stock_trend_ma": ma} if strategy else None,
                       "selected": [{"ticker": t, "rank": i, "price": 250.0, "trendMa": 240.0} for i, t in enumerate(selected.get(b, []), 1)]} for b in comp}
        t = {"schemaVersion": schema, "status": status, "rebalanceDate": day, "regime": {"raw": regime[0], "active": regime[1]},
             "composition": comp, "buckets": buckets, "limits": {"maxPositionDrawdownPct": 0.17}}
        folder = self.analyst / "targets"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"targets_{day}.json").write_text(json.dumps(t))
        return t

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
    def set_day(self, asof, targets_expected=False):
        """Make asof the run day: the ledger status and the run time (21:45 IST) point at it."""
        self.asof = asof
        self.ledger_status(good=asof)
        return datetime.fromisoformat(f"{asof}T21:45:00+05:30")

    def days_to(self, asof):
        return [d for d in self.days if d <= asof]

    def context(self, asof=None, targets=None, last_good=None, rebalance=None) -> Context:
        asof = asof or self.asof
        md = self.md
        cal = market.calendar(md)
        ctx = Context(self.cfg, asof, cal, md, LOG, risk_run.bucket_symbols(md, self.cfg, asof), last_good=last_good, targets=targets,
                      surv=risk_surveillance.load(md, self.cfg, cal, asof), rebalance=targets is not None if rebalance is None else rebalance,
                      reader=market.history)
        return ctx

    def portfolio(self, book=None, cash=700000.0) -> Portfolio:
        df = pd.read_csv(self.analyst / "ledger/book.csv", dtype=str, keep_default_na=False) if book is None else book
        df = df.astype({"qty": "int64", "avg_price": "float64"})
        return Portfolio("actual", self.risk / "state", self.risk / "nav" / "nav_actual.csv", self.risk / "signals", df, cash)

    def run_risk(self, now=NOW, force=False):
        report = Report("run")
        risk_run.run(self.cfg, now, LOG, report, argparse.Namespace(force=force, check=False), self.md)
        return report

    def signals(self, day=None):
        return read_json_or_none(self.risk / "signals" / f"signals_{day or self.asof}.json")

    def actions(self, day=None):
        return {a["ticker"]: a for a in self.signals(day)["actions"]}
