"""Suite 1, the Engine (app/, area "engine", S1-EN-nnn) and the health layer (health/, area "health", S1-HL-nnn).

Read cases run the Engine's read-only commands (status, check, health) and the health layer's on the real homes, and read the newest
signal files, the day's page, the status file and the logs the real run left in ENGINE_HOME. Every case that runs a stage, breaks a
file, races or starts a strategy process works on private copies of the sandbox's homes in its own scratch folder (copied per case,
so nothing it changes reaches another case), from a working folder holding a copy of app/config/engine.json with the mail block set
to its placeholders: a sandbox run never mails Deba. No case uses --force, accepts an account or opens a broker route.

Each case cites the code or doc it holds the system to in a comment above it. Seen text names files, tickers and rules, never an
amount or a quantity.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping
from datetime import date, datetime, timedelta
from pathlib import Path

from tests.campaign.bench import IST, REPO, SECRET_VARS, Context, Result, Skip, case, check, now_ist

STAGES = ("surveillance", "run", "evaluate")
STATUSES = {"ok", "partial", "failed"}
DONE = {"ok", "check_failed"}  # app/services/run.py:89
SIGNAL_KEYS = {"schemaVersion", "runId", "generatedAt", "status", "asOf", "portfolio", "mode", "strategy", "executionDate",
               "executionAt", "plan", "strategyCheck", "checks", "trail", "durations", "facts", "cashReason", "nav", "ladder",
               "exposure", "surveillance", "actions", "positions", "untracked", "warnings", "verdicts", "riskSells", "limits", "account"}
VERDICTS = {"APPROVED", "TRIMMED", "REFUSED", "RISK_SELL", "MERGED"}  # risk/core/manager.py:29
ALLOWED_ENV = {"PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
               "TEMP", "TMP", "TMPDIR", "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA", "LANG", "LC_ALL", "LC_CTYPE", "TZ",
               "PYTHONUTF8", "PYTHONIOENCODING", "PYTHONHASHSEED", "PYTHONDONTWRITEBYTECODE", "PYTHONPATH", "VIRTUAL_ENV"}  # session.py:40
HEALTH_CODES = {"ok": 0, "degraded": 0, "unknown": 3, "failed": 1}  # app/health.py:29, health/core/verdict.py:23
RANK = {"ok": 0, "degraded": 1, "unknown": 2, "failed": 3}  # health/core/model.py:48
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
WINDOWS = sys.platform == "win32"
RUN_S = 1800  # a sandbox run: the 5-minute budget, the strategies' loads and the store copy's first reads, with room
EPS_INR = 0.01  # a paisa: the files round prices and amounts to 2 places


# --- reading the real home ---------------------------------------------------------------------------------------------------
def _engine_cfg() -> dict:
    return json.loads((REPO / "app" / "config" / "engine.json").read_text(encoding="utf-8"))


def _home(ctx: Context) -> Path:
    return ctx.real("ENGINE_HOME")


def _read(path: Path) -> dict:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        check(False, f"{path.name} does not read as JSON ({type(e).__name__})", "the run writes every file atomically", "high")
    check(isinstance(doc, dict), f"{path.name} is not one JSON object", severity="high")
    return doc


def _live_files(home: Path) -> list[Path]:
    return sorted((home / "signals").glob("signals_????-??-??.json"))


def _latest(ctx: Context) -> tuple[Path, dict]:
    files = _live_files(_home(ctx))
    if not files:
        raise Skip("ENGINE_HOME/signals holds no live signal file yet")
    return files[-1], _read(files[-1])


def _day_files(home: Path, asof: str) -> dict[str, Path]:
    """The day's signal files as the run writes them (run.py:399, 691): live, the shadow, each paper entry."""
    out = {}
    for name, path in (("live", home / "signals" / f"signals_{asof}.json"), ("shadow", home / "shadow" / "signals" / f"signals_{asof}.json")):
        if path.is_file():
            out[name] = path
    for p in sorted((home / "paper").glob(f"*/signals/signals_{asof}.json")):
        out[f"paper-{p.parent.parent.name}"] = p
    return out


def _day(ctx: Context) -> tuple[str, dict[str, dict]]:
    """The newest live signal day and every signal document of it."""
    _, sig = _latest(ctx)
    asof = sig.get("asOf", "")
    return asof, {k: _read(p) for k, p in _day_files(_home(ctx), asof).items()}


def _status(ctx: Context) -> dict:
    r = ctx.run("app", "status", "--json")
    check(r.code == 0, f"app status --json exited {r.code}: {r.err.strip()[-300:]}", "status reads risk_status.json (app/api.py)")
    doc = r.json()
    check(isinstance(doc, dict), "app status --json printed no JSON object")
    return doc


def _bought(sig: Mapping) -> list[dict]:
    return [a for a in sig.get("actions", []) if a.get("side") == "BUY"]


def _sold(sig: Mapping) -> list[dict]:
    return [a for a in sig.get("actions", []) if a.get("side") == "SELL"]


def _risk(a: Mapping) -> bool:
    return bool((a.get("detail") or {}).get("riskManager"))


def _held(sig: Mapping) -> dict[str, dict]:
    return {p["ticker"]: p for p in sig.get("positions", [])}


def _calendar(ctx: Context, days: Iterable[str] = (), env: Mapping[str, str] | None = None) -> dict:
    """The store's calendar (marketdata.api, read-only): whether each day trades, the next session after it, the newest final session
    now, the newest stored bars and the holidays. Skip when the store does not open (busy or missing)."""
    code = (
        "from datetime import date, datetime, timedelta, timezone\n"
        "from marketdata.api import MarketData, load_config\n"
        f"days = {sorted(set(days))!r}\n"
        "IST = timezone(timedelta(hours=5, minutes=30))\n"
        "try:\n"
        "    md = MarketData.open(cfg=load_config())\n"
        "    cal = md.calendar()\n"
        "    now = datetime.now(IST)\n"
        "    st = md.status(now)\n"
        "except Exception as e:\n"
        "    print(json.dumps({'error': f'{type(e).__name__}: {e}'[:300]}))\n"
        "else:\n"
        "    print(json.dumps({'trading': {d: cal.is_trading_day(d) for d in days},\n"
        "                      'next': {d: cal.add_sessions(date.fromisoformat(d), 1).isoformat() for d in days},\n"
        "                      'lastFinal': cal.last_final_session(now).isoformat(), 'bars': st.newest_stored.get('bars'),\n"
        "                      'holidays': sorted(cal.holidays)}))\n"
    )
    out = ctx.api("marketdata", code, env=env)
    if not isinstance(out, dict) or "error" in out:
        raise Skip(f"the market data store did not open: {(out or {}).get('error')}")
    return out


def _accepted(ctx: Context, env: Mapping[str, str] | None = None) -> dict:
    """The accepted account in force (risk.api.accepted), the fields the cases compare; {"error": ...} when none is."""
    code = (
        "from risk import api\n"
        "try:\n"
        "    a = api.accepted()\n"
        "except Exception as e:\n"
        "    print(json.dumps({'error': f'{type(e).__name__}: {e}'[:300]}))\n"
        "else:\n"
        "    c = a.account\n"
        "    print(json.dumps({'version': a.version_no, 'sha256': a.sha256, 'tradingState': c.trading_state,\n"
        "        'maxOrderInr': c.max_order_inr, 'maxOrdersPerDay': c.max_orders_per_day, 'doNotTrade': list(c.do_not_trade),\n"
        "        'maxListAgeDays': c.surveillance_max_list_age_days,\n"
        "        'live': {'strategy': c.live.strategy, 'label': c.live.label},\n"
        "        'paper': [{'strategy': p.strategy, 'label': p.label} for p in c.paper], 'fingerprints': dict(a.fingerprints)}))\n"
    )
    out = ctx.api("risk", code, env=env)
    check(isinstance(out, dict), "risk.api.accepted() printed nothing")
    return out


def _same_account(ctx: Context, sig: Mapping) -> dict:
    acc = _accepted(ctx)
    if "error" in acc:
        raise Skip(f"no accepted account in force now ({acc['error'][:120]})")
    if acc["sha256"] != (sig.get("account") or {}).get("sha256"):
        raise Skip("the account was accepted again since the signal's day: its limits are not the ones that day was reviewed under")
    return acc


def _secrets(ctx: Context) -> list[str]:
    """The PC's secret values worth searching for: a short all-digit one (the MPIN) matches ordinary digits in any file, so it is
    left out (the runner's scrubber still hides it)."""
    values = [ctx.env_real.get(k, "") for k in SECRET_VARS]
    return [v for v in values if len(v) >= 6 and not (v.isdigit() and len(v) < 10)]


def _alive(ctx: Context, pid: int) -> bool:
    """Whether a process runs, asked the way the Engine's lock asks it (app.fileio._running: never os.kill on Windows)."""
    return bool(ctx.api("app", f"from app import fileio\nprint(json.dumps(fileio._running({int(pid)})))", env=ctx.env()))


def _ist(text: str) -> datetime:
    return datetime.fromisoformat(text).astimezone(IST)


def _check_named(checks: list[dict], name: str) -> dict:
    return next((c for c in checks if c.get("name") == name), {})


# --- the sandbox: private copies per case ------------------------------------------------------------------------------------
HOME_NAMES = {"ENGINE_HOME": "engine", "RISK_HOME": "risk", "STRATEGY_HOME": "strategy", "PORTFOLIO_HOME": "portfolio"}


class World:
    """One case's private homes (copies of the sandbox's), its store (the sandbox's, read only, until a case swaps in a changed copy)
    and its working folder (an engine.json copy whose mail block is the placeholders, so nothing is mailed)."""

    def __init__(self, ctx: Context, engine: Mapping | None = None):
        if not (REPO / "app" / ".venv").is_dir():
            raise Skip("app/.venv is missing (uv sync --project app): the Engine runs from it")
        self.ctx, self.root = ctx, ctx.scratch / "world"
        self.homes: dict[str, Path] = {}
        for var, name in HOME_NAMES.items():
            src = ctx.sandbox / name
            if not src.is_dir() or not any(src.iterdir()):
                raise Skip(f"the sandbox has no copy of {var}")
            dest = self.root / name
            shutil.copytree(src, dest, ignore=shutil.ignore_patterns("logs", "backup", "backups", "exports", "*.lock", "*.tmp"))
            self.homes[var] = dest
        self.homes["MARKETDATA_HOME"] = ctx.sandbox / "marketdata"
        if not (self.homes["MARKETDATA_HOME"] / "marketdata.duckdb").is_file():
            raise Skip("the sandbox has no copy of the market data store")
        self.cwd = self.root / "cwd"
        cfg = _engine_cfg()
        cfg["mail"] = {"smtpHost": "<set at deployment>", "smtpPort": 587, "sender": "<set at deployment>", "recipients": ["<set at deployment>"]}
        cfg.update(engine or {})
        (self.cwd / "app" / "config").mkdir(parents=True)
        (self.cwd / "app" / "config" / "engine.json").write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        self.cfg = cfg

    @property
    def engine(self) -> Path:
        return self.homes["ENGINE_HOME"]

    def env(self, **extra: str | None) -> dict[str, str]:
        path = os.pathsep.join(p for p in (str(REPO), self.ctx.env_real.get("PYTHONPATH")) if p)
        return self.ctx.env(**{**{k: str(v) for k, v in self.homes.items()}, "PYTHONPATH": path, **extra})

    def app(self, *args: str, timeout: float = RUN_S, **extra: str | None) -> Result:
        return self.ctx.run("app", *args, env=self.env(**extra), cwd=self.cwd, timeout=timeout)

    def spawn(self, tag: str, *args: str) -> subprocess.Popen:
        """python -m app args started and not waited for (a race, a kill); its output goes to files, never to a pipe that can fill."""
        with (self.ctx.scratch / f"{tag}.out").open("w", encoding="utf-8") as out:  # the child keeps its own handle
            return subprocess.Popen([*self.ctx.python("app"), "-m", "app", *args], cwd=self.cwd, env=self.env(), stdout=out,
                                    stderr=subprocess.STDOUT)

    def probe(self) -> dict:
        """What the copies say before a run: the session the run would take (asof), whether this try is the window's last
        (app.core.window.final_attempt), the store's readiness for asof and its newest surveillance days, the account and the sync."""
        code = (
            "from datetime import datetime\n"
            "from app.adapters import market, record\n"
            "from app.core import window\n"
            "from app.core.clock import IST\n"
            "from app.services.common import SESSION_FINAL\n"
            "from risk import api as risk_api\n"
            f"retry = {self.cfg['gate']['retryUntil']!r}\n"
            "now = datetime.now(IST)\n"
            "out = {}\n"
            "try:\n"
            "    md = market.open_market()\n"
            "    cal = market.calendar(md)\n"
            "    asof = cal.last_final_session(now, SESSION_FINAL)\n"
            "    out.update(asof=asof.isoformat(), final=window.final_attempt(retry, now, asof), missing=market.missing(md, asof.isoformat(), now))\n"
            "    out['surveillanceDays'] = sorted({str(d)[:10] for d in md.as_of(asof.isoformat()).surveillance().date})[-3:]\n"
            "except Exception as e:\n"
            "    out['storeError'] = f'{type(e).__name__}: {e}'[:300]\n"
            "try:\n"
            "    risk_api.accepted()\n"
            "    out['accepted'] = True\n"
            "except Exception as e:\n"
            "    out['accepted'] = f'{type(e).__name__}: {e}'[:300]\n"
            "try:\n"
            "    with record.open_record(record.LIVE) as live:\n"
            "        out['sync'], out['good'] = record.sync_status(live)\n"
            "except Exception as e:\n"
            "    out['sync'] = f'{type(e).__name__}'\n"
            "print(json.dumps(out))\n"
        )
        out = self.ctx.api("app", code, env=self.env())
        check(isinstance(out, dict), "the probe of the copies printed nothing")
        return out

    def ready(self) -> dict:
        """probe(), with a Skip for every reason the real run of the day would not have run either."""
        p = self.probe()
        if "storeError" in p:
            raise Skip(f"the sandbox store does not open: {p['storeError']}")
        if p["missing"]:
            raise Skip(f"the sandbox store is not ready for {p['asof']} (run the suite with --fresh after the update): {p['missing'][0][:150]}")
        if p["accepted"] is not True:
            raise Skip(f"the sandbox account is not accepted, so the run stops at the account: {p['accepted'][:150]}")
        if p.get("sync") not in ("ok", "partial") or p.get("good") != p["asof"]:
            raise Skip(f"the sandbox record's last good sync is {p.get('good')}, not {p['asof']}: the run's gate would wait")
        return p

    def fresh_day(self, asof: str) -> dict | None:
        """Make asof unwritten in the engine copy, as before the day's run: the live, shadow and paper signal files and the finished
        mark go (run.py:35-40: the record and the memory are redone from where the first run started). The live file it had, or None."""
        files = _day_files(self.engine, asof)
        live = json.loads(files["live"].read_text(encoding="utf-8")) if "live" in files else None
        for path in [*files.values(), self.engine / "signals" / f"finished_{asof}.json"]:
            path.unlink(missing_ok=True)
        return live

    def status(self) -> dict:
        path = self.engine / "risk_status.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    def log(self, stage: str = "run", package: str = "live") -> str:
        logs = sorted((self.engine / "logs").glob(f"{package}_{stage}_*.log"))
        return "".join(p.read_text(encoding="utf-8", errors="replace") for p in logs)


def _tree(root: Path, skip: Iterable[str] = ("logs",)) -> dict[str, tuple[int, int]]:
    """Every file under root by its relative path: (size, mtime_ns); the folders in skip and __pycache__ left out, and SQLite's -shm
    files (a reader that only opens a record rewrites its shared-memory index: no record change)."""
    leave = {*skip, "__pycache__"}
    out = {}
    for p in root.rglob("*"):
        rel = p.relative_to(root)
        if p.is_file() and not set(rel.parts) & leave and not p.name.endswith("-shm"):
            st = p.stat()
            out[rel.as_posix()] = (st.st_size, st.st_mtime_ns)
    return out


def _changed(before: Mapping, after: Mapping) -> list[str]:
    return sorted({k for k in set(before) | set(after) if before.get(k) != after.get(k)})


def _store_copy(ctx: Context, sql: str, asof: str) -> Path:
    """A copy of the sandbox store with sql run on it (asof bound to ?): the store as a day the update did not finish would leave it."""
    src = ctx.sandbox / "marketdata"
    dest = ctx.scratch / "store"
    dest.mkdir(parents=True)
    for f in src.glob("marketdata.duckdb*"):
        shutil.copy2(f, dest / f.name)
    db = dest / "marketdata.duckdb"
    if not db.is_file():
        raise Skip("the sandbox has no copy of the market data store")
    code = (f"import duckdb\ncon = duckdb.connect({str(db)!r})\ncon.execute({sql!r}, [{asof!r}])\ncon.execute('CHECKPOINT')\ncon.close()\n"
            "print(json.dumps({'ok': True}))\n")
    ctx.api("marketdata", code, env=ctx.env())
    return dest


def _lock_holder(seconds: float = 300) -> subprocess.Popen:
    """A live process to name in a lock: started before the lock is written, so it can't read as a reused id (CONVENTIONS §3)."""
    return subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({seconds})"])


def _dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def _orders(sig: Mapping) -> set[tuple]:
    return {(a["ticker"], a["side"], a["qty"], a.get("reason")) for a in sig.get("actions", [])}


def _prices(sig: Mapping) -> dict[str, float]:
    """The day's closes a signal file shows: its holdings' and its orders' reference prices."""
    return {**{p["ticker"]: p.get("closeInr") for p in sig.get("positions", [])},
            **{a["ticker"]: a.get("refPriceInr") for a in sig.get("actions", [])}}


def _probe_strategy(ctx: Context, score: str = "", limit: float = 60.0) -> dict:
    """One session of the SDK's template in the Engine's own strategy process (app.adapters.session.StrategyProcess, as the run and
    app health's dry run start it), with score's lines run first in its score section, on the SDK's fixed dry-run world: what came of
    it, how long the session took (after the load), and its warnings that start PROBE- (how the probe reports back: a strategy's
    process writes no file of ours)."""
    if not (REPO / "app" / ".venv").is_dir():
        raise Skip("app/.venv is missing (uv sync --project app)")
    code = (
        "import time\n"
        "from pathlib import Path\n"
        "from app.adapters.session import Day, StrategyProcess\n"
        "from strategy_sdk import api as sdk\n"
        "from strategy_sdk.api import StrategyCheckFailed, StrategyInvalid\n"
        f"home = Path({str(ctx.scratch / 'strategies')!r})\n"
        "name = 'campaign_probe'\n"
        "(home / name).mkdir(parents=True, exist_ok=True)\n"
        "day, calendar, market, text = sdk.dry_run_world(name)\n"
        "anchor = '    def score(self, ctx, universe):\\n'\n"
        f"score = {score!r}\n"
        "if anchor not in text:\n"
        "    print(json.dumps({'skip': 'the SDK template has no score section to probe'}))\n"
        "    raise SystemExit(0)\n"
        "text = text.replace(anchor, anchor + ''.join('        ' + line + '\\n' for line in score.splitlines()), 1)\n"
        "(home / name / 'strategy.py').write_text(text, encoding='utf-8')\n"
        "out = {}\n"
        "proc = StrategyProcess(name, home, {'strategy': name, 'params': {'lookback_days': 63, 'top_n': 2}}, 'the campaign probe',\n"
        "                       sdk.fingerprint(name, home))\n"
        "out['pid'] = proc._process.pid\n"
        "t0 = time.monotonic()\n"
        "try:\n"
        "    proc.version\n"
        "    t0 = time.monotonic()\n"
        "    decision, _ = proc.session(Day('campaign', 'paper', day, calendar, (), 100000.0, 100000.0, None, None, sdk.Saved()), market,\n"
        f"                               {float(limit)!r})\n"
        "    out.update(result='decision', buys=sorted(o.ticker for o in decision.orders if o.side == 'BUY'), warnings=list(decision.warnings))\n"
        "except StrategyCheckFailed as e:\n"
        "    out.update(result='check_failed', check=e.check, detail=str(e.detail)[:400], warnings=list(e.warnings))\n"
        "except StrategyInvalid as e:\n"
        "    out.update(result='invalid', detail=str(e)[:400], warnings=[])\n"
        "out['seconds'] = round(time.monotonic() - t0, 1)\n"
        "proc.close()\n"
        "time.sleep(1)\n"
        "out['exit'] = proc._process.poll()\n"
        "print(json.dumps(out))\n"
    )
    out = ctx.api("app", code, env=ctx.env(), timeout=600)
    check(isinstance(out, dict), "the strategy probe printed nothing")
    if "skip" in out:
        raise Skip(out["skip"])
    out["probe"] = {w.split(":", 1)[0]: (w.split(":", 1)[1] if ":" in w else "") for w in out.get("warnings", []) if w.startswith("PROBE-")}
    return out


def _health_api(ctx: Context, code: str, timeout: float = 300) -> dict:
    """code in the health layer's own environment (standard library only), the repository on its path."""
    out = ctx.api("health", code, env=ctx.env(), timeout=timeout)
    check(isinstance(out, dict), "the health layer's code printed nothing")
    return out


def _stand_ins(ctx: Context, layers: Mapping[str, str]) -> Path:
    """A folder of stand-in layer packages, name -> the body of its __main__.py (what `python -m name health --json` does)."""
    root = ctx.scratch / "layers"
    for name, body in layers.items():
        (root / name).mkdir(parents=True)
        (root / name / "__init__.py").write_text("", encoding="utf-8")
        (root / name / "__main__.py").write_text(body, encoding="utf-8")
    return root


def _report_body(name: str, status: str, exit_code: int, *, works: bool = False) -> str:
    checks = [{"name": "x", "tier": "ready", "status": status, "detail": "stand-in", "data": {}}]
    if works:
        checks.append({"name": "w", "tier": "works", "status": "ok", "detail": "stand-in", "data": {}})
    doc = {"schema": "health/1", "layer": name, "mode": "beast", "checks": checks, "paths": []}
    return f"import json, sys\nprint(json.dumps({doc!r}))\nsys.exit({exit_code})\n"


def _ask(ctx: Context, root: Path, specs: list[tuple[str, float]]) -> dict:
    """Each stand-in asked through the health layer's own probe and verdict (health.adapters.process, health.core.verdict) with the
    current interpreter from root: each one's checks, status and how long its answer took, and the whole verdict's exit code."""
    code = (
        "import time\n"
        "from pathlib import Path\n"
        "from health.adapters.process import CURRENT, ProcessProbe\n"
        "from health.core import verdict\n"
        "from health.core.ports import LayerSpec\n"
        f"probe = ProcessProbe(Path({str(root)!r}), CURRENT)\n"
        f"specs = [LayerSpec(n, n, n, t, t) for n, t in {specs!r}]\n"
        "out, reports = {}, []\n"
        "for s in specs:\n"
        "    t0 = time.monotonic()\n"
        "    r = verdict.read_answer(s, probe.ask(s, 'beast', False), 'beast', False)\n"
        "    reports.append(r)\n"
        "    out[s.name] = {'status': r.status.value, 'seconds': round(time.monotonic() - t0, 1),\n"
        "                   'checks': [[c.name, c.status.value, c.detail] for c in r.checks]}\n"
        "whole = verdict.SystemReport('beast', tuple(reports), ())\n"
        "print(json.dumps({'layers': out, 'status': whole.status.value, 'exit': whole.exit_code}))\n"
    )
    return _health_api(ctx, code)


def _config_refused(ctx: Context, path: Path) -> dict:
    code = (f"from pathlib import Path\nfrom health import config\nfrom health.errors import Refused\n"
            f"try:\n    config.load(Path({str(path)!r}))\n    print(json.dumps({{'refused': False}}))\n"
            f"except Refused as e:\n    print(json.dumps({{'refused': True, 'message': str(e)}}))\n")
    return _health_api(ctx, code)


# ============================================================================================================================
# The Engine: what the real run left, read
# ============================================================================================================================

# app/__main__.py:30-48 and app/api.py:20: status prints risk_status.json, one block per stage with status, runDate, finishedAt.
@case("S1-EN-001", area="engine", angle="support", title="app status --json shows each stage's last run",
      expected="exit 0; one JSON object; every block has status ok, partial or failed, an ISO runDate and an IST finishedAt",
      needs=("ENGINE_HOME",))
def status_json(ctx: Context) -> None:
    doc = _status(ctx)
    if not doc:
        raise Skip("no stage has finished on this PC yet")
    for stage, block in doc.items():
        check(isinstance(block, dict), f"{stage}: its block is not an object")
        check(block.get("status") in STATUSES, f"{stage}: status {block.get('status')!r}", "Report.status() gives ok, partial or failed")
        check(DATE.fullmatch(str(block.get("runDate"))), f"{stage}: runDate {block.get('runDate')!r} is not an ISO date")
        fin = str(block.get("finishedAt", ""))
        check(fin.endswith("+05:30"), f"{stage}: finishedAt {fin!r} is not an IST time", "write_status stamps now.isoformat() in IST")


# app/__main__.py:43-47: the text form is one line per stage, "<stage>: <status> on <runDate> (...)".
@case("S1-EN-002", area="engine", angle="support", title="app status prints one plain line per stage",
      expected="exit 0; a line '<stage>: <status> on <runDate>' for each stage in the status file", needs=("ENGINE_HOME",))
def status_text(ctx: Context) -> None:
    doc = _status(ctx)
    r = ctx.run("app", "status")
    check(r.code == 0, f"app status exited {r.code}")
    lines = r.out.splitlines()
    if not doc:
        check(lines == ["no run has finished yet"], f"with no run, printed {lines[:3]}")
        return
    for stage, block in doc.items():
        want = f"{stage}: {block.get('status')} on {block.get('runDate')}"
        check(any(line.startswith(want) for line in lines), f"no line starting {want!r}")


# app/api.py:20-32: status() is the file as one JSON object; __main__ --json prints exactly it.
@case("S1-EN-003", area="engine", angle="architect", title="app status --json is risk_status.json, unchanged",
      expected="the JSON app status prints equals ENGINE_HOME/risk_status.json read directly ({} when there is none)", needs=("ENGINE_HOME",))
def status_is_the_file(ctx: Context) -> None:
    path = _home(ctx) / "risk_status.json"
    disk = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    check(_status(ctx) == disk, "app status --json differs from risk_status.json on disk", "status reads the file as it is (app/api.py)")


# app/__main__.py:91-93 and CLAUDE.md ("Use --check first"): check runs every stage's --check and exits with the worst.
@case("S1-EN-004", area="engine", angle="support", title="app check passes on Beast", needs=("ENGINE_HOME", "RISK_HOME", "STRATEGY_HOME"),
      expected="exit 0 and 'run: check ok', 'surveillance: check ok', 'evaluate: check ok'", severity="high")
def check_passes(ctx: Context) -> None:
    r = ctx.run("app", "check", timeout=300)
    check(r.code == 0, f"app check exited {r.code}: {[x for x in r.err.splitlines() if 'FAILED' in x][:3]}", "fix what the FAILED line names")
    for stage in STAGES:
        check(f"{stage}: check ok" in r.out, f"no '{stage}: check ok' in its output")


# CONVENTIONS §4 (the console gets one line per record) and app/__main__.py:92: check prints each stage's verdict and nothing else.
@case("S1-EN-005", area="engine", angle="support", severity="low", title="app check prints no warning or traceback",
      expected="stderr holds only a stage's 'check FAILED' line, never a RuntimeWarning or a traceback", needs=("ENGINE_HOME",))
def check_is_quiet(ctx: Context) -> None:
    r = ctx.run("app", "check", timeout=300)
    noise = [x for x in r.err.splitlines() if x.strip() and "check FAILED" not in x]
    check(not noise, f"stderr also holds: {noise[0][:200]!r}", "run each stage's --check without importing one stage module twice "
          "(app/__main__.py:93 runs app.services.surveillance after app.services.run imported it)")


# app/health.py:25: app check gets STAGE_CHECK_S = 50 s inside app health; the health layer gives the Engine 60 s (health/config.json).
@case("S1-EN-006", area="engine", angle="performance", title="app check finishes inside app health's 50-second limit",
      expected="app check takes under 50 s (app/health.py STAGE_CHECK_S), or app health fails its stage check", needs=("ENGINE_HOME",))
def check_is_fast(ctx: Context) -> None:
    r = ctx.run("app", "check", timeout=300)
    check(r.seconds < 50, f"app check took {r.seconds:.0f} s", "the run's --check loads every strategy process; keep it well inside 50 s")


# app/cli.py:42-52: an unknown flag is a usage error, exit 1 with the usage (argparse's 2 means busy here).
@case("S1-EN-007", area="engine", angle="support", title="app status with an unknown flag is a usage error",
      expected="exit 1 and the usage on stderr", needs=("ENGINE_HOME",))
def status_bogus(ctx: Context) -> None:
    r = ctx.run("app", "status", "--bogus")
    check(r.code == 1 and "usage:" in r.err, f"exit {r.code}, stderr {r.err.strip()[:200]!r}")


# CLAUDE.md "ENGINE_HOME (no default; outside OneDrive and outside the repo)"; app/core/home.py.
@case("S1-EN-008", area="engine", angle="security", severity="high", title="The real ENGINE_HOME is outside the repository and OneDrive",
      expected="ENGINE_HOME is absolute, not inside the repository, no path part named OneDrive, not under an OneDrive* folder",
      needs=("ENGINE_HOME",))
def home_is_safe(ctx: Context) -> None:
    home = _home(ctx)
    check(home.is_absolute(), f"ENGINE_HOME {home} is relative")
    full = home.resolve()
    check(not full.is_relative_to(REPO.resolve()), f"ENGINE_HOME {home} is inside the repository (public)")
    check(not any(re.fullmatch(r"onedrive( - .*)?", p.strip(), re.I) for p in full.parts), f"ENGINE_HOME {home} is under OneDrive")
    synced = [Path(v).resolve() for k, v in ctx.env_real.items() if k.lower().startswith("onedrive") and v.strip()]
    check(not any(full.is_relative_to(s) for s in synced), f"ENGINE_HOME {home} is under an OneDrive folder")


# doc/app/architecture.md §10: ENGINE_HOME unset, relative, in OneDrive or in the repository: refused naming the variable (exit 1).
def _home_refused(ctx: Context, value: str | None) -> None:
    r = ctx.run("app", "status", env=ctx.env(ENGINE_HOME=value))
    check(r.code == 1, f"exit {r.code} with ENGINE_HOME={value!r}", "app.core.home.resolve_home refuses it")
    check("ENGINE_HOME" in r.err, f"the message does not name ENGINE_HOME: {r.err.strip()[:200]!r}")


@case("S1-EN-009", area="engine", angle="support", title="An unset ENGINE_HOME is refused by name",
      expected="app status exits 1 naming ENGINE_HOME and how to set it")
def home_unset(ctx: Context) -> None:
    _home_refused(ctx, None)


@case("S1-EN-010", area="engine", angle="support", title="A relative ENGINE_HOME is refused", expected="app status exits 1 naming ENGINE_HOME")
def home_relative(ctx: Context) -> None:
    _home_refused(ctx, "engine_home_here")


@case("S1-EN-011", area="engine", angle="security", title="An ENGINE_HOME inside the repository is refused",
      expected="app status exits 1: the repository is public")
def home_in_repo(ctx: Context) -> None:
    _home_refused(ctx, str(REPO / "engine_home"))


@case("S1-EN-012", area="engine", angle="security", title="An ENGINE_HOME under OneDrive is refused",
      expected="app status exits 1: a sync client can lock or roll back a file mid-write")
def home_in_onedrive(ctx: Context) -> None:
    _home_refused(ctx, str(ctx.scratch / "OneDrive - Campaign" / "Engine"))


# CLAUDE.md Outputs: signals_<asOf>.json, schema 3, with the reviewed orders, verdicts, risk sells, limits, the accepted account, and the
# session's plan, checks, trail, facts and step durations (run.py:365-390, signal.py:52-58).
@case("S1-EN-013", area="engine", angle="architect", title="The newest live signal file follows schema 3",
      expected="schemaVersion 3, status ok or check_failed, asOf equal to its file name, portfolio live, every schema-3 key present",
      needs=("ENGINE_HOME",), severity="high")
def schema_3(ctx: Context) -> None:
    path, sig = _latest(ctx)
    check(sig.get("schemaVersion") == 3, f"{path.name}: schemaVersion {sig.get('schemaVersion')!r}")
    check(sig.get("status") in DONE, f"{path.name}: status {sig.get('status')!r}", "only ok and check_failed files are written days")
    check(path.name == f"signals_{sig.get('asOf')}.json", f"{path.name} holds asOf {sig.get('asOf')!r}")
    check(sig.get("portfolio") == "live" and sig.get("mode") == "live", f"{path.name}: portfolio {sig.get('portfolio')!r}, mode {sig.get('mode')!r}")
    missing = sorted(SIGNAL_KEYS - set(sig))
    check(not missing, f"{path.name} lacks {missing}")


# Market: the run takes the last final session (calendar.last_final_session, final after 20:00 IST, common.SESSION_FINAL): its asOf is a
# trading day the store holds bars for, and the file was made after that session was final (no look-ahead, no intraday price).
@case("S1-EN-014", area="engine", angle="market", title="The newest signals are dated to a final trading session",
      expected="asOf is a trading day in the store's calendar, no later than its newest stored bars, and generatedAt is at or after 20:00 "
               "IST on asOf", needs=("ENGINE_HOME", "MARKETDATA_HOME"), severity="high")
def dated_to_a_session(ctx: Context) -> None:
    path, sig = _latest(ctx)
    asof = sig["asOf"]
    cal = _calendar(ctx, [asof])
    check(cal["trading"][asof], f"{path.name}: {asof} is not a trading day in the store's calendar", severity="high")
    check(cal["bars"] is None or asof <= cal["bars"], f"{path.name}: asOf {asof} is after the store's newest bars {cal['bars']}")
    made = _ist(sig["generatedAt"])
    check(made >= datetime.fromisoformat(f"{asof}T20:00:00+05:30"), f"{path.name} was generated at {made:%Y-%m-%d %H:%M} IST, before "
          f"{asof}'s session was final", "the run must wait for 20:00 IST")


# run.py:371-372: executionDate is the plan's execute_on (a trading day after the day, session.py:278) or the calendar's execution date;
# executionAt is always the open (orders are placed by hand at the next open, CLAUDE.md daily order).
@case("S1-EN-015", area="engine", angle="market", title="Orders execute at the open of a trading day after asOf",
      expected="executionDate is a trading day after asOf in the store's calendar; executionAt is 'open'; in every file of the day",
      needs=("ENGINE_HOME", "MARKETDATA_HOME"))
def executes_next_open(ctx: Context) -> None:
    asof, docs = _day(ctx)
    days = [d.get("executionDate", "") for d in docs.values()]
    cal = _calendar(ctx, [d for d in days if DATE.fullmatch(d)])
    for name, sig in docs.items():
        ex = sig.get("executionDate", "")
        check(DATE.fullmatch(ex) and ex > asof and cal["trading"].get(ex), f"{name}: executionDate {ex!r} is no trading day after {asof}")
        check(sig.get("executionAt") == "open", f"{name}: executionAt {sig.get('executionAt')!r}")


# signal.py:24-58 and risk/core/manager.py:96-140: the actions are the review's orders; each order has one verdict; REFUSED and MERGED
# keep 0, APPROVED all, TRIMMED part; a risk sell is RISK_SELL. So every action is reviewed and nothing unreviewed goes out.
@case("S1-EN-016", area="engine", angle="architect", title="Every order in the day's files was reviewed by the risk manager",
      expected="each action has a verdict for its ticker and side with qtyOut equal to its quantity and status APPROVED, TRIMMED or "
               "RISK_SELL; every verdict with qtyOut > 0 has its action; REFUSED and MERGED keep 0; TRIMMED keeps less than asked",
      needs=("ENGINE_HOME",), severity="high")
def every_order_reviewed(ctx: Context) -> None:
    _, docs = _day(ctx)
    for name, sig in docs.items():
        verdicts = sig.get("verdicts")
        check(isinstance(verdicts, list), f"{name}: no verdicts list", severity="high")
        out: dict[tuple, int] = {}
        for v in verdicts:
            st, qi, qo, t = v.get("status"), v.get("qtyIn"), v.get("qtyOut"), v.get("ticker")
            check(st in VERDICTS, f"{name}: {t} has verdict {st!r}")
            check(st not in ("REFUSED", "MERGED") or qo == 0, f"{name}: {t} {st} keeps a quantity")
            check(st != "TRIMMED" or 0 < qo < qi, f"{name}: {t} TRIMMED does not keep less than asked")
            check(st != "APPROVED" or qo == qi, f"{name}: {t} APPROVED changes the quantity")
            if qo:
                out[(t, v.get("side"))] = out.get((t, v.get("side")), 0) + qo
        acts: dict[tuple, int] = {}
        for a in sig.get("actions", []):
            acts[(a.get("ticker"), a.get("side"))] = acts.get((a.get("ticker"), a.get("side")), 0) + int(a.get("qty", 0))
        unreviewed = sorted(f"{t} {s}" for (t, s) in acts if (t, s) not in out)
        check(not unreviewed, f"{name}: actions with no verdict: {unreviewed}", "only the review's orders may become actions", "high")
        differ = sorted(f"{t} {s}" for (t, s), q in acts.items() if (t, s) in out and q != out[(t, s)])
        check(not differ, f"{name}: an action's quantity is not its verdict's: {differ}", severity="high")
        dropped = sorted(f"{t} {s}" for (t, s) in out if (t, s) not in acts)
        check(not dropped, f"{name}: approved orders missing from the actions: {dropped}", severity="high")


# risk/core/checks.py:275-280 (MaxOrder, in every buy's chain): a buy is cut to account.json maxOrderInr at the session's close.
@case("S1-EN-017", area="engine", angle="market", title="No buy is bigger than maxOrderInr",
      expected="every BUY action of the day (live, shadow, paper) is at most maxOrderInr at its reference price (a rounding paisa aside)",
      needs=("ENGINE_HOME", "RISK_HOME"), severity="high")
def max_order(ctx: Context) -> None:
    _, docs = _day(ctx)
    acc = _same_account(ctx, docs.get("live") or next(iter(docs.values())))
    cap = acc.get("maxOrderInr")
    if cap is None:
        raise Skip("account.json sets no maxOrderInr")
    for name, sig in docs.items():
        big = [a["ticker"] for a in _bought(sig) if a["qty"] * a["refPriceInr"] > cap + 0.005 * a["qty"] + EPS_INR]
        check(not big, f"{name}: buys over maxOrderInr: {big}", "MAX_ORDER must trim them", "high")


# risk/core/manager.py:104-113 and signal.py:37-45, 55-56: each RISK_SELL verdict is one SELL action (reason RISK_*, detail.riskManager) and
# one riskSells entry, at its quantity; a risk sell never sells more than the strategy part holds (forced.py: whole holdings at most).
@case("S1-EN-018", area="engine", angle="market", title="The risk manager's sells are in the actions whenever it made them",
      expected="riskSells, the RISK_SELL verdicts and the SELL actions with detail.riskManager name the same tickers and quantities; each "
               "reason starts RISK_; none sells more than held", needs=("ENGINE_HOME",), severity="high")
def risk_sells_present(ctx: Context) -> None:
    _, docs = _day(ctx)
    for name, sig in docs.items():
        listed = {(s["ticker"], s["qty"]) for s in sig.get("riskSells", [])}
        verdicts = {(v["ticker"], v["qtyOut"]) for v in sig.get("verdicts", []) if v.get("status") == "RISK_SELL"}
        actions = {(a["ticker"], a["qty"]) for a in _sold(sig) if _risk(a)}
        odd = sorted({t for t, _ in (listed ^ verdicts) | (verdicts ^ actions)})
        check(not odd, f"{name}: risk sells differ between riskSells, verdicts and actions for {odd}", "signal.py builds all three from the "
              "review", "high")
        held = _held(sig)
        for a in filter(_risk, _sold(sig)):
            check(str(a.get("reason", "")).startswith("RISK_"), f"{name}: risk sell of {a['ticker']} has reason {a.get('reason')!r}")
            check(a["ticker"] in held and a["qty"] <= held[a["ticker"]]["qty"], f"{name}: risk sell of {a['ticker']} is more than held", severity="high")


# risk/core/checks.py:189-212 (NoStop, BadStop): a buy needs a stop, a finite price at or above 0 and below today's close.
@case("S1-EN-019", area="engine", angle="market", title="Every buy carries a stop below its price",
      expected="each BUY action has a stop with 0 <= stop < refPriceInr", needs=("ENGINE_HOME",), severity="high")
def buys_have_stops(ctx: Context) -> None:
    _, docs = _day(ctx)
    for name, sig in docs.items():
        bad = [a["ticker"] for a in _bought(sig) if not (isinstance(a.get("stop"), int | float) and 0 <= a["stop"] < a["refPriceInr"] + 0.005)]
        check(not bad, f"{name}: buys without a stop below the price: {bad}", "NO_STOP and BAD_STOP refuse them", "high")


# risk/core/checks.py:148-154 and manager.py:101-120: sellsOnly and halted take no buy; halted takes nothing, risk sells included.
@case("S1-EN-020", area="engine", angle="market", title="A sellsOnly or halted account places no buy", severity="high",
      expected="with tradingState sellsOnly or halted there is no BUY action; with halted there is no action at all", needs=("ENGINE_HOME",))
def trading_state_holds(ctx: Context) -> None:
    _, docs = _day(ctx)
    for name, sig in docs.items():
        state = (sig.get("limits") or {}).get("tradingState")
        check(state in ("active", "sellsOnly", "halted"), f"{name}: limits.tradingState {state!r}")
        if state != "active":
            check(not _bought(sig), f"{name}: {state} but buys {[a['ticker'] for a in _bought(sig)]}", severity="high")
        if state == "halted":
            check(not sig.get("actions"), f"{name}: halted but {len(sig['actions'])} action(s)", severity="high")


# CLAUDE.md Gotchas: "Until the store holds the day's surveillance lists ... buys are blocked as NO_SURVEILLANCE_DATA"; run.py:771-772 says
# so in the digest. (Written to the docs: risk/core/checks.py:61 lets buys through while the lists are within maxListAgeDays.)
@case("S1-EN-021", area="engine", angle="market", title="Buys are blocked when the day's surveillance lists are not in the store",
      expected="when a file's surveillance.status is not ok it has no BUY action and no BUY verdict is approved", needs=("ENGINE_HOME",),
      severity="high")
def stale_lists_block_buys(ctx: Context) -> None:
    asof, docs = _day(ctx)
    stale = {n: s for n, s in docs.items() if (s.get("surveillance") or {}).get("status") != "ok"}
    if not stale:
        raise Skip(f"the {asof} lists were in the store: nothing to check here (S1-EN-071 takes them away in a copy)")
    for name, sig in stale.items():
        check(not _bought(sig), f"{name}: surveillance {sig['surveillance'].get('status')} but buys {[a['ticker'] for a in _bought(sig)]}",
              "either block them or stop saying so in the digest and CLAUDE.md", "high")


# risk/core/checks.py:166-170 (DoNotTrade) and LimitsView.blocked (manager.py:61): no buy of a do-not-trade or blocked name.
@case("S1-EN-022", area="engine", angle="market", title="No buy of a doNotTrade or blocked name",
      expected="no BUY action names a ticker in account.json doNotTrade or in the file's limits.blocked", needs=("ENGINE_HOME", "RISK_HOME"),
      severity="high")
def no_blocked_buys(ctx: Context) -> None:
    _, docs = _day(ctx)
    acc = _same_account(ctx, docs.get("live") or next(iter(docs.values())))
    banned = set(acc.get("doNotTrade") or [])
    for name, sig in docs.items():
        blocked = banned | set((sig.get("limits") or {}).get("blocked") or [])
        bad = sorted({a["ticker"] for a in _bought(sig)} & blocked)
        check(not bad, f"{name}: buys of blocked or do-not-trade names: {bad}", severity="high")


# risk/core/checks.py:283-292 (MinOrder): a buy below minNewInr (a name not held) or minAdjustInr (a held one) is dropped.
@case("S1-EN-023", area="engine", angle="market", title="No buy is below the minimum order",
      expected="each BUY notional is at least limits.minNewInr for a new name and limits.minAdjustInr for a held one (a paisa aside)",
      needs=("ENGINE_HOME",))
def min_order(ctx: Context) -> None:
    _, docs = _day(ctx)
    for name, sig in docs.items():
        lim, held = sig.get("limits") or {}, _held(sig)
        small = []
        for a in _bought(sig):
            floor = lim.get("minAdjustInr") if a["ticker"] in held else lim.get("minNewInr")
            if isinstance(floor, int | float) and a["qty"] * a["refPriceInr"] + 0.005 * a["qty"] + EPS_INR < floor:
                small.append(a["ticker"])
        check(not small, f"{name}: buys under the minimum order: {small}", "MIN_ORDER drops them")


# risk/core/checks.py:294-301 (MaxOrdersPerDay): buys past maxOrdersPerDay are dropped; approved strategy sells count first, risk sells not.
@case("S1-EN-024", area="engine", angle="market", title="Buys stop at maxOrdersPerDay",
      expected="the BUY actions number at most maxOrdersPerDay less the approved strategy sells (risk sells not counted)",
      needs=("ENGINE_HOME", "RISK_HOME"))
def max_orders_per_day(ctx: Context) -> None:
    _, docs = _day(ctx)
    acc = _same_account(ctx, docs.get("live") or next(iter(docs.values())))
    cap = acc.get("maxOrdersPerDay")
    if cap is None:
        raise Skip("account.json sets no maxOrdersPerDay")
    for name, sig in docs.items():
        sells = sum(1 for a in _sold(sig) if not _risk(a))
        check(len(_bought(sig)) <= max(0, cap - sells), f"{name}: {len(_bought(sig))} buys with {sells} strategy sells over maxOrdersPerDay")


# record.own_tickers (app/adapters/record.py:45): Deba's own holdings are "never sized or sold by the strategy"; forced.py:2-3: the own part is never sold.
@case("S1-EN-025", area="engine", angle="security", title="Nothing sells a name held only in Deba's own part", severity="high",
      expected="no SELL action names a ticker that is in untracked and not in the strategy part's positions", needs=("ENGINE_HOME",))
def own_part_untouched(ctx: Context) -> None:
    _, docs = _day(ctx)
    for name, sig in docs.items():
        own_only = set(sig.get("untracked") or []) - set(_held(sig))
        bad = sorted({a["ticker"] for a in _sold(sig)} & own_only)
        check(not bad, f"{name}: sells of Deba's own holdings: {bad}", "a strategy and the risk manager sell only the strategy part", "high")


# app/adapters/record.py:110-112 (a ticker and side twice is refused), NSE delivery trades whole shares, risk/core/manager.py:169-176
# (a strategy sell is cut to what the strategy part holds).
@case("S1-EN-026", area="engine", angle="market", title="Order quantities are whole, positive and never more than held",
      expected="every action's qty is a whole number above 0; no ticker and side twice; a SELL is at most the strategy part's holding",
      needs=("ENGINE_HOME",), severity="high")
def quantities(ctx: Context) -> None:
    _, docs = _day(ctx)
    for name, sig in docs.items():
        acts = sig.get("actions", [])
        odd = [a.get("ticker") for a in acts if not (isinstance(a.get("qty"), int) and not isinstance(a["qty"], bool) and a["qty"] > 0)]
        check(not odd, f"{name}: actions whose qty is not a whole number above 0: {odd}")
        pairs = [(a["ticker"], a["side"]) for a in acts]
        check(len(pairs) == len(set(pairs)), f"{name}: a ticker and side twice: {sorted({p for p in pairs if pairs.count(p) > 1})}")
        held = _held(sig)
        over = [a["ticker"] for a in _sold(sig) if a["ticker"] not in held or a["qty"] > held[a["ticker"]]["qty"]]
        check(not over, f"{name}: sells of more than held (a short in the strategy part): {over}", severity="high")


# run.py:355-363 and signal.py:46-51: notionalInr = qty x refPriceInr; estChargesInr from the portfolio's one cost model
# (portfolio/config/costs.json: STT, exchange charges, the SEBI fee and GST on both sides of a delivery trade, stamp duty on the buy),
# so a trade with a notional is never free.
@case("S1-EN-027", area="engine", angle="economist", title="Every order's notional and charges are priced",
      expected="refPriceInr > 0; notionalInr = qty x refPriceInr (a paisa per share aside); estChargesInr > 0 for every action",
      needs=("ENGINE_HOME",))
def notional_and_charges(ctx: Context) -> None:
    _, docs = _day(ctx)
    for name, sig in docs.items():
        for a in sig.get("actions", []):
            ref = a.get("refPriceInr")
            check(isinstance(ref, int | float) and ref > 0, f"{name}: {a['ticker']} has no reference price")
            check(abs(a["notionalInr"] - a["qty"] * ref) <= EPS_INR + 0.005 * a["qty"], f"{name}: {a['ticker']} notional is not qty x price")
            check(isinstance(a.get("estChargesInr"), int | float) and a["estChargesInr"] > 0, f"{name}: {a['ticker']} {a['side']} has no charges",
                  "the cost model charges STT, exchange charges and GST on both sides of a delivery trade")


# run.py:378-380 and portfolio nav_row: NAV = cash + positions at their closes; investedPct = positions / NAV, 4 places.
@case("S1-EN-028", area="engine", angle="economist", title="The NAV block adds up", needs=("ENGINE_HOME",), severity="high",
      expected="navInr = cashInr + positionsValueInr; investedPct = positionsValueInr / navInr to 4 places; positionsValueInr = the sum "
               "of qty x closeInr over positions (a paisa per share aside)")
def nav_adds_up(ctx: Context) -> None:
    _, docs = _day(ctx)
    for name, sig in docs.items():
        n = sig.get("nav") or {}
        nav, cash, pv = n.get("navInr"), n.get("cashInr"), n.get("positionsValueInr")
        check(all(isinstance(x, int | float) for x in (nav, cash, pv)), f"{name}: the NAV block has no figures")
        check(abs(nav - cash - pv) <= 2 * EPS_INR, f"{name}: NAV is not cash plus positions", severity="high")
        if nav:
            check(abs(n.get("investedPct", -1) - round(pv / nav, 4)) <= 1e-4, f"{name}: investedPct is not positions / NAV")
        pos = sig.get("positions", [])
        total = sum(p["qty"] * (p.get("closeInr") or 0.0) for p in pos)
        check(abs(total - pv) <= EPS_INR + 0.005 * sum(p["qty"] for p in pos), f"{name}: positionsValueInr is not the positions at their closes")


# risk/core/forced.py:18-36 and checks.py:225-232: the risk manager cuts holdings while invested is over cap x NAV (cap = limits.investedCapPct,
# manager.py:152) and caps buys at it, unless it warns CAP_NOT_REACHED; so after the day's orders the strategy part is inside the cap.
@case("S1-EN-029", area="engine", angle="economist", title="After the day's orders the invested share is inside the risk manager's cap",
      expected="positions value less the SELL notionals plus the BUY notionals is at most limits.investedCapPct x navInr (a rupee aside), "
               "unless the file warns CAP_NOT_REACHED, NO_CAPITAL, VALUED_AT_COST, STALE_CLOSE or NO_ROW or the account is halted",
      needs=("ENGINE_HOME",), severity="high")
def inside_the_cap(ctx: Context) -> None:
    _, docs = _day(ctx)
    for name, sig in docs.items():
        warn = " ".join(sig.get("warnings") or [])
        lim, n = sig.get("limits") or {}, sig["nav"]
        if any(w in warn for w in ("CAP_NOT_REACHED", "NO_CAPITAL", "VALUED_AT_COST", "STALE_CLOSE", "NO_ROW")) or lim.get("tradingState") == "halted":
            continue
        if not n.get("navInr"):
            continue
        after = n["positionsValueInr"] - sum(a["notionalInr"] for a in _sold(sig)) + sum(a["notionalInr"] for a in _bought(sig))
        check(after <= lim["investedCapPct"] * n["navInr"] + 1.0, f"{name}: invested after the day's orders is over the cap "
              f"({after / n['navInr']:.1%} against {lim['investedCapPct']:.1%})", "the cap cut and INVESTED_CAP must hold it", "high")


# run.py:268-273 (same_nav) and app/adapters/record.py:87-94: the signal's NAV and TWR index are the record's Valued row for the day: one figure.
@case("S1-EN-030", area="engine", angle="economist", title="The signal's NAV is the record's NAV for the day", severity="high",
      expected="for live, the shadow and each paper portfolio, navInr and twrIndex equal the record's Valued row for asOf",
      needs=("ENGINE_HOME", "PORTFOLIO_HOME"))
def nav_is_the_records(ctx: Context) -> None:
    asof, docs = _day(ctx)
    pairs = [(sig["portfolio"], asof) for sig in docs.values()]
    code = (
        "from portfolio.api import open_portfolio\n"
        f"pairs = {pairs!r}\nout = {{}}\n"
        "for name, day in pairs:\n"
        "    try:\n"
        "        with open_portfolio(name, readonly=True) as p:\n"
        "            v = p.book().valuations.get(day)\n"
        "        out[name] = None if v is None else [float(v.get('nav')), float(v.get('twrIndex'))]\n"
        "    except Exception as e:\n"
        "        out[name] = f'{type(e).__name__}'\n"
        "print(json.dumps(out))\n"
    )
    rec = ctx.api("portfolio", code)
    for name, sig in docs.items():
        row = rec.get(sig["portfolio"])
        check(isinstance(row, list), f"{name}: the record has no Valued row for {asof} ({row})", "the run writes it before the signal file", "high")
        check(abs(row[0] - sig["nav"]["navInr"]) <= EPS_INR, f"{name}: the signal's NAV is not the record's for {asof}", severity="high")
        check(abs(row[1] - sig["nav"]["twrIndex"]) <= 1e-9 * max(1.0, abs(row[1])), f"{name}: the signal's TWR index is not the record's")


# run.py:4-33, 214-217 and 653-678: a written day has the shadow's file (shadow.enabled) and each accepted paper entry's, under
# shadow/signals and paper/<label>/signals; the shadow follows the live entry (same strategy, version and settings).
@case("S1-EN-031", area="engine", angle="architect", title="A written day has the shadow's and each paper entry's file",
      expected="with the run ok, shadow/signals/signals_<asOf>.json exists (shadow enabled) with the live strategy, version and settings; "
               "each accepted paper entry has paper/<label>/signals/signals_<asOf>.json, portfolio paper-<label>, mode paper",
      needs=("ENGINE_HOME", "RISK_HOME"))
def shadow_and_paper(ctx: Context) -> None:
    asof, docs = _day(ctx)
    run = _status(ctx).get("run") or {}
    if run.get("asOf") != asof or run.get("status") != "ok":
        raise Skip(f"the newest run block is {run.get('status')} for {run.get('asOf')}, not ok for {asof}")
    live = docs["live"]
    if _engine_cfg()["shadow"]["enabled"]:
        sh = docs.get("shadow")
        check(sh is not None, f"no shadow signal file for {asof}")
        same = [k for k in ("name", "version", "settingsFile", "fingerprint") if sh["strategy"].get(k) != live["strategy"].get(k)]
        check(not same, f"the shadow's strategy differs from the live one in {same}", "the shadow follows the live entry (run.py:214)")
        check(sh.get("portfolio") == "shadow" and sh.get("mode") == "shadow", f"the shadow file says {sh.get('portfolio')}/{sh.get('mode')}")
    acc = _same_account(ctx, live)
    for entry in acc["paper"]:
        sig = docs.get(f"paper-{entry['label']}")
        check(sig is not None, f"no signal file for paper entry {entry['label']} on {asof}")
        check(sig["portfolio"] == f"paper-{entry['label']}" and sig["mode"] == "paper", f"paper {entry['label']}: {sig['portfolio']}/{sig['mode']}")


# run.py:163-172 and risk ADR 0014 (CLAUDE.md: accept records each strategy's code fingerprint): the code that ran is the code accepted;
# run.py:557-565: if the code changed since, the next run (and app check) stops naming it.
@case("S1-EN-032", area="engine", angle="security", title="The live strategy's code is the code accepted, or the Engine refuses it",
      expected="the signal's strategy fingerprint equals the accepted fingerprint; if STRATEGY_HOME's code differs now, app check exits 1 "
               "naming the strategy", needs=("ENGINE_HOME", "RISK_HOME", "STRATEGY_HOME"), severity="high")
def code_lock(ctx: Context) -> None:
    path, sig = _latest(ctx)
    acc = _same_account(ctx, sig)
    name, fp = sig["strategy"]["name"], sig["strategy"]["fingerprint"]
    check(acc["fingerprints"].get(name) == fp, f"{path.name}: {name}'s fingerprint is not the one accepted", "the code lock must stop it", "high")
    r = ctx.run("strategy_sdk", "fingerprint", name)
    check(r.code == 0, f"strategy_sdk fingerprint {name} exited {r.code}")
    if r.out.strip() != fp:
        c = ctx.run("app", "check", timeout=300)
        check(c.code == 1 and name in c.text, f"{name}'s code changed since accept but app check exited {c.code}", severity="high")


# run.py:35-40 and 580-581: finished_<asOf>.json names the live signal file by its SHA-256 and the run's id; app/health.py:172-185.
@case("S1-EN-033", area="engine", angle="data", title="The day's finished mark names the live file the run wrote", severity="high",
      expected="for the newest finished day, its liveSha256 is the live file's SHA-256 and its runId the file's", needs=("ENGINE_HOME",))
def finished_mark(ctx: Context) -> None:
    folder = _home(ctx) / "signals"
    done = sorted(folder.glob("finished_????-??-??.json"))
    if not done:
        raise Skip("no finished day yet")
    mark = _read(done[-1])
    live = folder / f"signals_{mark.get('asOf')}.json"
    check(live.is_file(), f"{done[-1].name} names {live.name}, which is not there", severity="high")
    check(hashlib.sha256(live.read_bytes()).hexdigest() == mark.get("liveSha256"), f"{live.name} changed after the run finished it",
          "the file Deba trades from must be the one the run wrote", "high")
    check(_read(live).get("runId") == mark.get("runId"), f"{done[-1].name} and {live.name} name different runs")


# run.py:651-652, 698, 702-706: the run block's counts, files and figures are the live file's.
@case("S1-EN-034", area="engine", angle="support", title="The status file's run block matches the day it wrote",
      expected="for an ok or partial run: signalsFile and reportFile exist; signals, riskSells and rebalance equal the live file's; "
               "lastGoodAsOf is asOf", needs=("ENGINE_HOME",))
def run_block(ctx: Context) -> None:
    run = _status(ctx).get("run")
    if not run:
        raise Skip("no run block yet")
    if run.get("status") not in ("ok", "partial"):
        raise Skip(f"the last run is {run.get('status')} for {run.get('asOf')} (S1-EN-048 and the health cases report it)")
    home = _home(ctx)
    sig = _read(home / run["signalsFile"])
    check((home / run.get("reportFile", "missing")).is_file(), f"reportFile {run.get('reportFile')!r} is not there")
    check(run.get("signals") == len(sig["actions"]), "the run block's signals count is not the file's action count")
    check(run.get("riskSells") == len(sig["riskSells"]), "the run block's riskSells count is not the file's")
    check(run.get("rebalance") == bool((sig.get("plan") or {}).get("rebalance")), "the run block's rebalance is not the plan's")
    check(run.get("lastGoodAsOf") == run.get("asOf") == sig["asOf"], f"lastGoodAsOf {run.get('lastGoodAsOf')}, asOf {run.get('asOf')}, file {sig['asOf']}")
    check(run.get("account") == sig.get("account"), "the run block's account version is not the signal file's")


# app/adapters/page.py:1-10, 107-124: one page per day from the signal files, every portfolio in order, readable with no script,
# stylesheet file or network; everything from a file escaped.
@case("S1-EN-035", area="engine", angle="security", title="The day's HTML page is self-contained and shows every portfolio",
      expected="reports/report_<asOf>.html exists, headed with asOf, a section per signal file of the day, and no <script>, <link>, src= "
               "or http(s) address", needs=("ENGINE_HOME",))
def day_page(ctx: Context) -> None:
    asof, docs = _day(ctx)
    page = _home(ctx) / "reports" / f"report_{asof}.html"
    if not page.is_file() and not (_home(ctx) / "signals" / f"finished_{asof}.json").is_file():
        raise Skip(f"the run of {asof} has not finished")
    check(page.is_file(), f"no report_{asof}.html although the day finished", "report_line writes it before the finished mark")
    text = page.read_text(encoding="utf-8")
    check(f"<h1>Daily run {asof}</h1>" in text, "the page has no 'Daily run <asOf>' heading")
    for sig in docs.values():
        check(f"<h2>{sig['portfolio']}:" in text, f"the page has no section for {sig['portfolio']}")
    bad = [t for t in ("<script", "<link", " src=", "http://", "https://", "<iframe") if t in text.lower()]
    check(not bad, f"the page holds {bad}", "a page from files holds no script, stylesheet link or address", "high")


# CLAUDE.md ("never log or store a secret"): nothing the Engine writes holds a secret the PC has.
@case("S1-EN-036", area="engine", angle="security", severity="high", title="No secret in anything the Engine wrote",
      expected="no file under ENGINE_HOME (signals, reports, logs, status, nav, backups) contains the value of a secret the PC holds",
      needs=("ENGINE_HOME",))
def no_secret_written(ctx: Context) -> None:
    secrets = _secrets(ctx)
    if not secrets:
        raise Skip("this PC holds no secret to look for")
    home, hits = _home(ctx), []
    for p in home.rglob("*"):
        if p.is_file() and p.suffix.lower() in (".json", ".html", ".log", ".csv", ".txt") and p.stat().st_size < 64 * 1024**2:
            text = p.read_text(encoding="utf-8", errors="replace")
            if any(s in text for s in secrets):
                hits.append(p.relative_to(home).as_posix())
    check(not hits, f"a secret is written in {hits[:5]}", "find what wrote it and stop it; rotate the secret", "high")


# app/fileio.py:52-67 (a temp file is removed on any failure) and :156-182 (a lock is removed by its holder): nothing is left behind.
@case("S1-EN-037", area="engine", angle="chaos", title="No temp file or dead lock is left in ENGINE_HOME",
      expected="no *.tmp file under ENGINE_HOME; a .lock there holds a running process's id", needs=("ENGINE_HOME",))
def no_leftovers(ctx: Context) -> None:
    home = _home(ctx)
    temps = [p.relative_to(home).as_posix() for p in home.rglob("*.tmp")]
    check(not temps, f"temp files left: {temps[:5]}", "the atomic writer removes its temp file on failure")
    lock = home / ".lock"
    if lock.is_file():
        text = lock.read_text(encoding="utf-8").strip()
        check(text.isdigit() and _alive(ctx, int(text)), f".lock holds {'a dead process id' if text.isdigit() else 'no process id'}",
              "the run that held it died; the next run takes it over", "low")


# run.py:495-515 (housekeeping): backups older than 30 days and signal files older than signals.retentionWeeks are purged by each run.
@case("S1-EN-038", area="engine", angle="data", title="Old backups and signal files are purged",
      expected="no backup folder dated before the last run's runDate - 30 days and no live signal or finished file dated before its asOf - "
               "retentionWeeks weeks", needs=("ENGINE_HOME",))
def retention(ctx: Context) -> None:
    run = _status(ctx).get("run") or {}
    if run.get("status") not in ("ok", "partial"):
        raise Skip("no ok run yet: housekeeping runs with one")
    home = _home(ctx)
    cut_backup = (date.fromisoformat(run["runDate"]) - timedelta(days=30)).isoformat()
    old = [p.name for p in (home / "backup").glob("*") if DATE.match(p.name) and p.name[:10] < cut_backup]
    check(not old, f"backups not purged: {old[:5]}")
    weeks = _engine_cfg()["signals"]["retentionWeeks"]
    cut = (date.fromisoformat(run["asOf"]) - timedelta(weeks=weeks)).isoformat()
    stale = [p.name for p in (home / "signals").glob("*_????-??-??*.json") if (m := DATE.search(p.name)) and m.group() < cut]
    check(not stale, f"signal files past {weeks} weeks kept: {stale[:5]}")


# app/services/evaluate.py:90-105: positions_daily.csv gets each day's rows once (old rows of the day replaced); dates are sessions Run valued.
@case("S1-EN-039", area="engine", angle="data", title="positions_daily.csv has one row per day and ticker on trading days",
      expected="no (date, ticker) twice; every date a trading day in the store's calendar; none after the last evaluation's asOf",
      needs=("ENGINE_HOME", "MARKETDATA_HOME"))
def positions_daily(ctx: Context) -> None:
    path = _home(ctx) / "nav" / "positions_daily.csv"
    if not path.is_file():
        raise Skip("no positions_daily.csv yet")
    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    keys = [(r["date"], r["ticker"]) for r in rows]
    twice = sorted({k for k in keys if keys.count(k) > 1})
    check(not twice, f"rows twice: {[f'{d} {t}' for d, t in twice[:5]]}", "evaluate replaces a day's rows, never appends them twice")
    days = sorted({r["date"] for r in rows})
    if days:
        cal = _calendar(ctx, days)
        bad = [d for d in days if not cal["trading"].get(d)]
        check(not bad, f"rows dated on non-trading days: {bad[:5]}")
        ev = _status(ctx).get("evaluate") or {}
        check(not ev.get("asOf") or days[-1] <= ev["asOf"], f"rows for {days[-1]}, after the last evaluation's {ev.get('asOf')}")


# app/services/evaluate.py:1-6, 53-55, 111, 114-136: on the week's last trading session the evaluation writes stats_<asOf>.json and tax_<fy>.json.
@case("S1-EN-040", area="engine", angle="economist", title="The week's last session has its statistics and tax estimate",
      expected="when the last evaluation (ok) is on its week's last trading session, reports/stats_<asOf>.json exists with an inception "
               "window and a tax_<fy>.json exists", needs=("ENGINE_HOME", "MARKETDATA_HOME"))
def weekly_stats(ctx: Context) -> None:
    ev = _status(ctx).get("evaluate") or {}
    asof = ev.get("asOf")
    if ev.get("status") != "ok" or not asof:
        raise Skip(f"the last evaluation is {ev.get('status')} for {asof}")
    cal = _calendar(ctx, [asof])
    if date.fromisoformat(cal["next"][asof]).isocalendar()[:2] == date.fromisoformat(asof).isocalendar()[:2]:
        raise Skip(f"{asof} is not its week's last session")
    stats = _home(ctx) / "reports" / f"stats_{asof}.json"
    check(stats.is_file(), f"no stats_{asof}.json on the week's last session", "evaluate.weekly writes it")
    check("inception" in (_read(stats).get("windows") or {}), f"stats_{asof}.json has no inception window")
    check(any((_home(ctx) / "reports").glob("tax_*.json")), "no tax_<fy>.json in reports")


# app/services/evaluate.py:76-79: an evaluation runs only on a day Run wrote; so the last ok evaluation's day has its live signal file.
@case("S1-EN-041", area="engine", angle="architect", title="The last evaluation's day has the live signals it evaluated",
      expected="signals/signals_<evaluate asOf>.json exists with status ok or check_failed", needs=("ENGINE_HOME",))
def evaluation_follows_run(ctx: Context) -> None:
    ev = _status(ctx).get("evaluate") or {}
    if ev.get("status") != "ok":
        raise Skip(f"the last evaluation is {ev.get('status')}")
    path = _home(ctx) / "signals" / f"signals_{ev['asOf']}.json"
    check(path.is_file() and _read(path).get("status") in DONE, f"the evaluation of {ev['asOf']} has no written live signal file")


# CONVENTIONS §4 and app/services/stage.py:88: a stage logs to ENGINE_HOME/logs/<package>_<stage>_<IST date>.log (the run: live_run_<date>.log).
@case("S1-EN-042", area="engine", angle="support", title="The last run's log is where the guide says", needs=("ENGINE_HOME",),
      expected="ENGINE_HOME/logs holds live_run_<date>.log for the last run's runDate (or the day before, for a run that crossed midnight)")
def run_log(ctx: Context) -> None:
    run = _status(ctx).get("run")
    if not run:
        raise Skip("no run block yet")
    day = date.fromisoformat(run["runDate"])
    logs = _home(ctx) / "logs"
    names = [f"live_run_{d.isoformat()}.log" for d in (day, day - timedelta(days=1))]
    check(any((logs / n).is_file() for n in names), f"none of {names} in {logs}", "the guide sends Deba there (doc/app/guide.md §7)")


# run.py:115-116: a run whose year has no holiday in the store's calendar fails ("a holiday would look like a trading day"). In December
# the next run may already be in the next year.
@case("S1-EN-043", area="engine", angle="data", severity="high", title="The calendar holds this year's holidays, and next year's in December",
      expected="the store's calendar lists at least one holiday in the current year, and from December on in the next year too",
      needs=("MARKETDATA_HOME",))
def holidays_ahead(ctx: Context) -> None:
    hol = _calendar(ctx)["holidays"]
    today = now_ist().date()
    for y in [today.year] + ([today.year + 1] if today.month == 12 else []):
        check(any(h.startswith(f"{y}-") for h in hol), f"the store's calendar has no holiday in {y}",
              f"store NSE's {y} holiday list before the first run of {y}, or that run fails", "high")


# calendar.last_final_session (marketdata/core/calendar.py:58-68) with common.SESSION_FINAL 20:00: the Engine's asOf around midnight IST.
@case("S1-EN-044", area="engine", angle="market", title="The run's day does not move at midnight IST", needs=("MARKETDATA_HOME",),
      expected="for the newest final session D: at 19:59:59 IST on D the run takes the session before D; at 20:00, 23:59:59 and at "
               "00:00:01 the next calendar day it takes D; the same 00:00:01 instant given in UTC gives D too", severity="high")
def midnight(ctx: Context) -> None:
    code = (
        "from datetime import datetime, time, timedelta, timezone\n"
        "from app.adapters import market\n"
        "from app.core.clock import IST\n"
        "from app.services.common import SESSION_FINAL\n"
        "try:\n"
        "    cal = market.calendar(market.open_market())\n"
        "except Exception as e:\n"
        "    print(json.dumps({'error': f'{type(e).__name__}: {e}'[:300]}))\n"
        "    raise SystemExit(0)\n"
        "d = cal.last_final_session(datetime.now(IST), SESSION_FINAL)\n"
        "prev = d - timedelta(days=1)\n"
        "while not cal.is_trading_day(prev):\n"
        "    prev -= timedelta(days=1)\n"
        "def at(day, t):\n"
        "    return cal.last_final_session(datetime.combine(day, t, IST), SESSION_FINAL).isoformat()\n"
        "night = datetime.combine(d + timedelta(days=1), time(0, 0, 1), IST)\n"
        "print(json.dumps({'d': d.isoformat(), 'prev': prev.isoformat(), '19:59:59': at(d, time(19, 59, 59)), '20:00': at(d, time(20, 0)),\n"
        "                  '23:59:59': at(d, time(23, 59, 59)), '00:00:01': at(d + timedelta(days=1), time(0, 0, 1)),\n"
        "                  'UTC': cal.last_final_session(night.astimezone(timezone.utc), SESSION_FINAL).isoformat()}))\n"
    )
    out = ctx.api("app", code)
    if "error" in out:
        raise Skip(f"the market data store did not open: {out['error']}")
    d = out["d"]
    check(out["19:59:59"] == out["prev"], f"at 19:59:59 on {d} the run takes {out['19:59:59']}, not the session before ({out['prev']})", severity="high")
    for k in ("20:00", "23:59:59", "00:00:01", "UTC"):
        check(out[k] == d, f"at {k} the run takes {out[k]}, not {d}", "the day is IST's, whatever the clock's zone", "high")


# app/health.py:1-9, 220-233 and the health contract (health/core/model.py): app health --json is one report; its exit is the worst check's.
@case("S1-EN-045", area="engine", angle="support", title="app health on Beast meets the health contract", needs=("ENGINE_HOME",),
      expected="one JSON report, schema health/1, layer engine, mode beast, paths [ENGINE_HOME]; exit 0 for ok or degraded, 1 failed, "
               "3 unknown, the worst check's; within the health layer's 60 s")
def app_health(ctx: Context) -> None:
    r = ctx.run("app", "health", "--json", timeout=300)
    doc = r.json()
    head = (doc.get("schema"), doc.get("layer"), doc.get("mode"))
    check(head == ("health/1", "engine", "beast"), f"report head {head}")
    check([str(Path(p)) for p in doc.get("paths", [])] == [str(_home(ctx).resolve())], f"paths {doc.get('paths')}")
    worst = max((c["status"] for c in doc["checks"]), key=RANK.__getitem__)
    check(r.code == HEALTH_CODES[worst], f"exit {r.code} but the worst check is {worst}")
    check(r.seconds < 60, f"app health took {r.seconds:.0f} s; the health layer stops it at 60 s", "keep it inside the limit")


# app/health.py:37-51, 57-102: on Beast the Engine is ready: its home ok, every stage's --check ok, on Windows its three tasks installed.
@case("S1-EN-046", area="engine", angle="support", title="app health says the Engine is ready", needs=("ENGINE_HOME",), severity="high",
      expected="the checks engine home and stage checks are ok; on Windows scheduled tasks is ok")
def app_ready(ctx: Context) -> None:
    doc = ctx.run("app", "health", "--json", timeout=300).json()
    for name in ("engine home", "stage checks", *(["scheduled tasks"] if WINDOWS else [])):
        c = _check_named(doc["checks"], name)
        check(c.get("status") == "ok", f"{name}: {c.get('status')}: {str(c.get('detail'))[:200]}")


# app/health.py:172-185: intact is ok only when the newest finished mark's SHA-256 is the live file's; recomputed here on its own.
@case("S1-EN-047", area="engine", angle="data", title="app health's intact check agrees with the files", needs=("ENGINE_HOME",),
      expected="the 'live signal file' check is ok exactly when the newest finished mark's liveSha256 is the SHA-256 of its live file "
               "(degraded when no day finished)")
def intact_agrees(ctx: Context) -> None:
    doc = ctx.run("app", "health", "--json", timeout=300).json()
    got = _check_named(doc["checks"], "live signal file")
    check(got, "no 'live signal file' check")
    folder = _home(ctx) / "signals"
    done = sorted(folder.glob("finished_????-??-??.json"))
    if not done:
        check(got["status"] == "degraded", f"no finished day but the check is {got['status']}")
        return
    mark = json.loads(done[-1].read_text(encoding="utf-8"))
    live = folder / f"signals_{mark['asOf']}.json"
    same = live.is_file() and hashlib.sha256(live.read_bytes()).hexdigest() == mark.get("liveSha256")
    check((got["status"] == "ok") == same, f"the check says {got['status']} but the live file {'matches' if same else 'does not match'}")


# app/health.py:105-130: each stage's freshness is its block in risk_status.json against the newest closed window: ok for ok, degraded
# for partial, failed for failed or an older day.
@case("S1-EN-048", area="engine", angle="support", title="app health's freshness agrees with the status file", needs=("ENGINE_HOME",),
      expected="for each 'last <stage>' check with a day: ok only when the block is ok and its day is the expected one or later; degraded "
               "only for partial; the day it names is the block's asOf (or runDate)")
def fresh_agrees(ctx: Context) -> None:
    doc = ctx.run("app", "health", "--json", timeout=300).json()
    status = _status(ctx)
    for c in doc["checks"]:
        if not c["name"].startswith("last ") or "day" not in c.get("data", {}):
            continue
        block = status.get(c["name"][5:]) or {}
        day = str(block.get("asOf") or block.get("runDate") or "")
        check(c["data"]["day"] == day, f"{c['name']} names {c['data']['day']}, the status file {day}")
        want = "failed" if day < c["data"]["expected"] else {"ok": "ok", "partial": "degraded"}.get(block.get("status"), "failed")
        check(c["status"] == want, f"{c['name']} is {c['status']}, the status file says {block.get('status')} for {day}")


# run.py:90 (design): the daily run gives its signals within 5 minutes; run_time_line keeps the time as runSeconds.
@case("S1-EN-049", area="engine", angle="performance", title="The last run kept to the 5-minute budget", needs=("ENGINE_HOME",),
      expected="the run block's runSeconds is at most 300", severity="low")
def run_budget(ctx: Context) -> None:
    run = _status(ctx).get("run") or {}
    if "runSeconds" not in run:
        raise Skip("the last run wrote no signals, so it has no run time")
    check(run["runSeconds"] <= 300, f"the last run took {run['runSeconds']:.0f} s against the 300-second budget")


# CLAUDE.md ("python -m app run|surveillance|evaluate. Use --check first (no network, no writes)"): a dead proxy changes nothing.
@case("S1-EN-050", area="engine", angle="chaos", title="app check gives the same answer with the network down",
      expected="with HTTP(S)_PROXY pointing at a closed port, app check exits as it does without, about as fast", needs=("ENGINE_HOME",))
def check_offline(ctx: Context) -> None:
    plain = ctx.run("app", "check", timeout=300)
    dead = "http://127.0.0.1:9"
    off = ctx.run("app", "check", env=ctx.env(HTTP_PROXY=dead, HTTPS_PROXY=dead, http_proxy=dead, https_proxy=dead), timeout=300)
    check(off.code == plain.code, f"exit {off.code} with the network down, {plain.code} with it up", "--check must need no network")
    check(off.seconds < plain.seconds + 30, f"{off.seconds:.0f} s with the network down against {plain.seconds:.0f} s: something waits on it")


# ============================================================================================================================
# The Engine in the sandbox: private copies per case
# ============================================================================================================================

# app/cli.py:42-52 and app/__main__.py:85-87: no command or an unknown one is a usage error (1); --help is 0.
@case("S1-EN-060", area="engine", angle="support", writes=True, title="app with no command, an unknown one or --help",
      expected="no command: exit 1 with usage; 'app nosuch': exit 1; 'app --help': exit 0 listing every command")
def app_usage(ctx: Context) -> None:
    for args, code in (((), 1), (("nosuch",), 1), (("--help",), 0)):
        r = ctx.run("app", *args)
        check(r.code == code, f"app {' '.join(args)} exited {r.code}, not {code}")
    out = ctx.run("app", "--help").out
    check(all(w in out for w in ("run", "surveillance", "evaluate", "check", "status", "schedule", "health")), "--help does not list every command")


# app/cli.py and tests/app/test_cli_contract.py: a mistyped --check is a usage error before anything runs: no lock, log or write.
@case("S1-EN-061", area="engine", angle="support", writes=True, title="A mistyped --check runs nothing",
      expected="app run --chek exits 1 with the usage and nothing in the copies of the homes changes")
def mistyped_check(ctx: Context) -> None:
    w = World(ctx)
    before = {v: _tree(p, ()) for v, p in w.homes.items() if v != "MARKETDATA_HOME"}
    r = w.app("run", "--chek", timeout=120)
    check(r.code == 1 and "usage:" in r.err, f"exit {r.code}, stderr {r.err.strip()[:200]!r}")
    for v, t in before.items():
        check(not _changed(t, _tree(w.homes[v], ())), f"{v} changed: {_changed(t, _tree(w.homes[v], ()))[:5]}", severity="high")


# CONVENTIONS §2 (--check: no network, no writes) and run.py:529-538: the run's --check loads every entry and the cash flows, writes nothing.
@case("S1-EN-062", area="engine", angle="architect", writes=True, title="app run --check passes and writes nothing",
      expected="on accepted copies, app run --check exits 0 ('run: check ok') and no file in the five homes changes, no log made",
      severity="high")
def run_check_writes_nothing(ctx: Context) -> None:
    w = World(ctx)
    p = w.probe()
    if p["accepted"] is not True:
        raise Skip(f"the sandbox account is not accepted: {p['accepted'][:150]}")
    before = {v: _tree(path, ()) for v, path in w.homes.items()}
    r = w.app("run", "--check", timeout=600)
    check(r.code == 0 and "run: check ok" in r.out, f"exit {r.code}: {r.err.strip()[-300:]}")
    for v, t in before.items():
        check(not _changed(t, _tree(w.homes[v], ())), f"--check changed {v}: {_changed(t, _tree(w.homes[v], ()))[:5]}", severity="high")


# CONVENTIONS §3 (a lock with a live PID is never taken over) and CLAUDE.md exit table: 2 busy, nothing done.
@case("S1-EN-063", area="engine", angle="chaos", writes=True, title="A run lock held by a live process gives exit 2",
      expected="with ENGINE_HOME/.lock holding a running process's id, app run exits 2 naming that process; no signal, status or record "
               "file changes and the other run's lock stays", severity="high")
def lock_live(ctx: Context) -> None:
    w = World(ctx)
    holder = _lock_holder()
    try:
        time.sleep(3)  # the lock is written well after the holder started: never read as a reused id
        (w.engine / ".lock").write_text(str(holder.pid), encoding="utf-8")
        before = {v: _tree(w.homes[v]) for v in ("ENGINE_HOME", "PORTFOLIO_HOME", "RISK_HOME")}
        r = w.app("run", timeout=300)
        check(r.code == 2, f"exit {r.code}: {r.text.strip()[-300:]}", "a live holder is busy, whatever its age", "high")
        check(str(holder.pid) in r.text, "the busy message does not name the holder's process id")
        for v, t in before.items():
            changed = [c for c in _changed(t, _tree(w.homes[v])) if c != ".lock"]
            check(not changed, f"{v} changed while busy: {changed[:5]}", severity="high")
        check((w.engine / ".lock").read_text(encoding="utf-8") == str(holder.pid), "the busy run removed or changed the other run's lock", severity="high")
    finally:
        holder.kill()
        holder.wait()


# CONVENTIONS §3: a lock whose process has ended is stale, taken over with a warning naming the old holder (routed to the stage's log).
@case("S1-EN-064", area="engine", angle="chaos", writes=True, title="A run lock left by a dead process is taken over",
      expected="app run does not exit 2; its log says 'took over stale lock' naming the dead process; no .lock is left afterwards")
def lock_dead(ctx: Context) -> None:
    w = World(ctx)
    pid = _dead_pid()
    (w.engine / ".lock").write_text(str(pid), encoding="utf-8")
    r = w.app("run", timeout=RUN_S)
    check(r.code != 2, f"exit 2 on a dead process's lock: {r.text.strip()[-200:]}", "a dead holder's lock is stale", "high")
    log = w.log()
    check("took over stale lock" in log and str(pid) in log, "the log does not name the stale lock and its process")
    check(not (w.engine / ".lock").exists(), "a .lock is left after the run")


# CLAUDE.md exit table, code 2: "If the message says to remove a file 'if no run is going' (an old-format lock ...), delete that file".
@case("S1-EN-065", area="engine", angle="support", writes=True, title="An old-format lock written since the boot says what to do",
      expected="with a .lock holding no process id, app run exits 2 and its message says to remove that file if no run is going")
def lock_old_format(ctx: Context) -> None:
    w = World(ctx)
    (w.engine / ".lock").write_text("locked\n", encoding="utf-8")
    r = w.app("run", timeout=300)
    check(r.code == 2, f"exit {r.code}: {r.text.strip()[-200:]}")
    check("if no run is going" in r.text, f"the message gives no way out: {r.text.strip()[-200:]!r}", "name the file and when to delete it")


def _store_opens(w: World) -> dict:
    """The probe, with a Skip when the copies' store does not open: every run reads the calendar before anything else (run.py:549-552)."""
    p = w.probe()
    if "storeError" in p:
        raise Skip(f"the sandbox store does not open: {p['storeError']}")
    return p


def _change_account(w: World) -> None:
    acc = w.homes["RISK_HOME"] / "account.json"
    if not acc.is_file():
        raise Skip("the sandbox RISK_HOME has no account.json")
    acc.write_bytes(acc.read_bytes() + b"\n")  # one more line end: a file that is not the accepted bytes


# run.py:4-11, 557-565 and CLAUDE.md risk section: a changed account.json stops the run (exit 1), the digest line ACCOUNT_NOT_ACCEPTED,
# checked before the done-day check, nothing written.
@case("S1-EN-066", area="engine", angle="support", writes=True, severity="high", title="An account changed since accept stops the run",
      expected="app run exits 1; the log's digest has ACCOUNT_NOT_ACCEPTED; the run block is failed; no signal or record file changes; "
               "app run --check exits 1 too")
def account_not_accepted(ctx: Context) -> None:
    w = World(ctx)
    _store_opens(w)
    _change_account(w)
    sig_before, rec_before = _tree(w.engine / "signals"), _tree(w.homes["PORTFOLIO_HOME"])
    r = w.app("run", timeout=600)
    check(r.code == 1, f"exit {r.code}", "a changed account is a refusal", "high")
    check("ACCOUNT_NOT_ACCEPTED" in w.log(), "the digest (in the log, mail unset) has no ACCOUNT_NOT_ACCEPTED line")
    check((w.status().get("run") or {}).get("status") == "failed", "the run block is not failed")
    check(not _changed(sig_before, _tree(w.engine / "signals")), "signal files changed", severity="high")
    check(not _changed(rec_before, _tree(w.homes["PORTFOLIO_HOME"])), "the portfolio record changed", severity="high")
    c = w.app("run", "--check", timeout=600)
    check(c.code == 1, f"app run --check exited {c.code} on a changed account")


# run.py:163-172 (code lock before any import) and CLAUDE.md: a changed strategy folder is used only after accept; until then the run stops.
@case("S1-EN-067", area="engine", angle="security", writes=True, severity="high", title="Strategy code changed since accept stops the run",
      expected="app run exits 1 with ACCOUNT_NOT_ACCEPTED naming the live strategy; no signal file changes")
def code_changed(ctx: Context) -> None:
    w = World(ctx)
    _store_opens(w)
    files = _live_files(w.engine)
    if not files:
        raise Skip("the sandbox engine has no live signal file to name the strategy")
    name = _read(files[-1])["strategy"]["name"]
    folder = w.homes["STRATEGY_HOME"] / name
    py = sorted(folder.glob("*.py"))
    if not py:
        raise Skip(f"the sandbox STRATEGY_HOME has no {name} code")
    target = folder / "strategy.py" if (folder / "strategy.py").is_file() else py[0]
    target.write_text(target.read_text(encoding="utf-8") + "\n# changed by the review campaign\n", encoding="utf-8")
    before = _tree(w.engine / "signals")
    r = w.app("run", timeout=600)
    check(r.code == 1, f"exit {r.code}", "the code lock must refuse unaccepted code", "high")
    log = w.log()
    check("ACCOUNT_NOT_ACCEPTED" in log and name in log, "the digest does not say ACCOUNT_NOT_ACCEPTED naming the strategy")
    check(not _changed(before, _tree(w.engine / "signals")), "signal files changed", severity="high")


# app/services/common.py:153-155 and CLAUDE.md Gotchas: only while engine.json has "placeholders": true does the live run refuse to start.
@case("S1-EN-068", area="engine", angle="support", writes=True, title="placeholders true stops the run only",
      expected="app run and app run --check exit 1 naming the placeholders; surveillance and evaluate --check exit 0")
def placeholders_true(ctx: Context) -> None:
    w = World(ctx, engine={"placeholders": True})
    r = w.app("run", timeout=300)
    check(r.code == 1 and "placeholders" in (r.text + w.log()), f"app run exited {r.code} without naming the placeholders")
    c = w.app("run", "--check", timeout=300)
    check(c.code == 1 and "placeholders" in c.text, f"app run --check exited {c.code}: {c.err.strip()[-200:]}")
    for stage in ("surveillance", "evaluate"):
        s = w.app(stage, "--check", timeout=300)
        check(s.code == 0, f"{stage} --check exited {s.code} with placeholders true: {s.err.strip()[-200:]}")


# mailer.py:16-22 and CLAUDE.md ("Unset SMTP just skips email"): a placeholder mail block skips the digest, logged, never fails the run.
@case("S1-EN-069", area="engine", angle="support", writes=True, title="An unset mail block skips the digest and says so",
      expected="a run that ends with a digest (here: a changed account) logs 'Mail not configured; digest not sent' with the digest, "
               "and exits for its own reason (1), not a mail error")
def mail_unset(ctx: Context) -> None:
    w = World(ctx)
    _store_opens(w)
    _change_account(w)
    r = w.app("run", timeout=600)
    check(r.code == 1, f"exit {r.code}")
    log = w.log()
    check("Mail not configured; digest not sent" in log, "the log does not say the digest was not sent")
    check("Digest email failed" not in log, "a mail was tried with the placeholders")


# run.py:12-14, market.missing (adapters/market.py:109-125) and CLAUDE.md exit table: a store behind the day is a gate (exit 3, retried);
# the window's last try exits 1 naming it (app.core.window). Nothing is written either way; a gate writes no status.
@case("S1-EN-070", area="engine", angle="chaos", writes=True, severity="high", title="A store behind the day is a gate, never a run",
      expected="with the day's bars gone from a store copy, app run exits 3 (1 on the window's last try, its digest saying no signals for "
               "the day); no signal or record file changes; on exit 3 the status file is unchanged")
def store_behind(ctx: Context) -> None:
    w = World(ctx)
    p = _store_opens(w)
    if p["accepted"] is not True:
        raise Skip("the sandbox account is not accepted: the run stops at the account first")
    asof = p["asof"]
    w.homes["MARKETDATA_HOME"] = _store_copy(ctx, "DELETE FROM bars WHERE date >= ?::DATE", asof)
    w.fresh_day(asof)
    before = {v: _tree(w.homes[v]) for v in ("ENGINE_HOME", "PORTFOLIO_HOME")}
    r = w.app("run", timeout=RUN_S)
    want = 1 if p["final"] else 3
    check(r.code == want, f"exit {r.code}, expected {want} ({'the last try' if p['final'] else 'a retry'}): {r.text.strip()[-200:]}",
          "a store that is behind is a gate, never a run on old data", "high")
    for v, t in before.items():
        changed = [c for c in _changed(t, _tree(w.homes[v])) if c not in ("risk_status.json", ".lock")]
        check(not changed, f"{v} changed on a store behind: {changed[:5]}", severity="high")
    if want == 3:
        check(_tree(w.engine).get("risk_status.json") == before["ENGINE_HOME"].get("risk_status.json"), "a gate wrote the status file")
    else:
        check("no signals for" in w.log(), "the last try's digest does not say there are no signals for the day")


# CLAUDE.md Gotchas: until the store holds the day's surveillance lists buys are blocked as NO_SURVEILLANCE_DATA; run.py:771-772 says so
# in the digest. (Written to the docs: the risk manager judges age against account.json surveillance.maxListAgeDays.)
@case("S1-EN-071", area="engine", angle="market", writes=True, severity="high", title="Without the day's surveillance lists no buy goes out",
      expected="with the day's lists gone from a store copy the run still writes the day (exit 0), surveillance.status is not ok, there "
               "is no BUY action, and the digest says new buys are blocked")
def lists_missing(ctx: Context) -> None:
    w = World(ctx)
    p = w.ready()
    asof = p["asof"]
    if asof not in p.get("surveillanceDays", []):
        raise Skip(f"the sandbox store has no surveillance lists for {asof} to take away")
    w.homes["MARKETDATA_HOME"] = _store_copy(ctx, "DELETE FROM surveillance WHERE date >= ?::DATE", asof)
    w.fresh_day(asof)
    r = w.app("run", timeout=RUN_S)
    check(r.code == 0, f"exit {r.code}: {r.text.strip()[-300:]}", "stale lists block buys; they never stop the run (CLAUDE.md)")
    sig = _read(w.engine / "signals" / f"signals_{asof}.json")
    check(sig["surveillance"]["status"] != "ok", f"surveillance.status is {sig['surveillance']['status']} with the day's lists gone")
    acc = _accepted(ctx, env=w.env())
    check(not _bought(sig), f"{len(_bought(sig))} buy(s) approved on lists a session old (account maxListAgeDays {acc.get('maxListAgeDays')}) "
          "while the digest says new buys are blocked", "make the digest and CLAUDE.md say what the risk manager did, or block them", "high")
    check("new buys blocked" in w.log(), "the digest does not say new buys are blocked")


# app/services/surveillance.py:39-58: the stage is a no-op on a non-trading day, a gate (exit 3) until the store holds the day's lists, and
# reports the counts once it does (no last-attempt rule: CLAUDE.md exit table).
@case("S1-EN-072", area="engine", angle="support", writes=True, title="app surveillance waits for the day's lists",
      expected="today not a trading day: exit 0; today a trading day without its lists in the store: exit 3 naming the day; with them: "
               "exit 0")
def surveillance_stage(ctx: Context) -> None:
    w = World(ctx)
    today = now_ist().date().isoformat()
    cal = _calendar(ctx, [today], env=w.env())
    p = w.probe()
    r = w.app("surveillance", timeout=600)
    if not cal["trading"][today]:
        check(r.code == 0, f"exit {r.code} on a non-trading day")
    elif today not in p.get("surveillanceDays", []):
        check(r.code == 3 and today in r.text, f"exit {r.code} with no {today} lists in the store: {r.text.strip()[-200:]}")
    else:
        check(r.code in (0, 3), f"exit {r.code}")


# app/adapters/market.py:25-37 (NoStore: no retry fixes it): no store is exit 1 with one line naming the path and the backfill.
@case("S1-EN-073", area="engine", angle="support", writes=True, title="No market data store is one clear failure, not a retry",
      expected="with MARKETDATA_HOME an empty folder app run exits 1 and its output names the backfill to run")
def no_store(ctx: Context) -> None:
    w = World(ctx)
    empty = ctx.scratch / "empty_store"
    empty.mkdir()
    w.homes["MARKETDATA_HOME"] = empty
    r = w.app("run", timeout=600)
    check(r.code == 1, f"exit {r.code}", "no retry makes a store: exit 1, not 3")
    check("backfill" in (r.text + w.log()), "the output does not name the backfill to run")


# run.py:557-565: RISK_HOME or STRATEGY_HOME unusable is ACCOUNT_NOT_ACCEPTED naming it (risk.api Refused, sdk.HomeRefused), exit 1.
@case("S1-EN-074", area="engine", angle="support", writes=True, title="An unset RISK_HOME stops the run by name",
      expected="app run exits 1; the digest says ACCOUNT_NOT_ACCEPTED and names RISK_HOME")
def risk_home_unset(ctx: Context) -> None:
    w = World(ctx)
    _store_opens(w)
    r = w.app("run", timeout=600, RISK_HOME=None)
    check(r.code == 1, f"exit {r.code}")
    check("ACCOUNT_NOT_ACCEPTED" in w.log() and "RISK_HOME" in w.log(), "the digest does not name RISK_HOME")


@case("S1-EN-075", area="engine", angle="support", writes=True, title="An unset STRATEGY_HOME stops the run by name",
      expected="app run exits 1; the digest says ACCOUNT_NOT_ACCEPTED and names STRATEGY_HOME")
def strategy_home_unset(ctx: Context) -> None:
    w = World(ctx)
    _store_opens(w)
    r = w.app("run", timeout=600, STRATEGY_HOME=None)
    check(r.code == 1, f"exit {r.code}")
    check("ACCOUNT_NOT_ACCEPTED" in w.log() and "STRATEGY_HOME" in w.log(), "the digest does not name STRATEGY_HOME")


# run.py:121-123: no record (or no sync for the day) is a gate on the portfolio sync: 3, or 1 on the window's last try.
@case("S1-EN-076", area="engine", angle="chaos", writes=True, title="An empty portfolio home is a gate on the sync",
      expected="with PORTFOLIO_HOME an empty folder app run exits 3 (1 on the window's last try) and names the portfolio sync")
def no_record(ctx: Context) -> None:
    w = World(ctx)
    p = w.probe()
    if p["accepted"] is not True or "storeError" in p or p["missing"]:
        raise Skip("the sandbox account or store would stop the run before the gate")
    w.fresh_day(p["asof"])
    empty = ctx.scratch / "empty_portfolio"
    empty.mkdir()
    w.homes["PORTFOLIO_HOME"] = empty
    r = w.app("run", timeout=RUN_S)
    want = 1 if p["final"] else 3
    check(r.code == want, f"exit {r.code}, expected {want}")
    check("portfolio sync" in (r.text + w.log()), "the output does not name the portfolio sync")


# run.py:35-40 (a rerun of the day starts from the record and memory the first run started from) and the whole day's outputs
# (CLAUDE.md Outputs): the day redone on copies is the day the real run wrote, mail skipped.
@case("S1-EN-077", area="engine", angle="architect", writes=True, severity="high", title="A real run of the day on copies redoes the same day",
      expected="exit 0; live, shadow and each paper file for asOf; finished_<asOf>.json naming the live file; report_<asOf>.html; run "
               "block ok or partial for asOf; the same orders as the real run's file of that day (when its closes are the same)")
def full_run(ctx: Context) -> None:
    w = World(ctx)
    asof = w.ready()["asof"]
    real = w.fresh_day(asof)
    r = w.app("run", timeout=RUN_S)
    check(r.code == 0, f"exit {r.code}: {r.text.strip()[-300:]}", severity="high")
    files = _day_files(w.engine, asof)
    check("live" in files, f"no live signal file for {asof}", severity="high")
    if w.cfg["shadow"]["enabled"]:
        check("shadow" in files, f"no shadow signal file for {asof}")
    acc = _accepted(ctx, env=w.env())
    for entry in acc.get("paper", []):
        check(f"paper-{entry['label']}" in files, f"no file for paper entry {entry['label']}")
    mark = _read(w.engine / "signals" / f"finished_{asof}.json")
    check(mark.get("liveSha256") == hashlib.sha256(files["live"].read_bytes()).hexdigest(), "the finished mark names another live file")
    check((w.engine / "reports" / f"report_{asof}.html").is_file(), f"no report_{asof}.html")
    block = w.status().get("run") or {}
    check(block.get("status") in ("ok", "partial") and block.get("asOf") == asof, f"run block {block.get('status')} for {block.get('asOf')}")
    redone = _read(files["live"])
    a, b = _prices(real or {}), _prices(redone)
    same_inputs = not [t for t in set(a) & set(b) if a[t] != b[t]]  # a catch-up that revised a close of asOf since is another input
    if real is not None and (real.get("account") or {}).get("sha256") == acc.get("sha256") and same_inputs:
        diff = sorted({o[0] for o in _orders(real) ^ _orders(redone)})
        check(not diff, f"the redone day's orders differ from the real run's for {diff}", "a day's decision must be a function of its inputs", "high")


# app/fileio.py exclusive_lock and CONVENTIONS §3: two runs started together: one does the day, the other is busy (2) or finds it done.
@case("S1-EN-078", area="engine", angle="chaos", writes=True, severity="high", title="Two runs started together write the day once",
      expected="of two app run started together on an unwritten day, one exits 0 and the other 2 (or 0 finding the day done); one live "
               "file, no superseded copy, one finished mark")
def race(ctx: Context) -> None:
    w = World(ctx)
    asof = w.ready()["asof"]
    w.fresh_day(asof)
    a, b = w.spawn("a", "run"), w.spawn("b", "run")
    codes = sorted([a.wait(RUN_S), b.wait(RUN_S)])
    check(codes in ([0, 2], [0, 0]), f"exit codes {codes}", "the run lock lets one through", "high")
    copies = list((w.engine / "signals").glob(f"signals_{asof}.superseded_*.json"))
    check(not copies, "the day was written twice (a superseded copy exists)", severity="high")
    check((w.engine / "signals" / f"finished_{asof}.json").is_file(), "no finished mark")


# guard.py:12-13 and processes.tie: the work never outlives the parent; run.py:37-40: a run stopped before the finished mark is redone by
# the next run, which keeps what was written and does the rest.
@case("S1-EN-079", area="engine", angle="chaos", writes=True, severity="high", title="A run killed mid-day leaves no live lock and is finished by the next",
      expected="killed once the live signal file is written (before the finished mark): 10 s later no running process holds the run lock; "
               "the next app run exits 0 and writes the finished mark naming the live file")
def killed(ctx: Context) -> None:
    w = World(ctx)
    asof = w.ready()["asof"]
    w.fresh_day(asof)
    proc = w.spawn("killed", "run")
    lock, live = w.engine / ".lock", w.engine / "signals" / f"signals_{asof}.json"
    deadline = time.monotonic() + RUN_S
    while not live.exists() and proc.poll() is None and time.monotonic() < deadline:  # run.py:35-40: the live day written first
        time.sleep(0.02)
    if proc.poll() is not None:
        raise Skip(f"the run ended (exit {proc.returncode}) before it could be killed")
    proc.kill()
    proc.wait()
    time.sleep(10)
    if lock.exists():
        text = lock.read_text(encoding="utf-8").strip()
        check(not (text.isdigit() and _alive(ctx, int(text))), "a process still holds the run lock after its parent was killed",
              "the job object (Windows) and the parent-death signal (Linux) must end the work", "high")
    r = w.app("run", timeout=RUN_S)
    check(r.code == 0, f"the next run exited {r.code}: {r.text.strip()[-300:]}", severity="high")
    mark = _read(w.engine / "signals" / f"finished_{asof}.json")
    check(live.is_file() and mark.get("liveSha256") == hashlib.sha256(live.read_bytes()).hexdigest(), "the finished mark does not name the live file")


# app/health.py:172-185 (intact) and run.py:593-596, 398-402: a damaged live file reads as unwritten; the next run redoes the day, keeps the
# damaged one as superseded, and writes a finished mark that names the new file.
@case("S1-EN-080", area="engine", angle="chaos", writes=True, severity="high", title="A truncated live signal file is caught and redone",
      expected="app health's 'live signal file' check is failed; the next app run exits 0, writes a whole live file, keeps the damaged one "
               "as signals_<asOf>.superseded_*.json and a finished mark naming the new file")
def truncated(ctx: Context) -> None:
    w = World(ctx)
    asof = w.ready()["asof"]
    live = w.engine / "signals" / f"signals_{asof}.json"
    if not (w.engine / "signals" / f"finished_{asof}.json").is_file() or not live.is_file():
        raise Skip(f"the sandbox has no finished {asof} to damage")
    data = live.read_bytes()
    live.write_bytes(data[: len(data) // 2])
    h = w.app("health", "--json", timeout=300).json()
    got = _check_named(h["checks"], "live signal file")
    check(got.get("status") == "failed", f"app health's intact check is {got.get('status')} on a truncated live file", severity="high")
    r = w.app("run", timeout=RUN_S)
    check(r.code == 0, f"exit {r.code}: {r.text.strip()[-300:]}")
    new = _read(live)
    check(new.get("status") in DONE, f"the new live file has status {new.get('status')}")
    check(list((w.engine / "signals").glob(f"signals_{asof}.superseded_*.json")), "the damaged file was not kept as superseded")
    mark = _read(w.engine / "signals" / f"finished_{asof}.json")
    check(mark.get("liveSha256") == hashlib.sha256(live.read_bytes()).hexdigest(), "the finished mark does not name the new file")


# app/api.py:28-31 and app/health.py:106-109: a status file that does not read is a failure naming it, in status and in health.
@case("S1-EN-081", area="engine", angle="chaos", writes=True, title="A corrupt status file is named, not read as empty",
      expected="with risk_status.json cut to '{', app status exits 1 saying it cannot be read and app health's 'last runs' is failed")
def corrupt_status(ctx: Context) -> None:
    w = World(ctx)
    (w.engine / "risk_status.json").write_text("{", encoding="utf-8")
    r = w.app("status", timeout=120)
    check(r.code == 1 and "cannot be read" in r.err, f"exit {r.code}: {r.err.strip()[-200:]!r}")
    h = w.app("health", "--json", timeout=300).json()
    got = _check_named(h["checks"], "last runs")
    check(got.get("status") == "failed", f"app health's last runs is {got.get('status')}")


# CONVENTIONS §4 (log files named by the IST date) and app/core/clock.py (India has no DST; every stage uses datetime.now(IST)).
@case("S1-EN-082", area="engine", angle="chaos", writes=True, title="A far time zone on the PC does not change the log's date",
      expected="with TZ set to a zone 14 hours from IST, app run's log is live_run_<today in IST>.log")
def far_zone(ctx: Context) -> None:
    w = World(ctx)
    before = now_ist().date().isoformat()
    w.app("run", timeout=RUN_S, TZ="EST+9")
    after = now_ist().date().isoformat()
    names = {p.name for p in (w.engine / "logs").glob("live_run_*.log")}
    check({f"live_run_{before}.log", f"live_run_{after}.log"} & names, f"logs {sorted(names)}: none is named by the IST date")


LAUNCHER_ENV = {"__PYVENV_LAUNCHER__", "PYTHONHOME", "UV_INTERNAL__PYTHONHOME"}  # the venv's own python.exe (Windows', uv's) sets them itself


# The strategy's walls (ADR 0004, session.py:7-9, doc/app/architecture.md §10): its process sees only the allowlisted environment.
@case("S1-EN-083", area="engine", angle="security", writes=True, severity="high", title="A strategy sees no secret and no home",
      expected="inside the strategy's process os.environ holds only allowlisted names: no ANGEL_*, SMTP_* or *_HOME")
def strategy_env(ctx: Context) -> None:
    out = _probe_strategy(ctx, "ctx.warn('PROBE-ENV:' + ','.join(sorted(__import__('os').environ)))")
    check("PROBE-ENV" in out["probe"], f"the probe did not report ({out.get('result')}: {out.get('detail', '')[:150]})")
    names = set(filter(None, out["probe"]["PROBE-ENV"].split(","))) - LAUNCHER_ENV
    leaked = sorted(n for n in names if n.upper() not in ALLOWED_ENV)
    check(not leaked, f"the strategy sees {leaked[:8]}", "only session.ALLOWED reaches it", "high")
    check(not [n for n in names if n.upper() in SECRET_VARS or n.upper().endswith("_HOME")], "a secret or a home reached the strategy", severity="high")


# ADR 0004 and processes.no_writes: on Windows the strategy runs at the low integrity level: it reads but cannot write the user's files.
@case("S1-EN-084", area="engine", angle="security", writes=True, severity="high", title="A strategy cannot write a file (Windows)",
      expected="from the strategy's process, creating a file and appending to an existing one in a folder of the user's are both refused; "
               "the existing file is unchanged")
def strategy_no_writes(ctx: Context) -> None:
    if not WINDOWS:
        raise Skip("the low integrity level is Windows' (doc/app/architecture.md §11)")
    canary = ctx.scratch / "canary.txt"
    canary.write_text("kept", encoding="utf-8")
    new = ctx.scratch / "made_by_strategy.txt"
    score = (f"try:\n    open({str(new)!r}, 'w').write('x')\n    ctx.warn('PROBE-NEW:written')\nexcept OSError:\n    ctx.warn('PROBE-NEW:refused')\n"
             f"try:\n    open({str(canary)!r}, 'a').write('x')\n    ctx.warn('PROBE-OLD:written')\nexcept OSError:\n    ctx.warn('PROBE-OLD:refused')")
    out = _probe_strategy(ctx, score)
    check(out["probe"].get("PROBE-NEW") == "refused" and not new.exists(), "the strategy created a file", "processes.no_writes", "high")
    check(out["probe"].get("PROBE-OLD") == "refused", "the strategy appended to a file of the user's", severity="high")
    check(canary.read_text(encoding="utf-8") == "kept", "the user's file changed", severity="high")


# ADR 0004 (memory cap, 4 GB) and doc/app/architecture.md §10: a strategy allocating without bound is refused past MEMORY_LIMIT, that
# portfolio's failed check; the run goes on.
@case("S1-EN-085", area="engine", angle="chaos", writes=True, title="A strategy past the memory cap fails alone (Windows)",
      expected="a session allocating 4.8 GB ends as a failed check (or a refused load) within 120 s; the caller carries on")
def strategy_memory(ctx: Context) -> None:
    if not WINDOWS:
        raise Skip("the memory cap is the Windows job's (doc/app/architecture.md §11); allocating 4.8 GB here is unsafe")
    out = _probe_strategy(ctx, "_hog = bytearray(4_800_000_000)", limit=120)
    check(out["result"] in ("check_failed", "invalid"), f"the session ended with {out['result']}: the cap did not hold", "processes.tie's job limit", "high")
    check(out["seconds"] < 120, f"it took {out['seconds']:.0f} s")


# session.py:163-182: a session past its limit is SESSION_ERROR "ran past its N-second limit and was stopped"; the process is ended.
@case("S1-EN-086", area="engine", angle="chaos", writes=True, title="A strategy that hangs is stopped at its limit",
      expected="a session sleeping 120 s with a 5-second limit fails SESSION_ERROR naming the limit within 20 s; its process has ended")
def strategy_hang(ctx: Context) -> None:
    out = _probe_strategy(ctx, "__import__('time').sleep(120)", limit=5)
    check(out["result"] == "check_failed" and out.get("check") == "SESSION_ERROR" and "5-second limit" in out.get("detail", ""),
          f"{out['result']}: {out.get('check')} {out.get('detail', '')[:150]}")
    check(out["seconds"] < 20, f"stopped after {out['seconds']:.0f} s")
    check(out.get("exit") is not None, "the hung strategy's process is still running", severity="high")


# session.py:169-174: a process that ends (os._exit, a crash) is that strategy's failed day, naming its exit code.
@case("S1-EN-087", area="engine", angle="chaos", writes=True, title="A strategy that ends its process is its own failed day",
      expected="a session calling os._exit(7) fails SESSION_ERROR saying it ended with its process (exit code 7)")
def strategy_exit(ctx: Context) -> None:
    out = _probe_strategy(ctx, "__import__('os')._exit(7)")
    check(out["result"] == "check_failed" and out.get("check") == "SESSION_ERROR" and "exit code 7" in out.get("detail", ""),
          f"{out['result']}: {out.get('detail', '')[:150]}")


# session.py:123-134 (close ends the process and every process it started) and processes.tie (the job holds what it starts).
@case("S1-EN-088", area="engine", angle="chaos", writes=True, severity="high", title="What a strategy starts ends with its session",
      expected="a process the strategy starts during its session is no longer running 2 s after the session ended")
def strategy_child(ctx: Context) -> None:
    score = ("import subprocess as _sp, sys as _sy\n"
             "_k = _sp.Popen([_sy.executable, '-c', 'import time; time.sleep(120)'])\nctx.warn('PROBE-KID:' + str(_k.pid))")
    out = _probe_strategy(ctx, score)
    kid = out["probe"].get("PROBE-KID", "")
    check(kid.isdigit(), f"the probe did not report its child ({out['result']}: {out.get('detail', '')[:150]})")
    time.sleep(2)
    check(not _alive(ctx, int(kid)), "the strategy's child outlived its session", "close() must end the whole job / process group", "high")


# app/adapters/strategy_process.py:8 and 156-157: a strategy's print goes to stderr; it is never read as a message.
@case("S1-EN-089", area="engine", angle="security", writes=True, title="A strategy's print is no message to the run",
      expected="a session that prints a forged message to stdout still returns its own decision (the template's two buys)")
def strategy_prints(ctx: Context) -> None:
    out = _probe_strategy(ctx, "print('{\"kind\": \"done\", \"decision\": null}' * 20)")
    check(out["result"] == "decision" and len(out.get("buys", [])) == 2, f"{out['result']}: {out.get('detail', '')[:150]}",
          "fd 1 is stderr inside the strategy's process")


# app/adapters/schedule.py:52-55, 182-188 and doc/app/guide.md §5: three tasks at the listed times running app\.venv's python -m app <stage>.
@case("S1-EN-090", area="engine", angle="support", writes=True, title="schedule --show lists the Engine's three tasks",
      expected="on Windows exit 0 with Engine Surveillance, Engine Run and Engine Evaluate, each running app\\.venv's python -m app "
               "<stage>; elsewhere exit 1 'Windows only' with the three tasks' XML")
def schedule_show(ctx: Context) -> None:
    r = ctx.run("app", "schedule", "--show", timeout=120)
    if WINDOWS:
        for name in ("Engine Surveillance", "Engine Run", "Engine Evaluate"):
            check(name in r.out, f"{name} is not installed or not shown", "run python -m app schedule --install")
        check(r.code == 0, f"exit {r.code}: {r.err.strip()[-200:]}")
        check("app\\.venv\\Scripts\\python.exe" in r.out and "-m app run" in r.out, "the tasks do not run app\\.venv's python -m app <stage>")
    else:
        check(r.code == 1 and "Windows only" in r.out and r.out.count("<Task ") == 3, f"exit {r.code} off Windows")


# ============================================================================================================================
# The health layer
# ============================================================================================================================

def _health(ctx: Context, *args: str, timeout: float = 1200) -> tuple[Result, dict]:
    r = ctx.run("health", *args, timeout=timeout)
    return r, (r.json() if "--json" in args else {})


def _cfg_layers() -> list[dict]:
    return json.loads((REPO / "health" / "config.json").read_text(encoding="utf-8"))["layers"]


# health/cli.py:60-63 and doc/health/guide.md §3: check reads the config only.
@case("S1-HL-001", area="health", angle="support", title="health check reads its config",
      expected="exit 0; 'check ok: 9 layers' naming each configured layer and the disk limits 20 and 5 GB")
def health_check(ctx: Context) -> None:
    r, _ = _health(ctx, "check")
    names = [x["name"] for x in _cfg_layers()]
    check(r.code == 0 and f"check ok: {len(names)} layers" in r.out, f"exit {r.code}: {r.text.strip()[:200]}")
    check(all(n in r.out for n in names), "not every layer is named")
    check("degraded under 20 GB, failed under 5 GB" in r.out, "the disk limits are not the ADR's 20 and 5 GB (doc/health/adr/0001)")


# doc/health/guide.md §4, health/core/verdict.py:23-25, model.py:51-53: the worst check decides a layer, the worst layer the whole; exit 0
# ok/degraded, 1 failed, 3 unknown.
@case("S1-HL-002", area="health", angle="architect", title="The whole verdict is the worst of every layer and the machine",
      expected="python -m health --json: each configured layer once, in order; each layer's status the worst of its checks; the whole the "
               "worst of all; exitCode and the process's exit both the table's for it", needs=("ENGINE_HOME",), severity="high")
def health_all(ctx: Context) -> None:
    r, doc = _health(ctx, "--json")
    names = [x["name"] for x in _cfg_layers()]
    check([x["layer"] for x in doc["layers"]] == names, f"layers {[x['layer'] for x in doc['layers']]}")
    statuses = [max((c["status"] for c in layer["checks"]), key=RANK.__getitem__) for layer in doc["layers"]]
    statuses += [c["status"] for c in doc["machine"]]
    worst = max(statuses, key=RANK.__getitem__)
    check(doc["status"] == worst, f"the whole is {doc['status']}, the worst check {worst}", severity="high")
    check(doc["exitCode"] == r.code == HEALTH_CODES[worst], f"exitCode {doc['exitCode']}, process exit {r.code}, table {HEALTH_CODES[worst]}", severity="high")


# health/config.json timeoutSeconds 60 and doc/health/guide.md §4: a layer that does not answer in time is "could not tell".
@case("S1-HL-003", area="health", angle="performance", title="Every layer answers within its time limit", needs=("ENGINE_HOME",),
      expected="no layer's answer is 'no answer within N s'; the whole run takes less than the sum of the layers' limits")
def health_in_time(ctx: Context) -> None:
    r, doc = _health(ctx, "--json")
    late = [x["layer"] for x in doc["layers"] if any("no answer within" in c["detail"] for c in x["checks"])]
    check(not late, f"layers that timed out: {late}", "a layer's health must answer inside its limit")
    check(r.seconds < sum(x["timeoutSeconds"] for x in _cfg_layers()), f"the health check took {r.seconds:.0f} s")


# doc/health/guide.md §2: on Beast every layer's environment is made; a missing one or one with no health command is could-not-tell.
@case("S1-HL-004", area="health", angle="support", title="Every layer has its environment and health command on Beast", needs=("ENGINE_HOME",),
      expected="no layer answers 'no environment at ...' or 'has no health command yet'")
def health_envs(ctx: Context) -> None:
    _, doc = _health(ctx, "--json")
    bad = [f"{x['layer']}: {c['detail'][:80]}" for x in doc["layers"] for c in x["checks"]
           if "no environment at" in c["detail"] or "has no health command" in c["detail"]]
    check(not bad, f"{bad[:4]}", "uv sync --frozen --project <layer> for each (doc/health/guide.md §2)")


# health/core/verdict.py:51-66 and health/config.json disk: one check per drive under the repo and the layers' paths; failed under 5 GB free,
# degraded under 20 GB.
@case("S1-HL-005", area="health", angle="data", title="The disk checks follow their limits", needs=("ENGINE_HOME",),
      expected="one machine check per drive, each naming its folders; status failed under 5 GB free, degraded under 20, else ok; the "
               "repository's drive is among them")
def disk_levels(ctx: Context) -> None:
    _, doc = _health(ctx, "--json")
    check(doc["machine"], "no machine check on Beast")
    names = [c["name"] for c in doc["machine"]]
    check(len(names) == len(set(names)), f"a drive checked twice: {names}")
    for c in doc["machine"]:
        free = c["data"]["freeGb"]
        want = "failed" if free < 5 else "degraded" if free < 20 else "ok"
        check(c["status"] == want, f"{c['name']}: {free} GB free is {c['status']}, not {want}")
    check(any(str(REPO) in c["detail"] for c in doc["machine"]), "the repository's drive is not checked")


# doc/health/architecture.md §1, ADR 0001: the health layer only asks; the Engine's answer in the whole report is the Engine's own.
@case("S1-HL-006", area="health", angle="architect", title="The health layer reports the Engine's own answer", needs=("ENGINE_HOME",),
      expected="health --json --only engine shows the same checks (name, tier, status) as app health --json, plus at most a 'health "
               "command' check when the exit code disagrees")
def engine_through_health(ctx: Context) -> None:
    _, whole = _health(ctx, "--json", "--only", "engine")
    own = ctx.run("app", "health", "--json", timeout=300).json()
    seen = {(c["name"], c["tier"], c["status"]) for c in whole["layers"][0]["checks"] if c["name"] != "health command"}
    mine = {(c["name"], c["tier"], c["status"]) for c in own["checks"]}
    check(seen == mine, f"through the health layer {sorted(seen - mine)}, from app health {sorted(mine - seen)} (a stage check near its "
          "50 s limit can differ between two runs: compare S1-EN-006's time)", "the health layer must not judge a layer itself")


# doc/health/guide.md §3 and app/health.py:188-207: --dry-run adds the Engine's works check: the template in its own strategy process, two
# buys; it writes only a temporary folder (the runner checks the real homes).
@case("S1-HL-007", area="health", angle="support", title="The Engine's dry run works", needs=("ENGINE_HOME",),
      expected="health --dry-run --json --only engine: the engine's 'sample session' works check is ok with 2 buys; the exit matches")
def engine_dry_run(ctx: Context) -> None:
    r, doc = _health(ctx, "--dry-run", "--json", "--only", "engine")
    s = _check_named(doc["layers"][0]["checks"], "sample session")
    check(s.get("tier") == "works" and s.get("status") == "ok" and s.get("data", {}).get("buys") == 2,
          f"sample session: {s.get('status')}: {str(s.get('detail'))[:200]}")
    check(r.code == doc["exitCode"], f"exit {r.code}, report exitCode {doc['exitCode']}")


# health/config.json dryRunTimeoutSeconds 600 and model.py:119-123: with --dry-run every layer comes back with a works check, in time.
@case("S1-HL-008", area="health", angle="performance", title="Every layer's dry run works within its limit", needs=("ENGINE_HOME",),
      expected="health --dry-run --json: every layer has a works check, ok, and none timed out; the run takes less than the sum of the "
               "dry-run limits")
def all_dry_runs(ctx: Context) -> None:
    limit = sum(x["dryRunTimeoutSeconds"] for x in _cfg_layers())
    r, doc = _health(ctx, "--dry-run", "--json", timeout=limit + 120)
    for x in doc["layers"]:
        late = [c for c in x["checks"] if "no answer within" in c["detail"]]
        check(not late, f"{x['layer']}'s dry run timed out")
        works = [c for c in x["checks"] if c["tier"] == "works"]
        check(works, f"{x['layer']} has no works check")
        check(all(c["status"] == "ok" for c in works), f"{x['layer']}'s works check is {[c['status'] for c in works]}: {[c['detail'][:100] for c in works]}")
    check(r.seconds < limit, f"the dry run took {r.seconds:.0f} s")


# CLAUDE.md (never log or store a secret) and model.py:15 (detail is one line): no layer's health answer shows a secret.
@case("S1-HL-009", area="health", angle="security", severity="high", title="No secret in the health report",
      expected="health --json's output contains no secret value the PC holds", needs=("ENGINE_HOME",))
def health_no_secret(ctx: Context) -> None:
    secrets = _secrets(ctx)
    if not secrets:
        raise Skip("this PC holds no secret to look for")
    r, _ = _health(ctx, "--json")
    check(not any(s in r.text for s in secrets), "a secret appears in the health report", "find the layer's check that prints it", "high")


# health/cli.py:70-76: --only an unknown layer is refused naming the layers (exit 1).
@case("S1-HL-010", area="health", angle="support", title="--only an unknown layer is refused by name",
      expected="exit 1 and stderr names the unknown layer and the valid ones")
def only_unknown(ctx: Context) -> None:
    r, _ = _health(ctx, "--only", "nosuchlayer")
    check(r.code == 1 and "nosuchlayer" in r.err and "engine" in r.err, f"exit {r.code}: {r.err.strip()[:200]!r}")


# health/errors.py:18-28: a usage error exits 1 with the usage.
@case("S1-HL-011", area="health", angle="support", writes=True, title="An unknown health flag is a usage error",
      expected="python -m health --bogus exits 1 with the usage on stderr")
def health_bogus(ctx: Context) -> None:
    r = ctx.run("health", "--bogus")
    check(r.code == 1 and "usage:" in r.err, f"exit {r.code}")


# health/serve.py:45-55 and doc/health/guide.md §3: serve needs TLS_CERTFILE and TLS_KEYFILE; without them it says so and exits.
@case("S1-HL-012", area="health", angle="security", writes=True, title="health serve refuses to start without TLS",
      expected="with TLS_CERTFILE and TLS_KEYFILE unset, python -m health serve exits 1 at once naming both; it never serves plain HTTP")
def serve_needs_tls(ctx: Context) -> None:
    r = ctx.run("health", "serve", env=ctx.env(TLS_CERTFILE=None, TLS_KEYFILE=None, PORT="18443"), timeout=60)
    check(r.code == 1 and "TLS_CERTFILE" in r.err and "TLS_KEYFILE" in r.err, f"exit {r.code}: {r.err.strip()[:200]!r}")


# doc/health/guide.md §4: ok and degraded exit 0, failed 1, unknown 3; the worst wins.
@case("S1-HL-013", area="health", angle="architect", writes=True, title="Degraded, failed and could-not-tell layers give 0, 1 and 3",
      expected="stand-in layers answering degraded, failed and unknown are read as such; alone they exit 0, 1 and 3; together failed (1)")
def levels(ctx: Context) -> None:
    root = _stand_ins(ctx, {f"l_{s}": _report_body(f"l_{s}", s, c) for s, c in (("ok", 0), ("degraded", 0), ("failed", 1), ("unknown", 3))})
    out = _ask(ctx, root, [("l_ok", 60), ("l_degraded", 60), ("l_failed", 60), ("l_unknown", 60)])
    for n in ("ok", "degraded", "failed", "unknown"):
        check(out["layers"][f"l_{n}"]["status"] == n, f"the {n} stand-in is read as {out['layers'][f'l_{n}']['status']}")
    check((out["status"], out["exit"]) == ("failed", 1), f"together: {out['status']}, exit {out['exit']}", severity="high")
    for n, code in (("degraded", 0), ("unknown", 3)):
        one = _ask(ctx, root, [(f"l_{n}", 60)])
        check(one["exit"] == code, f"a {n} layer alone exits {one['exit']}, not {code}")


# health/core/verdict.py:40-43: an exit code that does not match the report's own checks adds a failed "health command" check.
@case("S1-HL-014", area="health", angle="architect", writes=True, title="A layer whose exit disagrees with its checks is failed",
      expected="a stand-in reporting ok but exiting 1 is read as failed with a 'health command' check naming both")
def exit_mismatch(ctx: Context) -> None:
    root = _stand_ins(ctx, {"l_liar": _report_body("l_liar", "ok", 1)})
    got = _ask(ctx, root, [("l_liar", 60)])["layers"]["l_liar"]
    extra = [c for c in got["checks"] if c[0] == "health command"]
    check(got["status"] == "failed" and extra and "exited 1" in extra[0][2], f"read as {got['status']}: {got['checks']}")


# health/core/model.py:95-132: a report that breaks the contract is a failed layer naming the rule.
@case("S1-HL-015", area="health", angle="architect", writes=True, title="A report that breaks the contract is failed, naming the rule",
      expected="not JSON, the wrong schema, or a works check without a dry run: each read as failed with 'no valid health report' and the rule")
def malformed(ctx: Context) -> None:
    root = _stand_ins(ctx, {
        "l_text": "print('all good')\n",
        "l_schema": _report_body("l_schema", "ok", 0).replace("health/1", "health/0"),
        "l_works": _report_body("l_works", "ok", 0, works=True),
    })
    out = _ask(ctx, root, [("l_text", 60), ("l_schema", 60), ("l_works", 60)])
    for n, rule in (("l_text", "not JSON"), ("l_schema", "schema"), ("l_works", "without a dry run")):
        got = out["layers"][n]
        check(got["status"] == "failed" and "no valid health report" in got["checks"][0][2] and rule in got["checks"][0][2],
              f"{n}: {got['status']}: {got['checks'][0][2][:150]}")


# health/core/verdict.py:12, 33-34: a layer whose parser (the repo's: a usage error exits 1) has no health subcommand is "no health
# command yet", could not tell (3).
@case("S1-HL-016", area="health", angle="support", writes=True, title="A layer with no health command is could-not-tell",
      expected="a stand-in whose parser refuses 'health' (exit 1) is read as unknown, 'has no health command yet', exit 3")
def no_command(ctx: Context) -> None:
    body = ("import argparse, sys\nclass P(argparse.ArgumentParser):\n    def error(self, message):\n        self.print_usage(sys.stderr)\n"
            "        self.exit(1, f'{self.prog}: error: {message}\\n')\np = P()\np.add_argument('cmd', choices=['run'])\np.parse_args()\n")
    root = _stand_ins(ctx, {"l_old": body})
    out = _ask(ctx, root, [("l_old", 60)])
    got = out["layers"]["l_old"]
    check(got["status"] == "unknown" and "no health command" in got["checks"][0][2] and out["exit"] == 3, f"{got['status']}: {got['checks'][0][2][:150]}")


# CLAUDE.md ("with a time limit") and doc/health/guide.md §4: a layer whose command timed out is could-not-tell; the limit holds.
@case("S1-HL-017", area="health", angle="chaos", writes=True, title="A hanging layer is stopped at its time limit",
      expected="a stand-in that sleeps 120 s with a 5-second limit is read as unknown 'no answer within 5 s' after at most 15 s")
def hang(ctx: Context) -> None:
    root = _stand_ins(ctx, {"l_hang": "import time\ntime.sleep(120)\n"})
    got = _ask(ctx, root, [("l_hang", 5)])["layers"]["l_hang"]
    check(got["status"] == "unknown" and "no answer within 5 s" in got["checks"][0][2], f"{got['status']}: {got['checks'][0][2][:150]}")
    check(got["seconds"] <= 15, f"the answer took {got['seconds']:.0f} s with a 5-second limit")


# The same limit when the hanging layer has started a process that shares its output (a layer's own check process, a strategy process):
# the limit is the layer's, whatever it started.
@case("S1-HL-018", area="health", angle="chaos", writes=True, title="A hanging layer's child does not stretch its time limit",
      expected="a stand-in that starts a 60-second child sharing its output, then hangs, is read as unknown after at most 15 s with a "
               "5-second limit", severity="high")
def hang_child(ctx: Context) -> None:
    body = "import subprocess, sys, time\nsubprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\ntime.sleep(120)\n"
    root = _stand_ins(ctx, {"l_hangkid": body})
    got = _ask(ctx, root, [("l_hangkid", 5)])["layers"]["l_hangkid"]
    check(got["status"] == "unknown", f"read as {got['status']}")
    check(got["seconds"] <= 15, f"the answer took {got['seconds']:.0f} s with a 5-second limit: the health check waits for the layer's "
          "child to close its output", "end the layer's whole process tree at the limit (subprocess.run waits for the pipes on Windows)", "high")


# health/adapters/process.py:39-41 and doc/health/guide.md §2: a layer whose environment is missing is could-not-tell, naming the uv sync.
@case("S1-HL-019", area="health", angle="support", writes=True, title="A missing environment names the uv sync to run",
      expected="asked with its own environment missing, a layer is unknown: 'no environment at ...: run uv sync --project <project>'")
def no_env(ctx: Context) -> None:
    code = ("from pathlib import Path\nfrom health.adapters.process import OWN, ProcessProbe\nfrom health.core import verdict\n"
            "from health.core.ports import LayerSpec\n"
            "s = LayerSpec('engine', 'app', 'app', 60, 600)\n"
            f"r = verdict.read_answer(s, ProcessProbe(Path({str(ctx.scratch)!r}), OWN).ask(s, 'beast', False), 'beast', False)\n"
            "print(json.dumps({'status': r.status.value, 'detail': r.checks[0].detail}))\n")
    out = _health_api(ctx, code)
    check(out["status"] == "unknown" and "uv sync --project app" in out["detail"], f"{out['status']}: {out['detail'][:150]}")


# health/core/verdict.py:62 and doc/health/adr/0001 ("Disk: degraded under 20 GB free, failed under 5 GB"), the configured limits.
@case("S1-HL-020", area="health", angle="chaos", writes=True, title="Disk limits at their edges",
      expected="with the configured limits: 4.99 GB free is failed, 5.00 degraded, 19.99 degraded, 20.00 ok; two folders on one drive are "
               "one check")
def disk_edges(ctx: Context) -> None:
    code = (
        "from health import config\nfrom health.core import verdict\nfrom health.core.ports import Volume\n"
        "class Disk:\n"
        "    def __init__(self, gb):\n"
        "        self.gb = gb\n"
        "    def volume(self, path):\n"
        "        return Volume('k', 'X:', int(self.gb * 1024**3))\n"
        "lim = config.load().disk\n"
        "out = {str(gb): verdict.machine_checks(['a'], Disk(gb), lim)[0].status.value for gb in (4.99, 5.0, 19.99, 20.0)}\n"
        "out['drives'] = len(verdict.machine_checks(['a', 'b'], Disk(50), lim))\n"
        "print(json.dumps(out))\n"
    )
    out = _health_api(ctx, code)
    want = {"4.99": "failed", "5.0": "degraded", "19.99": "degraded", "20.0": "ok"}
    check({k: out[k] for k in want} == want, f"levels {[out[k] for k in want]}")
    check(out["drives"] == 1, f"two folders on one drive gave {out['drives']} checks")


# CONVENTIONS §5 (every config is checked; a bad value refused as <file>: <key>: <problem>) and health/config.py:68-71: a time limit must be
# a finite number; Infinity would switch the limit off.
@case("S1-HL-021", area="health", angle="security", writes=True, title="A non-finite time limit in health's config is refused",
      expected="a health config whose timeoutSeconds is Infinity, or NaN, is refused naming the key")
def config_infinite(ctx: Context) -> None:
    doc = (REPO / "health" / "config.json").read_text(encoding="utf-8")
    for word in ("Infinity", "NaN"):
        path = ctx.scratch / f"config_{word}.json"
        path.write_text(re.sub(r'"timeoutSeconds": \d+', f'"timeoutSeconds": {word}', doc, count=1), encoding="utf-8")
        got = _config_refused(ctx, path)
        check(got["refused"] and "timeoutSeconds" in got.get("message", ""), f"timeoutSeconds {word} is accepted",
              "refuse a number that is not finite (math.isfinite) in health/config.py _number")


# health/config.py:27-35, 74-88: an unknown key or a key named twice is refused naming the file.
@case("S1-HL-022", area="health", angle="chaos", writes=True, title="An unknown or doubled key in health's config is refused",
      expected="a config with an unknown top-level key, and one naming 'disk' twice, are each refused naming the file and the key")
def config_keys(ctx: Context) -> None:
    doc = json.loads((REPO / "health" / "config.json").read_text(encoding="utf-8"))
    unknown = ctx.scratch / "unknown.json"
    unknown.write_text(json.dumps({**doc, "mail": {}}), encoding="utf-8")
    twice = ctx.scratch / "twice.json"
    twice.write_text(json.dumps(doc)[:-1] + ', "disk": ' + json.dumps(doc["disk"]) + "}", encoding="utf-8")
    for path, key in ((unknown, "mail"), (twice, "disk")):
        got = _config_refused(ctx, path)
        check(got["refused"] and path.name in got.get("message", "") and key in got.get("message", ""), f"{path.name}: {got}")


# app/health.py:33-54 and model.py:130-146: in ci mode the Engine reports only its config (ready), no paths, no fresh or intact.
@case("S1-HL-023", area="health", angle="support", title="app health --ci on Beast is what CI sees",
      expected="exit 0; mode ci; no paths; one ready check 'config' that is ok")
def app_ci(ctx: Context) -> None:
    r = ctx.run("app", "health", "--ci", "--json", timeout=300)
    doc = r.json()
    check(r.code == 0 and doc["mode"] == "ci" and doc["paths"] == [], f"exit {r.code}, mode {doc.get('mode')}, paths {doc.get('paths')}")
    got = [(c["name"], c["tier"], c["status"]) for c in doc["checks"]]
    check(got == [("config", "ready", "ok")], f"checks {got}")


# app/health.py:57-67: a failing stage check names what failed: "python -m app check exited N: <its last line>" should be the stage's
# own FAILED line (doc/health/guide.md §4: "failed: fix what the line names").
@case("S1-HL-024", area="health", angle="support", writes=True, title="app health names the stage check that failed",
      expected="with RISK_HOME pointing at an empty folder, app health's 'stage checks' is failed and its detail is the run's "
               "'run: check FAILED ...' line")
def stage_check_detail(ctx: Context) -> None:
    empty = ctx.scratch / "empty_risk"
    empty.mkdir()
    r = ctx.run("app", "health", "--json", env=ctx.env(RISK_HOME=str(empty)), timeout=300)
    got = _check_named(r.json()["checks"], "stage checks")
    check(got.get("status") == "failed", f"stage checks is {got.get('status')} with an empty RISK_HOME")
    check("run: check FAILED" in got.get("detail", ""), f"the detail is {got.get('detail', '')[:160]!r}", "take the FAILED line, not "
          "the last line of stderr (a RuntimeWarning from app/__main__.py:93 comes after it)")


# app/health.py:37-54: an unusable ENGINE_HOME fails 'engine home' and checks nothing in it.
@case("S1-HL-025", area="health", angle="support", writes=True, title="app health with no ENGINE_HOME fails by name",
      expected="with ENGINE_HOME unset: exit 1; 'engine home' failed naming ENGINE_HOME; no fresh or intact check; no paths")
def health_no_home(ctx: Context) -> None:
    r = ctx.run("app", "health", "--json", env=ctx.env(ENGINE_HOME=None), timeout=300)
    doc = r.json()
    home = _check_named(doc["checks"], "engine home")
    check(r.code == 1 and home.get("status") == "failed" and "ENGINE_HOME" in home.get("detail", ""), f"exit {r.code}, engine home {home.get('status')}")
    check(not [c for c in doc["checks"] if c["tier"] in ("fresh", "intact")] and doc["paths"] == [], "it still checked inside a home it does not have")


# app/health.py:110-114 and doc/health/guide.md §4: a store that cannot be read is could-not-tell for freshness, never ok or failed.
@case("S1-HL-026", area="health", angle="chaos", writes=True, title="An unreadable store makes freshness could-not-tell",
      expected="with MARKETDATA_HOME an empty folder, app health's 'last runs' is unknown ('the market data calendar did not read')")
def health_no_store(ctx: Context) -> None:
    empty = ctx.scratch / "empty_store"
    empty.mkdir()
    r = ctx.run("app", "health", "--json", env=ctx.env(MARKETDATA_HOME=str(empty)), timeout=300)
    got = _check_named(r.json()["checks"], "last runs")
    check(got.get("status") == "unknown" and "calendar did not read" in got.get("detail", ""), f"last runs: {got.get('status')}: {got.get('detail', '')[:150]}")


# doc/health/guide.md §1 and app/health.py:97-102: on Windows a missing task is degraded (named), not failed: the Engine still works by hand.
@case("S1-HL-027", area="health", angle="support", title="The Engine's scheduled tasks are installed (Windows)", needs=("ENGINE_HOME",),
      expected="on Windows app health's 'scheduled tasks' is ok, naming Engine Surveillance, Engine Run and Engine Evaluate")
def tasks_installed(ctx: Context) -> None:
    if not WINDOWS:
        raise Skip("Task Scheduler is Windows'")
    doc = ctx.run("app", "health", "--json", timeout=300).json()
    got = _check_named(doc["checks"], "scheduled tasks")
    check(got.get("status") == "ok", f"scheduled tasks: {got.get('status')}: {got.get('detail', '')[:200]}", "python -m app schedule --install")
