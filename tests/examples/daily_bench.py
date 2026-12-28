"""The daily run's speed on the real market data store (design: signals within 5 minutes), on the trading PC:

    uv run python -m tests.examples.daily_bench [--day YYYY-MM-DD] [--out FOLDER]

It runs the real daily run (app.services.run.run, the same code the evening task runs) twice, end to end, in a sandbox of its own:
a temporary RISK_HOME with the repo's default account accepted (momentum_rotation live on regime_weekly, on paper with
vol_adjusted_monthly, and the shadow), a temporary STRATEGY_HOME with a copy of the sample, a temporary portfolio record, and the
risk folder, logs and backups in the sandbox too. The store is only read.

- the first day is a rebalance day (--day, or the newest session with a session after it and stocks in its cap buckets on which
  both settings rebalance, else the newest on which the live entry's settings do), on a book that starts as cash, so the live
  entry and its shadow rank the universe and buy (the paper entry too when its settings rebalance that day); where the store
  holds no market-cap snapshot as old as the day, the runs use the newest snapshot's cap buckets, and the summary says so;
- the second day is the next session, holding what the first day bought (the live buys entered in the sandbox's record at their
  reference prices; the shadow and paper fill them at the Open as every day), so the exits, stops and room run on holdings.

Each day's time is the run's own runSeconds (from the start of the run to its last file), with the time of each step inside it
(the gate, each portfolio's day, the risk manager's reads, the record writes, the shadow, the paper entries, the backups).
Writes daily_bench.json to --out and prints a summary. Exit 0 when both days wrote ok signals, the first day bought for every entry,
and each day took at most the budget; 1 when a day took longer; 2 for a --day that is not a trading day before the store's last
one; 3 when a day failed or did not test what it should (no stock in the cap buckets, no rebalance or no buys for the live entry
or its shadow, a failed check)."""

import argparse
import contextlib
import json
import logging
import os
import shutil
import sys
import tempfile
import time
from collections import defaultdict
from datetime import date, datetime
from datetime import time as clock
from pathlib import Path
from unittest import mock

from app.adapters import market, record
from app.adapters.market_port import LiveMarket
from app.cli import Gate
from app.core.clock import IST, iso
from app.services import run as live_run
from app.services import shadow
from app.services.common import SESSION_FINAL, Report, load_config
from portfolio.api import Event, RunRecord
from risk import api as risk_api
from strategy_sdk import api as sdk
from tests.strategy_home import REPO, SAMPLE, accept_sample, home_with_sample

ACCOUNT = REPO / "backtest" / "config" / "accounts" / "default.json"  # the account accept_sample accepts
BUDGET_S = live_run.RUN_BUDGET_S
START_CASH = 300000.0
SEARCH_SESSIONS = 60  # how far back the first day is looked for
LOG = logging.getLogger("daily_bench")
BUCKET_SYMBOLS = live_run.bucket_symbols  # the run's own, kept before one_day puts buckets_for in its place
STEPS = ("check_gate", "commit", "run_shadow", "run_paper", "housekeeping")


def now() -> datetime:
    return datetime.now(IST)


def evening(day: str) -> datetime:
    """The run's clock on day: after the session is final, as the evening task runs."""
    return datetime.combine(date.fromisoformat(day), clock(21, 45), tzinfo=IST)


def buckets_for(md, cfg: dict, day: str, newest: str) -> tuple[dict[str, list[str]], str]:  # noqa: ANN001 - MarketData
    """The live cap buckets of day, and the day they are from: day's own (the newest market-cap snapshot on or before it), or,
    where the store holds no snapshot that old, newest's (the bench times the run; which stocks are in it does not change what
    it costs, and the summary names the day the buckets came from)."""
    own = BUCKET_SYMBOLS(md, cfg, day)
    if any(own.values()):
        return own, day
    return BUCKET_SYMBOLS(md, cfg, newest), newest


def rebalance_days(md, cfg: dict, cal, newest: str) -> list[tuple[str, bool]]:  # noqa: ANN001 - MarketData, Calendar
    """Sessions up to SEARCH_SESSIONS back from newest whose cap buckets (buckets_for) hold stocks and on which the live entry's
    settings plan a rebalance (the schedule section's answer alone, as a backtest asks it), newest first, each with whether every settings file
    of the sample rebalances that day too."""
    live = json.loads(ACCOUNT.read_text(encoding="utf-8"))["live"]["values"]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        home = home_with_sample(Path(tmp))
        strategies = {f.name: sdk.load_document("momentum_rotation", home, json.loads(f.read_text(encoding="utf-8")), f.name).strategy
                      for f in sorted((SAMPLE / "settings").glob("*.json"))}
        span = cal.days(date.fromordinal(date.fromisoformat(newest).toordinal() - 2 * SEARCH_SESSIONS), date.fromisoformat(newest))
        found = []
        for d in reversed([x.isoformat() for x in span][-SEARCH_SESSIONS:]):
            buckets, _ = buckets_for(md, cfg, d, newest)
            if not any(buckets.values()):
                continue  # no market-cap snapshot at all: no universe to rank
            port = LiveMarket(md, d, buckets, cal)
            plans = {}
            for name, s in strategies.items():
                r = sdk.daily_runner(s, "bench", "paper", sdk.Saved())
                plans[name] = r.plan(r.context(d, cal, port, [], START_CASH, START_CASH)).rebalance
            if plans[Path(live).name]:
                found.append((d, all(plans.values())))
        return found


class Sandbox:
    """The sandbox's folders and environment, and its portfolio record."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.risk_home = root / "riskhome"
        self.risk_home.mkdir()
        self.strategy_home = home_with_sample(root)
        (root / "portfolio.json").write_text(json.dumps({"cashFlowsFile": str(root / "cash_flows.csv"), "seedFile": str(root / "seed.csv")}),
                                             encoding="utf-8")
        (root / "cash_flows.csv").write_text(f"date,type,amount_inr,note\n2000-01-01,OPENING,{START_CASH:.0f},bench\n", encoding="utf-8")
        self.env = {"RISK_HOME": str(self.risk_home), "STRATEGY_HOME": str(self.strategy_home), "PORTFOLIO_HOME": str(root / "portfolio"),
                    "PORTFOLIO_CONFIG": str(root / "portfolio.json"), "ENGINE_HOME": str(root / "risk")}

    def config(self) -> dict:
        """The Engine's config (engine.json and live.json, read where the bench starts) with every path in the sandbox: the config
        files it reads copied there, the folders it writes made there (ENGINE_HOME is the sandbox's risk folder)."""
        cfg = load_config("run", self.env)
        paths = {}
        for key, value in cfg["paths"].items():
            src = Path(value)
            if src.is_file():
                paths[key] = self.root / "config" / src.name
                paths[key].parent.mkdir(exist_ok=True)
                shutil.copyfile(src, paths[key])
            else:
                paths[key] = self.root / key
        cfg["paths"] = {k: str(v) for k, v in paths.items()}
        return cfg

    def start_record(self, day: str) -> None:
        """The live record: the opening cash, and a good sync on day (the gate's)."""
        with record.open_record(record.LIVE, readonly=False) as rec:
            rec.record([Event(record.LIVE, "strategy", day, "CashFlow", "BENCH-OPEN", {"type": "OPENING", "amount": START_CASH}, "MANUAL")],
                       RunRecord(f"bench-sync-{day}", "sync", day, day, "ok", {"day": day, "reconciled": True}))

    def fill_live(self, signal: dict, day: str) -> int:
        """The live signal's buys entered as filled on day at their reference prices, and a good sync on day; how many."""
        buys = [a for a in signal["actions"] if a["side"] == "BUY" and a["refPriceInr"]]
        events = [Event(record.LIVE, "strategy", day, "Buy", f"BENCH-{day}-{a['ticker']}",
                        {"ticker": a["ticker"], "qty": int(a["qty"]), "price": float(a["refPriceInr"]), "charges": 0.0,
                         "cashDelta": -int(a["qty"]) * float(a["refPriceInr"])}, "FILL") for a in buys]
        with record.open_record(record.LIVE, readonly=False) as rec:
            rec.record(events, RunRecord(f"bench-sync-{day}", "sync", day, day, "ok", {"day": day, "reconciled": True}))
        return len(buys)


class Stopwatch:
    """Times the run's steps (functions of app.services.run, the risk manager's facts and the simulated fills) while it runs, and
    what each portfolio's day decided."""

    def __init__(self) -> None:
        self.steps: dict[str, float] = defaultdict(float)
        self.portfolios: dict[str, dict] = {}

    def wrap(self, name: str, fn):  # noqa: ANN001, ANN201 - a function of the run
        def timed(*args, **kwargs):  # noqa: ANN202 - its arguments
            began = time.perf_counter()
            try:
                return fn(*args, **kwargs)
            finally:
                self.steps[name] += time.perf_counter() - began

        return timed

    def wrap_day(self, fn):  # noqa: ANN001, ANN201 - app.services.run.run_day
        def timed(env, plan, *args, **kwargs):  # noqa: ANN001, ANN202 - run_day's arguments
            began = time.perf_counter()
            day = fn(env, plan, *args, **kwargs)
            took = time.perf_counter() - began
            self.steps["run_day"] += took
            sig = day.signal
            self.portfolios[plan.portfolio] = {
                "seconds": round(took, 3), "sessionSeconds": round(sig["durations"].get("total", 0.0), 3), "status": sig["status"],
                "rebalance": day.rebalance, "orders": len(sig["actions"]), "buys": sum(a["side"] == "BUY" for a in sig["actions"]),
                "held": len(sig["positions"])}
            return day

        return timed

    def patches(self) -> list:
        out = [mock.patch.object(live_run, n, self.wrap(n, getattr(live_run, n))) for n in STEPS]
        out.append(mock.patch.object(live_run, "run_day", self.wrap_day(live_run.run_day)))
        out.append(mock.patch.object(risk_api, "facts_for", self.wrap("risk_facts", risk_api.facts_for)))
        out.append(mock.patch.object(shadow, "apply", self.wrap("simulated_fills", shadow.apply)))
        return out


def one_day(cfg: dict, md, day: str, newest: str) -> dict:  # noqa: ANN001 - MarketData
    """The daily run for day, timed (see the module text), with the cap buckets of buckets_for."""
    watch, report = Stopwatch(), Report("run")
    patches = [*watch.patches(), mock.patch.object(live_run, "bucket_symbols", lambda md_, cfg_, asof: buckets_for(md_, cfg_, asof, newest)[0])]
    for p in patches:
        p.start()
    try:
        live_run.run(cfg, evening(day), LOG, report, argparse.Namespace(force=True, check=False), md)
    finally:
        for p in reversed(patches):
            p.stop()
    return {"day": day, "status": report.status(), "error": report.error, "runSeconds": report.block.get("runSeconds"),
            "steps": {k: round(v, 3) for k, v in watch.steps.items()}, "portfolios": watch.portfolios, "digest": list(report.lines)}


def problems(days: list[dict], universe: int) -> list[str]:
    """Why the bench did not test what it should: no stock in the cap buckets, a day that failed, a portfolio whose check failed
    or that did not run, a first day on which the live entry or its shadow did not rebalance and buy."""
    out = [] if universe else [f"{days[0]['day']}: no stock in the cap buckets (the store holds no market-cap snapshot)"]
    for i, d in enumerate(days):
        if d["status"] != "ok" or d["runSeconds"] is None:
            out.append(f"{d['day']}: the run did not write ok signals ({d['status']}: {d['error']})")
        if len(d["portfolios"]) < 3:
            out.append(f"{d['day']}: {len(d['portfolios'])} portfolios ran, not the live, the shadow and the paper entry")
        for name, p in d["portfolios"].items():
            if p["status"] != "ok":
                out.append(f"{d['day']} {name}: {p['status']}")
            if i == 0 and name in ("live", "shadow") and not (p["rebalance"] and p["buys"]):
                out.append(f"{d['day']} {name}: no rebalance with buys on the first day")
    return out


def first_day(md, cfg: dict, cal, wanted: str | None) -> tuple[str | None, str, int]:  # noqa: ANN001 - MarketData, Calendar
    """(the first day, or None; the store's newest final session; the exit code when None). Without --day: the newest session
    before the store's last on which every settings file rebalances, or else the newest on which the live entry's does (the
    paper entry then runs its stops and sells only that day, which the summary shows)."""
    newest = iso(cal.last_final_session(now(), SESSION_FINAL))
    if wanted:
        if not cal.is_trading_day(date.fromisoformat(wanted)) or wanted >= newest:
            print(f"{wanted} is not a trading day before the store's last final session {newest}", file=sys.stderr)
            return None, newest, 2
        return wanted, newest, 0
    found = [(d, every) for d, every in rebalance_days(md, cfg, cal, newest) if d < newest]
    if not found:
        print(f"no rebalance day of the live settings with stocks in the cap buckets in the {SEARCH_SESSIONS} sessions before {newest}",
              file=sys.stderr)
        return None, newest, 3
    return next((d for d, every in found if every), found[0][0]), newest, 0


def report(result: dict, path: Path) -> None:
    print(f"{result['universe']} stocks in the cap buckets of {result['universeDay']}, run on {result['days'][0]['day']}; "
          f"{result['liveBuysFilled']} live buys filled")
    for d in result["days"]:
        steps = ", ".join(f"{k} {v:.1f}s" for k, v in sorted(d["steps"].items(), key=lambda kv: -kv[1]))
        print(f"{d['day']}: run {d['runSeconds']}s of {BUDGET_S}s ({d['status']}); {steps}")
        for name, s in d["portfolios"].items():
            print(f"  {name}: {s['seconds']:.1f}s (session {s['sessionSeconds']:.1f}s), {s['held']} held, {s['orders']} orders, "
                  f"rebalance {s['rebalance']}, {s['status']}")
    for w in result["problems"]:
        print(f"PROBLEM: {w}")
    print(f"wrote {path}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tests.examples.daily_bench", description=__doc__.splitlines()[0])
    p.add_argument("--day", help="the first day, a rebalance day (default: see the module text)")
    p.add_argument("--out", default=".", help="folder for daily_bench.json (default: here)")
    args = p.parse_args(argv)
    out = Path(args.out).resolve()  # before the bench moves into its sandbox
    out.mkdir(parents=True, exist_ok=True)
    began = time.perf_counter()
    with contextlib.ExitStack() as stack:
        tmp = stack.enter_context(tempfile.TemporaryDirectory(ignore_cleanup_errors=True))
        stack.enter_context(mock.patch.dict(os.environ, {}))
        box = Sandbox(Path(tmp).resolve())
        os.environ.update(box.env)
        cfg = box.config()
        md = market.open_market()
        stack.enter_context(contextlib.chdir(box.root))
        with market.busy_as(Gate), md.reading():
            cal = market.calendar(md)
            first, newest, code = first_day(md, cfg, cal, args.day)
            if first is None:
                return code
            second = cal.execution_date(date.fromisoformat(first)).isoformat()
            buckets, universe_day = buckets_for(md, cfg, first, newest)
            universe = sum(len(v) for v in buckets.values())
        accept_sample(box.risk_home, box.strategy_home)
        box.start_record(first)
        days = [one_day(cfg, md, first, newest)]
        signals = Path(cfg["paths"]["risk"]) / "signals" / f"signals_{first}.json"
        filled = box.fill_live(json.loads(signals.read_text(encoding="utf-8")), second) if signals.exists() else 0
        days.append(one_day(cfg, md, second, newest))
    slowest = max((d["runSeconds"] or 0.0) for d in days)
    result = {"days": days, "universe": universe, "universeDay": universe_day, "liveBuysFilled": filled, "budgetSeconds": BUDGET_S,
              "slowestRunSeconds": slowest,
              "problems": problems(days, universe), "wallSeconds": round(time.perf_counter() - began, 1)}
    path = out / "daily_bench.json"
    path.write_text(json.dumps(result, indent=2), encoding="utf-8")
    report(result, path)
    if result["problems"]:
        return 3
    return 0 if slowest <= BUDGET_S else 1


if __name__ == "__main__":
    sys.exit(main())
