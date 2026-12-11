"""Switch the system's layers off one at a time on the same data and window, to see what each costs or earns.

Each variant is the shipped config with a few keys changed in memory (nothing is written). Run from the repo root:
  python -m backtest.ablate [--start D] [--end D] [--only NAME ...] [--workers N]
"""

import argparse
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor, as_completed

from backtest import api, config, report, workers, world

FLAT_LADDER = {"levels": [{"drawdownPct": 0.97, "maxInvestedPct": 1.0}, {"drawdownPct": 0.98, "maxInvestedPct": 1.0},
                          {"drawdownPct": 0.99, "maxInvestedPct": 1.0}, {"drawdownPct": 0.995, "maxInvestedPct": 0.0}]}
WIDE_STOPS = {"clampPct": {"LargeCap": [0.9, 0.95], "MidCap": [0.9, 0.95], "SmallCap": [0.9, 0.95]}}
# Sizing reads the stop width (risk / width), so without stops a name would get 1.4% of NAV: size by the name caps instead,
# and lift the heat cap, which also reads the stop distance.
NO_STOPS = {"stops": WIDE_STOPS, "sizing": {"riskPerPositionPct": 0.1}, "heat": {"capPct": 1.0}}
SAME_STRATEGY = {r: {b: {"top_n": 5, "lookback": 252, "stock_trend_ma": 150} for b in ("LargeCap", "MidCap", "SmallCap")}
                 for r in ("BULL", "TREND", "WEAK", "BEAR")}

VARIANTS = {
    "shipped": ({}, {}),
    "no ladder": ({"ladder": FLAT_LADDER}, {}),
    "no stops (sized by name caps)": (NO_STOPS, {}),
    "no ladder, no stops": ({"ladder": FLAT_LADDER, **NO_STOPS}, {}),
    "cash in BEAR": ({"exposure": {"regimeCap": {"BEAR": 0.0}}}, {}),
    "no heat cap": ({"heat": {"capPct": 1.0}}, {}),
    "half slippage": ({"costs": {"slippageBpsPerSide": {"LargeCap": 5, "MidCap": 12, "SmallCap": 25}}}, {}),
    "12-1 momentum, 5 names, same in all regimes": ({}, {"strategies": SAME_STRATEGY, "selector": {"momentumSkipDays": 21}}),
}

_W: dict = {}


def _init(cfg: dict) -> None:
    workers.init_worker()
    _W["w"] = world.World.build(cfg)


def run_variant(name: str, start: str | None, end: str | None) -> tuple[str, dict]:
    w = _W["w"]
    risk_over, analyst_over = VARIANTS[name]
    risk, analyst = world.deep_merge(w.risk, risk_over), world.deep_merge(w.analyst, analyst_over)
    start = start or w.first_known_regime()
    t0 = time.perf_counter()
    ev = api.evaluate_config(w, risk, analyst, start, end)
    rep = report.build(ev.result, ev.taxes, ev.post_tax_nav, risk, w.cfg, False, {})
    print(f"[{name}] done in {time.perf_counter() - t0:.0f}s", flush=True)
    return name, {"postTaxCagr": rep["objectives"]["postTaxCagr"], "maxDD": rep["objectives"]["maxDrawdown"],
                  "total": rep["postTax"]["totalReturn"], "fills": rep["trades"]["fills"], "costDrag": rep["trades"]["costDrag"],
                  "inMarket": rep["exposure"]["timeInMarket"], "bench": rep["benchmark"]["cagr"]}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="backtest.ablate")
    p.add_argument("--start")
    p.add_argument("--end")
    p.add_argument("--only", nargs="*", help="variant names (default: all)")
    p.add_argument("--workers", type=int, default=2)
    a = p.parse_args(argv)
    cfg = config.load()
    names = a.only or list(VARIANTS)
    rows = {}
    workers.limit_threads()
    with ProcessPoolExecutor(min(a.workers, len(names)), initializer=_init, initargs=(cfg,)) as pool:
        for fut in as_completed([pool.submit(run_variant, n, a.start, a.end) for n in names]):
            n, r = fut.result()
            rows[n] = r
    print(f"{'variant':<46}{'CAGR':>8}{'total':>9}{'maxDD':>8}{'fills':>7}{'costDrag':>9}{'inMkt':>7}")
    for n in names:
        r = rows[n]
        print(f"{n:<46}{r['postTaxCagr']:>8.3f}{r['total']:>9.3f}{r['maxDD']:>8.3f}{r['fills']:>7}{r['costDrag']:>9.3f}{r['inMarket']:>7.2f}")
    print(f"Nifty 50 CAGR {rows[names[0]]['bench']:.3f}")
    print(json.dumps(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
