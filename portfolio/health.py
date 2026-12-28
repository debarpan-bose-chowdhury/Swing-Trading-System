"""`python -m portfolio health`: the portfolio record's own health, in the health contract (health/core/model.py, schema health/1).

ready: the config, the home, the seed and cash-flow files and the cost model read (check_inputs; unset broker secrets are degraded,
since every sync fails until they are set); on Windows the "Portfolio Sync" task is installed. fresh: the newest ok or partial sync
covers the newest trading day whose sync window has closed (23:59 IST), from the record's own runs and the market data calendar;
today's sync not done yet while its retries run is degraded. intact: the record's hash chain and snapshots verify. In ci mode there
is no home or record: ready is the config and cost model only. works (--dry-run): the fixed sample's buy and sell booked on a
fresh in-memory ledger (portfolio.sim) must leave the expected cash and nothing held; nothing is written."""

import json
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from pathlib import Path

from portfolio import config

IST = timezone(timedelta(hours=5, minutes=30))
SAMPLE = Path(__file__).with_name("sample") / "health.json"
WINDOW_CLOSES = "23:59"  # the sync's last retry is 23:58 (portfolio.services.schedule.LAST_CALL)
CODES = {"ok": 0, "degraded": 0, "unknown": 3, "failed": 1}
ORDER = ("ok", "degraded", "unknown", "failed")


def checks(env: Mapping[str, str], ci: bool, dry_run: bool, now: datetime, windows: bool | None = None,
           trading_day: Callable[[str], bool] | None = None) -> tuple[list[dict], list[str]]:
    """The portfolio's checks and the folders it names. windows and trading_day are seams for tests (default: this machine and the
    market data store's calendar)."""
    out, paths = [], []
    if ci:
        out.append(_config_only(env))
    else:
        ready, cfg = _inputs(env, now)
        out.append(ready)
        if cfg is not None:
            paths.append(cfg["home"])
            out += _record(Path(cfg["home"]), now, trading_day, cfg["syncAfter"])
        out += _task(windows)
    if dry_run:
        out.append(_works())
    return out, paths


def _config_only(env: Mapping[str, str]) -> dict:
    from portfolio.api import charges

    try:
        cfg = config.load_config(env=env)
        charges(cfg).total("BUY", 1.0)
    except (ValueError, OSError) as e:
        return _check("config", "ready", "failed", str(e))
    return _check("config", "ready", "ok", "the config and the cost model read")


def _inputs(env: Mapping[str, str], now: datetime) -> tuple[dict, dict | None]:
    from portfolio.api import check_inputs

    try:
        notes = check_inputs(now.astimezone(IST).date().isoformat(), env)
        cfg = config.load_config(env=env)
    except (ValueError, OSError) as e:
        return _check("inputs", "ready", "failed", str(e)), None
    if notes:
        return _check("inputs", "ready", "degraded", notes[0]), cfg
    return _check("inputs", "ready", "ok", f"config, home {cfg['home']}, seed, cash flows and cost model read; broker secrets set"), cfg


def _record(home: Path, now: datetime, trading_day: Callable[[str], bool] | None, sync_after: str) -> list[dict]:
    from portfolio.api import exists, open_portfolio

    if not exists(home):
        return [_check("record", "intact", "failed", f"no portfolio record in {home}: run python -m portfolio sync")]
    try:
        with open_portfolio("live", home, readonly=True) as p:
            verified = p.store.verify()
            last_good, last = p.last_good_sync_day(), p.last_sync()
    except Exception as e:  # noqa: BLE001 - a record that cannot be opened (locked, damaged) is could not tell
        return [_check("record", "intact", "unknown", f"portfolio.sqlite not read: {type(e).__name__}: {e}")]
    intact = _check("record verifies", "intact", "ok" if verified.ok else "failed", str(verified),
                    {"events": verified.events, "snapshots": verified.snapshots})
    return [intact, _fresh(last_good, last, now, trading_day, sync_after)]


def _fresh(last_good: str | None, last: object, now: datetime, trading_day: Callable[[str], bool] | None, sync_after: str) -> dict:
    try:
        is_trading = trading_day or _store_calendar()
        expected, today_open = _expected_day(now.astimezone(IST), is_trading, sync_after)
    except Exception as e:  # noqa: BLE001 - no calendar (no store, its update holding it): could not tell
        return _check("last sync", "fresh", "unknown", f"the market data calendar did not read: {type(e).__name__}: {e}")
    data = {"lastGoodSync": last_good, "expected": expected}
    failed_last = f"; the newest run ({last.summary.get('day')}) {last.status}" if last is not None and last.status == "failed" else ""
    if last_good is None or last_good < expected:
        return _check("last sync", "fresh", "failed", f"no good sync for {expected}: the newest is {last_good or 'none'}{failed_last}", data)
    if today_open and last_good < now.astimezone(IST).date().isoformat():
        return _check("last sync", "fresh", "degraded", f"today's sync is not done yet (retries until 23:58); the newest good one is {last_good}", data)
    return _check("last sync", "fresh", "ok", f"the newest good sync is {last_good}", data)


def _expected_day(now: datetime, is_trading: Callable[[str], bool], sync_after: str) -> tuple[str, bool]:
    """The newest trading day whose sync window has closed, and whether today's window is open now (a trading day after syncAfter)."""
    today, closed = now.date(), now.strftime("%H:%M") >= WINDOW_CLOSES
    today_open = is_trading(today.isoformat()) and sync_after <= now.strftime("%H:%M") < WINDOW_CLOSES
    day = today if closed else today - timedelta(days=1)
    for _ in range(30):
        if is_trading(day.isoformat()):
            return day.isoformat(), today_open
        day -= timedelta(days=1)
    raise ValueError(f"no trading day in the 30 days before {today}")


def _store_calendar() -> Callable[[str], bool]:
    from portfolio.adapters.marketdata import StoreActions, open_market, reading

    with reading():
        md = open_market()
    market = StoreActions(md)
    return lambda day: bool(market.is_trading_day(day))


def _task(windows: bool | None) -> list[dict]:
    from portfolio.services import schedule

    if not (schedule.windows() if windows is None else windows):
        return []  # Task Scheduler is Windows' own: off Windows there is no task to look for
    done = schedule.run_schtasks(["schtasks", "/Query", "/TN", schedule.TASK_NAME])
    if done.returncode == 0:
        return [_check("scheduled task", "ready", "ok", f"the {schedule.TASK_NAME} task is installed")]
    return [_check("scheduled task", "ready", "degraded", f"the {schedule.TASK_NAME} task is not installed: run python -m portfolio schedule --install")]


def _works() -> dict:
    from portfolio.sim import SimLedger

    try:
        doc = json.loads(SAMPLE.read_text(encoding="utf-8"))
        ledger = SimLedger(doc["startCashInr"], True)
        for fill in doc["fills"]:
            ledger.apply(fill, "health sample")
            ledger.close_session()
        got = {"cashInr": ledger.cash, "held": {t: ledger.held(t) for t in doc["expect"]["held"]}, "sellOpened": ledger.fills[-1]["book_entry_date"]}
    except Exception as e:  # noqa: BLE001 - any failure of the dry run is the check's verdict
        return _check("sample fills", "works", "failed", f"{SAMPLE.name}: {type(e).__name__}: {e}")
    ok = got == doc["expect"]
    return _check("sample fills", "works", "ok" if ok else "failed",
                  f"a buy and a sell leave cash Rs {got['cashInr']:,.2f}" + ("" if ok else f", expected {doc['expect']}"), {"cashInr": got["cashInr"]})


def _check(name: str, tier: str, status: str, detail: str, data: dict | None = None) -> dict:
    return {"name": name, "tier": tier, "status": status, "detail": " ".join(str(detail).split())[:300], "data": data or {}}


def report(env: Mapping[str, str], ci: bool, dry_run: bool, now: datetime | None = None, **seams) -> dict:
    """The whole report."""
    found, paths = checks(env, ci, dry_run, now or datetime.now(IST), **seams)
    return {"schema": "health/1", "layer": "portfolio", "mode": "ci" if ci else "beast", "checks": found, "paths": paths}


def exit_code(doc: dict) -> int:
    """The repo's exit code for the report's worst check: ok and degraded 0, failed 1, could not tell 3."""
    return CODES[max((c["status"] for c in doc["checks"]), key=ORDER.index)]


def lines(doc: dict) -> list[str]:
    """The report for people: one line per check."""
    return [f"portfolio health: {c['status']} {c['tier']} {c['name']}: {c['detail']}" for c in doc["checks"]]


