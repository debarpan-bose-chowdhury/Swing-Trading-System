"""`python -m app health`: the Engine's own health, in the health contract (health/core/model.py, schema health/1).

ready: ENGINE_HOME is allowed; every stage's --check passes (config and imports, no network, lock, log or writes); on Windows the
Engine's three tasks are installed. fresh: each stage's last run in risk_status.json (its own record) ended ok (partial is degraded,
failed is failed) and covers the newest trading day whose window in the Engine's own scheduled task has closed. intact: the newest
finished_<asOf>.json still names the live signal file's SHA-256 (the file Deba trades from has not changed since the run wrote it). In
ci mode there is no home: ready is every stage's config (with a temporary ENGINE_HOME) and imports. works (--dry-run): the Strategy
SDK's template, run for one session in the Engine's own strategy process (its allowlisted environment, memory cap and capped pipe) on
the SDK's fixed dry-run world, must come back with two buys. Nothing is written but a temporary STRATEGY_HOME."""

import hashlib
import json
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from app import api

IST = timezone(timedelta(hours=5, minutes=30))
LOOK_BACK_DAYS = 30
STAGE_CHECK_S = 50  # python -m app check: a few seconds; the health layer gives this command 60
MODULES = ("app.services.run", "app.services.surveillance", "app.report.evaluate")
REPO = Path(__file__).resolve().parents[1]
STAGES = ("surveillance", "run", "evaluate")
CODES = {"ok": 0, "degraded": 0, "unknown": 3, "failed": 1}
ORDER = ("ok", "degraded", "unknown", "failed")


def checks(env: Mapping[str, str], ci: bool, dry_run: bool, now: datetime, windows: bool | None = None,
           trading_day: Callable[[str], bool] | None = None, stage_check: Callable[[], tuple[int, str]] | None = None) -> tuple[list[dict], list[str]]:
    """The Engine's checks and the folders it names. windows, trading_day and stage_check are seams for tests."""
    out, paths = [], []
    if not ci:
        try:
            home = api.home(env)
        except ValueError as e:
            out.append(_check("engine home", "ready", "failed", str(e)))
            home = None
        else:
            paths.append(str(home))
            out.append(_check("engine home", "ready", "ok", f"ENGINE_HOME is {home}"))
    out.append(_stages(ci, stage_check))
    if not ci:
        out += _tasks(windows)
        if home is not None:
            out += _fresh(env, now, trading_day)
            out.append(_signals(home))
    if dry_run:
        out.append(_works())
    return out, paths


def _stages(ci: bool, stage_check: Callable[[], tuple[int, str]] | None) -> dict:
    if ci:
        return _config()
    try:
        code, said = (stage_check or _every_stage_check)()
    except Exception as e:  # noqa: BLE001 - a check that crashes or hangs is the check's verdict
        return _check("stage checks", "ready", "failed", f"{type(e).__name__}: {e}")
    if code == 0:
        return _check("stage checks", "ready", "ok", f"{', '.join(STAGES)}: --check passed")
    lines = [line for line in said.splitlines() if line.strip()]
    return _check("stage checks", "ready", "failed", f"python -m app check exited {code}: {lines[-1] if lines else 'no message'}")


def _every_stage_check() -> tuple[int, str]:
    """python -m app check in a process of its own (the run's --check starts one anyway): its exit code and what it said."""
    done = subprocess.run([sys.executable, "-m", "app", "check"], capture_output=True, text=True, timeout=STAGE_CHECK_S, check=False,
                          cwd=REPO)
    return done.returncode, done.stdout + done.stderr


def _config() -> dict:
    """CI has no home: every stage's config loads and is valid (with a temporary ENGINE_HOME) and every stage imports."""
    import importlib

    from app.services.common import load_config

    try:
        with tempfile.TemporaryDirectory() as tmp:
            for stage in STAGES:
                load_config(stage, {"ENGINE_HOME": tmp})
        for module in MODULES:
            importlib.import_module(module)
    except Exception as e:  # noqa: BLE001 - whatever stops a stage's config or import is the check's verdict
        return _check("config", "ready", "failed", f"{type(e).__name__}: {e}")
    return _check("config", "ready", "ok", f"engine.json and live.json are valid for {', '.join(STAGES)}; every stage imports")


def _tasks(windows: bool | None) -> list[dict]:
    from app.adapters import schedule

    if not (schedule.windows() if windows is None else windows):
        return []  # Task Scheduler is Windows' own
    missing = [t.name for t in schedule.TASKS if schedule.run_schtasks(["schtasks", "/Query", "/TN", t.name]).returncode != 0]
    if missing:
        return [_check("scheduled tasks", "ready", "degraded", f"not installed: {', '.join(missing)}: run python -m app schedule --install")]
    return [_check("scheduled tasks", "ready", "ok", f"installed: {', '.join(t.name for t in schedule.TASKS)}")]


def _fresh(env: Mapping[str, str], now: datetime, trading_day: Callable[[str], bool] | None) -> list[dict]:
    try:
        data = api.status(env)
    except ValueError as e:
        return [_check("last runs", "fresh", "failed", str(e))]
    try:
        is_trading = trading_day or _store_calendar()
        expected = {stage: _expected_day(stage, now.astimezone(IST), is_trading) for stage in STAGES}
    except Exception as e:  # noqa: BLE001 - no calendar (no store, its update holding it): could not tell
        return [_check("last runs", "fresh", "unknown", f"the market data calendar did not read: {type(e).__name__}: {e}")]
    return [_stage_fresh(stage, data.get(stage), expected[stage]) for stage in STAGES]


def _stage_fresh(stage: str, block: Mapping | None, expected: str | None) -> dict:
    name = f"last {stage}"
    if expected is None:
        return _check(name, "fresh", "ok", f"no {stage} window has closed in the last {LOOK_BACK_DAYS} days")
    if not block:
        return _check(name, "fresh", "failed", f"no {stage} has finished yet (expected one for {expected})", {"expected": expected})
    day = str(block.get("asOf") or block.get("runDate") or "")
    status = block.get("status")
    data = {"day": day, "status": status, "expected": expected}
    if day < expected:
        return _check(name, "fresh", "failed", f"the newest {stage} is for {day or 'no day'} ({status}); expected {expected}", data)
    level = {"ok": "ok", "partial": "degraded"}.get(status, "failed")
    return _check(name, "fresh", level, f"{stage} for {day}: {status}", data)


def _expected_day(stage: str, now: datetime, is_trading: Callable[[str], bool]) -> str | None:
    """The newest trading day whose window for stage has closed, by the Engine's own scheduled task (app.adapters.schedule.TASKS):
    a day's window opens at its trigger on that weekday and closes when the trigger's repeat ends (the run's: 08:00 the next morning,
    Monday 08:00 for a Friday). None when no window closed in the last LOOK_BACK_DAYS days."""
    today = now.date()
    for back in range(LOOK_BACK_DAYS):
        day = today - timedelta(days=back)
        closes = _window_closes(stage, day)
        if closes is not None and closes <= now.replace(tzinfo=None) and is_trading(day.isoformat()):
            return day.isoformat()
    return None


def _window_closes(stage: str, day: date) -> datetime | None:
    from app.adapters import schedule

    task = next(t for t in schedule.TASKS if t.stage == stage)
    for trigger in task.triggers:
        if day.strftime("%A") in trigger.days:
            hh, mm = map(int, trigger.at.split(":"))
            return datetime.combine(day, time(hh, mm)) + _duration(trigger.duration)
    return None


def _duration(text: str) -> timedelta:
    """PT10H15M, PT2H: the ISO 8601 durations the Engine's triggers use."""
    found = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?", text)
    if not found:
        raise ValueError(f"not a duration of hours and minutes: {text}")
    return timedelta(hours=int(found[1] or 0), minutes=int(found[2] or 0))


def _store_calendar() -> Callable[[str], bool]:
    from app.adapters import market

    cal = market.calendar(market.open_market())
    return lambda day: bool(cal.is_trading_day(day))


def _signals(home: Path) -> dict:
    folder = home / "signals"
    done = sorted(folder.glob("finished_????-??-??.json"))
    if not done:
        return _check("live signal file", "intact", "degraded", f"no finished day in {folder} yet")
    try:
        mark = json.loads(done[-1].read_text(encoding="utf-8"))
        live = folder / f"signals_{mark['asOf']}.json"
        sha = hashlib.sha256(live.read_bytes()).hexdigest()
    except (OSError, ValueError, KeyError, TypeError) as e:
        return _check("live signal file", "intact", "failed", f"{done[-1].name}: {type(e).__name__}: {e}")
    if sha != mark.get("liveSha256"):
        return _check("live signal file", "intact", "failed", f"{live.name} changed after the run wrote it: its SHA-256 is not the one {done[-1].name} names")
    return _check("live signal file", "intact", "ok", f"{live.name} is the file the run of {mark['asOf']} wrote", {"asOf": mark["asOf"]})


def _works() -> dict:
    from app.adapters.session import Day, StrategyProcess
    from strategy_sdk import api as sdk

    try:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            day, calendar, market, text = sdk.dry_run_world("health_sample")
            (home / "health_sample").mkdir()
            _write(home / "health_sample" / "strategy.py", text)
            fingerprint = sdk.fingerprint("health_sample", home)
            settings = {"strategy": "health_sample", "params": {"lookback_days": 63, "top_n": 2}}
            process = StrategyProcess("health_sample", home, settings, "the health dry run", fingerprint)
            decision, _ = process.session(Day("health", "paper", day, calendar, (), 100_000.0, 100_000.0, None, None,
                                              sdk.Saved()), market, 120.0)
    except Exception as e:  # noqa: BLE001 - any failure of the dry run is the check's verdict
        return _check("sample session", "works", "failed", f"{type(e).__name__}: {e}")
    buys = sorted(o.ticker for o in decision.orders if o.side == "BUY")
    return _check("sample session", "works", "ok" if len(buys) == 2 else "failed",
                  f"the template in the Engine's strategy process on {day}: buys {', '.join(buys) or 'none'} (expected 2)", {"buys": len(buys)})


def _write(path: Path, text: str) -> None:
    from app.fileio import write_text_atomic

    write_text_atomic(path, text)


def _check(name: str, tier: str, status: str, detail: str, data: dict | None = None) -> dict:
    return {"name": name, "tier": tier, "status": status, "detail": " ".join(str(detail).split())[:300], "data": data or {}}


def report(env: Mapping[str, str], ci: bool, dry_run: bool, now: datetime | None = None, **seams) -> dict:
    """The whole report."""
    found, paths = checks(env, ci, dry_run, now or datetime.now(IST), **seams)
    return {"schema": "health/1", "layer": "engine", "mode": "ci" if ci else "beast", "checks": found, "paths": paths}


def exit_code(doc: dict) -> int:
    """The repo's exit code for the report's worst check: ok and degraded 0, failed 1, could not tell 3."""
    return CODES[max((c["status"] for c in doc["checks"]), key=ORDER.index)]


def lines(doc: dict) -> list[str]:
    """The report for people: one line per check."""
    return [f"engine health: {c['status']} {c['tier']} {c['name']}: {c['detail']}" for c in doc["checks"]]
