"""Task 17: write the old core's outputs (commit 80f3d02) as stored fixtures, before the old core is deleted.

This script runs only at commit 80f3d02, where the old core (backtest/replay.py, fills.py, targets.py) and the tests it reads
still exist; at any later commit its imports fail, and main refuses to run unless `git rev-parse HEAD` starts with 80f3d02, so
it cannot rewrite the tracked golden.json and old_core.json from other code. It is kept as the record of how the stored fixtures were made, not to be run
again: the old core is gone, so the fixtures cannot be regenerated, only read. pytest does not collect it (the name does not
start with test_). To run it anyway, in a full clone (not a shallow one, which may lack 80f3d02), with no worktree:
  git clone <this repo> /tmp/old-core && cd /tmp/old-core && git checkout 80f3d02
  cp <this repo>/tests/backtest/engine/make_fixtures.py tests/backtest/engine/
  uv run --project backtest python tests/backtest/engine/make_fixtures.py

Then run make_fixtures_ledger.py the same way.

Writes tests/backtest/engine/golden.json (old replay.simulate on the synthetic world, every case tests/backtest/engine/test_golden.py
compares, plus the old report's figures test_analyzer compared) and tests/backtest/engine/old_core.json (the unit-level references:
fills.execute for test_broker, fills.vanish and Dividends.credit for test_ledger, targets.Targets.build for test_live_rules).
Every case is the existing test's own code with the old call recorded.
"""

import copy
import hashlib
import json
import math
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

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


if __name__ == "__main__":
    require_old_commit()  # before the old core's imports, which fail at later commits


import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

from app.risk import common as risk_common  # noqa: E402
from app.strategy.base import Order  # noqa: E402
from backtest import dividends, fills, pit, report, tax  # noqa: E402
from backtest.engine.broker import Broker  # noqa: E402
from backtest.engine.feed import Feed  # noqa: E402
from backtest.engine.ledger import Ledger  # noqa: E402
from backtest.targets import Targets  # noqa: E402
from tests.backtest.engine import test_broker as tb  # noqa: E402
from tests.backtest.engine import test_ledger as tl  # noqa: E402
from tests.backtest.engine.test_golden import Changing, Engine  # noqa: E402
from tests.backtest.engine.test_live_rules import Membership, TargetsCase  # noqa: E402
from tests.backtest.helpers import repo_config  # noqa: E402
from tests.backtest.test_targets import BUCKETS  # noqa: E402


def plain(x):
    """JSON types: numpy scalars to Python, tuples to lists; NaN refused (the fixtures hold none)."""
    if isinstance(x, dict):
        return {str(k): plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [plain(v) for v in x]
    if isinstance(x, np.generic):
        x = x.item()
    if isinstance(x, float) and not math.isfinite(x):
        raise ValueError(f"non-finite float {x!r}")
    return x


def digest(x) -> str:
    """SHA-256 of the canonical JSON of x (sorted keys, numpy scalars as Python): the signals and targets are stored as digests."""
    text = json.dumps(x, sort_keys=True, separators=(",", ":"), default=lambda o: o.item() if isinstance(o, np.generic) else str(o))
    return hashlib.sha256(text.encode()).hexdigest()


def strip(sigs: list[dict]) -> list[dict]:
    return [{k: v for k, v in s.items() if k != "generatedAt"} for s in sigs]


def frame(df: pd.DataFrame) -> dict:
    out = {"columns": list(df.columns), "dtypes": {c: str(t) for c, t in df.dtypes.items()},
           "rows": [plain(list(r)) for r in df.itertuples(index=False, name=None)]}
    back = pd.DataFrame(out["rows"], columns=out["columns"]).astype(out["dtypes"]) if out["rows"] else \
        pd.DataFrame({c: pd.Series(dtype=t) for c, t in out["dtypes"].items()})
    pd.testing.assert_frame_equal(back, df, check_exact=True)  # the stored form rebuilds the frame exactly
    return out


def result(r, signals: bool) -> dict:
    out = {"nav": frame(r.nav), "fills": frame(r.fills), "reasons": list(r.reasons), "warnings": plain(dict(r.warnings)),
           "dividends": plain(r.dividends), "vanished": plain(r.vanished), "restarts": list(r.restarts)}
    if signals:
        out["signals"] = [digest(s) for s in strip(r.signals)]
    return out


def check(old: dict, new) -> None:
    """The new engine's run on the same case gives the same digests (so the stored form compares as the test compared)."""
    if "signals" in old:
        assert [digest(s) for s in strip(new.signals)] == old["signals"]


def last_fill(d: dict) -> dict:
    return {f"{t}|{s}": v for (t, s), v in sorted(d.items())}


class Gen(Engine):
    def runTest(self):
        pass


class GenTargets(TargetsCase):
    def runTest(self):
        pass


def golden() -> dict:
    Gen.setUpClass()
    t = Gen()
    t.setUp()
    try:
        cases = {}
        old = t.sim(keep_signals=True)
        cases["static"] = result(old, True)
        check(cases["static"], t.new(keep_signals=True)[0])
        # the old report's figures on the same run (test_analyzer.AgainstOldReport)
        bt = repo_config()
        pieces = tax.lots(old.fills)
        taxes = tax.assess(pieces, bt["tax"]["schedule"])
        rep = report.build(old, taxes, tax.post_tax_curve(old.nav, taxes), t.risk, bt, False, {})
        cases["static"]["oldReport"] = plain({k: rep[k] for k in ("preTax", "postTax", "benchmark", "exposure", "stress")})

        moved = pit.PitData(t.data.series, t.data.index, t.data.buckets)
        moved.add_pit({}, Membership(BUCKETS))
        cases["pitStatic"] = result(t.sim(data=moved, targets=Targets(moved, t.cfg), keep_signals=True), True)
        check(cases["pitStatic"], t.new(moved, single_path=True, keep_signals=True)[0])

        moved = pit.PitData(t.data.series, t.data.index, t.data.buckets)
        moved.add_pit({}, Changing(BUCKETS, t.days[480]))
        cases["pitChanging"] = result(t.sim(data=moved, targets=Targets(moved, t.cfg), keep_signals=True), True)
        check(cases["pitChanging"], t.new(moved, single_path=True, keep_signals=True)[0])

        # dividends and a vanished name (test_compat_equals_old_replay_with_dividends_and_a_vanished_name)
        base = t.sim()
        buys, sells = base.fills[base.fills.side == "BUY"], base.fills[base.fills.side == "SELL"]
        for f in buys.itertuples():
            i = t.days.index(f.trade_date)
            if i + 6 < t.days.index(t.end) and not ((sells.ticker == f.ticker) & (sells.trade_date <= t.days[i + 6])).any():
                gone, last = f.ticker, t.days[i + 2]
                break
        series = copy.deepcopy(t.data.series)
        series[gone] = series[gone][series[gone].Date <= last].reset_index(drop=True)
        cut = pit.PitData(series, t.data.index.copy(), t.data.buckets)
        cut_run = t.sim(data=cut, targets=Targets(cut, t.cfg))
        b = cut_run.fills[(cut_run.fills.side == "BUY") & (cut_run.fills.ticker != gone)].iloc[0]
        i = t.days.index(b.trade_date)
        sold = cut_run.fills[(cut_run.fills.ticker == b.ticker) & (cut_run.fills.side == "SELL")]
        ex = next(d for d in t.days[i + 1:i + 4] if not (sold.trade_date <= d).any())
        divs = dividends.Dividends(pd.DataFrame({"Ticker": [b.ticker], "ExDate": [ex], "Amount": [5.0]}))
        old = t.sim(data=cut, targets=Targets(cut, t.cfg), dividends=divs, vanish_haircut=0.3, keep_signals=True)
        cases["dividendsVanish"] = result(old, True) | {"inputs": {"gone": gone, "last": last, "dividend": [b.ticker, ex, 5.0], "haircut": 0.3}}
        check(cases["dividendsVanish"], t.new(cut, divs=divs, haircut=0.3, keep_signals=True)[0])

        # the owner's restart (test_owner_restart_equals_old_replay)
        levels = [{"drawdownPct": d, "maxInvestedPct": m} for d, m in ((0.004, 0.75), (0.008, 0.5), (0.012, 0.25), (0.016, 0.0))]
        saved = copy.deepcopy(t.risk)
        t.risk["ladder"]["levels"] = levels
        cases["ownerRestart"] = result(t.sim(keep_signals=True, restart_after=20, end=t.days[850]), True)
        check(cases["ownerRestart"], t.new(restart_after=20, end=t.days[850], keep_signals=True)[0])
        validated = copy.deepcopy(t.risk)
        risk_common.validate(validated, "run")  # test_live_rules' restart case validates the tightened ladder first
        assert validated == t.risk, "validate changed the risk config: the live_rules restart case needs its own fixture"
        t.risk = saved

        # grace 0 on a mid-holding gap (DelistGrace.test_grace_zero_flags_no_gap); the gapped name is found on the new engine's
        # compat run, which equals the old one (cases["static"] holds that)
        new_base, _ = t.new()
        stale = None
        buys, sells = new_base.fills[new_base.fills.side == "BUY"], new_base.fills[new_base.fills.side == "SELL"]
        for f in buys.itertuples():
            i = t.days.index(f.trade_date)
            if i + 10 < t.days.index(t.end) and not ((sells.ticker == f.ticker) & (sells.trade_date <= t.days[i + 10])).any():
                stale = f.ticker
                break
        missing = t.days[i + 3]
        series = copy.deepcopy(t.data.series)
        series[stale] = series[stale][series[stale].Date != missing].reset_index(drop=True)
        gap = pit.PitData(series, t.data.index.copy(), t.data.buckets)
        cases["graceZeroGap"] = result(t.sim(data=gap, targets=Targets(gap, t.cfg)), False) | {"inputs": {"ticker": stale, "missing": missing}}
        return {"about": "backtest/replay.py simulate (the old engine, commit 80f3d02) on the synthetic world of "
                         "tests/backtest/test_targets.py (at 80f3d02; now in tests/backtest/helpers.py), start days[400], end days[560] "
                         "unless the case says; written once by tests/backtest/engine/make_fixtures.py before the old core was deleted. "
                         "test_golden.py compares the new engine in compat with it.",
                "cases": cases}
    finally:
        t.doCleanups()


def broker_case() -> dict:
    """test_broker.ModelsOff.test_models_off_matches_fills_execute, recording the old fills.execute each session."""
    rng = np.random.default_rng(11)
    DAYS, COSTS, CAPITAL = tb.DAYS, tb.COSTS, tb.CAPITAL
    names = {"L1": "LargeCap", "L2": "LargeCap", "M1": "MidCap", "S1": "SmallCap", "G1": "MidCap"}
    spans = dict.fromkeys(names, DAYS)
    spans["G1"] = DAYS[:6] + DAYS[8:12] + DAYS[22:]
    feed = tb.make_feed(spans, close={"G1": 0.2})
    book, ledger, broker = fills.Book(CAPITAL), Ledger(CAPITAL, paise=False), Broker(7, tb.OFF)
    queue, stop_qty, sessions = [], 0, []
    for i, day in enumerate(DAYS[:-2]):
        queue = [s for s in queue if (pd.Timestamp(day) - pd.Timestamp(s["asOf"])).days <= 7]
        new, old_warn, old_cash = fills.execute(book, COSTS, day, copy.deepcopy(queue), lambda t, d=day: feed.open(t, d), 7)
        got, warn, cash = tb.session(broker, ledger, day, tb.OpenOnly(feed))
        assert (got, warn, cash, ledger.cash) == (new, old_warn, old_cash, book.cash), day  # the test as it stands passes
        sessions.append(plain({"day": day, "fills": new, "warnings": old_warn, "cash": old_cash, "storedCash": book.cash,
                               "reasons": book.reasons[len(book.reasons) - len(new):], "lastFill": last_fill(book.last_fill),
                               "book": frame(book.frame())}))
        acts = [{"ticker": t, "bucket": names[t], "side": "SELL", "qty": int(p["qty"] * rng.choice([0.5, 1.0, 1.5])), "reason": "S"}
                for t, p in sorted(book.pos.items()) if t != "L2" and rng.random() < 0.3]
        if "L2" in book.pos and not stop_qty:
            stop_qty = int(book.pos["L2"]["qty"])
        if stop_qty:
            acts.append({"ticker": "L2", "bucket": "LargeCap", "side": "SELL", "qty": stop_qty, "reason": "STOP"})
        buys = [str(t) for t in rng.choice(["L1", "L2", "M1", "S1"], size=2, replace=False)] + (["G1"] if 4 <= i < 12 else [])
        acts += [{"ticker": t, "bucket": names[t], "side": "BUY", "qty": 5 if t == "G1" else int(rng.choice([5, 40, 300, 2000])),
                  "reason": f"B{i}"} for t in buys]
        execution = DAYS[i + 2] if rng.random() < 0.2 else DAYS[i + 1]
        queue.append({"asOf": day, "executionDate": execution, "actions": acts})
        broker.submit(day, execution, [Order(a["ticker"], a["bucket"], a["side"], a["qty"], a["reason"]) for a in acts])
    return {"sessions": sessions}


def ledger_cases() -> dict:
    """test_ledger: Delisting.test_grace_zero_matches_old_vanish (fills.vanish each session) and Dividend.test_dividend_credit_matches_old."""
    DAYS = tl.DAYS
    feed = tl.make_feed({"AAA": DAYS[:5], "BBB": DAYS[:8], "CCC": DAYS, "DDD": DAYS[:6] + DAYS[9:], "EEE": DAYS[:8]})
    book, ledger = tl.twin(feed, [("AAA", "LargeCap", 10), ("BBB", "MidCap", 20), ("CCC", "LargeCap", 5), ("DDD", "SmallCap", 8), ("EEE", "MidCap", 4)])
    more = [tl.buy_signal(DAYS[1], DAYS[2], [("AAA", "SmallCap", 3)])]
    fills.execute(book, tl.COSTS, DAYS[2], copy.deepcopy(more), lambda t: feed.open(t, DAYS[2]), 7)
    tl.session(ledger, DAYS[2], copy.deepcopy(more), lambda t: feed.open(t, DAYS[2]), 7)
    vanish = []
    for asof in DAYS[3:20]:
        old = fills.vanish(book, asof, lambda t, a=asof: (feed.last_date(t) or a) < a, feed.last_close, 0.3)
        assert ledger.delist(asof, feed, 0, 0.3, DAYS) == old, asof
        vanish.append(plain({"day": asof, "exits": old, "cash": book.cash, "fills": book.fills, "reasons": book.reasons,
                             "lastFill": last_fill(book.last_fill), "book": frame(book.frame())}))
    feed = tl.make_feed({"AAA": DAYS, "BBB": DAYS})
    book, ledger = tl.twin(feed, [("AAA", "LargeCap", 13)])
    divs = dividends.Dividends(pd.DataFrame({"Ticker": ["AAA", "BBB", "AAA", "AAA"], "ExDate": [DAYS[3], DAYS[3], DAYS[4], DAYS[5]],
                                             "Amount": [5.0, 2.0, 0.0, 1.237]}))
    credit = []
    for asof in DAYS[2:7]:
        rows = divs.credit(book, asof)
        assert ledger.credit_dividends(divs, asof) == rows, asof
        credit.append(plain({"day": asof, "rows": rows, "cash": book.cash}))
    return {"vanish": vanish, "dividends": credit}


def targets_case() -> dict:
    """test_live_rules.SelectionPathTests.test_compat_window_equals_todays_targets_on_every_rebalance_date: Targets.build per date."""
    GenTargets.setUpClass()
    t = GenTargets()
    t.setUp()
    try:
        lr = t.rules()
        found = next(d for d in t.dates() if d >= t.days[300] and lr.targets(t.at(d))["buckets"]["SmallCap"]["selected"])
        i = t.days.index(found)
        gaps = set(t.days[i - 170:i - 1:6])
        series = {k: (df[~df.Date.isin(gaps)].reset_index(drop=True) if k in BUCKETS["SmallCap"] else df) for k, df in t.data.series.items()}
        old = Targets(pit.PitData(series, t.data.index, t.data.buckets), t.cfg)
        feed, compat = Feed(pit.PitData(series, t.data.index, t.data.buckets)), t.rules(single_path=False)
        out = {d: digest(old.build(d)) for d in t.dates() if d >= t.days[210]}
        for d, v in out.items():
            assert digest(compat.targets(t.at(d, feed))) == v, d
        return {"found": found, "targets": out}
    finally:
        t.doCleanups()


def main() -> None:
    require_old_commit()
    here = REPO / "tests/backtest/engine"
    g = golden()
    (here / "golden.json").write_text(json.dumps(g, indent=None, separators=(",", ":"), allow_nan=False) + "\n", encoding="utf-8")
    core = {"about": "The old core's outputs (backtest/fills.py, dividends.Dividends.credit, targets.py; commit 80f3d02), written once by "
                     "tests/backtest/engine/make_fixtures.py before the old core was deleted, as the references of test_broker, test_ledger "
                     "and test_live_rules.",
            "broker": broker_case(), "ledger": ledger_cases(), "targets": targets_case()}
    (here / "old_core.json").write_text(json.dumps(core, indent=None, separators=(",", ":"), allow_nan=False) + "\n", encoding="utf-8")
    for name in ("golden.json", "old_core.json"):
        print(name, (here / name).stat().st_size)


if __name__ == "__main__":
    main()
