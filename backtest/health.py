"""`python -m backtest health`: the backtest engine's own health, in the health contract (health/core/model.py, schema health/1).

ready: backtest.json and the compare overlays are valid (as --check starts); on Beast, `python -m backtest.run --check` passes too in a
process of its own (the strategy, the account, the store and the Nifty 50 TRI; exit 3, an input missing or busy, is could-not-tell).
The backtest keeps no schedule and no record of its own beyond what a run writes, so it has no fresh or intact check; it never opens
the holdout. works (--dry-run): the Strategy SDK's template, run through the engine's day loop (the risk manager reviewing every
order against the default backtest account, the cost model, the simulated ledger) over a fixed sample of four rising stocks for 110
sessions, must buy the two that rise fastest and end with a NAV on every session. Nothing is written but a temporary STRATEGY_HOME."""

import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

import pandas as pd

REPO = Path(__file__).resolve().parents[1]
CHECK_S = 50  # python -m backtest.run --check: a few seconds; the health layer gives this command 60
CODES = {"ok": 0, "degraded": 0, "unknown": 3, "failed": 1}
ORDER = ("ok", "degraded", "unknown", "failed")
SAMPLE_TICKERS = ("AAA", "BBB", "CCC", "DDD")  # each rises a fifth of a rupee a session more than the one before it
SAMPLE_DAYS = 380  # the template's warm-up (260 sessions) and 110 sessions to run
SAMPLE_START = 270
CAPITAL = 1_000_000.0


def checks(env: Mapping[str, str], ci: bool, dry_run: bool, run_check=None) -> tuple[list[dict], list[str]]:  # noqa: ANN001 - a seam
    """The backtest's checks (no folders of its own to name). run_check is a seam for tests."""
    out = [_config()]
    if not ci:
        out.append(_run_check(run_check or _backtest_check))
    if dry_run:
        out.append(_works())
    return out, []


def _config() -> dict:
    from backtest import config
    from backtest.run import DEFAULT_COMPARE

    try:
        cfg = config.load(sections=())
        config.validate(cfg)
        for overlay in DEFAULT_COMPARE:
            try:
                config.validate(config.apply_overlay(cfg, overlay))
            except ValueError as e:
                raise ValueError(f"{overlay}: {e}") from e
    except Exception as e:  # noqa: BLE001 - whatever stops the config is the check's verdict
        return _check("config", "ready", "failed", f"{type(e).__name__}: {e}")
    return _check("config", "ready", "ok", f"backtest.json and the {len(DEFAULT_COMPARE)} compare overlays are valid")


def _backtest_check() -> tuple[int, str]:
    done = subprocess.run([sys.executable, "-m", "backtest.run", "--check"], capture_output=True, text=True, timeout=CHECK_S,
                          check=False, cwd=REPO)
    return done.returncode, done.stdout + done.stderr


def _run_check(run_check) -> dict:  # noqa: ANN001 - () -> (exit code, what it said)
    try:
        code, said = run_check()
    except Exception as e:  # noqa: BLE001 - a check that crashes or hangs is the check's verdict
        return _check("run check", "ready", "failed", f"{type(e).__name__}: {e}")
    lines = [line.strip() for line in said.splitlines() if line.strip()]
    if code == 0:
        return _check("run check", "ready", "ok", "python -m backtest.run --check passed" + (f": {lines[-1]}" if len(lines) > 1 else ""))
    level = "unknown" if code == 3 else "failed"  # 3: an input missing or the store busy (backtest.errors.GATE)
    return _check("run check", "ready", level, f"python -m backtest.run --check exited {code}: {lines[-1] if lines else 'no message'}")


def sample() -> tuple[dict[str, pd.DataFrame], pd.DataFrame, list[str]]:
    """The fixed sample: four stocks rising a fifth of a rupee a session apart and the index rising five points a session, on
    SAMPLE_DAYS weekdays from 2025-01-01."""
    days = [d.date().isoformat() for d in pd.bdate_range("2025-01-01", periods=SAMPLE_DAYS)]

    def frame(ticker: str, closes: list[float]) -> pd.DataFrame:
        c = pd.Series(closes).round(2)
        return pd.DataFrame({"Ticker": ticker, "Date": days, "Open": c, "High": c * 1.01, "Low": c * 0.99, "Close": c, "AdjClose": c,
                             "Volume": 10_000_000})

    series = {t: frame(t, [100 + (i + 1) * 0.2 * n for n in range(SAMPLE_DAYS)]) for i, t in enumerate(SAMPLE_TICKERS)}
    return series, frame("^NSEI", [10_000 + 5 * n for n in range(SAMPLE_DAYS)]), days


def _works() -> dict:
    try:
        result = _sample_run()
    except Exception as e:  # noqa: BLE001 - any failure of the dry run is the check's verdict
        return _check("sample run", "works", "failed", f"{type(e).__name__}: {e}")
    buys = sorted(set(result.fills.loc[result.fills.side == "BUY", "ticker"]))
    navs = len(result.nav)
    ok = buys == ["CCC", "DDD"] and navs > 0 and not result.nav.nav.isna().any()
    return _check("sample run", "works", "ok" if ok else "failed",
                  f"the template over the sample, {navs} sessions: bought {', '.join(buys) or 'nothing'} (expected CCC, DDD)",
                  {"sessions": navs, "fills": len(result.fills)})


def _sample_run():  # noqa: ANN202 - backtest.engine.loop.Result
    from backtest import config, surv_proxy
    from backtest.engine import clock, loop, risk_facts
    from backtest.engine.broker import Broker
    from backtest.engine.execution import Models
    from backtest.engine.feed import Feed
    from backtest.engine.sdk_strategy import SdkStrategy
    from backtest.files import write_text_atomic
    from backtest.pit import PitData
    from marketdata.core.calendar import Calendar
    from portfolio.sim import SimLedger
    from strategy_sdk import api as sdk

    cfg = config.load(sections=())
    series, index, days = sample()
    groups = config.bucket_names(cfg)
    data = PitData(series, index, {g: list(SAMPLE_TICKERS) if n == 0 else [] for n, g in enumerate(groups)})
    costs = config.base_costs()
    account, _ = config.load_account(cfg)
    cal = Calendar({})  # every weekday trades: the sample's days
    with tempfile.TemporaryDirectory() as tmp:
        home = Path(tmp)
        _, _, _, text = sdk.dry_run_world("health_sample")
        (home / "health_sample").mkdir()
        write_text_atomic(home / "health_sample" / "strategy.py", text)
        loaded = sdk.load("health_sample", home, {"lookback_days": 63, "top_n": 2})
        feed = Feed(data)
        sessions = clock.sessions(cal, feed, days[SAMPLE_START], None)
        return loop.run(feed, SdkStrategy(sdk.backtest_runner(loaded.strategy), costs),
                        Broker(config.carry_over_days(cfg), Models(costs), account.liquidity_adv_days), SimLedger(CAPITAL, paise=False),
                        sessions, None, surv_proxy.no_surveillance, cal, account=account, charges=risk_facts.Charges(costs))


def _check(name: str, tier: str, status: str, detail: str, data: dict | None = None) -> dict:
    return {"name": name, "tier": tier, "status": status, "detail": " ".join(str(detail).split())[:300], "data": data or {}}


def report(env: Mapping[str, str], ci: bool, dry_run: bool, **seams) -> dict:
    """The whole report."""
    found, paths = checks(env, ci, dry_run, **seams)
    return {"schema": "health/1", "layer": "backtest", "mode": "ci" if ci else "beast", "checks": found, "paths": paths}


def exit_code(doc: dict) -> int:
    """The repo's exit code for the report's worst check: ok and degraded 0, failed 1, could not tell 3."""
    return CODES[max((c["status"] for c in doc["checks"]), key=ORDER.index)]


def lines(doc: dict) -> list[str]:
    """The report for people: one line per check."""
    return [f"backtest health: {c['status']} {c['tier']} {c['name']}: {c['detail']}" for c in doc["checks"]]


def main(argv: list[str] | None = None) -> int:
    """python -m backtest health [--json] [--ci] [--dry-run]."""
    import json
    import os

    from backtest import errors

    p = errors.parser("python -m backtest", description="The backtest engine's health (its runs are python -m backtest.run).")
    sub = p.add_subparsers(dest="command", required=True)
    h = sub.add_parser("health", help="its health in the health contract (schema health/1)")
    h.add_argument("--json", action="store_true", help="print the report as JSON (what python -m health reads)")
    h.add_argument("--ci", action="store_true", help="only what CI can check: the config, no store or strategies")
    h.add_argument("--dry-run", action="store_true", help="also run the template over the fixed sample")
    try:
        args = p.parse_args(argv)
    except SystemExit as done:  # --help exits 0, a usage error 1 (backtest.errors.parser)
        return done.code if isinstance(done.code, int) else errors.FAILED
    doc = report(os.environ, args.ci, args.dry_run)
    print(json.dumps(doc, indent=2) if args.json else "\n".join(lines(doc)))
    return exit_code(doc)
