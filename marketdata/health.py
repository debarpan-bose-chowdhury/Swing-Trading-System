"""`python -m marketdata health`: the market data store's own health, in the health contract (health/core/model.py, schema health/1).

ready: the config read, the home allowed, the SmartAPI credentials named (unset is degraded: the backup source cannot log in), and
on Windows the "MarketData Update" task installed. fresh: the store's own verdict (read.report.verdict, the one `check` and `status`
use) from its last run and the calendar: ok; behind (degraded, or ok while only today's session waits for the evening update,
whose catch-up runs until 23:30); no store, a failed last run or a stored owner entry that can't be right (failed); the update
holding the store (could not tell). In ci mode there is no home: ready is the config only. works (--dry-run): a fresh DuckDB store
in a temporary folder takes the fixed sample (two stocks, ten sessions, one split) through the store's own migrations and writer,
and reads it back. Nothing is written to the real store, and no source is called."""

import tempfile
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta
from pathlib import Path

from marketdata import config
from marketdata.credentials import CREDENTIALS, unset
from marketdata.errors import FAILED, GATE, OK, Busy

CATCH_UP_UNTIL = "23:30"  # the update's last half-hourly catch-up (marketdata.services.schedule)
CODES = {"ok": 0, "degraded": 0, "unknown": 3, "failed": 1}
ORDER = ("ok", "degraded", "unknown", "failed")


def checks(cfg: dict | None, env: Mapping[str, str], ci: bool, dry_run: bool, now: datetime, windows: bool | None = None) -> tuple[list[dict], list[str]]:
    """The store's checks and the folders it names; cfg is None when the config did not read (the check says why)."""
    out, paths = [], []
    if cfg is None:
        out.append(_check("config", "ready", "failed", "the config did not read (see the line above)"))
    elif ci:
        out.append(_check("config", "ready", "ok", f"the config read: sources {', '.join(sorted(cfg['sources']))}"))
    else:
        home = config.home(cfg, env)
        paths.append(str(home))
        missing = [n for n in CREDENTIALS if unset(env.get(n))]
        out.append(_check("credentials", "ready", "degraded" if missing else "ok",
                          f"SmartAPI credentials not set: {', '.join(missing)}" if missing else "SmartAPI credentials set"))
        out.append(_fresh(cfg, env, now))
        out += _task(windows)
    if dry_run:
        out.append(_works())
    return out, paths


def _fresh(cfg: dict, env: Mapping[str, str], now: datetime) -> dict:
    from marketdata.read.report import health, verdict

    try:
        found = health(cfg, env, now)
    except Busy as e:
        return _check("store fresh", "fresh", "unknown", f"the update holds the store: {e}")
    except Exception as e:  # noqa: BLE001 - the home refused, a store a migration has not reached yet, a damaged file: the report says so
        return _check("store fresh", "fresh", "failed", str(e))
    code, said = verdict(found)
    st, line = found.status, "; ".join(said)
    if st is None:
        return _check("store fresh", "fresh", "failed", line)
    data = {"newestStored": st.newest_stored.get("bars"), "newestFinal": st.newest_final, "lastRun": st.last_run.get("status")}
    if code == OK:
        return _check("store fresh", "fresh", "ok", line, data)
    if code == FAILED:
        return _check("store fresh", "fresh", "failed", line, data)
    today = now.date().isoformat()
    if code == GATE and st.stale == [today] and not st.history and st.last_run.get("status") != "behind" and now.strftime("%H:%M") < CATCH_UP_UNTIL:
        return _check("store fresh", "fresh", "ok", f"today's session {today} waits for the evening update (catch-up until {CATCH_UP_UNTIL})", data)
    return _check("store fresh", "fresh", "degraded", line, data)


def _task(windows: bool | None) -> list[dict]:
    from marketdata.services import schedule

    if not (schedule.windows() if windows is None else windows):
        return []  # Task Scheduler is Windows' own
    done = schedule.run_schtasks(["schtasks", "/Query", "/TN", schedule.TASK_NAME])
    if done.returncode == 0:
        return [_check("scheduled task", "ready", "ok", f"the {schedule.TASK_NAME} task is installed")]
    return [_check("scheduled task", "ready", "degraded", f"the {schedule.TASK_NAME} task is not installed: run python -m marketdata schedule --install")]


def _works(open_store: Callable | None = None) -> dict:
    try:
        with tempfile.TemporaryDirectory() as tmp:
            got = _sample_round_trip(Path(tmp), open_store)
    except Exception as e:  # noqa: BLE001 - any failure of the dry run is the check's verdict
        return _check("sample store", "works", "failed", f"{type(e).__name__}: {' '.join(str(e).split())}")
    want = {"last": SAMPLE_DAYS[-1], "rows": 20, "splits": 1}
    return _check("sample store", "works", "ok" if got == want else "failed",
                  f"a fresh store took {got['rows']} bars and {got['splits']} split, newest {got['last']}" + ("" if got == want else f"; expected {want}"),
                  {"rows": got["rows"]})


def _weekdays(start: str, n: int) -> list[str]:
    d, out = date.fromisoformat(start), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


SAMPLE_DAYS = _weekdays("2024-01-01", 10)


def _sample_round_trip(home: Path, open_store: Callable | None) -> dict:
    import pandas as pd

    from marketdata.core.models import Action, Instrument
    from marketdata.storage.duckdb_store import Store

    def bars(symbol: str, close: float) -> pd.DataFrame:
        n = len(SAMPLE_DAYS)
        return pd.DataFrame({"symbol": symbol, "date": SAMPLE_DAYS, "open": close, "high": close + 1, "low": close - 1, "close": close,
                             "prev_close": close, "volume": [100 * (i + 1) for i in range(n)], "value": close * 100.0, "open_interest": None,
                             "source": "nse_files"})

    store = (open_store or Store.open)(home, read_only=False)
    try:
        with store.write(None, 1) as w:
            w.upsert_instruments([Instrument("AAA", "equity"), Instrument("BBB", "equity")])
            w.upsert_bars(pd.concat([bars("AAA", 100.0), bars("BBB", 50.0)]))
            w.upsert_actions([Action("AAA", SAMPLE_DAYS[4], "split", 2.0, None, "nse_files")], SAMPLE_DAYS[4])
        rows = len(store.bar_arrays(None, None, None, ["close"])["day"])
        return {"last": store.last_session("bars"), "rows": rows, "splits": int((store.action_frame(None, None, None).kind == "split").sum())}
    finally:
        store.close()


def _check(name: str, tier: str, status: str, detail: str, data: dict | None = None) -> dict:
    return {"name": name, "tier": tier, "status": status, "detail": " ".join(str(detail).split())[:300], "data": data or {}}


def report(cfg: dict | None, env: Mapping[str, str], ci: bool, dry_run: bool, now: datetime, **seams) -> dict:
    """The whole report."""
    found, paths = checks(cfg, env, ci, dry_run, now, **seams)
    return {"schema": "health/1", "layer": "marketdata", "mode": "ci" if ci else "beast", "checks": found, "paths": paths}


def exit_code(doc: dict) -> int:
    """The repo's exit code for the report's worst check: ok and degraded 0, failed 1, could not tell 3."""
    return CODES[max((c["status"] for c in doc["checks"]), key=ORDER.index)]


def lines(doc: dict) -> list[str]:
    """The report for people: one line per check."""
    return [f"marketdata health: {c['status']} {c['tier']} {c['name']}: {c['detail']}" for c in doc["checks"]]
