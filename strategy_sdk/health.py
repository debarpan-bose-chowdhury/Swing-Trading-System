"""`python -m strategy_sdk health`: the SDK's own health, in the health contract (health/core/model.py, schema health/1).

ready: STRATEGY_HOME is set, outside the repository and OneDrive, and every strategy folder in it loads (none: degraded); in ci mode
there is no home, so only the SDK's own template is loaded. works (--dry-run): the template `new` writes, loaded in a temporary
home and run for one session on a fixed synthetic market (three rising stocks, a weekday calendar), must rebalance and buy. The SDK
runs on no schedule and keeps no record of its own (the Engine writes the strategies' memory), so it has no fresh or intact check."""

import tempfile
from collections.abc import Mapping
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from strategy_sdk import api
from strategy_sdk.core.context import SessionContext
from strategy_sdk.files import write_text_atomic
from strategy_sdk.template import TEMPLATE

CODES = {"ok": 0, "degraded": 0, "unknown": 3, "failed": 1}
ORDER = ("ok", "degraded", "unknown", "failed")
SAMPLE_DAY = "2026-01-09"  # a Friday: the template's weekly rebalance day on the sample calendar
TICKERS = ("AAA", "BBB", "CCC")


def checks(env: Mapping[str, str], ci: bool, dry_run: bool) -> tuple[list[dict], list[str]]:
    """The SDK's checks and the folders it names for the machine check."""
    out, paths = [], []
    if ci:
        out.append(_template_loads())
    else:
        try:
            home = api.home(env)
        except api.HomeRefused as e:
            out.append(_check("strategy home", "ready", "failed", str(e)))
        else:
            paths.append(str(home))
            out.append(_check("strategy home", "ready", "ok", f"STRATEGY_HOME is {home}"))
            out.append(_strategies(home))
    if dry_run:
        out.append(_works())
    return out, paths


def _strategies(home: Path) -> dict:
    found = api.discover(home)
    broken = [f for f in found if f.problem]
    if broken:
        return _check("strategies load", "ready", "failed", f"{len(broken)} of {len(found)} do not load: {broken[0].name}: {broken[0].problem}",
                      {"strategies": len(found), "broken": len(broken)})
    if not found:
        return _check("strategies load", "ready", "degraded", f"no strategy folder in {home}", {"strategies": 0})
    return _check("strategies load", "ready", "ok", ", ".join(f"{f.name} {f.version}" for f in found), {"strategies": len(found)})


def _template_loads() -> dict:
    try:
        with tempfile.TemporaryDirectory() as tmp:
            loaded = _write_template(Path(tmp))
    except Exception as e:  # noqa: BLE001 - any failure is the check's verdict, not a crash of the health command
        return _check("template loads", "ready", "failed", f"{type(e).__name__}: {e}")
    return _check("template loads", "ready", "ok", f"{loaded.name} {loaded.version} loads with its ten sections")


def _write_template(home: Path):  # noqa: ANN202 - strategy_sdk.loader.Loaded
    (home / "health_sample").mkdir()
    write_text_atomic(home / "health_sample" / "strategy.py", TEMPLATE.format(name="health_sample", class_name="HealthSample"))
    return api.load("health_sample", home, {"lookback_days": 63, "top_n": 2})


def _works() -> dict:
    try:
        with tempfile.TemporaryDirectory() as tmp:
            loaded = _write_template(Path(tmp))
            ctx = SessionContext(SAMPLE_DAY, WeekdayCalendar(), SampleMarket(), "health", (), 100_000.0, 100_000.0, mode="backtest")
            decision = api.run_session(loaded.strategy, ctx, None)
    except Exception as e:  # noqa: BLE001 - any failure of the dry run is the check's verdict
        return _check("sample session", "works", "failed", f"{type(e).__name__}: {e}")
    buys = sorted(o.ticker for o in decision.orders if o.side == "BUY")
    ok = decision.plan.rebalance and len(buys) == 2
    return _check("sample session", "works", "ok" if ok else "failed",
                  f"template on {SAMPLE_DAY}: rebalance {decision.plan.rebalance}, buys {', '.join(buys) or 'none'} (expected 2)", {"buys": len(buys)})


class WeekdayCalendar:
    """The sample's calendar: every Monday to Friday trades (the SDK keeps no calendar rule; this one only serves the dry run)."""

    def is_trading_day(self, day: date | str) -> bool:
        return _day(day).weekday() < 5

    def sessions_between(self, after: str | None, through: str) -> list[str]:
        start = _day(after) + timedelta(days=1) if after else date(1990, 1, 1)
        return [d.date().isoformat() for d in pd.bdate_range(start, through)]

    def live_rebalance_date(self, today: date) -> date | None:
        return today + timedelta(days=4 - today.weekday())

    def scheduled(self, day: date | str, schedule: str) -> bool:
        return _day(day).weekday() == 4 if schedule == "weekly" else _day(day).day <= 7 and _day(day).weekday() == 4

    def execution_date(self, rebalance: date) -> date:
        return (pd.Timestamp(rebalance) + pd.offsets.BDay(1)).date()


class SampleMarket:
    """Three stocks rising a rupee a session from 2025-01-01, one index at 1, one universe group holding all three."""

    def __init__(self) -> None:
        days = [d.date().isoformat() for d in pd.bdate_range("2025-01-01", "2026-03-31")]
        close = pd.DataFrame({t: [100.0 + i + n for n in range(len(days))] for i, t in enumerate(TICKERS)}, index=days)
        self.panels = {"close": close, "adj_close": close, "open": close, "high": close + 1, "low": close - 1, "volume": close * 0 + 1e6}
        self.index = pd.Series(1.0, index=days)

    def panel(self, field_name: str, tickers, start: str | None, end: str) -> pd.DataFrame:  # noqa: ANN001 - Sequence[str] | None
        f = self.panels[field_name] if tickers is None else self.panels[field_name].reindex(columns=list(tickers))
        return f[(f.index <= end) & ((f.index >= start) if start else True)]

    def bars(self, ticker: str, start: str | None, end: str) -> pd.DataFrame:
        f = pd.DataFrame({k: v[ticker] for k, v in self.panels.items()})
        return f[(f.index <= end) & ((f.index >= start) if start else True)]

    def index_closes(self, name: str, start: str | None, end: str) -> pd.Series:
        s = self.index
        return s[(s.index <= end) & ((s.index >= start) if start else True)]

    def universe(self, kind: str, rules: Mapping, day: str) -> Mapping[str, list[str]]:
        return {"All": list(TICKERS)}

    def symbols(self) -> set[str]:
        return set(TICKERS)

    def first_day(self) -> str | None:
        return self.index.index[0]


def _day(value: date | str) -> date:
    return value if isinstance(value, date) else date.fromisoformat(value)


def _check(name: str, tier: str, status: str, detail: str, data: dict | None = None) -> dict:
    return {"name": name, "tier": tier, "status": status, "detail": detail.replace("\n", " ")[:300], "data": data or {}}


def report(env: Mapping[str, str], ci: bool, dry_run: bool) -> dict:
    """The whole report."""
    found, paths = checks(env, ci, dry_run)
    return {"schema": "health/1", "layer": "strategy_sdk", "mode": "ci" if ci else "beast", "checks": found, "paths": paths}


def exit_code(doc: dict) -> int:
    """The repo's exit code for the report's worst check: ok and degraded 0, failed 1, could not tell 3."""
    return CODES[max((c["status"] for c in doc["checks"]), key=ORDER.index)]


def lines(doc: dict) -> list[str]:
    """The report for people: one line per check."""
    return [f"strategy_sdk health: {c['status']} {c['tier']} {c['name']}: {c['detail']}" for c in doc["checks"]]
