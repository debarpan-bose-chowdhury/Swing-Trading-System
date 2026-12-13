"""Temporary diagnosis (delete in the cleanup): why the calendar-clock run stops trading in 2013.

Runs the --fixes calendar_clock case (compat.json with engine.compat false) to --end and prints, for each rebalance day and each
session with orders between FROM and the end: the strategy's last weekly regime row, whether targets were built, the regime,
the ladder rung and cap, the invested share, the orders, what was blocked and the risk engine's warnings.

    uv run --project backtest python -m backtest.debug_clock [FROM] [END]      (defaults 2012-10-01 2013-09-30)
"""

import json
import sys
import tempfile
from pathlib import Path

from app.strategy import live_rules
from backtest import run

FROM, END = (sys.argv[1:] + ["2012-10-01", "2013-09-30"][len(sys.argv[1:]):])[:2]
_orig = live_rules.LiveRules.on_session


def _logged(self, view):
    d = _orig(self, view)
    if FROM <= view.asof <= END and (view.rebalance or d.orders):
        s, h = d.signal or {}, self._hist
        print(view.asof, "REB" if view.rebalance else "   ",
              "histLast", h.date.iloc[-1] if len(h) else None,
              "targets", (s.get("weekly") or {}).get("included"),
              "regime", (s.get("regime") or {}).get("active"),
              "rung", (s.get("ladder") or {}).get("rung"),
              "cap", (s.get("exposure") or {}).get("finalCap"),
              "invested", (s.get("nav") or {}).get("investedPct"),
              "orders", [(o.ticker, o.side, o.reason) for o in d.orders],
              "blocked", [(b.get("ticker"), b.get("reason")) for b in s.get("blocked", [])][:4],
              "warn", [w for w in s.get("warnings", []) if not w.startswith("ATR")][:4], flush=True)
    return d


def main() -> int:
    live_rules.LiveRules.on_session = _logged
    with tempfile.TemporaryDirectory() as tmp:
        clock = Path(tmp) / "calendar_clock.json"
        clock.write_text(json.dumps({"engine": {"compat": False}}), encoding="utf-8")
        return run.main(["--overlay", run.COMPAT_OVERLAY, "--overlay", str(clock), "--end", END])


if __name__ == "__main__":
    sys.exit(main())
