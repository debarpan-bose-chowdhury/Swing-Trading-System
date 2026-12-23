"""The daily run's speed on the real market data store (design: signals within 5 minutes), on the trading PC:

    uv run python -m tests.examples.daily_bench [--day YYYY-MM-DD] [--out FOLDER]

It times the parts of a daily run that grow with the store: the day's shared reads (the cap buckets, the surveillance lists, the
benchmark close) and the SDK sessions of examples/momentum_rotation, for each settings file in its settings folder, first with
an empty book and then holding what that first session bought (so the exits and stops run too). The sessions run the way
app.live.run runs them (one LiveMarket for the day, shared by every session, as the live, shadow and paper entries share it),
on a copy of the sample in a temporary STRATEGY_HOME, with no limits from the account (the sample then sizes against its own
NoLimits). The record, the risk review and the files are left out: they read and write a handful of rows a day.

Writes daily_bench.json (every timing, the session count, the estimate and the store's day) to --out and prints a summary. Reads
the store only; writes nothing else. Exit 0 when the estimate for a day of one live, one shadow and two paper entries is within
the budget, 1 when it is not."""

import argparse
import json
import sys
import tempfile
import time
from datetime import date, datetime
from pathlib import Path

from app.live import surveillance
from app.live.common import SESSION_FINAL, load_config
from app.live.market_port import LiveMarket
from app.live.run import Held, bucket_symbols, index_close
from app.shared import market
from app.shared.clock import IST, iso
from portfolio.core.charges import order_charges
from strategy_sdk import api as sdk
from strategy_sdk.core.errors import StrategyCheckFailed
from tests.strategy_home import SAMPLE, home_with_sample

BUDGET_S = 300.0  # design: the daily run gives its signals within 5 minutes
SESSIONS_A_DAY = 4  # the repo's account: live, its shadow, and the paper entries (one now; two leaves room for another)
START_CASH = 300000.0


def timed(times: dict, key: str, fn, *args, **kwargs):  # noqa: ANN001, ANN201 - any call
    began = time.perf_counter()
    try:
        return fn(*args, **kwargs)
    finally:
        times[key] = round(time.perf_counter() - began, 3)


def session(strategy, label: str, day: str, cal, port: LiveMarket, held: list[Held], cash: float, surv: dict, charges) -> dict:  # noqa: ANN001 - SDK Strategy, Calendar, charges
    """One SDK session as the daily run runs it; what it decided and how long it took."""
    runner = sdk.daily_runner(strategy, f"bench-{label}", "paper", sdk.Saved())
    nav = cash + sum(h.value for h in held)
    began, loads = time.perf_counter(), port.loads
    ctx = runner.context(day, cal, port, held, cash, nav, None, charges, {"surveillance": surv})
    try:
        decision, failed = runner.session(ctx), None
    except StrategyCheckFailed as e:
        decision, failed = None, e
    took = time.perf_counter() - began
    out = {"seconds": round(took, 3), "bulkReads": port.loads - loads, "held": len(held)}
    if failed is not None:
        return out | {"status": "check_failed", "check": failed.check}
    return out | {"status": "ok", "rebalance": decision.plan.rebalance, "orders": len(decision.orders),
                  "buys": [o.ticker for o in decision.orders if o.side == "BUY"]}


def bought(port: LiveMarket, day: str, result: dict, cash: float) -> tuple[list[Held], float]:
    """The first session's buys as a book at the day's close (an equal share of cash each), for the session that holds them."""
    names = result.get("buys", [])
    if not names:
        return [], cash
    closes = port.panel("close", names, None, day).iloc[-1]
    each, held = cash * 0.9 / len(names), []
    for t in names:
        c = float(closes[t])
        qty = int(each // c) if c == c and c > 0 else 0
        if qty:
            held.append(Held(t, qty, c, day, c, qty * c))
    return held, cash - sum(h.value for h in held)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tests.examples.daily_bench", description=__doc__.splitlines()[0])
    p.add_argument("--day", help="the run day (default: the store's last final session)")
    p.add_argument("--out", default=".", help="folder for daily_bench.json (default: here)")
    args = p.parse_args(argv)
    cfg, times, began = load_config("run"), {}, time.perf_counter()
    md = timed(times, "openStore", market.open_market)
    with md.reading():
        cal = timed(times, "calendar", market.calendar, md)
        day = args.day or iso(cal.last_final_session(datetime.now(IST), SESSION_FINAL))
        if not cal.is_trading_day(date.fromisoformat(day)):
            print(f"{day} is not a trading day", file=sys.stderr)
            return 2
        buckets = timed(times, "capBuckets", bucket_symbols, md, cfg, day)
        surv = timed(times, "surveillance", surveillance.load, md, cfg, cal, day)
        timed(times, "benchmarkClose", index_close, md, cfg, day)
        port = LiveMarket(md, day, buckets, cal)
        charges = order_charges(cfg["costs"])
        runs = {}
        with tempfile.TemporaryDirectory() as tmp:
            home = home_with_sample(Path(tmp))
            for file in sorted((SAMPLE / "settings").glob("*.json")):
                doc = json.loads(file.read_text(encoding="utf-8"))
                strategy = sdk.load_document("momentum_rotation", home, doc, str(file.name)).strategy
                first = session(strategy, file.stem, day, cal, port, [], START_CASH, surv, charges)
                held, cash = bought(port, day, first, START_CASH)
                strategy = sdk.load_document("momentum_rotation", home, doc, str(file.name)).strategy  # a fresh instance, as each entry has
                runs[file.stem] = {"emptyBook": first, "holding": session(strategy, file.stem, day, cal, port, held, cash, surv, charges)}
    shared = sum(times.values())
    slowest = max(r[k]["seconds"] for r in runs.values() for k in r)
    estimate = round(shared + SESSIONS_A_DAY * slowest, 1)
    result = {"day": day, "universe": sum(len(v) for v in buckets.values()), "shared": times, "bulkReads": port.loads, "sessions": runs,
              "estimateSeconds": estimate, "budgetSeconds": BUDGET_S, "sessionsADay": SESSIONS_A_DAY,
              "wallSeconds": round(time.perf_counter() - began, 1), "leftOut": "the record, the risk review and the files"}
    out = Path(args.out) / "daily_bench.json"
    out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"day {day}, {result['universe']} stocks in the cap buckets, shared reads {shared:.1f}s ({port.loads} bulk reads)")
    for name, r in runs.items():
        for k, s in r.items():
            extra = f"{s['orders']} orders, rebalance {s['rebalance']}" if s["status"] == "ok" else f"check failed: {s['check']}"
            print(f"  {name} {k}: {s['seconds']:.2f}s, {s['bulkReads']} bulk reads, {s['held']} held, {extra}")
    print(f"estimate for {SESSIONS_A_DAY} sessions: {estimate}s of {BUDGET_S:.0f}s (the record and the review left out); wrote {out}")
    return 0 if estimate <= BUDGET_S else 1


if __name__ == "__main__":
    sys.exit(main())
