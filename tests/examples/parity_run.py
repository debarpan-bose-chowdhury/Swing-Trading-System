"""The same-trades check on the real market data store, every session of a backtest (run it on Beast before the cleanup step
removes the old strategy):

    uv run --project backtest python -m tests.examples.parity_run --settings regime_weekly
    uv run --project backtest python -m tests.examples.parity_run --settings vol_adjusted_monthly

It runs the backtest exactly as `python -m backtest.run` does (with --overlay backtest/config/<settings>.json), with the holdout
locked (the run ends the day before the holdout starts), and at every session runs examples/momentum_rotation beside today's
strategy (tests.examples.parity.Twin). Writes parity_<settings>.json (every difference: day, what, old, new) to --out and prints a
summary. Exit 0 when nothing differs, 1 when something does. Writes nothing else: no run file, and the holdout is not pinned."""

import argparse
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from backtest import data as bt_data
from backtest import run
from strategy_sdk import api as sdk
from tests.examples.parity import REPO, Twin, home_with_sample, load_sample, old_configs, params_from_configs

OVERLAYS = {"regime_weekly": [], "vol_adjusted_monthly": [str(REPO / "backtest/config/vol_adjusted_monthly.json")]}


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tests.examples.parity_run", description=__doc__.splitlines()[0])
    p.add_argument("--settings", choices=sorted(OVERLAYS), required=True)
    p.add_argument("--start", help="first day (default: the backtest's)")
    p.add_argument("--end", help="last day (default: the day before the holdout start)")
    p.add_argument("--out", default=".", help="folder for parity_<settings>.json (default: here)")
    args = p.parse_args(argv)
    twins: list[Twin] = []
    began = time.monotonic()
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"STRATEGY_HOME": str(home_with_sample(Path(tmp)))}):
        home = Path(os.environ["STRATEGY_HOME"])  # the run loads the sample from this copy too (the settings file it names)
        cfg = run.load_config(OVERLAYS[args.settings])
        md = bt_data.open_market()
        plan = run.validate(cfg, args.start, args.end, md=md)
        risk, analyst = old_configs(args.settings)

        def build(cfg_, setup):
            twin = Twin(risk, analyst, load_sample(home, params_from_configs(risk, analyst)))
            twin.runner = sdk.backtest_runner(twin.sdk)  # the engine asks it for the first ready day
            twins.append(twin)
            return twin

        with patch.object(run, "build_strategy", build):
            run.simulate(plan, md=md)
    twin = twins[-1]
    out = Path(args.out) / f"parity_{args.settings}.json"
    out.write_text(json.dumps({"settings": args.settings, "sessions": twin.sessions, "orders": twin.orders, "seconds": round(time.monotonic() - began),
                               "differences": [{"day": d.day, "what": d.what, "old": d.old, "new": d.new} for d in twin.diffs]},
                              indent=1, default=str), encoding="utf-8")
    print(f"parity {args.settings}: {twin.sessions} sessions, {twin.orders} orders of today's strategy, {len(twin.diffs)} differences "
          f"({round(time.monotonic() - began)} s); wrote {out}")
    for d in twin.diffs[:20]:
        print(f"  {d.day} {d.what}: old {d.old} new {d.new}")
    return 0 if not twin.diffs else 1


if __name__ == "__main__":
    sys.exit(main())
