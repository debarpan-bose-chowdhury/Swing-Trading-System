"""Parity of the backtest with the live app on YOUR data. Read-only: nothing under app/ is written, no network.

  python -m backtest.parity --check                 which inputs exist (stored live targets and signals, regime history)
  python -m backtest.parity --targets               backtest targets vs the app's own replay (and vs stored live target files)
  python -m backtest.parity --signals               stored live signals vs the backtest's regime, rebalance rule and exposure caps
  python -m backtest.parity --targets --signals     both; writes backtest/data/parity/report.json

--targets
  replay  For sampled past rebalance dates the app's own target building (app.analyst.signals.build_targets, as
          `python -m app.analyst.signals --as-of <date>` runs it) is called in this process (read-only) and compared with the
          backtest's: the default strategy's own targets (app.strategy.live_rules.LiveRules.targets) on the stored data as of the
          date. Recent dates share the live universe, so any difference there is a real logic or data difference. Older dates can
          differ legitimately because the app replays with today's cap buckets and its data-quality gates. A replay the app refuses
          with its Gate (data not ready) is reported as LIVE_REFUSED and not counted; any other error stops the check with
          "parity: FAILED" (exit 1), so a crash is never mistaken for a refusal.
  stored  Every stored app/data/analyst/targets/targets_<date>.json is compared with the backtest's targets for the same date: regime,
          composition, tickers and ranks must agree; numbers are compared with a tolerance because Yahoo revises adjusted closes.

--signals
  Each stored app/data/risk/signals/signals_<asOf>.json is checked for: the regime against the backtest's regime for that day, the
  weekly flag against the rebalance rule, the execution date, and the exposure caps against the strategy's regime caps. The
  portfolio-dependent parts (book, NAV, ladder state, actions) depend on your real account and are NOT compared.

The strategy's settings are live_rules' default values (app/strategy/live_rules/values.json, live_configs): the backtest never
reads RISK_HOME, so where the accepted live values differ from them, so may the targets. Both sides read the same market data
store (backtest.data.open_market: MARKETDATA_HOME, read-only).

Exit codes: 0 ok, 1 a parity mismatch or failure, 3 inputs missing.
"""

import json
import logging
import sys
from contextlib import nullcontext
from datetime import date, datetime
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd

from app import cli
from app.analyst import common as analyst_common
from app.analyst import regime, selector, signals
from app.cli import Gate
from app.fileio import read_json, write_text_atomic
from app.live import common as live_common
from app.risk.common import iso
from app.shared import market
from app.shared.clock import IST
from app.strategy import configs as strategy_configs
from app.strategy.live_rules import LiveRules
from backtest import config
from backtest import data as bt_data
from backtest.engine.feed import Feed
from backtest.pit import PitData
from marketdata.api import MarketData
from marketdata.core.calendar import Calendar

LOG = logging.getLogger("backtest.parity")
REPLAY_TOL = 1e-9  # the same code on the same files: floating-point noise only
STORED_TOL = 0.02  # a stored file was computed on the data of its day; adjusted closes have been revised since
PICK_KEYS = ("ticker", "rank", "momentum", "price", "trendMa", "score")  # the parts of a pick that decide trades
# price and trendMa are levels of AdjClose, whose scale depends on the actions the adjustment knew: the app's replay adjusts as known on
# the rebalance date (md.as_of), the backtest's data as known on the store's newest day, so a dividend or split after the date moves
# both levels by the same factor on one side only. diff compares them scale-free, as their ratio (the trend test itself), allowing for
# the 6-decimal rounding of each (ROUNDED); momentum and score are ratios already. An action the store learnt after the date with its
# ex-date inside the window still differs, and is a real point-in-time difference.
ROUNDED = 5e-7  # the selector rounds a pick's numbers to 6 decimals, so each is off by at most this much


class Backtest:
    """The backtest's side: the default strategy's own target building (LiveRules.targets, with the per-bucket window of today's
    names, as the compat profile runs it) on the stored data, as of each date. dates / active: the weekly regime rows whose week
    the calendar calls over (the data's unfinished last week is not a rebalance date), oldest first."""

    def __init__(self, data: PitData, acfg: dict, cal: Calendar):
        self.data, self.feed, self.cal = data, Feed(data), cal
        self.rules = LiveRules({"buckets": list(data.buckets)}, acfg, single_path=False)  # targets() reads only the buckets
        close = pd.Series(data.index.Close.to_numpy(float), index=pd.DatetimeIndex(data.index.Date))
        h = regime.regime_history(close, acfg["regime"]["persistenceWeeks"], regime.windows_of(acfg), **regime.shape_of(acfg))
        h = h[[self.cal.live_rebalance_date(date.fromisoformat(d)) == date.fromisoformat(d) for d in h.date]]
        self.dates, self.active = list(h.date), list(h.active_regime)

    def _view(self, asof: str) -> SimpleNamespace:
        """The parts of a session's View that targets() and regimes() read."""
        a = self.feed.at(asof)
        return SimpleNamespace(asof=asof, cal=self.cal, index_closes=a.index_closes, members=a.members, panels=a.panels)

    def build(self, asof: str) -> dict | None:
        """The strategy's targets for the date, None when it makes none (not a weekly row date)."""
        return self.rules.targets(self._view(asof))

    def regimes(self, asof: str) -> tuple[dict, list[str]]:
        return self.rules.regimes(self._view(asof))


def view(t: dict) -> dict:
    """The part of a targets dict that decides trades (what decide() reads), in a comparable shape."""
    return {"regime": {k: t["regime"].get(k) for k in ("raw", "active")}, "composition": t.get("composition"),
            "buckets": {b: {"strategy": e.get("strategy"), "selected": [{k: p[k] for k in PICK_KEYS if k in p} for p in e.get("selected", [])]}
                        for b, e in t["buckets"].items()}}


def _close(a, b, tol: float) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool):
        return abs(a - b) <= tol * max(abs(a), abs(b), 1e-12)
    return a == b


def diff(mine: dict, live: dict, tol: float, numbers_fail: bool = True) -> tuple[list[str], float]:
    """(differences, largest relative difference among the compared numbers). With numbers_fail False a number beyond tol is not a difference."""
    a, b, out, worst = view(mine), view(live), [], 0.0
    if a["regime"] != b["regime"]:
        out.append(f"regime {a['regime']} vs {b['regime']}")
    if a["composition"] != b["composition"]:
        out.append(f"composition {a['composition']} vs {b['composition']}")
    for bucket in sorted(set(a["buckets"]) | set(b["buckets"])):
        x, y = a["buckets"].get(bucket), b["buckets"].get(bucket)
        if x is None or y is None:
            out.append(f"{bucket}: only in {'backtest' if y is None else 'live'}")
            continue
        if x["strategy"] != y["strategy"]:
            out.append(f"{bucket}: strategy {x['strategy']} vs {y['strategy']}")
        tx, ty = [p["ticker"] for p in x["selected"]], [p["ticker"] for p in y["selected"]]
        if tx != ty:
            out.append(f"{bucket}: picks differ; only backtest {sorted(set(tx) - set(ty))}, only live {sorted(set(ty) - set(tx))}"
                       + ("" if set(tx) != set(ty) else f"; same names, different order {tx} vs {ty}"))
            continue
        for p, q in zip(x["selected"], y["selected"], strict=True):
            for k, u, v, t in _compared(p, q, tol):
                if not _close(u, v, t):
                    if isinstance(u, (int, float)) and isinstance(v, (int, float)):
                        worst = max(worst, abs(u - v) / max(abs(u), abs(v), 1e-12))
                    if numbers_fail or not (isinstance(u, (int, float)) and isinstance(v, (int, float))):
                        out.append(f"{bucket} {p['ticker']} {k}: {u} vs {v}")
    return out, worst


def _compared(p: dict, q: dict, tol: float) -> list[tuple]:
    """(key, backtest value, live value, tolerance) for two picks of the same name: price and trendMa as their ratio (see ROUNDED),
    with a trend MA of 0 (no trend test) compared as itself and the price left out."""
    out = [(k, p[k], q[k], tol) for k in PICK_KEYS if k not in ("price", "trendMa") and k in p and k in q]
    levels = [d[k] for d in (p, q) for k in ("price", "trendMa") if k in d]
    if len(levels) == 4 and all(levels):
        rounding = 4 * ROUNDED / min(abs(v) for v in levels)  # both sides' ratios, each off by up to 2 ROUNDED / the smaller level
        out.append(("price/trendMa", p["price"] / p["trendMa"], q["price"] / q["trendMa"], max(tol, rounding)))
    elif "trendMa" in p and "trendMa" in q:
        out.append(("trendMa", p["trendMa"], q["trendMa"], tol))
    return out


def sample_dates(dates: list[str], recent: int, spread: int) -> list[tuple[str, str]]:
    """[(date, 'recent' | 'history')]: the newest `recent` dates, plus `spread` evenly spaced older ones."""
    recent_part = dates[-recent:] if recent else []
    older = dates[:len(dates) - len(recent_part)]
    picks = [older[round(i * (len(older) - 1) / max(spread - 1, 1))] for i in range(min(spread, len(older)))] if spread and older else []
    return [(d, "history") for d in dict.fromkeys(picks)] + [(d, "recent") for d in recent_part]


def newest_universe(md: MarketData, cfg: dict, rules: dict, bucket: str, rebalance: str) -> tuple[str, list[str]]:
    """selector.bucket_universe without the date rule: the bucket in the live cap buckets of the newest market-cap snapshot, whatever
    its date. This is the universe the backtest (mode today) trades, so a replay on it isolates the selection logic from the universe
    churn the app's date rule would add."""
    if bucket not in {b["name"] for b in rules["capBuckets"]}:
        raise ValueError(f"no {bucket} bucket in the metadata config's filter.capBuckets")
    day = md.status().newest_stored.get("caps")
    if day is None:
        raise ValueError("no market caps in the market data store")
    return day, md.universe("live", rules).get(bucket, [])


def live_replay(md: MarketData, acfg: dict, asof: str, app_universe: bool = False) -> dict:
    """The app's own read-only targets for the rebalance date on or before asof: signals.build_targets called directly, as
    `signals --as-of` calls it (regime history from the store's index, no holdings).

    By default the newest cap buckets are the universe (see newest_universe); app_universe=True keeps the app's own rule (the newest
    market-cap snapshot on or before the date, an error when absent or too old). build_targets takes no universe argument (it calls
    selector.bucket_universe itself), so the default swaps that one function for the duration of the call.
    """
    close = regime.index_close(md, acfg)
    history = regime.regime_history(close, acfg["regime"]["persistenceWeeks"], regime.windows_of(acfg), **regime.shape_of(acfg))
    before = history.date[history.date <= asof]
    if before.empty:
        raise ValueError(f"{asof} is before the first rebalance date {history.date.iloc[0]}")
    rebalance = before.max()
    row = history[history.date == rebalance].iloc[0]
    with nullcontext() if app_universe else patch.object(selector, "bucket_universe", newest_universe):
        return signals.build_targets(acfg, md, md.calendar(), LOG, analyst_common.Report("signals"), rebalance, row, datetime.now(IST), None)


def pick_gaps(mine: dict, live: dict) -> dict[str, tuple[list[str], list[str]]]:
    """bucket -> (picked only by the backtest, picked only by the live file)."""
    out = {}
    for b in sorted(set(mine["buckets"]) & set(live["buckets"])):
        x = [p["ticker"] for p in mine["buckets"][b].get("selected", [])]
        y = [p["ticker"] for p in live["buckets"][b].get("selected", [])]
        if set(x) != set(y):
            out[b] = (sorted(set(x) - set(y)), sorted(set(y) - set(x)))
    return out


def explain_gaps(gaps: dict, tg: Backtest, md: MarketData, rules: dict, asof: str) -> list[str]:
    """Why a pick is on one side only: universe membership, the store's instrument status, stored history, and which market-cap
    snapshots the buckets come from (rules: the app's filter block)."""
    newest, then = md.status().newest_stored.get("caps"), market.caps_date(md, asof)
    old = market.bucket_symbols(md, rules, asof) if then else None
    known = md.instruments().set_index("symbol")
    lines = []
    for b, (only_mine, only_live) in gaps.items():
        lines.append(f"{b}: newest market caps {newest or 'none'}; newest on or before {asof}: {then or 'none'}")
        members = set(tg.data.buckets.get(b, []))
        for t in only_live:
            n = len(tg.data.series[t]) if t in tg.data.series else 0
            lines.append(f"  live-only {t}: in the backtest universe {'yes' if t in members else 'NO'}; store {_status(known, t)}; {n} stored rows")
        for t in only_mine:
            lines.append(
                f"  backtest-only {t}: in the buckets of the day "
                f"{'yes' if old is not None and t in old.get(b, []) else ('NO' if old is not None else 'n/a (no caps)')}; store {_status(known, t)}"
            )
    return lines


def _status(known: pd.DataFrame, t: str) -> str:
    """The store's word on a stock: unknown, or active / dormant with its last bar."""
    if t not in known.index:
        return "unknown"
    row = known.loc[t]
    return f"{'active' if bool(row.active) else 'dormant'} (last bar {row.last_bar})"


def check_targets(acfg: dict, tg: Backtest, recent: int, spread: int, replay=live_replay, md: MarketData | None = None,
                  rules: dict | None = None) -> dict:
    """replay(acfg, date) -> the app's targets for the date; see live_replay. The app's Gate is a refusal (LIVE_REFUSED, not
    counted); any other error from the replay propagates, so the check fails (exit 1) instead of calling a crash a refusal.
    md, rules: the store and the live cap-bucket rules (backtest.data.live_rules) the explanation of a pick gap reads (no md: no
    explanation)."""
    known = [d for d, a in zip(tg.dates, tg.active, strict=True) if a != "Unknown"]
    rows = []
    for d, kind in sample_dates(known, recent, spread):
        mine = tg.build(d)
        try:
            live = replay(acfg, d)
        except Gate as e:  # data not ready for the app (its own retry rule): say so and move on; anything else stops the check
            rows.append({"date": d, "kind": kind, "source": "replay", "status": "LIVE_REFUSED", "detail": f"Gate: {str(e)[:160]}"})
            continue
        diffs, worst = diff(mine, live, REPLAY_TOL)
        row = {"date": d, "kind": kind, "source": "replay", "status": "DIFF" if diffs else "MATCH", "detail": diffs[:8], "worstRelDiff": worst}
        gaps = pick_gaps(mine, live)
        if gaps and md is not None:
            row["explain"] = explain_gaps(gaps, tg, md, rules, d)
        rows.append(row)
    folder = Path(acfg["paths"]["analyst"]) / "targets"
    for f in sorted(folder.glob("targets_*.json")) if folder.exists() else []:
        d = f.stem.removeprefix("targets_")
        live = read_json(f)
        mine = tg.build(d)
        if mine is None:
            rows.append(
                {"date": d, "kind": "stored", "source": "stored", "status": "NO_BACKTEST_ROW", "detail": "the backtest regime history has no row for this date"}
            )
            continue
        diffs, worst = diff(mine, live, STORED_TOL, numbers_fail=False)
        row = {"date": d, "kind": "stored", "source": "stored", "status": "DIFF" if diffs else "MATCH", "detail": diffs[:8], "worstRelDiff": worst}
        gaps = pick_gaps(mine, live)
        if gaps and md is not None:
            row["explain"] = explain_gaps(gaps, tg, md, rules, d)
        rows.append(row)
    return {"rows": rows}


def check_signals(rcfg: dict, tg: Backtest, cal: Calendar) -> dict:
    folder = Path(rcfg["paths"]["risk"]) / "signals"
    rows = []
    for f in sorted(folder.glob("signals_*.json")) if folder.exists() else []:
        s = read_json(f)
        d, problems = s["asOf"], []
        mine, _ = tg.regimes(d)
        if s["regime"].get("active") != mine["active"]:
            problems.append(f"regime active {s['regime'].get('active')} live vs {mine['active']} backtest")
        if s["regime"].get("raw") != mine["raw"]:
            problems.append(f"regime raw {s['regime'].get('raw')} live vs {mine['raw']} backtest")
        is_rebalance = cal.live_rebalance_date(date.fromisoformat(d)) == date.fromisoformat(d)
        if s["weekly"]["included"] and not is_rebalance:
            problems.append(f"live included weekly targets on {d}, which the rebalance rule does not call a rebalance day")
        ex = iso(cal.execution_date(date.fromisoformat(d)))
        if s["executionDate"] != ex:
            problems.append(f"executionDate {s['executionDate']} live vs {ex} backtest")
        cap = rcfg["exposure"]["regimeCap"].get(s["regime"]["active"], 1.0)
        if s["exposure"]["regimeCap"] != cap:
            problems.append(f"regimeCap {s['exposure']['regimeCap']} live vs {cap} in the strategy's values")
        problems += cap_problems(s)
        rows.append({"date": d, "status": "DIFF" if problems else "MATCH", "detail": problems})
    return {"rows": rows}


def cap_problems(s: dict) -> list[str]:
    """The exposure caps of one stored signal. Schema 2 (the live run under the risk manager): finalCap is the lower of regimeCap
    and the review's invested cap (limits.investedCapPct), which is never above the drawdown cap (ladderCap). Schema 1: finalCap is
    the lower of regimeCap and ladderCap, or regimeCap alone in a file written while the live run had no risk manager (ladderCap
    null)."""
    ex, problems = s["exposure"], []
    if s.get("schemaVersion", 1) >= 2:
        invested, ladder = (s.get("limits") or {}).get("investedCapPct"), ex.get("ladderCap")
        if invested is None or ladder is None:
            return ["a schema-2 signal without limits.investedCapPct or exposure.ladderCap"]
        if invested > ladder + 1e-9:
            problems.append(f"the invested cap {invested} is above the drawdown cap (ladderCap) {ladder}")
        want, what = min(ex["regimeCap"], invested), "the lower of regimeCap and limits.investedCapPct"
    elif ex.get("ladderCap") is None:
        want, what = ex["regimeCap"], "regimeCap (no ladderCap in this file)"
    else:
        want, what = min(ex["regimeCap"], ex["ladderCap"]), "the lower of regimeCap and ladderCap"
    if ex.get("finalCap") is None or abs(ex["finalCap"] - want) > 1e-9:
        problems.append(f"finalCap {ex.get('finalCap')} is not {what}")
    return problems


def summarize(name: str, part: dict) -> list[str]:
    rows, lines = part["rows"], []
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    lines.append(f"{name}: {len(rows)} checked; " + (", ".join(f"{v} {k}" for k, v in sorted(counts.items())) or "nothing to compare"))
    for r in rows:
        if r["status"] != "MATCH":
            tag = f"{r.get('kind', '')}/{r.get('source', '')}".strip("/")
            detail = r["detail"] if isinstance(r["detail"], str) else "; ".join(r["detail"])
            lines.append(f"  {r['date']} {r['status']} ({tag}) {detail}"[:400])
            lines += [f"    {x}" for x in r.get("explain", [])]
    return lines


def live_configs() -> tuple[dict, dict]:
    """(analyst, risk): live_rules' configs on its default values (the values a backtest runs with; the backtest never reads
    RISK_HOME), the risk config's paths.risk live.json's risk folder."""
    risk, analyst = strategy_configs.build(strategy_configs.default_values(LiveRules))
    risk["paths"] = {"risk": live_common.load_config("parity")["paths"]["risk"]}
    return analyst, risk


def inputs(acfg: dict, rcfg: dict) -> dict:
    t, s = Path(acfg["paths"]["analyst"]) / "targets", Path(rcfg["paths"]["risk"]) / "signals"
    return {
        "storedTargets": len(list(t.glob("targets_*.json"))) if t.exists() else 0,
        "storedSignals": len(list(s.glob("signals_*.json"))) if s.exists() else 0,
        "regimeHistory": (Path(acfg["paths"]["analyst"]) / "regime" / "regime_history.csv").exists(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = cli.parser("backtest.parity")
    parser.add_argument("--check", action="store_true", help="list which inputs exist; no comparison")
    parser.add_argument("--targets", action="store_true", help="backtest targets vs the app's replay and vs stored live target files")
    parser.add_argument("--signals", action="store_true", help="stored live signals vs the backtest's regime, rebalance rule and exposure caps")
    parser.add_argument(
        "--app-universe",
        action="store_true",
        help="--targets: replay with the app's own bucket-file date rule (a past date whose bucket file is purged fails the check; "
        "use it with --spread 0)",
    )
    parser.add_argument("--recent", type=int, default=8, help="--targets: newest rebalance dates replayed (the live universe still applies)")
    parser.add_argument("--spread", type=int, default=8, help="--targets: older dates, evenly spaced over the history")
    args = parser.parse_args(argv)
    try:
        cfg = config.load()
        acfg, rcfg = live_configs()
        found = inputs(acfg, rcfg)
        print(
            f"parity: stored live targets {found['storedTargets']}, stored live signals {found['storedSignals']}, regime history file "
            f"{'yes' if found['regimeHistory'] else 'no'}"
        )
        if args.check or not (args.targets or args.signals):
            return cli.OK
        cfg["universe"]["mode"] = "today"  # the app replays with today's cap buckets, which the static universe mirrors
        md = bt_data.open_market()
        data = bt_data.load_pit(md, cfg, None)
        tg = Backtest(data, acfg, md.calendar())  # the live analyst config, no backtest overrides
        report: dict = {"generatedAt": datetime.now(IST).isoformat(timespec="seconds"), "inputs": found}
        lines: list[str] = []
        if args.targets:
            replay = partial(live_replay, md, app_universe=args.app_universe)
            report["targets"] = check_targets(acfg, tg, args.recent, args.spread, replay, md, bt_data.live_rules(cfg["paths"]["appConfig"]))
            lines += summarize("targets", report["targets"])
        if args.signals:
            report["signals"] = check_signals(rcfg, tg, md.calendar())
            lines += summarize("signals", report["signals"])
        out = Path(cfg["paths"]["data"]) / "parity" / "report.json"
        write_text_atomic(out, json.dumps(report, indent=2, default=str))
        print("\n".join(lines))
        bad = sum(1 for part in ("targets", "signals") for r in report.get(part, {}).get("rows", []) if r["status"] in ("DIFF", "NO_BACKTEST_ROW"))
        print(f"parity: wrote {out}; " + ("MISMATCHES FOUND" if bad else "no mismatches (refused replays are listed above, not counted)"))
        return cli.FAILED if bad else cli.OK
    except bt_data.MissingInput as e:
        print(f"parity: {e}", file=sys.stderr)
        return cli.GATE
    except Exception as e:
        print(f"parity: FAILED: {e!r}", file=sys.stderr)
        return cli.FAILED


if __name__ == "__main__":
    sys.exit(main())
