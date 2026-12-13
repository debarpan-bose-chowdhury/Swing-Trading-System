"""Task 17, second part: two more test_ledger references from the old fills.execute, added to tests/backtest/engine/old_core.json.

The old backtest/fills.py is read from commit 80f3d02 with `git show` (it imports only app.analyst.costs and pandas) and loaded as a
module, so the references are the old code's output. As a check, its fills.vanish run again must give old_core.json's stored vanish
case. Run it after make_fixtures.py.

This script is meant for commit 80f3d02: it reads the old fills.py from that commit and uses test_ledger's helpers as they were
there. Its imports also succeed at later commits (it imports only the current engine's Ledger and test_ledger), so main refuses
to run unless `git rev-parse HEAD` starts with 80f3d02: elsewhere it would rewrite old_core.json's ledger cases against other
tests. It is kept as the record of how the stored fixtures were made, not to be run again: the old core is gone, so the
fixtures cannot be regenerated, only read. pytest does not collect it (the name does not start with test_). To run it anyway,
in a full clone (not a shallow one, which may lack 80f3d02), with no worktree:
  git clone <this repo> /tmp/old-core && cd /tmp/old-core && git checkout 80f3d02
  cp <this repo>/tests/backtest/engine/make_fixtures_ledger.py tests/backtest/engine/
  uv run --project backtest python tests/backtest/engine/make_fixtures_ledger.py
"""

import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

import backtest  # noqa: E402
from backtest.engine.ledger import Ledger  # noqa: E402

OLD_COMMIT = "80f3d02"


def require_old_commit() -> None:
    """Exit with a message unless HEAD is commit 80f3d02: at any other commit a run would rewrite the tracked fixtures from other
    code."""
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True, check=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        head = ""
    if not head.startswith(OLD_COMMIT):
        sys.exit(f"{Path(__file__).name}: refused: HEAD is {head or 'unknown'}, not {OLD_COMMIT}. It writes the tracked fixtures from "
                 f"the old core and runs only in a checkout of {OLD_COMMIT} (see the module text).")


def old_fills():
    src = subprocess.run(["git", "show", f"{OLD_COMMIT}:backtest/fills.py"], cwd=REPO, capture_output=True, text=True, check=True).stdout
    path = Path(tempfile.mkdtemp()) / "old_fills.py"
    path.write_text(src, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("old_fills", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def plain(x):
    if isinstance(x, dict):
        return {str(k): plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [plain(v) for v in x]
    return x.item() if isinstance(x, np.generic) else x


def frame(df: pd.DataFrame) -> dict:
    out = {"columns": list(df.columns), "dtypes": {c: str(t) for c, t in df.dtypes.items()},
           "rows": [plain(list(r)) for r in df.itertuples(index=False, name=None)]}
    back = pd.DataFrame(out["rows"], columns=out["columns"]).astype(out["dtypes"]) if out["rows"] else \
        pd.DataFrame({c: pd.Series(dtype=t) for c, t in out["dtypes"].items()})
    pd.testing.assert_frame_equal(back, df, check_exact=True)
    return out


def twin(fills, feed, orders, day=1):
    book, ledger = fills.Book(tl.CAPITAL), Ledger(tl.CAPITAL, paise=False)
    sig = [tl.buy_signal(tl.DAYS[day - 1], tl.DAYS[day], orders)]
    fills.execute(book, tl.COSTS, tl.DAYS[day], copy.deepcopy(sig), lambda t: feed.open(t, tl.DAYS[day]), 7)
    tl.session(ledger, tl.DAYS[day], copy.deepcopy(sig), lambda t: feed.open(t, tl.DAYS[day]), 7)
    return book, ledger


def check_vanish(fills, stored: list[dict]) -> None:
    DAYS = tl.DAYS
    feed = tl.make_feed({"AAA": DAYS[:5], "BBB": DAYS[:8], "CCC": DAYS, "DDD": DAYS[:6] + DAYS[9:], "EEE": DAYS[:8]})
    book, _ = twin(fills, feed, [("AAA", "LargeCap", 10), ("BBB", "MidCap", 20), ("CCC", "LargeCap", 5), ("DDD", "SmallCap", 8), ("EEE", "MidCap", 4)])
    fills.execute(book, tl.COSTS, DAYS[2], [tl.buy_signal(DAYS[1], DAYS[2], [("AAA", "SmallCap", 3)])], lambda t: feed.open(t, DAYS[2]), 7)
    for asof, want in zip(DAYS[3:20], stored, strict=True):
        exits = fills.vanish(book, asof, lambda t, a=asof: (feed.last_date(t) or a) < a, feed.last_close, 0.3)
        assert plain(exits) == want["exits"] and book.cash == want["cash"], asof


def apply_case(fills) -> list[dict]:
    """test_ledger.Fills.test_apply_matches_execute_day_by_day, recording fills.execute each session."""
    DAYS, COSTS, CAPITAL = tl.DAYS, tl.COSTS, tl.CAPITAL
    rng = np.random.default_rng(5)
    names = {"L1": "LargeCap", "L2": "LargeCap", "M1": "MidCap", "S1": "SmallCap"}
    spans = dict.fromkeys(names, DAYS)
    spans["M1"] = DAYS[:12] + DAYS[15:]
    feed = tl.make_feed(spans)
    book, ledger = fills.Book(CAPITAL), Ledger(CAPITAL, paise=False)
    queue, prev, out = [], None, []
    for i, day in enumerate(DAYS[:-1]):
        new, old_warn, old_cash = fills.execute(book, COSTS, day, copy.deepcopy(queue), lambda t, d=day: feed.open(t, d), 7)
        cash, warn = tl.session(ledger, day, copy.deepcopy(queue), lambda t, d=day: feed.open(t, d), 7)
        assert (cash, warn, ledger.cash, ledger.fills) == (old_cash, old_warn, book.cash, book.fills), day  # the test as it stands passes
        out.append(plain({"day": day, "fills": new, "warnings": old_warn, "cash": old_cash, "storedCash": book.cash,
                          "reasons": book.reasons[len(book.reasons) - len(new):], "book": frame(book.frame())}))
        acts = [{"ticker": t, "bucket": names[t], "side": "SELL", "qty": int(p["qty"] * rng.choice([0.5, 1.0, 1.5])), "reason": "S"}
                for t, p in sorted(book.pos.items()) if rng.random() < 0.3]
        acts += [a for a in (prev or {"actions": []})["actions"] if a["side"] == "SELL"]
        acts += [{"ticker": str(t), "bucket": names[t], "side": "BUY", "qty": int(rng.choice([5, 40, 300, 2000])), "reason": "B"}
                 for t in rng.choice(sorted(names), size=2, replace=False)]
        prev = {"asOf": day, "executionDate": DAYS[i + 1], "actions": acts}
        queue = [s for s in queue if (pd.Timestamp(day) - pd.Timestamp(s["asOf"])).days <= 7] + [prev]
    return out


def buys_first_case(fills) -> dict:
    """test_ledger.Fills.test_a_sessions_buys_reach_the_book_before_its_sells: the old book, fills and cash after the session."""
    DAYS = tl.DAYS
    feed = tl.make_feed({"AAA": DAYS})
    book, _ = twin(fills, feed, [("AAA", "LargeCap", 10)])
    sigs = [tl.buy_signal(DAYS[1], DAYS[2], [("AAA", "LargeCap", 10)], side="SELL"), tl.buy_signal(DAYS[1], DAYS[2], [("AAA", "LargeCap", 4)])]
    fills.execute(book, tl.COSTS, DAYS[2], copy.deepcopy(sigs), lambda t: 150.0, 7)
    return plain({"book": frame(book.frame()), "fills": book.fills, "cash": book.cash})


def main() -> None:
    require_old_commit()
    global tl  # noqa: PLW0603 -- the old test_ledger module, imported once the old fills module is in place
    fills = old_fills()
    sys.modules["backtest.fills"], backtest.fills = fills, fills  # test_ledger at 80f3d02 imports it for its helpers
    from tests.backtest.engine import test_ledger as tl  # noqa: PLC0415
    path = REPO / "tests/backtest/engine/old_core.json"
    core = json.loads(path.read_text(encoding="utf-8"))
    check_vanish(fills, core["ledger"]["vanish"])
    core["ledger"]["apply"] = apply_case(fills)
    core["ledger"]["buysFirst"] = buys_first_case(fills)
    path.write_text(json.dumps(core, indent=None, separators=(",", ":"), allow_nan=False) + "\n", encoding="utf-8")
    print(path.name, path.stat().st_size)


if __name__ == "__main__":
    main()
