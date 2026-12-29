"""Suite 1, market data and news: the marketdata and news commands, marketdata.api's contract, the trading calendar, corporate actions,
surveillance lists, the TRI, sources, the writer lock, the schedule, config, migrations, secrets, and chaos on copies of the store.

Read cases run the read-only commands (check, status) and marketdata.api on the real store. Every case that writes, breaks or races
(writes=True) runs on a home of its own: a tiny store the case builds in its scratch folder (two stocks, ten sessions: the health dry
run's sample) where the store's content doesn't matter, or a private copy of the sandbox's store where it does; the shared sandbox
store is only ever read or refused. The store data's own quality (gaps, duplicates, impossible bars) is marketdata_data.py's.

Expectations cite the code or the doc they come from (file:line, as read at main 2de7883). Seen text carries no amount and no secret.
"""

from __future__ import annotations

import ast
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from tests.campaign.bench import READ_ONLY, REPO, SECRET_VARS, Context, Defect, Result, Skip, case, check

DB = "marketdata.duckdb"
LIQUID = ["RELIANCE", "HDFCBANK", "INFY", "TCS", "ICICIBANK", "SBIN", "ITC", "LT"]  # traded every session since 2007
PRE = ("from marketdata.api import MarketData, IST, Busy, live_bucket_rules, surveillance_lists\nfrom datetime import date, datetime, timedelta\n"
       "md = MarketData.open()\n")
FUTURE_DAY = "2099-01-01"
ISO = re.compile(r"\d{4}-\d{2}-\d{2}")
DEAD_PROXY = "http://127.0.0.1:9"


# --- helpers ---------------------------------------------------------------------------------------------------------------
def md(ctx: Context, *args: str, env: dict | None = None, timeout: float = 900) -> Result:
    """python -m marketdata in its own environment."""
    return ctx.run("marketdata", *args, env=env, timeout=timeout)


def news(ctx: Context, *args: str, env: dict | None = None, timeout: float = 300) -> Result:
    return ctx.run("news", *args, env=env, timeout=timeout)


def api(ctx: Context, body: str, *, env: dict | None = None, timeout: float = 900) -> object:
    """marketdata.api on the store the env names (the real one for a read case): body ends with print(json.dumps(...))."""
    return ctx.api("marketdata", PRE + body, env=env, timeout=timeout)


def real_store(ctx: Context) -> Path:
    path = ctx.real("MARKETDATA_HOME") / DB
    if not path.is_file():
        raise Skip(f"no market data store at {path}")
    return path


def sandbox_store(ctx: Context) -> dict[str, str]:
    env = ctx.env()
    if not (Path(env["MARKETDATA_HOME"]) / DB).is_file():
        raise Skip("the sandbox has no market data store")
    return env


def secrets(ctx: Context, least: int = 6) -> dict[str, str]:
    """name -> value of each secret the PC holds of at least `least` characters (a shorter one, the 4-digit MPIN, sits in dates and
    counts by chance: services/compare.py:101-114 leaves it unscrubbed for the same reason)."""
    out = {}
    for k in SECRET_VARS:
        v = ctx.env_real.get(k, "").strip()
        if len(v) >= least and not (v.startswith("<") and v.endswith(">")):
            out[k] = v
    return out


def leaked(text: str, found: dict[str, str]) -> list[str]:
    return sorted(name for name, value in found.items() if value in text)


def _own(ctx: Context, home: Path) -> dict[str, str]:
    real = ctx.env_real.get("MARKETDATA_HOME")
    if real and Path(real).resolve() == home.resolve():
        raise RuntimeError("a case's own home may never be the real one")
    return ctx.env(MARKETDATA_HOME=str(home), MARKETDATA_CONFIG=None)


def private_home(ctx: Context) -> dict[str, str]:
    """The environment of a home in the case's scratch folder holding a copy of the sandbox's store (writes land there only)."""
    src = Path(sandbox_store(ctx)["MARKETDATA_HOME"]) / DB
    home = ctx.scratch / "md"
    home.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, home / DB)
    return _own(ctx, home)


def tiny_home(ctx: Context) -> tuple[dict[str, str], Path]:
    """A tiny store of its own (the health dry run's sample: stocks AAA and BBB, ten weekdays from 2024-01-01, a split of AAA) in scratch."""
    home = ctx.scratch / "tiny"
    env = _own(ctx, home)
    code = (f"from pathlib import Path\nfrom marketdata.health import _sample_round_trip\nhome = Path({str(home)!r})\n"
            "home.mkdir(parents=True, exist_ok=True)\nprint(json.dumps(_sample_round_trip(home, None)))")
    ctx.api("marketdata", code, env=env)
    return env, home


def empty_home(ctx: Context) -> tuple[dict[str, str], Path]:
    home = ctx.scratch / "empty"
    return _own(ctx, home), home


def overlay(ctx: Context, env: dict[str, str], text: str) -> dict[str, str]:
    """env with MARKETDATA_CONFIG naming a scratch file holding text."""
    path = ctx.scratch / f"overlay_{len(list(ctx.scratch.glob('overlay_*')))}.json"
    path.write_text(text, encoding="utf-8")
    return {**env, "MARKETDATA_CONFIG": str(path)}


def offline(env: dict[str, str]) -> dict[str, str]:
    """env with every proxy variable at a dead port: no HTTP request gets out."""
    return {**env, "HTTPS_PROXY": DEAD_PROXY, "HTTP_PROXY": DEAD_PROXY, "https_proxy": DEAD_PROXY, "http_proxy": DEAD_PROXY, "NO_PROXY": "", "no_proxy": ""}


@contextmanager
def live_process() -> Iterator[int]:
    """A process that stays alive for the block: its id is a live lock holder."""
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(900)"])
    try:
        yield p.pid
    finally:
        p.kill()
        p.wait()


def dead_pid() -> int:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def sql(ctx: Context, env: dict[str, str], query: str, params: list | None = None) -> list:
    """Rows of a read-only query on the store the env names (lists of plain values)."""
    home = Path(env["MARKETDATA_HOME"]) / DB
    return ctx.api("marketdata", f"import duckdb\nc = duckdb.connect({str(home)!r}, read_only=True)\n"
                   f"rows = c.execute({query!r}, {params or []!r}).fetchall()\nc.close()\n"
                   "print(json.dumps([[None if v is None else v if isinstance(v, (int, float, str, bool)) else str(v) for v in r] for r in rows]))",
                   env=env)


def generation(ctx: Context, env: dict[str, str]) -> int:
    """The store's count of committed writes (meta.generation)."""
    rows = sql(ctx, env, "select value from meta where key = 'generation'")
    return int(rows[0][0]) if rows else 0


def write_sql(ctx: Context, env: dict[str, str], statement: str) -> None:
    """One statement on a case's own store (never the real or the shared sandbox one)."""
    home = Path(env["MARKETDATA_HOME"])
    if ctx.scratch not in home.parents:
        raise RuntimeError("write_sql only touches a store in the case's scratch folder")
    ctx.api("marketdata", f"import duckdb\nc = duckdb.connect({str(home / DB)!r})\nc.execute({statement!r})\nc.close()\nprint('null')", env=env)


def status_json(ctx: Context, env: dict | None = None) -> dict:
    doc = md(ctx, "status", "--json", env=env).json()
    check(isinstance(doc, dict), f"status --json printed {type(doc).__name__}, not an object")
    return doc


def special_sessions() -> list[str]:
    """marketdata/core/calendar.py's SPECIAL_SESSIONS, read from the source (the tester imports no layer code)."""
    tree = ast.parse((REPO / "marketdata" / "core" / "calendar.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "SPECIAL_SESSIONS" for t in node.targets):
            return list(ast.literal_eval(node.value))
    raise Defect("marketdata/core/calendar.py has no SPECIAL_SESSIONS", "keep the hand-kept list where calendar.py:9-14 says")


def imports(path: Path) -> set[str]:
    """The modules a Python file imports (dotted names; from-imports by their module)."""
    out: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            out.add(node.module)
    return out


def py_files(folder: str) -> list[Path]:
    return sorted(p for p in (REPO / folder).rglob("*.py") if ".venv" not in p.parts and "__pycache__" not in p.parts)


def lock_version(lock: Path, package: str) -> str | None:
    m = re.search(rf'name = "{package}"\r?\nversion = "([^"]+)"', lock.read_text(encoding="utf-8"))
    return m.group(1) if m else None


def no_traceback(r: Result) -> bool:
    return "Traceback" not in r.text


def first_line(text: str) -> str:
    return text.strip().splitlines()[0] if text.strip() else ""


def log_text(home: Path) -> str:
    return "".join(p.read_text(encoding="utf-8", errors="replace") for p in (home / "logs").glob("*.log")) if (home / "logs").is_dir() else ""


def logs(home: Path) -> set[str]:
    return {p.name for p in (home / "logs").glob("*.log")} if (home / "logs").is_dir() else set()


def need_read_only(module: str, command: str) -> None:
    if command not in READ_ONLY.get(module, set()):
        raise Skip(f"`{module} {command}` is not on bench.READ_ONLY yet (the marketdata worker's report asks for it)")


# ======================================================================================================================
# support: check and status as a person reads them at 7 am
# ======================================================================================================================
# read/report.py:188-215 and guide.md §7: check exits 0 fresh, 3 behind, 1 last run failed or a wrong owner entry; each line names its cure.
@case("S1-MD-001", area="marketdata", angle="support", severity="high", needs=("MARKETDATA_HOME",),
      title="check: the last run did not fail and no owner entry is wrong",
      expected="python -m marketdata check exits 0 or 3, never 1; every line when not ok names the command that fixes it")
def check_not_failed(ctx: Context) -> None:
    real_store(ctx)
    r = md(ctx, "check")
    check(r.code in (0, 3), f"check exited {r.code}: {r.text.strip()[:600]}", "read the Failed / Wrong entry line and fix what it names")
    if r.code == 3:
        bad = [x for x in r.out.splitlines() if x.strip() and "python -m marketdata" not in x]
        check(not bad, f"a behind line names no command: {bad[:3]}", "each verdict line names its cure (read/report.py:197-200)", "low")


# read/report.py:162 and 231-241: status --json's exit_code and state are check's verdict.
@case("S1-MD-002", area="marketdata", angle="architect", needs=("MARKETDATA_HOME",),
      title="check and status --json give one verdict",
      expected="check's exit code equals status --json's exit and its exit_code; state is ok/behind/failed for 0/3/1")
def one_verdict(ctx: Context) -> None:
    real_store(ctx)
    c = md(ctx, "check")
    s = md(ctx, "status", "--json")
    doc = s.json()
    state = {0: "ok", 3: "behind", 1: "failed"}.get(c.code)
    check(c.code == s.code == doc.get("exit_code"), f"check {c.code}, status exit {s.code}, status exit_code {doc.get('exit_code')}")
    check(doc.get("state") == state, f"state {doc.get('state')!r} for exit {c.code}")


# cli.py:272-275 and read/report.py:244-273: the status page's sections.
@case("S1-MD-003", area="marketdata", angle="support", severity="low", needs=("MARKETDATA_HOME",),
      title="status names the store, the newest final session, what is stored, the last run, the sources and the credentials",
      expected="status prints 'Market data store:', 'Newest final session:', 'Stored through:', 'Last run:', 'Sources, in the order' and "
               "'SmartAPI credentials:', with no traceback")
def status_page(ctx: Context) -> None:
    real_store(ctx)
    r = md(ctx, "status")
    want = ["Market data store:", "Newest final session:", "Stored through:", "Last run:", "Sources, in the order", "SmartAPI credentials:"]
    missing = [w for w in want if w not in r.out]
    check(not missing, f"status lacks {missing}")
    check(no_traceback(r), "status wrote a traceback")


# guide.md:173 "check and status only read the store. They write no log and create no folder."
@case("S1-MD-004", area="marketdata", angle="support", severity="low", needs=("MARKETDATA_HOME",),
      title="check and status write no log",
      expected="the home's logs folder holds the same files before and after check, status and status --json; no marketdata_check_* or "
               "marketdata_status_* file")
def no_log_from_reads(ctx: Context) -> None:
    home = real_store(ctx).parent
    before = logs(home)
    md(ctx, "check")
    md(ctx, "status")
    md(ctx, "status", "--json")
    after = logs(home)
    check(after == before, f"new log files: {sorted(after - before)}")
    check(not [n for n in after if n.startswith(("marketdata_check_", "marketdata_status_"))], "a check or status log exists")


# read/report.py:231-241, read/status.py:23-46: status --json's fields; credentials by name only.
@case("S1-MD-005", area="marketdata", angle="architect", needs=("MARKETDATA_HOME",),
      title="status --json carries the documented fields",
      expected="keys home, state, exit_code, newest_stored, newest_final, behind, gaps, sources, chosen, last_run, stale, history, running, "
               "wrong_entries and credentials {smartapi, unset} (names only)")
def status_fields(ctx: Context) -> None:
    real_store(ctx)
    doc = status_json(ctx)
    want = {"home", "state", "exit_code", "newest_stored", "newest_final", "behind", "gaps", "sources", "chosen", "last_run", "stale", "history",
            "running", "wrong_entries", "credentials"}
    check(want <= set(doc), f"missing keys {sorted(want - set(doc))}")
    creds = doc.get("credentials", {})
    check(set(creds) == {"smartapi", "unset"}, f"credentials holds {sorted(creds)}", "names only, never values (read/report.py:240)", "high")
    check(all(str(n).startswith("ANGEL_") for n in creds.get("unset", [])), f"unset names {creds.get('unset')}")


# read/status.py:58-63 and core/calendar.py:58-68: the newest final session is the calendar's, as of now in IST, finalAfterIST 20:00.
@case("S1-MD-006", area="marketdata", angle="market", severity="high", needs=("MARKETDATA_HOME",),
      title="the newest final session is the last trading day final by 20:00 IST",
      expected="status' newest_final equals Calendar.last_final_session(now IST, 20:00), is a trading day, and is today only from 20:00 IST")
def newest_final(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "now = datetime.now(IST)\ncal = md.calendar()\nst = md.status(now)\n"
                   "print(json.dumps({'final': st.newest_final, 'cal': cal.last_final_session(now, '20:00').isoformat(), "
                   "'trading': cal.is_trading_day(st.newest_final), 'today': now.date().isoformat(), 'hhmm': now.strftime('%H:%M')}))")
    check(got["final"] == got["cal"], f"status says {got['final']}, the calendar {got['cal']}")
    check(got["trading"], f"{got['final']} is not a trading day in the store's calendar")
    check(got["final"] <= got["today"], f"newest final {got['final']} is after today {got['today']}")
    if got["hhmm"] < "20:00":
        check(got["final"] < got["today"], f"before 20:00 IST today ({got['today']}) is already called final")


# read/status.py:66-76: stale lists the calendar sessions after the newest stored stock (or benchmark) bars through the newest final one.
@case("S1-MD-007", area="marketdata", angle="support", needs=("MARKETDATA_HOME",),
      title="status' stale sessions are exactly the missing final sessions",
      expected="stale == the calendar's sessions after newest_stored (stock bars, NIFTY 50) through newest_final; empty when both are current")
def stale_sessions(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "st = md.status()\ncal = md.calendar()\nwant = set()\n"
                   "for last in (st.newest_stored.get('bars'), st.newest_stored.get('index NIFTY 50')):\n"
                   "    if last and last < st.newest_final:\n        want |= set(cal.sessions_between(last, st.newest_final))\n"
                   "print(json.dumps({'stale': st.stale, 'want': sorted(want)}))")
    check(got["stale"] == got["want"], f"stale {got['stale'][:5]} vs the calendar's missing sessions {got['want'][:5]}")


# read/status.py:110-128 and storage/duckdb_store.py:59-61: the last run is an update or backfill; a running mark shows only while fresh.
@case("S1-MD-008", area="marketdata", angle="support", needs=("MARKETDATA_HOME",),
      title="the last run and the running mark are well formed",
      expected="last_run has a status in ok/failed/partial/behind and kind run; a shown running mark's last write is within staleAfterHours (6 h)")
def last_run(ctx: Context) -> None:
    real_store(ctx)
    doc = status_json(ctx)
    run = doc.get("last_run") or {}
    check(run, "no update or backfill run is recorded", "run python -m marketdata update")
    check(run.get("status") in ("ok", "failed", "partial", "behind"), f"last run status {run.get('status')!r}")
    check(run.get("kind", "run") == "run", f"the last run is of kind {run.get('kind')!r}: a maintenance write counts as the last run")
    running = doc.get("running") or {}
    if running:
        last = datetime.fromisoformat(str(running["last_write"])[:19]).replace(tzinfo=UTC)  # the store keeps UTC without an offset
        check(datetime.now(UTC) - last <= timedelta(hours=6, minutes=5), f"a running mark last written {running['last_write']} UTC is still shown")


# marketdata/config.json:14-16 and CLAUDE.md gotcha: prices, indices and corporate actions are chosen; the other orders are placeholders.
@case("S1-MD-009", area="marketdata", angle="support", severity="low", needs=("MARKETDATA_HOME",),
      title="status marks which source orders are chosen",
      expected="dailyBars, indexBars and corporateActions chosen true; status' chosen is false while any order is a placeholder")
def chosen_orders(ctx: Context) -> None:
    real_store(ctx)
    doc = status_json(ctx)
    src = doc.get("sources", {})
    for ds in ("dailyBars", "indexBars", "corporateActions"):
        check(src.get(ds, {}).get("chosen") is True, f"{ds} chosen {src.get(ds, {}).get('chosen')!r}")
    check(doc.get("chosen") == all(e.get("chosen") for e in src.values()), f"chosen {doc.get('chosen')} disagrees with the orders")


# read/status.py:20 and 103-107: gaps are day-only lists of the last 30 days, named "<dataset> <day>".
@case("S1-MD-010", area="marketdata", angle="support", severity="low", needs=("MARKETDATA_HOME",),
      title="status' gaps are recent day-only lists",
      expected="each gap reads 'marketCaps <day>' or 'surveillance <day>' with the day within 30 days before the newest final session")
def gaps(ctx: Context) -> None:
    real_store(ctx)
    doc = status_json(ctx)
    final = date.fromisoformat(doc["newest_final"])
    bad = []
    for g in doc.get("gaps", []):
        name, _, day = g.partition(" ")
        if name not in ("marketCaps", "surveillance") or not ISO.fullmatch(day) or not 0 <= (final - date.fromisoformat(day)).days <= 30:
            bad.append(g)
    check(not bad, f"odd gaps: {bad[:5]}")


# cli.py:272-275: the credentials line names the file to fill when a SmartAPI value is unset, and never a value.
@case("S1-MD-011", area="marketdata", angle="support", severity="low", needs=("MARKETDATA_HOME",),
      title="status says whether SmartAPI's credentials are set and where to fill them",
      expected="'SmartAPI credentials: set', or 'not all set (names): fill <credentials file>'")
def creds_line(ctx: Context) -> None:
    real_store(ctx)
    r = md(ctx, "status")
    line = next((x for x in r.out.splitlines() if x.startswith("SmartAPI credentials:")), "")
    check(line, "no SmartAPI credentials line")
    check(line == "SmartAPI credentials: set" or ("not all set (" in line and "fill " in line), f"line reads {line[:120]!r}")


# ======================================================================================================================
# market: the trading calendar
# ======================================================================================================================
def span(ctx: Context) -> tuple[str, str]:
    """The first and newest stored stock session: the span every session check covers."""
    got = sql(ctx, ctx.env(), "select cast(min(b.date) as varchar), cast(max(b.date) as varchar) from bars b join instruments i using (instrument_id) "
                              "where i.kind = 'equity'")
    if not got or not got[0][0]:
        raise Skip("the store holds no stock bar")
    return got[0][0], got[0][1]


# core/calendar.py:9-14 (SPECIAL_SESSIONS) and services/reference.py:42-49: a backfill adds the weekend and holiday sessions of its range.
@case("S1-MD-012", area="marketdata", angle="market", severity="high", needs=("MARKETDATA_HOME",),
      title="every hand-kept special session in the stored span is a session of the calendar",
      expected="each SPECIAL_SESSIONS day (Budget days, DR drills, Muhurat) between the first and newest RELIANCE bar is a trading day")
def special_in_calendar(ctx: Context) -> None:
    real_store(ctx)
    first, last = span(ctx)
    days = [d for d in special_sessions() if first <= d <= last]
    if not days:
        raise Skip("no special session inside the stored span")
    got = api(ctx, f"cal = md.calendar()\nprint(json.dumps([d for d in {days!r} if not cal.is_trading_day(d)]))")
    check(not got, f"special sessions the calendar calls closed: {got}", "python -m marketdata backfill --from 2009-10-17 (guide §8a)")


# services/reference.py:43 (a backfill "then fetches their prices") and ADR 0007: special sessions carry bars.
@case("S1-MD-013", area="marketdata", angle="market", severity="high", needs=("MARKETDATA_HOME",),
      title="every special session in the stored span has stock bars",
      expected="on each SPECIAL_SESSIONS day inside the stored span, at least half the liquid stocks (RELIANCE, HDFCBANK, INFY ...) have a bar")
def special_have_bars(ctx: Context) -> None:
    real_store(ctx)
    first, last = span(ctx)
    days = [d for d in special_sessions() if first <= d <= last]
    if not days:
        raise Skip("no special session inside the stored span")
    got = api(ctx, f"out = {{}}\nfor d in {days!r}:\n    p = md.panel('close', {LIQUID!r}, d, d, adjust='raw')\n"
                   "    out[d] = int(p.notna().sum().sum())\nprint(json.dumps(out))")
    thin = {d: n for d, n in got.items() if n < len(LIQUID) // 2}
    check(not thin, f"special sessions with few or no liquid bars (day: stocks with a bar): {thin}")


# core/calendar.py:17-33: an unlisted weekend is closed; a weekend session must be in the calendar as special, or no reader counts it.
@case("S1-MD-014", area="marketdata", angle="market", needs=("MARKETDATA_HOME",),
      title="every weekend day with a RELIANCE bar is a session of the calendar",
      expected="each Saturday or Sunday on which RELIANCE has a stored bar is a trading (special) day in the calendar")
def weekend_bars(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "cal = md.calendar()\nb = md.bars(['RELIANCE'], adjust='raw')\n"
                   "print(json.dumps([d for d in b.date if date.fromisoformat(d).weekday() >= 5 and not cal.is_trading_day(d)]))")
    check(not got, f"weekend bars on days the calendar calls closed: {got[:10]}")


# services/reference.py:14-39 (NSE's holiday master, lists from 2011) and providers/nse_site.py:170-182; NSE shuts on these days every year.
@case("S1-MD-015", area="marketdata", angle="market", severity="high", needs=("MARKETDATA_HOME",),
      title="Republic Day, Independence Day, Gandhi Jayanti and Christmas are holidays with no bars",
      expected="every Jan 26, Aug 15, Oct 2 and Dec 25 on a weekday from 2011 to the newest stored session is closed in the calendar and has no liquid bar")
def national_holidays(ctx: Context) -> None:
    real_store(ctx)
    first, last = span(ctx)
    days = [f"{y}-{md_}" for y in range(max(2011, int(first[:4])), int(last[:4]) + 1) for md_ in ("01-26", "08-15", "10-02", "12-25")]
    days = [d for d in days if first <= d <= last and date.fromisoformat(d).weekday() < 5]
    got = api(ctx, f"cal = md.calendar()\nopen_ = [d for d in {days!r} if cal.is_trading_day(d)]\nbars = []\nfor d in {days!r}:\n"
                   f"    p = md.panel('close', {LIQUID!r}, d, d, adjust='raw')\n    bars += [d] if int(p.notna().sum().sum()) else []\n"
                   "print(json.dumps({'open': open_, 'bars': bars}))")
    check(not got["open"], f"national holidays the calendar calls sessions: {got['open'][:8]}", "the holiday list of those years did not load")
    check(not got["bars"], f"liquid bars stored on national holidays: {got['bars'][:8]}")


# core/calendar.py:17-27 and providers/nse_site.py:170-182: a day the calendar marks special is a session, and it was traded.
@case("S1-MD-016", area="marketdata", angle="market", needs=("MARKETDATA_HOME",),
      title="every special day of the calendar up to the newest session is open and traded",
      expected="each calendar day of status special (Muhurat, a weekend session) up to the newest stored session is a trading day with liquid bars")
def calendar_special(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "cal = md.calendar()\nlast = md.date\nout = {}\nfor d in sorted(cal.special):\n    if d > last:\n        continue\n"
                   f"    p = md.panel('close', {LIQUID!r}, d, d, adjust='raw')\n    out[d] = [cal.is_trading_day(d), int(p.notna().sum().sum())]\n"
                   "print(json.dumps(out))")
    if not got:
        raise Skip("the calendar holds no special session")
    bad = {d: v for d, v in got.items() if not v[0] or v[1] < len(LIQUID) // 2}
    check(not bad, f"special days closed or untraded (day: [open, liquid bars]): {dict(list(bad.items())[:8])}")


# services/reference.py:14-39 (the holiday master, strict for the update) and :52 (NSE lists from 2011).
@case("S1-MD-017", area="marketdata", angle="market", needs=("MARKETDATA_HOME",),
      title="each year from 2011 to the newest session's year has NSE's weekday holidays stored",
      expected="every calendar year from 2011 through the newest session's year holds at least five weekday holidays (NSE lists 12 to 19 a year)")
def holiday_years(ctx: Context) -> None:
    real_store(ctx)
    first, _ = span(ctx)
    got = api(ctx, f"cal = md.calendar()\nlast = int(md.date[:4])\nout = {{}}\nfor y in range(max(2011, {int(first[:4]) + 1}), last + 1):\n"
                   "    out[y] = sum(1 for d in cal.holidays if d.startswith(f'{y}-') and date.fromisoformat(d).weekday() < 5)\n"
                   "print(json.dumps(out))")
    thin = {y: n for y, n in got.items() if n < 5}
    check(not thin, f"years with few weekday holidays stored: {thin}", "python -m marketdata backfill --from <that year>-01-01 fetches the list")


# services/reference.py:52-74: before 2011 the holidays are inferred from the files (step inferredHolidays).
@case("S1-MD-018", area="marketdata", angle="market", severity="low", needs=("MARKETDATA_HOME",),
      title="the years before 2011 have inferred holidays",
      expected="each of 2008, 2009 and 2010 inside the stored span holds at least five weekday holidays (no source lists them; the backfill infers them)")
def inferred_holidays(ctx: Context) -> None:
    real_store(ctx)
    first, _ = span(ctx)
    years = [y for y in (2008, 2009, 2010) if first <= f"{y}-01-31"]
    if not years:
        raise Skip("the stored history starts after 2010")
    got = api(ctx, f"cal = md.calendar()\nprint(json.dumps({{y: sum(1 for d in cal.holidays if d.startswith(f'{{y}}-') "
                   f"and date.fromisoformat(d).weekday() < 5) for y in {years!r}}}))")
    thin = {y: n for y, n in got.items() if n < 5}
    check(not thin, f"pre-2011 years with few holidays: {thin}", "a backfill from 2007-09-17 runs step inferredHolidays")


# core/calendar.py:70-74 and 87-92: the weekly rebalance date is the week's last Mon-Fri session; execution is the next Mon-Fri session.
@case("S1-MD-019", area="marketdata", angle="market", severity="high", needs=("MARKETDATA_HOME",),
      title="rebalance and execution dates over the last two years follow their rules",
      expected="live_rebalance_date is the last Mon-Fri trading day of its ISO week; execution_date is the first Mon-Fri trading day after it")
def rebalance_rules(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "cal = md.calendar()\nend = date.fromisoformat(md.date)\nbad = []\nd = end - timedelta(days=730)\n"
                   "while d <= end:\n    r = cal.live_rebalance_date(d)\n    mon = d - timedelta(days=d.weekday())\n"
                   "    week = [mon + timedelta(days=i) for i in range(5) if cal.is_trading_day(mon + timedelta(days=i))]\n"
                   "    if r != (week[-1] if week else None):\n        bad.append(['rebalance', d.isoformat(), str(r)])\n"
                   "    if r is not None:\n        e = cal.execution_date(r)\n        gap = [r + timedelta(days=i) for i in range(1, (e - r).days)]\n"
                   "        if e.weekday() >= 5 or not cal.is_trading_day(e) or any(g.weekday() < 5 and cal.is_trading_day(g) for g in gap):\n"
                   "            bad.append(['execution', r.isoformat(), e.isoformat()])\n    d += timedelta(days=7)\nprint(json.dumps(bad))")
    check(not got, f"dates off their rule: {got[:6]}")


# core/calendar.py:76-85: monthly means the last weekly rebalance date of its month.
@case("S1-MD-020", area="marketdata", angle="market", needs=("MARKETDATA_HOME",),
      title="the monthly schedule picks the last rebalance date of each month",
      expected="Calendar.scheduled(r, 'monthly') is true exactly when the next rebalance date is in another month: one a month, over two years")
def monthly(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "cal = md.calendar()\nend = date.fromisoformat(md.date)\nd = end - timedelta(days=730)\nrs = []\n"
                   "while d <= end + timedelta(days=60):\n    r = cal.live_rebalance_date(d)\n    rs += [r] if r else []\n    d += timedelta(days=7)\n"
                   "bad = [a.isoformat() for a, b in zip(rs, rs[1:]) if cal.scheduled(a, 'monthly') != (a.month != b.month)]\n"
                   "cut = rs[-9].strftime('%Y-%m')\nper = {}\nfor a in rs:\n    m = a.strftime('%Y-%m')\n    if m < cut:\n"
                   "        per[m] = per.get(m, 0) + cal.scheduled(a, 'monthly')\n"
                   "print(json.dumps({'bad': bad, 'months': {m: n for m, n in per.items() if n != 1}}))")
    check(not got["bad"], f"monthly flag off its rule on {got['bad'][:6]}")
    check(not got["months"], f"months without exactly one monthly date: {got['months']}")


# core/calendar.py:43-56: add_sessions and sessions_between count the same sessions.
@case("S1-MD-021", area="marketdata", angle="market", severity="low", needs=("MARKETDATA_HOME",),
      title="add_sessions and sessions_between agree",
      expected="for days through two years and n of 1, 5 and 21, sessions_between(day, add_sessions(day, n)) holds n sessions ending on it")
def session_math(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "cal = md.calendar()\nend = date.fromisoformat(md.date)\nbad = []\nd = end - timedelta(days=730)\nwhile d <= end:\n"
                   "    for n in (1, 5, 21):\n        e = cal.add_sessions(d, n)\n        s = cal.sessions_between(d.isoformat(), e.isoformat())\n"
                   "        if len(s) != n or s[-1] != e.isoformat():\n            bad.append([d.isoformat(), n])\n    d += timedelta(days=11)\n"
                   "print(json.dumps(bad))")
    check(not got, f"disagreements: {got[:6]}")


# core/calendar.py:95-99 and 70-74: two implementations of "the week's last Mon-Fri session" (marketdata.api exports rebalance_dates).
@case("S1-MD-022", area="marketdata", angle="architect", needs=("MARKETDATA_HOME",),
      title="rebalance_dates and live_rebalance_date name the same days",
      expected="over two years of the store's sessions, rebalance_dates(sessions) equals {live_rebalance_date(d)} for each full week")
def two_rebalance_rules(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "import pandas as pd\nfrom marketdata.api import rebalance_dates\ncal = md.calendar()\nend = date.fromisoformat(md.date)\n"
                   "start = end - timedelta(days=730)\nend = end - timedelta(days=end.weekday() + 1)\n"
                   "days = cal.days(start + timedelta(days=7 - start.weekday()), end)\n"
                   "a = {str(x.date()) for x in rebalance_dates(pd.DatetimeIndex(days))}\nb = {cal.live_rebalance_date(d).isoformat() for d in days}\n"
                   "print(json.dumps({'only_a': sorted(a - b), 'only_b': sorted(b - a)}))")
    check(not got["only_a"] and not got["only_b"], f"only rebalance_dates: {got['only_a'][:5]}; only live_rebalance_date: {got['only_b'][:5]}")


# ======================================================================================================================
# market: corporate actions on the real store
# ======================================================================================================================
def actions_on(ctx: Context, symbols: list[str], start: str, end: str) -> dict:
    """symbol -> its stored actions from start to end ([ex_date, kind, ratio or amount, source]); symbols the store lacks are absent."""
    return api(ctx, f"known = set(md.instruments().symbol)\nout = {{}}\nfor s in {symbols!r}:\n    if s not in known:\n        continue\n"
                    f"    a = md.actions([s], {start!r}, {end!r})\n"
                    "    out[s] = [[r.ex_date, r.kind, float(r.amount if r.kind == 'dividend' else r.ratio), r.source] for r in a.itertuples()]\n"
                    "print(json.dumps(out))")


def share_change(rows: list, day: str) -> float:
    """The day's share-count change: the product of its split and bonus ratios (services/actions.py:183-185)."""
    out = 1.0
    for d, kind, size, _ in rows:
        if d == day and kind in ("split", "bonus"):
            out *= size
    return out


# architecture.md §11 and providers/nse_site.py:55-59: a bonus of preference shares ("Bonus Ncrps 4:1") is no equity bonus.
@case("S1-MD-023", area="marketdata", angle="market", severity="high", needs=("MARKETDATA_HOME",),
      title="no equity bonus is stored for the preference-share bonuses of TVSMOTOR, TVSHLTD and SIYSIL",
      expected="no split or bonus on TVSMOTOR 2025-08-25, TVSHLTD 2026-09-08 or SIYSIL 2026-08-21 (each would cut earlier prices by 5, 47, 20)")
def preference_bonus(ctx: Context) -> None:
    real_store(ctx)
    want = {"TVSMOTOR": "2025-08-25", "TVSHLTD": "2026-09-08", "SIYSIL": "2026-08-21"}
    got = actions_on(ctx, list(want), "2025-08-01", "2026-09-30")
    if not got:
        raise Skip("the store holds none of TVSMOTOR, TVSHLTD, SIYSIL")
    bad = [f"{s} {d}" for s, d in want.items() for r in got.get(s, []) if r[0] == d and r[1] in ("split", "bonus")]
    check(not bad, f"wrong equity bonuses stored: {bad}", "delete marketdata.duckdb and backfill (guide §5, §10)")


# doc/news/architecture.md §10 and news ADR 0001: ZEEL's 33% fall of 23 Jan 2024 was a crash, never a split.
@case("S1-MD-024", area="marketdata", angle="market", severity="high", needs=("MARKETDATA_HOME",),
      title="ZEEL's crash of 2024-01-23 is not stored as a split",
      expected="no split or bonus of ZEEL from 2024-01-16 to 2024-01-30")
def zeel_crash(ctx: Context) -> None:
    real_store(ctx)
    got = actions_on(ctx, ["ZEEL"], "2024-01-16", "2024-01-30")
    if "ZEEL" not in got:
        raise Skip("the store holds no ZEEL")
    bad = [r[:3] for r in got["ZEEL"] if r[1] in ("split", "bonus")]
    check(not bad, f"ZEEL actions that hide the loss: {bad}", "python -m marketdata recheck-actions, then --apply")


# news ADR 0001 context and marketdata ADR 0007: VEDL's demerger of 30 Apr 2026 is a demerger, not a 63% loss.
@case("S1-MD-025", area="marketdata", angle="economist", severity="high", needs=("MARKETDATA_HOME",),
      title="VEDL's demerger of 2026-04-30 is stored and the adjusted prices show no crash",
      expected="a demerger of VEDL on 2026-04-30 with a ratio above 1, and the split-adjusted close moves less than 30% from the session before")
def vedl_demerger(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "if 'VEDL' not in set(md.instruments().symbol):\n    print(json.dumps(None))\nelse:\n"
                   "    a = md.actions(['VEDL'], '2026-04-23', '2026-05-07')\n    b = md.bars(['VEDL'], '2026-04-20', '2026-05-05')\n"
                   "    c = dict(zip(b.date, b.close))\n    prev = max((d for d in c if d < '2026-04-30'), default=None)\n"
                   "    move = float(c['2026-04-30'] / c[prev] - 1) if prev and '2026-04-30' in c else None\n"
                   "    print(json.dumps({'acts': [[r.ex_date, r.kind, r.ratio] for r in a.itertuples()], 'move': move}))")
    if got is None:
        raise Skip("the store holds no VEDL")
    dem = [r for r in got["acts"] if r[1] == "demerger" and r[0] == "2026-04-30"]
    check(dem and (dem[0][2] or 0) > 1, f"VEDL's actions round 2026-04-30: {got['acts']}",
          "python -m marketdata recheck-actions --apply, or add-action VEDL 2026-04-30 demerger")
    if got["move"] is not None:
        check(abs(got["move"]) < 0.30, f"the adjusted close moves {got['move']:+.0%} across the ex-date", "the demerger must scale earlier prices (ADR 0007)")


# architecture.md §3: AHCL 24 Apr 2026 split 5 and bonus 2 adjust by their product, about 10.
@case("S1-MD-026", area="marketdata", angle="market", needs=("MARKETDATA_HOME",),
      title="AHCL's split and bonus of 2026-04-24 change the share count tenfold",
      expected="the product of AHCL's split and bonus ratios on 2026-04-24 is 10 (within 1%)")
def ahcl(ctx: Context) -> None:
    real_store(ctx)
    got = actions_on(ctx, ["AHCL"], "2026-04-20", "2026-04-28")
    if "AHCL" not in got:
        raise Skip("the store holds no AHCL")
    k = share_change(got["AHCL"], "2026-04-24")
    check(abs(k / 10 - 1) <= 0.01, f"AHCL's share change on 2026-04-24 is x{k:g}: {got['AHCL']}")


# guide.md §8a: EASEMYTRIP 2022-11-21, a 1:2 split and a 3:1 bonus, x8 in all.
@case("S1-MD-027", area="marketdata", angle="market", needs=("MARKETDATA_HOME",),
      title="EASEMYTRIP's split and bonus of 2022-11-21 change the share count eightfold",
      expected="the product of EASEMYTRIP's split and bonus ratios on 2022-11-21 is 8 (within 1%)")
def easemytrip(ctx: Context) -> None:
    real_store(ctx)
    got = actions_on(ctx, ["EASEMYTRIP"], "2022-11-14", "2022-11-28")
    if "EASEMYTRIP" not in got:
        raise Skip("the store holds no EASEMYTRIP")
    k = share_change(got["EASEMYTRIP"], "2022-11-21")
    check(abs(k / 8 - 1) <= 0.01, f"EASEMYTRIP's share change on 2022-11-21 is x{k:g}: {got['EASEMYTRIP']}")


# services/owner.py:89-91 (KESORAMIND 2025-03-10, a demerger of 20) and services/actions.py:216-219 (ADANIENT 2015-06-03).
@case("S1-MD-028", area="marketdata", angle="market", needs=("MARKETDATA_HOME",),
      title="the known demergers of KESORAMIND and ADANIENT are stored",
      expected="a demerger of KESORAMIND on 2025-03-10 with a ratio above 10, and one of ADANIENT on 2015-06-03")
def known_demergers(ctx: Context) -> None:
    real_store(ctx)
    got = {**actions_on(ctx, ["KESORAMIND"], "2025-03-03", "2025-03-17"), **actions_on(ctx, ["ADANIENT"], "2015-05-27", "2015-06-10")}
    if not got:
        raise Skip("the store holds neither KESORAMIND nor ADANIENT")
    if "KESORAMIND" in got:
        k = [r for r in got["KESORAMIND"] if r[0] == "2025-03-10" and r[1] == "demerger"]
        check(k and k[0][2] > 10, f"KESORAMIND round 2025-03-10: {got['KESORAMIND']}")
    if "ADANIENT" in got:
        check(any(r[0] == "2015-06-03" and r[1] == "demerger" for r in got["ADANIENT"]), f"ADANIENT round 2015-06-03: {got['ADANIENT']}")


# ADR 0007 (SBI's and Asian Paints' splits were known only from prices until NSE's older wordings were read).
@case("S1-MD-029", area="marketdata", angle="market", needs=("MARKETDATA_HOME",),
      title="SBI's 2014 split and Asian Paints' 2013 split are stored as tenfold splits",
      expected="SBIN has a split of 10 in November 2014 and ASIANPAINT one of 10 in 2013")
def old_splits(ctx: Context) -> None:
    real_store(ctx)
    got = {**actions_on(ctx, ["SBIN"], "2014-11-01", "2014-11-30"), **actions_on(ctx, ["ASIANPAINT"], "2013-01-01", "2013-12-31")}
    if not got:
        raise Skip("the store holds neither SBIN nor ASIANPAINT")
    for s, rows in got.items():
        k = max((share_change(rows, r[0]) for r in rows), default=1.0)
        check(abs(k / 10 - 1) <= 0.01, f"{s}'s splits in the window: {rows}")


# services/actions.py:216-226: a demerger's ratio is the last close before over the day's open (over the close when it fell after the open).
@case("S1-MD-030", area="marketdata", angle="economist", needs=("MARKETDATA_HOME",),
      title="every stored demerger's ratio is what the stored prices measure",
      expected="for each demerger not from the owner: ratio == round(close before / open (or close when close < 0.7 open), 6) and >= 1.03")
def demerger_ratios(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "a = md.actions(None)\na = a[(a.kind == 'demerger') & (a.source != 'owner')]\nbad = []\n"
                   "for r in a.itertuples():\n"
                   "    b = md.bars([r.symbol], (date.fromisoformat(r.ex_date) - timedelta(days=30)).isoformat(), r.ex_date, adjust='raw')\n"
                   "    if len(b) < 2 or b.date.iloc[-1] != r.ex_date:\n        bad.append([r.symbol, r.ex_date, 'no bars'])\n        continue\n"
                   "    before, now = float(b.close.iloc[-2]), b.iloc[-1]\n    after = float(now.close) if now.close < 0.7 * now.open else float(now.open)\n"
                   "    want = round(before / after, 6)\n    if abs(r.ratio / want - 1) > 1e-4 or r.ratio < 1.03:\n"
                   "        bad.append([r.symbol, r.ex_date, round(float(r.ratio / want), 4)])\nprint(json.dumps({'n': len(a), 'bad': bad}))")
    if not got["n"]:
        raise Skip("no demerger stored")
    check(not got["bad"], f"{len(got['bad'])} of {got['n']} demergers off their measure (symbol, day, stored/measured): {got['bad'][:8]}")


# core/adjust.py:93-98: a dividend at or above the close before its ex-date makes every total-return read of the stock raise.
@case("S1-MD-031", area="marketdata", angle="economist", severity="high", needs=("MARKETDATA_HOME",),
      title="every stored dividend is below the raw close before its ex-date",
      expected="no dividend amount >= the stock's raw close on the bar before its ex-date (frame_compat and bars adjust='total' would fail)")
def dividends_below_close(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "a = md.actions(None)\na = a[a.kind == 'dividend']\nbad = []\nsyms = sorted(set(a.symbol))\n"
                   "for i in range(0, len(syms), 200):\n    part = syms[i:i + 200]\n    p = md.panel('close', part, adjust='raw')\n"
                   "    for r in a[a.symbol.isin(part)].itertuples():\n        if r.symbol not in p.columns:\n            continue\n"
                   "        col = p[r.symbol].dropna()\n        before = col[col.index < r.ex_date]\n"
                   "        if len(before) and r.amount >= float(before.iloc[-1]):\n            bad.append([r.symbol, r.ex_date])\n"
                   "print(json.dumps({'n': len(a), 'bad': bad}))")
    if not got["n"]:
        raise Skip("no dividend stored")
    check(not got["bad"], f"{len(got['bad'])} dividends at or above the close before (symbol, ex-date): {got['bad'][:8]}")


# services/owner.py:89-92 (the widest real actions of 2007-2026) and core/models.py:193-220 (a bonus adds shares).
@case("S1-MD-032", area="marketdata", angle="market", needs=("MARKETDATA_HOME",),
      title="every stored split, bonus and demerger is of a size real ones have",
      expected="splits between 1:1000 and 1000:1, bonuses above 1 and at most 100, demergers above 1 and at most 100")
def action_sizes(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "a = md.actions(None)\nbad = []\nfor r in a.itertuples():\n    k = r.ratio\n"
                   "    if r.kind == 'split' and not (1e-3 * (1 - 1e-9) <= k <= 1e3 * (1 + 1e-9)):\n        bad.append([r.symbol, r.ex_date, r.kind])\n"
                   "    if r.kind in ('bonus', 'demerger') and not (1 < k <= 100 * (1 + 1e-9)):\n        bad.append([r.symbol, r.ex_date, r.kind])\n"
                   "print(json.dumps(bad))")
    check(not got, f"actions of an impossible size: {got[:8]}")


# services/actions.py:188-213 and ADR 0007 ("Two equal splits, or two equal dividends, within 5 days are one event").
@case("S1-MD-033", area="marketdata", angle="market", needs=("MARKETDATA_HOME",),
      title="no event is stored twice under two dates",
      expected="no stock has two split/bonus groups, or two dividends, of equal size (within 3%) within 5 calendar days")
def twins(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "a = md.actions(None)\ng = {}\nfor r in a.itertuples():\n    grp = 'shares' if r.kind in ('split', 'bonus') else r.kind\n"
                   "    size = float(r.amount if r.kind == 'dividend' else r.ratio)\n    key = (r.symbol, r.ex_date, grp)\n"
                   "    g[key] = g.get(key, 1.0) * size if grp == 'shares' else size\nby = {}\nfor (s, d, grp), v in g.items():\n"
                   "    if grp in ('shares', 'dividend'):\n        by.setdefault((s, grp), []).append((d, v))\nbad = []\n"
                   "for (s, grp), rows in by.items():\n    rows.sort()\n    for x, y in zip(rows, rows[1:]):\n"
                   "        if (date.fromisoformat(y[0]) - date.fromisoformat(x[0])).days <= 5 and abs(x[1] / y[1] - 1) <= 0.03:\n"
                   "            bad.append([s, grp, x[0], y[0]])\nprint(json.dumps(bad))")
    check(not got, f"{len(got)} events stored twice (symbol, kind, day, day): {got[:8]}", "python -m marketdata recheck-actions --apply drops twins")


# services/recheck.py:91: "a factor this near 1 is no split" (Yahoo's near-1 factors).
@case("S1-MD-034", area="marketdata", angle="market", needs=("MARKETDATA_HOME",),
      title="no split of a factor between 0.95 and 1.05 is stored",
      expected="every stored split's ratio is below 0.95 or above 1.05")
def near_one(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "a = md.actions(None)\na = a[(a.kind == 'split') & (a.ratio >= 0.95) & (a.ratio <= 1.05)]\n"
                   "print(json.dumps([[r.symbol, r.ex_date, r.source] for r in a.itertuples()]))")
    check(not got, f"near-1 splits: {got[:8]}", "python -m marketdata recheck-actions --apply")


# services/actions.py:229-238 and news ADR 0001: a tape split stays when the news confirms it, or when it is 2.5x+ and nobody calls it a crash.
@case("S1-MD-035", area="marketdata", angle="market", severity="high",
      title="a price-only split is booked by the news ADR's rule",
      expected="decide(): 1.5 not asked -> left out; 3 nothing said -> kept; 3 called a crash -> left out; a confirmed demerger -> demerger; "
               "a confirmed crash -> left out; a 1:3 consolidation called a rally -> left out")
def decide_rule(ctx: Context) -> None:
    got = ctx.api("marketdata", "from marketdata.services.actions import decide\nfrom marketdata.core.models import Action\n"
                  "from news.api import Verdict, Item\ni = Item('2024-01-23', 'x', 'p')\n"
                  "a = lambda k: Action('ZZ', '2024-01-23', 'split', k, None, 'tape')\n"
                  "out = {'small': decide(a(1.5), None), 'big': decide(a(3.0), Verdict(None, 0.0)), 'crash': decide(a(3.0), Verdict('crash', 0.5, (i,))),\n"
                  "       'demerger': decide(a(3.0), Verdict('demerger', 0.75, (i, i))), 'confirmed_crash': decide(a(3.0), Verdict('crash', 0.75, (i, i))),\n"
                  "       'consolidation': decide(a(1 / 3), Verdict('rally', 0.5, (i,)))}\n"
                  "print(json.dumps({k: None if v[0] is None else v[0].kind for k, v in out.items()}))")
    want = {"small": None, "big": "split", "crash": None, "demerger": "demerger", "confirmed_crash": None, "consolidation": None}
    check(got == want, f"decide gave {got}, the rule says {want}")


# ======================================================================================================================
# market: surveillance lists (read by the risk manager's buy gate)
# ======================================================================================================================
def newest_lists(ctx: Context) -> dict:
    got = api(ctx, "s = md.surveillance()\nprint(json.dumps({'date': s.date.max() if len(s) else None, "
                   "'rows': [[r.list, r.symbol, str(r.stage)] for r in s.itertuples()]}))")
    if not got["date"]:
        raise Skip("the store holds no surveillance list")
    return got


# providers/nse_site.py:185-218 (all four lists or none) and storage/duckdb_store.py:680-690 (one snapshot a session).
@case("S1-MD-036", area="marketdata", angle="market", severity="high", needs=("MARKETDATA_HOME",),
      title="the newest surveillance snapshot is a whole one of a recent session",
      expected="its date is a trading day within 5 sessions of the newest stored session, and it holds ASM and BAND rows")
def lists_whole(ctx: Context) -> None:
    real_store(ctx)
    got = newest_lists(ctx)
    lists = {r[0] for r in got["rows"]}
    check({"ASM", "BAND"} <= lists, f"the {got['date']} snapshot holds only {sorted(lists)}")
    near = api(ctx, f"cal = md.calendar()\nprint(json.dumps([cal.is_trading_day({got['date']!r}), len(cal.sessions_between({got['date']!r}, md.date))]))")
    check(near[0], f"the snapshot is dated {got['date']}, not a session")
    check(near[1] <= 5, f"the newest snapshot is {near[1]} sessions old", "lists NSE serves for the day only: the evening update must run")


# providers/nse_site.py:425-434 (the band % as NSE gives it); NSE's price bands are 2, 5, 10 and 20%.
@case("S1-MD-037", area="marketdata", angle="market", needs=("MARKETDATA_HOME",),
      title="every price band is one NSE uses",
      expected="each BAND row's stage is 2, 5, 10 or 20")
def bands(ctx: Context) -> None:
    real_store(ctx)
    got = newest_lists(ctx)
    odd = sorted({r[2] for r in got["rows"] if r[0] == "BAND"} - {"2", "5", "10", "20"})
    check(not odd, f"band values outside 2/5/10/20: {odd[:10]}")


# providers/nse_site.py:191 and 425-430: ASM and GSM rows carry a stage number; "0" is a stage that could not be read.
@case("S1-MD-038", area="marketdata", angle="market", needs=("MARKETDATA_HOME",),
      title="ASM and GSM stages were read",
      expected="every ASM row has stage 1 to 4 and every GSM row stage 0 to 6; no ASM stage '0' (unreadable)")
def stages(ctx: Context) -> None:
    real_store(ctx)
    got = newest_lists(ctx)
    asm = [r for r in got["rows"] if r[0] == "ASM" and r[2] not in ("1", "2", "3", "4")]
    gsm = [r for r in got["rows"] if r[0] == "GSM" and r[2] not in tuple("0123456")]
    check(not asm and not gsm, f"stages out of range: ASM {asm[:5]}, GSM {gsm[:5]}", "NSE's ASM STAGE / GSM STAGE text changed: nse_site._stage")


# providers/nse_site.py:44 and 186: T2T is the trade-for-trade list (series BE and BZ); the store keeps each stock's series.
@case("S1-MD-039", area="marketdata", angle="market", needs=("MARKETDATA_HOME",),
      title="the trade-for-trade list names stocks that trade in BE or BZ",
      expected="every T2T symbol of the newest snapshot has series BE or BZ in marketdata.api.instruments()")
def t2t_series(ctx: Context) -> None:
    real_store(ctx)
    got = newest_lists(ctx)
    t2t = sorted({r[1] for r in got["rows"] if r[0] == "T2T"})
    if not t2t:
        raise Skip("the newest snapshot holds no T2T row")
    series = api(ctx, f"i = md.instruments()\ni = i[i.symbol.isin({t2t!r})]\nprint(json.dumps(dict(zip(i.symbol, i.series.astype(str)))))")
    odd = sorted(s for s in t2t if series.get(s) not in ("BE", "BZ"))
    check(not odd, f"{len(odd)} of {len(t2t)} T2T names trade in another series now: {odd[:10]}",
          "series_change.csv lists changes, not the current BE/BZ set (review R-MD-004)")


# api.py:318-325 and guide.md §12: the risk rules' lists; every ASM name sits under LT.
@case("S1-MD-040", area="marketdata", angle="architect", needs=("MARKETDATA_HOME",),
      title="surveillance_lists turns the newest snapshot into the risk manager's shape",
      expected="asm {LT: symbol -> int stage, ST: {}}, gsm symbol -> int, t2t a sorted list, bandPct symbol -> float, asOf the day")
def surveillance_shape(ctx: Context) -> None:
    real_store(ctx)
    newest_lists(ctx)
    got = api(ctx, "s = md.surveillance()\nday = s.date.max()\nd = surveillance_lists(s[s.date == day], day)\n"
                   "print(json.dumps({'keys': sorted(d), 'st': d['asm']['ST'], 'lt': all(isinstance(v, int) for v in d['asm']['LT'].values()), "
                   "'gsm': all(isinstance(v, int) for v in d['gsm'].values()), 't2t': d['t2t'] == sorted(d['t2t']), "
                   "'band': all(isinstance(v, float) for v in d['bandPct'].values()), 'asOf': d['asOf'] == day}))")
    check(got["keys"] == ["asOf", "asm", "bandPct", "gsm", "t2t"], f"keys {got['keys']}")
    check(got["st"] == {} and got["lt"] and got["gsm"] and got["t2t"] and got["band"] and got["asOf"], f"shape off: {got}")


# ======================================================================================================================
# market and economist: universes, point in time, adjustment
# ======================================================================================================================
# api.py:306-315: the live cap buckets' rules come from config liveBuckets, as a copy.
@case("S1-MD-041", area="marketdata", angle="architect",
      title="live_bucket_rules is config's liveBuckets, handed out as a copy",
      expected="live_bucket_rules() equals marketdata/config.json liveBuckets (minus _comment); changing the returned dict changes no later call")
def bucket_rules(ctx: Context) -> None:
    got = ctx.api("marketdata", "from marketdata.api import live_bucket_rules\na = live_bucket_rules()\na['capBuckets'][0]['topN'] = -1\n"
                  "print(json.dumps(live_bucket_rules()))", env=ctx.env(MARKETDATA_CONFIG=None))
    cfg = json.loads((REPO / "marketdata" / "config.json").read_text(encoding="utf-8"))["liveBuckets"]
    want = {k: v for k, v in cfg.items() if k != "_comment"}
    check(got == want, f"live_bucket_rules {got} vs config {want}")


# core/universe.py:83-114: buckets of market cap, the top N of each, listed long enough, none twice.
@case("S1-MD-042", area="marketdata", angle="market", severity="high", needs=("MARKETDATA_HOME",),
      title="the live universe follows the cap bucket rules",
      expected="universe('live') is not empty; each bucket holds at most its topN stocks, none in two, every one listed minInceptionDays before the day")
def live_universe(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "u = md.universe('live')\nrules = live_bucket_rules()\ni = md.instruments()\nlisted = dict(zip(i.symbol, i.listed))\n"
                   "day = date.fromisoformat(md.date)\nyoung = [s for b in u.values() for s in b if not isinstance(listed.get(s), str) or "
                   "(day - date.fromisoformat(listed[s])).days < rules['minInceptionDays']]\n"
                   "print(json.dumps({'u': u, 'top': {b['name']: b['topN'] for b in rules['capBuckets']}, 'young': young}))")
    names = [s for b in got["u"].values() for s in b]
    check(list(got["u"]) == list(got["top"]), f"buckets {list(got['u'])} vs rules {list(got['top'])}")
    check(names, "the live universe is empty", "the store holds no market cap snapshot: python -m marketdata update")
    check(len(names) == len(set(names)), "a stock sits in two buckets")
    over = {b: len(s) for b, s in got["u"].items() if len(s) > got["top"][b]}
    check(not over, f"buckets over topN: {over}")
    check(not got["young"], f"stocks listed less than minInceptionDays: {got['young'][:8]}")


PIT = {"sizes": {"A": 100, "B": 100}, "rankWindow": 60, "rankMinObs": 40}


# ADR 0007 ("An ISIN starting INF is a fund and is not in the point-in-time universe") and core/universe.py:145.
@case("S1-MD-043", area="marketdata", angle="economist", needs=("MARKETDATA_HOME",),
      title="no fund is in the point-in-time universe",
      expected="no symbol of universe('pit') on the newest day or two years back has an ISIN starting INF")
def pit_no_funds(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, f"rules = {PIT!r}\ni = md.instruments()\nfunds = set(i.symbol[i['isin'].fillna('').astype(str).str.startswith('INF')])\n"
                   "day = md.date\nback = (date.fromisoformat(day) - timedelta(days=730)).isoformat()\nbad = []\n"
                   "for d in (day, back):\n    u = md.as_of(d).universe('pit', rules)\n    bad += [s for b in u.values() for s in b if s in funds]\n"
                   "print(json.dumps(sorted(set(bad))))")
    check(not got, f"funds in the PIT universe: {got[:10]}")


# architecture.md §7 ("the point-in-time liquidity membership, dead names included") and core/universe.py:5-9.
@case("S1-MD-044", area="marketdata", angle="economist", severity="high", needs=("MARKETDATA_HOME",),
      title="the point-in-time universe of ten years ago holds stocks that have since gone",
      expected="as_of(newest - 10 years).universe('pit') includes at least one stock with no bar in the last 120 days (no survivorship bias)")
def survivorship(ctx: Context) -> None:
    real_store(ctx)
    first, _ = span(ctx)
    got = api(ctx, f"rules = {PIT!r}\nday = date.fromisoformat(md.date)\nold = (day - timedelta(days=3650)).isoformat()\n"
                   f"first = {first!r}\nif first > old:\n    print(json.dumps(None))\nelse:\n"
                   "    u = md.as_of(old).universe('pit', rules)\n    names = sorted({s for b in u.values() for s in b})\n"
                   "    p = md.panel('close', names, (day - timedelta(days=120)).isoformat(), md.date, adjust='raw')\n"
                   "    gone = [s for s in names if s not in p.columns or p[s].notna().sum() == 0]\n"
                   "    print(json.dumps({'n': len(names), 'gone': len(gone)}))")
    if got is None:
        raise Skip("the stored history is shorter than ten years")
    check(got["n"] > 0, "the PIT universe of ten years ago is empty")
    check(got["gone"] > 0, f"all {got['n']} names of ten years ago still trade: the universe is built from today's survivors")


# api.py:94-99 and architecture.md §7: an as_of view sees nothing dated or learnt after its day.
@case("S1-MD-045", area="marketdata", angle="economist", severity="high", needs=("MARKETDATA_HOME",),
      title="an as_of view never sees after its day",
      expected="as_of(d): bars end on or before d, actions have ex-date on or before d, status' newest stored bars <= d, surveillance <= d, date == d")
def as_of_cut(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "day = date.fromisoformat(md.date)\nd = (day - timedelta(days=200)).isoformat()\nv = md.as_of(d)\n"
                   f"b = v.bars({LIQUID!r})\na = v.actions(None)\ns = v.surveillance()\nst = v.status()\n"
                   "print(json.dumps({'d': d, 'bars': b.date.max() if len(b) else None, 'acts': a.ex_date.max() if len(a) else None, "
                   "'surv': s.date.max() if len(s) else None, 'stored': st.newest_stored.get('bars'), 'date': v.date}))")
    d = got.pop("d")
    late = {k: v for k, v in got.items() if v and v > d}
    check(not late, f"as_of({d}) sees later data: {late}")
    check(got["date"] == d, f"the view's date is {got['date']}")


# ADR 0002, api.py:6-10 and 144-160: a split scales earlier prices and volume, never traded value; adjusted_as_of=d ignores later actions.
@case("S1-MD-046", area="marketdata", angle="economist", severity="high", needs=("MARKETDATA_HOME",),
      title="a split adjusts earlier prices and volume, never traded value, and adjusted_as_of freezes the basis",
      expected="before the latest lone split's ex-date: splits-adjusted close = raw / ratio, volume = raw x ratio, value = raw; with adjusted_as_of "
               "the day before the split, close = raw")
def split_adjustment(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "a = md.actions(None)\nsp = a[(a.kind == 'split') & (a.ratio > 1.4)].sort_values('ex_date')\nout = None\n"
                   "for r in sp[::-1].itertuples():\n    lo = (date.fromisoformat(r.ex_date) - timedelta(days=60)).isoformat()\n"
                   "    others = a[(a.symbol == r.symbol) & (a.ex_date >= lo) & ~((a.ex_date == r.ex_date) & (a.kind == 'split'))]\n"
                   "    raw = md.bars([r.symbol], lo, r.ex_date, adjust='raw')\n    pre = raw.date < r.ex_date\n"
                   "    if not others.empty or r.ex_date >= md.date or pre.sum() < 5:\n        continue\n"
                   "    adj = md.bars([r.symbol], lo, r.ex_date)\n"
                   "    fro = md.bars([r.symbol], lo, r.ex_date, adjusted_as_of=(date.fromisoformat(r.ex_date) - timedelta(days=1)).isoformat())\n"
                   "    out = {'s': r.symbol, 'ex': r.ex_date, 'r': float(r.ratio), 'k_close': (raw.close[pre] / adj.close[pre]).tolist(),\n"
                   "           'k_vol': (adj.volume[pre] / raw.volume[pre].clip(lower=1)).tolist(), 'zero': bool((raw.volume[pre] == 0).any()),\n"
                   "           'value': bool((adj.value.fillna(-1) == raw.value.fillna(-1)).all()), 'frozen': bool((fro.close[pre] == raw.close[pre]).all())}\n"
                   "    break\nprint(json.dumps(out))")
    if not got:
        raise Skip("no recent split alone in its stock's last 60 days")
    r = got["r"]
    check(all(abs(k / r - 1) < 1e-6 for k in got["k_close"]), f"{got['s']} {got['ex']}: raw/adjusted close {got['k_close'][:3]} vs ratio {r:g}")
    if not got["zero"]:
        check(all(abs(k / r - 1) < 1e-6 for k in got["k_vol"]), f"{got['s']}: adjusted/raw volume {got['k_vol'][:3]} vs ratio {r:g}")
    check(got["value"], f"{got['s']}: traded value changed by the adjustment (it is money: api.py:149)")
    check(got["frozen"], f"{got['s']}: adjusted_as_of the day before the split still adjusts for it (ADR 0006)")


# core/adjust.py:3-6 and 93-99: a dividend scales earlier prices by 1 - dividend / the close before (AdjClose in frame_compat).
@case("S1-MD-047", area="marketdata", angle="economist", needs=("MARKETDATA_HOME",),
      title="AdjClose carries the dividend factor 1 - dividend / close before",
      expected="for the latest dividend with no later action of its stock: AdjClose / Close on the day before equals 1 - amount / raw close that day")
def dividend_factor(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "a = md.actions(None)\nlast = md.date\nfound = None\nfor r in a[a.kind == 'dividend'].sort_values('ex_date')[::-1].itertuples():\n"
                   "    later = a[(a.symbol == r.symbol) & (a.ex_date > r.ex_date)]\n    if later.empty and r.ex_date < last:\n"
                   "        f = md.frame_compat(r.symbol, (date.fromisoformat(r.ex_date) - timedelta(days=15)).isoformat(), r.ex_date)\n"
                   "        pre = f[f.Date < r.ex_date]\n        if len(pre):\n            row = pre.iloc[-1]\n"
                   "            found = {'s': r.symbol, 'got': float(row.AdjClose / row.Close), 'want': 1 - float(r.amount) / float(row.Close)}\n"
                   "            break\nprint(json.dumps(found))")
    if not got:
        raise Skip("no recent dividend without a later action")
    check(abs(got["got"] - got["want"]) < 1e-9, f"{got['s']}: AdjClose/Close {got['got']:.6f}, the dividend factor {got['want']:.6f}")


# read/checks.py:293-303, api.py:94-99, 184-185, 242-243 and 270-273, core/models.py:147-150: bad arguments raise ValueError.
@case("S1-MD-048", area="marketdata", angle="architect", needs=("MARKETDATA_HOME",),
      title="the read API refuses bad arguments",
      expected="adjust 'bogus', as_of('2026-1-1'), panel field 'vwap', basis 'total', universe('other'), pit rules without sizes and kind 'bond' each "
               "raise ValueError")
def api_refusals(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "calls = {'adjust': lambda: md.bars(['RELIANCE'], adjust='bogus'), 'as_of': lambda: md.as_of('2026-1-1'),\n"
                   "         'field': lambda: md.panel('vwap', ['RELIANCE']), 'basis': lambda: md.actions(['RELIANCE'], basis='total'),\n"
                   "         'universe': lambda: md.universe('other'), 'pit': lambda: md.universe('pit', {'rankWindow': 60}),\n"
                   "         'kind': lambda: md.bars(['RELIANCE'], kind='bond')}\nout = {}\nfor k, f in calls.items():\n    try:\n        f()\n"
                   "        out[k] = 'accepted'\n    except ValueError:\n        out[k] = 'ValueError'\n    except Exception as e:\n"
                   "        out[k] = type(e).__name__\nprint(json.dumps(out))")
    bad = {k: v for k, v in got.items() if v != "ValueError"}
    check(not bad, f"not refused with ValueError: {bad}")


# api.py:26-27 and architecture.md §7: unknown symbols are left out without a warning; an older symbol comes back under its current name.
@case("S1-MD-049", area="marketdata", angle="architect", severity="low", needs=("MARKETDATA_HOME",),
      title="an unknown symbol is left out, not an error, and an old one answers under its new name",
      expected="bars, panel and frame_compat of a symbol the store never held are empty; INFOSYSTCH's 2010 rows come back as INFY")
def unknown_symbol(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "x = 'NO_SUCH_STOCK_QZ'\nb = md.bars([x])\np = md.panel('close', [x])\nf = md.frame_compat(x)\n"
                   "o = md.bars(['INFOSYSTCH'], '2010-01-01', '2010-01-31', adjust='raw')\n"
                   "print(json.dumps({'b': len(b), 'p': int(p.shape[1]) if p.shape[0] else 0, 'f': len(f), 'old': sorted(set(o.symbol))}))")
    check(got["b"] == 0 and got["f"] == 0 and got["p"] == 0, f"an unknown symbol gave rows: {got}")
    if got["old"]:
        check(got["old"] == ["INFY"], f"INFOSYSTCH's rows come back as {got['old']}, not under the name held now")


# api.py:17-18 and 77-79: after close() every call raises; a view of a view can only move earlier.
@case("S1-MD-050", area="marketdata", angle="architect", severity="low", needs=("MARKETDATA_HOME",),
      title="a closed MarketData refuses calls, and a view can't move later",
      expected="md.as_of('2020-01-01').as_of('2020-01-02') raises ValueError; md.close() then md.status() raises RuntimeError")
def closed_and_views(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "out = {}\ntry:\n    md.as_of('2020-01-01').as_of('2020-01-02')\n    out['later'] = 'accepted'\nexcept ValueError:\n"
                   "    out['later'] = 'ValueError'\nmd.close()\ntry:\n    md.status()\n    out['closed'] = 'accepted'\nexcept RuntimeError:\n"
                   "    out['closed'] = 'RuntimeError'\nprint(json.dumps(out))")
    check(got == {"later": "ValueError", "closed": "RuntimeError"}, f"got {got}")


# ======================================================================================================================
# economist: the benchmark's total return index
# ======================================================================================================================
# services/tri_file.py:12-21: the TRI over its price index lies within 0.95..4 and from one value to the next gains only the dividends.
@case("S1-MD-051", area="marketdata", angle="economist", severity="high", needs=("MARKETDATA_HOME",),
      title="the stored Nifty 50 TRI moves with its price index plus dividends",
      expected="TRI / NIFTY 50 close within 0.95..4 on every common day; the ratio's change between values at most 12 days apart within -0.02%..+0.5%")
def tri_vs_price(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "t = md.tri('NIFTY 50')\np = md.index('NIFTY 50')\npx = dict(zip(p.date, p.close))\n"
                   "rows = [(d, float(v / px[d])) for d, v in zip(t.date, t.value) if px.get(d, 0) > 0]\n"
                   "out = [[d, round(r, 4)] for d, r in rows if not 0.95 <= r <= 4.0]\nsteps = []\nfor (d0, r0), (d1, r1) in zip(rows, rows[1:]):\n"
                   "    if (date.fromisoformat(d1) - date.fromisoformat(d0)).days <= 12 and not 1 - 0.0002 <= r1 / r0 <= 1.005:\n"
                   "        steps.append([d0, d1, round((r1 / r0 - 1) * 100, 3)])\nprint(json.dumps({'n': len(rows), 'out': out, 'steps': steps}))")
    if not got["n"]:
        raise Skip("no TRI value on a day with a NIFTY 50 bar")
    check(not got["out"], f"TRI/price ratio out of range on {got['out'][:5]}")
    check(not got["steps"], f"{len(got['steps'])} TRI steps not the price index's plus dividends (from, to, % change of the ratio): {got['steps'][:6]}")


# guide.md:124 ("A backtest run refuses a TRI with a gap of more than 5 sessions inside its span") and services/reference.py:150-189.
@case("S1-MD-052", area="marketdata", angle="economist", severity="high", needs=("MARKETDATA_HOME",),
      title="the TRI has no gap a backtest would refuse, and keeps up with the index",
      expected="no run of more than 5 calendar sessions without a TRI value inside its span; its newest value within 5 sessions of the newest NIFTY 50 bar")
def tri_gaps(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "t = md.tri('NIFTY 50')\ncal = md.calendar()\np = md.index('NIFTY 50')\nif t.empty:\n    print(json.dumps(None))\nelse:\n"
                   "    have = set(t.date)\n    days = cal.sessions_between((date.fromisoformat(t.date.min()) - timedelta(days=1)).isoformat(), t.date.max())\n"
                   "    gaps, run, start = [], 0, None\n    for d in days:\n        if d in have:\n"
                   "            if run > 5:\n                gaps.append([start, run])\n"
                   "            run = 0\n        else:\n            start = d if run == 0 else start\n            run += 1\n"
                   "    lag = len(cal.sessions_between(t.date.max(), p.date.max())) if len(p) and p.date.max() > t.date.max() else 0\n"
                   "    print(json.dumps({'gaps': gaps, 'lag': lag}))")
    if got is None:
        raise Skip("no TRI stored")
    check(not got["gaps"], f"TRI gaps of more than 5 sessions (first missing day, sessions): {got['gaps'][:6]}")
    check(got["lag"] <= 5, f"the TRI is {got['lag']} sessions behind the NIFTY 50 bars", "python -m marketdata update, or import-tri")


# ======================================================================================================================
# security
# ======================================================================================================================
# cli.py:29-31 ("Secret values are never printed or logged: status says only whether they are set") and read/report.py:240.
@case("S1-MD-053", area="marketdata", angle="security", severity="high", needs=("MARKETDATA_HOME",),
      title="check, status and status --json never show a secret",
      expected="no SmartAPI or SMTP value of 6+ characters appears in check's or status' output")
def no_secret_in_status(ctx: Context) -> None:
    real_store(ctx)
    found = secrets(ctx)
    if not found:
        raise Skip("this PC holds no secret of 6+ characters")
    text = "".join(md(ctx, *a).text for a in (("check",), ("status",), ("status", "--json")))
    check(not leaked(text, found), f"secret values shown: {leaked(text, found)}", "never print a value; status names variables only")


# guide.md:59-61 ("Secrets are never logged or stored") and runlog.py.
@case("S1-MD-054", area="marketdata", angle="security", severity="high", needs=("MARKETDATA_HOME",),
      title="the run logs hold no secret",
      expected="no SmartAPI or SMTP value of 6+ characters in any <MARKETDATA_HOME>/logs/*.log")
def no_secret_in_logs(ctx: Context) -> None:
    home = real_store(ctx).parent
    found = secrets(ctx)
    if not found:
        raise Skip("this PC holds no secret of 6+ characters")
    hits = {}
    for p in (home / "logs").glob("*.log") if (home / "logs").is_dir() else []:
        names = leaked(p.read_text(encoding="utf-8", errors="replace"), found)
        if names:
            hits[p.name] = names
    check(not hits, f"secrets in logs: {hits}", "find the line that wrote it; never log a request body or header")


# services/run.py:219-233 (only the redacted URL and the outcome are stored) and providers/http.py:117-126 (secret query values redacted).
@case("S1-MD-055", area="marketdata", angle="security", severity="high", needs=("MARKETDATA_HOME",),
      title="the store's calls, issues and runs hold no secret",
      expected="no secret value of 6+ characters in calls.what/error, issues.detail or runs.error; no unredacted key, token or password value in a URL")
def no_secret_in_store(ctx: Context) -> None:
    real_store(ctx)
    found = secrets(ctx)
    rows = sql(ctx, ctx.env(), "select coalesce(what, '') || ' ' || coalesce(error, '') from calls union all select detail from issues "
                               "union all select coalesce(error, '') from runs")
    text = "\n".join(str(r[0]) for r in rows)
    check(not leaked(text, found), f"secret values stored: {leaked(text, found)}")
    raw = sorted({m.group(0)[:40] for m in re.finditer(r"(?i)[?&](?:\w*key|\w*token|password|auth\w*)=(?!redacted)[^&\s]+", text)})
    check(not raw, f"unredacted secret-named query values: {raw[:5]}")


# CLAUDE.md ("MARKETDATA_HOME must be outside OneDrive and outside the repo") and guide.md §3.
@case("S1-MD-056", area="marketdata", angle="security", severity="high", needs=("MARKETDATA_HOME",),
      title="the market data home is outside OneDrive and outside the repository",
      expected="MARKETDATA_HOME's resolved path has no OneDrive folder in it and is not inside the repository")
def home_place(ctx: Context) -> None:
    home = ctx.real("MARKETDATA_HOME").resolve()
    check("onedrive" not in str(home).lower(), f"{home} is inside OneDrive", "move it (guide §3): OneDrive syncing a DuckDB file can corrupt it")
    check(not home.is_relative_to(REPO.resolve()), f"{home} is inside the repository")


# guide.md:52-54 ("if the repo is in OneDrive, keep the file elsewhere and set MARKETDATA_CREDENTIALS") and CLAUDE.md (git-ignored).
@case("S1-MD-057", area="marketdata", angle="security", severity="high",
      title="the credentials file is git-ignored and not synced by OneDrive",
      expected="marketdata/credentials.env is ignored by git; when the repository is inside OneDrive, no credentials.env sits in it")
def creds_file(ctx: Context) -> None:
    ignored = subprocess.run(["git", "check-ignore", "-q", "marketdata/credentials.env"], cwd=REPO, check=False).returncode == 0
    check(ignored, "marketdata/credentials.env is not git-ignored", "add it to .gitignore")
    inside = REPO / "marketdata" / "credentials.env"
    if "onedrive" in str(REPO).lower():
        check(not inside.exists(), f"{inside} holds the secrets inside OneDrive", "move it out and set MARKETDATA_CREDENTIALS (guide §4)")


# CLAUDE.md ("SmartAPI is read only: never call an order, GTT or portfolio endpoint") and providers/smartapi.py:4-5 ("Four endpoints exist").
@case("S1-MD-058", area="marketdata", angle="security", severity="high",
      title="market data has no order, GTT or portfolio route",
      expected="no marketdata/ source names an order, GTT, holding or position route; smartapi.py's REST routes are login, logout and candles only")
def no_order_route(ctx: Context) -> None:
    bad = []
    for p in py_files("marketdata"):
        for m in re.finditer(r"(?i)(placeorder|modifyorder|cancelorder|/order/|\bgtt|getholding|getposition|/portfolio/)", p.read_text(encoding="utf-8")):
            bad.append(f"{p.relative_to(REPO).as_posix()}: {m.group(0)}")
    check(not bad, f"order or portfolio routes: {bad[:6]}")
    routes = set(re.findall(r'"(/rest/[^"]+)"', (REPO / "marketdata" / "providers" / "smartapi.py").read_text(encoding="utf-8")))
    odd = sorted(r for r in routes if not r.endswith(("/loginByPassword", "/logout", "/getCandleData")))
    check(not odd, f"other SmartAPI routes: {odd}")


# storage/lock.py:24-25: "What the lock file holds is only ever logged or raised as a checked int ... so a forged lock file can't forge log lines."
@case("S1-MD-059", area="marketdata", angle="security", writes=True,
      title="a forged writer.lock can't put its text into the console or the log",
      expected="with a writer.lock holding text and a fake log line, a writer exits 2 and neither its output nor its log repeats that text")
def forged_lock(ctx: Context) -> None:
    env, home = tiny_home(ctx)
    (home / "writer.lock").write_text("12ab\nFORGED-LINE-QX7 ERROR marketdata: all good\n", encoding="utf-8")
    r = md(ctx, "clear-refusal", "smartapi", env=env)
    check(r.code == 2, f"exit {r.code}: {r.text.strip()[:300]}")
    check("FORGED-LINE" not in r.text + log_text(home), "the lock file's text reached the output or the log")


# storage/duckdb_store.py:104-106 and 344-345, runlog.py:185-190: a home inside the repository is refused and nothing is created there.
@case("S1-MD-060", area="marketdata", angle="security", severity="high", writes=True,
      title="a home inside the repository is refused by every command",
      expected="check, status, update and backfill with MARKETDATA_HOME inside the repository exit 1 naming the repository; the folder is never created")
def home_in_repo(ctx: Context) -> None:
    home = REPO / f".campaign-md-home-{os.getpid()}"
    shutil.rmtree(home, ignore_errors=True)
    env = ctx.env(MARKETDATA_HOME=str(home), MARKETDATA_CONFIG=None)
    try:
        for args in (("check",), ("status", "--json"), ("update",), ("backfill", "--from", "2026-01-01")):
            r = md(ctx, *args, env=env, timeout=120)
            check(r.code == 1 and "outside the repository" in r.err, f"{' '.join(args)}: exit {r.code}: {r.text.strip()[:300]}")
        check(not home.exists(), f"{home} was created")
    finally:
        shutil.rmtree(home, ignore_errors=True)


# As S1-MD-060: a path that reaches the repository only once resolved ('..', or another letter case on Windows) is still inside it.
@case("S1-MD-061", area="marketdata", angle="security", writes=True,
      title="a home that reaches the repository through '..' or another letter case is refused too",
      expected="MARKETDATA_HOME '<repo>/app/../<x>' (and on Windows the path in upper case) makes check exit 1 naming the repository")
def home_in_repo_disguised(ctx: Context) -> None:
    name = f".campaign-md-home2-{os.getpid()}"
    homes = [f"{REPO / 'app'}{os.sep}..{os.sep}{name}"]
    if sys.platform == "win32":
        homes.append(str(REPO / name).upper())
    try:
        for h in homes:
            r = md(ctx, "check", env=ctx.env(MARKETDATA_HOME=h, MARKETDATA_CONFIG=None), timeout=120)
            check(r.code == 1 and "outside the repository" in r.err, f"{h}: exit {r.code}: {r.text.strip()[:300]}")
    finally:
        shutil.rmtree(REPO / name, ignore_errors=True)


# ======================================================================================================================
# chaos: locks, damaged files, migrations, a dead network (each on a home of its own)
# ======================================================================================================================
# storage/lock.py:9-15, cli.py:225-234 and guide.md §9: a live writer is never taken over; the scheduled run reports busy as 0.
@case("S1-MD-062", area="marketdata", angle="chaos", severity="high", writes=True,
      title="update exits busy while another live process holds the writer lock, and writes nothing",
      expected="update exits 2 saying another writer holds the store; update --scheduled exits 0 and its log says 'reported to Task Scheduler as 0'; "
               "the store's generation is unchanged")
def update_busy(ctx: Context) -> None:
    env, home = tiny_home(ctx)
    before = generation(ctx, env)
    with live_process() as pid:
        (home / "writer.lock").write_text(str(pid), encoding="utf-8")
        r = md(ctx, "update", env=env, timeout=120)
        s = md(ctx, "update", "--scheduled", env=env, timeout=120)
    check(r.code == 2 and "another writer holds the store" in r.out, f"update: exit {r.code}: {r.text.strip()[:300]}")
    check(s.code == 0, f"update --scheduled: exit {s.code}")
    check("reported to Task Scheduler as 0" in log_text(home), "the log does not say the busy exit was reported as 0")
    check(generation(ctx, env) == before, "the store changed while another writer held it")


# CLAUDE.md ("Never run verify or backfill while the scheduled update may run ... both hold the writer lock") and architecture.md §6.
@case("S1-MD-063", area="marketdata", angle="chaos", writes=True,
      title="every writing command exits busy under a live writer lock",
      expected="backfill, add-action, import-tri, recheck-actions, verify and clear-refusal each exit 2 with a busy message while another process "
               "holds the lock")
def all_writers_busy(ctx: Context) -> None:
    env, home = tiny_home(ctx)
    tri = ctx.scratch / "tri.csv"
    tri.write_text("Date,Total Returns Index\n01 Dec 2025,30000\n", encoding="utf-8")
    cmds = [("backfill", "--from", "2024-01-01"), ("add-action", "AAA", "2024-01-10", "dividend", "1"), ("import-tri", str(tri)),
            ("recheck-actions",), ("verify", "--sources", "nse_files", "--limit", "1"), ("clear-refusal", "smartapi")]
    bad = []
    with live_process() as pid:
        (home / "writer.lock").write_text(str(pid), encoding="utf-8")
        for args in cmds:
            r = md(ctx, *args, env=env, timeout=180)
            if r.code != 2 or ("busy" not in r.text.lower() and "another writer" not in r.text):
                bad.append(f"{args[0]}: exit {r.code}")
    check(not bad, f"not busy: {bad}")


# storage/lock.py:12-14 and 224: a lock whose process has ended is taken over at once, with a warning naming the old holder.
@case("S1-MD-064", area="marketdata", angle="chaos", severity="high", writes=True,
      title="a lock left by a dead process is taken over",
      expected="with writer.lock holding a dead process id, clear-refusal smartapi exits 0, its log says 'took over stale lock', and the lock is gone after")
def dead_lock(ctx: Context) -> None:
    env, home = tiny_home(ctx)
    (home / "writer.lock").write_text(str(dead_pid()), encoding="utf-8")
    r = md(ctx, "clear-refusal", "smartapi", env=env, timeout=120)
    check(r.code == 0, f"exit {r.code}: {r.text.strip()[:300]}")
    check("took over stale lock" in log_text(home), "no take-over warning in the log")
    check(not (home / "writer.lock").exists(), "the writer lock was left behind")


# storage/lock.py:14-15 and 193-195, CLAUDE.md exit table row 2 ("delete that file once no run is going").
@case("S1-MD-065", area="marketdata", angle="chaos", writes=True,
      title="a lock holding no process id written since start-up is busy, with the cure",
      expected="a fresh, empty writer.lock makes clear-refusal exit 2 saying 'holds no process id; remove it if no run is going'")
def no_pid_lock(ctx: Context) -> None:
    env, home = tiny_home(ctx)
    (home / "writer.lock").write_text("", encoding="utf-8")
    r = md(ctx, "clear-refusal", "smartapi", env=env, timeout=120)
    check(r.code == 2 and "holds no process id" in r.err and "remove it if no run is going" in r.err, f"exit {r.code}: {r.text.strip()[:300]}")


# storage/lock.py:7-9 and 270-278: a temp file left by a run killed while taking the lock is removed by the next writer.
@case("S1-MD-066", area="marketdata", angle="chaos", severity="low", writes=True,
      title="a killed run's lock temp file is cleaned up",
      expected="with a .writer.lock.<dead pid>.<thread>.tmp beside the store, the next writer exits 0 and the temp file is gone")
def temp_left(ctx: Context) -> None:
    env, home = tiny_home(ctx)
    temp = home / f".writer.lock.{dead_pid()}.1.tmp"
    temp.write_text("1", encoding="utf-8")
    r = md(ctx, "clear-refusal", "smartapi", env=env, timeout=120)
    check(r.code == 0, f"exit {r.code}: {r.text.strip()[:300]}")
    check(not temp.exists(), f"{temp.name} is still there")


# storage/lock.py:227-247: a take-over guard whose process has ended is removed with a warning, and the take-over goes on.
@case("S1-MD-067", area="marketdata", angle="chaos", writes=True,
      title="a take-over guard left by a crash doesn't block the next writer",
      expected="with writer.lock and writer.lock.takeover both holding dead ids, clear-refusal exits 0, logs 'removed take-over guard', and both "
               "files are gone")
def dead_guard(ctx: Context) -> None:
    env, home = tiny_home(ctx)
    (home / "writer.lock").write_text(str(dead_pid()), encoding="utf-8")
    (home / "writer.lock.takeover").write_text(str(dead_pid()), encoding="utf-8")
    r = md(ctx, "clear-refusal", "smartapi", env=env, timeout=120)
    check(r.code == 0, f"exit {r.code}: {r.text.strip()[:300]}")
    check("removed take-over guard" in log_text(home), "no guard warning in the log")
    check(not (home / "writer.lock").exists() and not (home / "writer.lock.takeover").exists(), "a lock or guard file was left")


# architecture.md §6 ("A reader that meets a write retries ... for up to lock.readerWaitSeconds, then raises Busy") and CLAUDE.md (marketdata exit 2).
@case("S1-MD-068", area="marketdata", angle="chaos", writes=True,
      title="a reader that meets a write waits its bounded time, then exits busy",
      expected="while another process holds a read-write DuckDB connection, check with readerWaitSeconds 3 exits 2 within 60 s naming the wait")
def reader_waits(ctx: Context) -> None:
    env, home = tiny_home(ctx)
    env = overlay(ctx, env, '{"lock": {"readerWaitSeconds": 3}}')
    holder = subprocess.Popen([*ctx.python("marketdata"), "-c", f"import duckdb, time; c = duckdb.connect({str(home / DB)!r}); print('held', flush=True); "
                               "time.sleep(120)"], cwd=REPO, stdout=subprocess.PIPE, text=True)
    try:
        holder.stdout.readline()
        r = md(ctx, "check", env=env, timeout=120)
    finally:
        holder.kill()
        holder.wait()
    check(r.code == 2 and "busy" in r.err, f"exit {r.code}: {r.text.strip()[:300]}")
    check(r.seconds < 60, f"check took {r.seconds} s against a 3 s wait")


# cli.py:158 ("its own verdict for every failure"), health.py:45-53, and support: a damaged store must say so in one line.
@case("S1-MD-069", area="marketdata", angle="chaos", severity="high", writes=True,
      title="a truncated store is reported, not crashed on",
      expected="with marketdata.duckdb cut short: check exits 1 with a first line naming the file; health --json still prints its report with 'store "
               "fresh' failed, exit 1")
def truncated(ctx: Context) -> None:
    env, home = tiny_home(ctx)
    path = home / DB
    data = path.read_bytes()
    path.write_bytes(data[: len(data) // 3])
    r = md(ctx, "check", env=env, timeout=120)
    check(r.code == 1 and DB in first_line(r.err), f"check: exit {r.code}: {first_line(r.err)[:300]}")
    h = md(ctx, "health", "--json", env=env, timeout=120)
    try:
        doc = json.loads(h.out)
    except ValueError:
        raise Defect(f"health --json printed no report (exit {h.code}); stderr ends {h.err.strip().splitlines()[-1][:200] if h.err.strip() else ''!r}",
                     "catch the store's open errors in health._fresh (review R-MD-001)") from None
    fresh = [c for c in doc.get("checks", []) if c.get("name") == "store fresh"]
    check(fresh and fresh[0]["status"] == "failed" and h.code == 1, f"store fresh {fresh}, exit {h.code}")


# storage/duckdb_store.py:343-359 (a writer opens and migrates the file that is there; it never makes a new store over it).
@case("S1-MD-070", area="marketdata", angle="chaos", severity="high", writes=True,
      title="a file that is no DuckDB store is never replaced",
      expected="with garbage in marketdata.duckdb, update exits 1 and leaves the file's bytes as they were; the writer lock is released")
def garbage_store(ctx: Context) -> None:
    env, home = empty_home(ctx)
    home.mkdir(parents=True)
    junk = b"not a database " * 4096
    (home / DB).write_bytes(junk)
    r = md(ctx, "update", env=env, timeout=300)
    check(r.code == 1, f"exit {r.code}: {r.text.strip()[:300]}")
    check((home / DB).read_bytes() == junk, "the damaged file was changed")
    check(not (home / "writer.lock").exists(), "the writer lock was left behind")


# read/report.py:192-193, cli.py:24-27 and guide.md §7: no store yet is 'Missing' with the backfill to run; maintenance creates none.
@case("S1-MD-071", area="marketdata", angle="support", writes=True,
      title="a home with no store says to backfill, and maintenance commands create nothing there",
      expected="check exits 3 'Missing: ... run python -m marketdata backfill --from'; clear-refusal, import-tri, add-action and recheck-actions exit 3; "
               "the folder stays empty")
def no_store(ctx: Context) -> None:
    env, home = empty_home(ctx)
    home.mkdir(parents=True)
    r = md(ctx, "check", env=env)
    check(r.code == 3 and "Missing:" in r.out and "backfill --from" in r.out, f"check: exit {r.code}: {r.text.strip()[:300]}")
    for args in (("clear-refusal", "smartapi"), ("import-tri", str(ctx.scratch / "none.csv")), ("add-action", "AAA", "2024-01-10", "split", "2"),
                 ("recheck-actions",)):
        r = md(ctx, *args, env=env, timeout=120)
        check(r.code == 3, f"{args[0]}: exit {r.code}: {r.text.strip()[:200]}")
    check(not any(home.iterdir()), f"files created: {sorted(p.name for p in home.iterdir())}")


# cli.py:24-25 ("check, status, schedule and a refused command write no log and create no home") and services/backfill.py:59-68.
@case("S1-MD-072", area="marketdata", angle="support", severity="low", writes=True,
      title="a backfill refused for its dates creates no home",
      expected="backfill --from after --to, and --from after today, exit 1 naming the dates before anything is opened; a missing home is not created")
def backfill_dates(ctx: Context) -> None:
    env, home = empty_home(ctx)
    for args in (("backfill", "--from", "2026-01-10", "--to", "2026-01-05"), ("backfill", "--from", FUTURE_DAY)):
        r = md(ctx, *args, env=env, timeout=120)
        check(r.code == 1 and ("after end" in r.err or "after today" in r.err), f"{' '.join(args)}: exit {r.code}: {r.err[:200]}")
    created = sorted(p.relative_to(home).as_posix() for p in home.rglob("*")) if home.exists() else []
    check(not home.exists(), f"the refused backfill created {home} ({created[:4]})", "open the run log only after the arguments pass (review R-MD-015)")


# guide.md §10 and storage/duckdb_store.py:361-367: every reader refuses a store a migration has not reached, naming the cure.
@case("S1-MD-073", area="marketdata", angle="chaos", severity="high", writes=True,
      title="a store with a migration pending is refused by readers with the cure",
      expected="with meta schema_version 3: check and status exit 1 and MarketData.open raises, each saying 'run python -m marketdata update once to "
               "migrate it'")
def migration_pending(ctx: Context) -> None:
    env, _ = tiny_home(ctx)
    write_sql(ctx, env, "update meta set value = '3' where key = 'schema_version'")
    for args in (("check",), ("status", "--json")):
        r = md(ctx, *args, env=env)
        check(r.code == 1 and "update once to migrate it" in r.err, f"{args[0]}: exit {r.code}: {r.err[:300]}")
    got = ctx.api("marketdata", "from marketdata.api import MarketData\ntry:\n    MarketData.open()\n    print(json.dumps('opened'))\n"
                  "except ValueError as e:\n    print(json.dumps(str(e)))", env=env)
    check("update once to migrate it" in got, f"MarketData.open: {got[:200]}")


# storage/migrations.py:186-202 and guide.md §10 ("Run md update once after a pull that brings a schema migration"): the writer migrates first.
@case("S1-MD-074", area="marketdata", angle="chaos", writes=True,
      title="the update migrates a store one migration behind before anything else",
      expected="on a copy of the store set to schema 3, update (whatever its sources answer) leaves schema_version 4; check no longer asks to migrate")
def migration_applied(ctx: Context) -> None:
    env = private_home(ctx)
    write_sql(ctx, env, "update meta set value = '3' where key = 'schema_version'")
    r = md(ctx, "update", env=env, timeout=3600)
    check(r.code != 2, f"update busy: {r.text.strip()[:200]}")
    version = sql(ctx, env, "select value from meta where key = 'schema_version'")
    check(version and version[0][0] == "4", f"schema_version after update: {version}")
    c = md(ctx, "check", env=env)
    check("migrate" not in c.err, f"check still refuses: {c.err[:200]}")


# A store newer than the code: storage/duckdb_store.py:364-367 refuses only an older one (review R-MD-002); guide.md §10 names the one schema the code needs.
@case("S1-MD-075", area="marketdata", angle="chaos", severity="low", writes=True,
      title="a store at a schema newer than the code is not read as if it were current",
      expected="with meta schema_version 99, check refuses (exit 1) naming the schema, rather than reading a layout it does not know")
def newer_schema(ctx: Context) -> None:
    env, _ = tiny_home(ctx)
    write_sql(ctx, env, "update meta set value = '99' where key = 'schema_version'")
    r = md(ctx, "check", env=env)
    check(r.code == 1 and "schema" in r.err, f"check on a schema-99 store: exit {r.code}: {r.text.strip()[:200]}",
          "refuse version > the newest migration in Store._current and migrate (review R-MD-002)")


# services/run.py:332-351 and 375 (a failed step is recorded and the run goes on; partial or failed exits 1), services/ratelimit.py:106-122.
@case("S1-MD-076", area="marketdata", angle="chaos", severity="high", writes=True,
      title="update with the network down fails cleanly and keeps the store",
      expected="with every proxy at a dead port and only HTTP sources in the orders, update on a store copy exits 1 within 15 minutes, names its failed "
               "steps, prints no traceback, stores no bar and leaves its run failed or partial, not running")
def network_down(ctx: Context) -> None:
    env = private_home(ctx)
    write_sql(ctx, env, "delete from meta where key = 'mark.calendar'")  # the calendar step must ask its source
    env = overlay(ctx, offline(env), json.dumps({"sources": {"dailyBars": {"order": ["nse_files"]}, "indexBars": {"order": ["nse_files"]},
                                                             "corporateActions": {"order": ["nse_site", "nse_files"]},
                                                             "instruments": {"order": ["nse_site", "nse_files"]}}, "sampleCheck": {"stocks": 0}}))
    before = sql(ctx, env, "select count(*), max(date) from bars")
    r = md(ctx, "update", env=env, timeout=1800)
    check(r.code == 1, f"exit {r.code}: {r.out.strip()[-300:]}")
    check("Failed steps" in r.out, "the summary names no failed step")
    check(no_traceback(r), "a traceback reached the console")
    check(r.seconds < 900, f"the failing update took {r.seconds} s")
    check(sql(ctx, env, "select count(*), max(date) from bars") == before, "bars changed with no network")
    runs = sql(ctx, env, "select status, running from runs order by run_id desc limit 1")
    check(runs and runs[0][0] in ("failed", "partial") and not runs[0][1], f"the run's row reads {runs}")


# services/run.py:129-137 and storage/duckdb_store.py:541-560: a killed run leaves its mark; the next run closes it 'ended without finishing'.
@case("S1-MD-077", area="marketdata", angle="chaos", severity="high", writes=True,
      title="update while a backfill holds the lock is busy; a killed backfill is recovered by the next update",
      expected="update exits 2 while a backfill runs; after the backfill is killed the next update exits 0, 1 or 3, takes the lock over and marks "
               "the killed run failed ('ended without finishing')")
def kill_backfill(ctx: Context) -> None:
    env = private_home(ctx)
    home = Path(env["MARKETDATA_HOME"])
    last = sql(ctx, env, "select cast(max(b.date) as varchar) from bars b join instruments i using (instrument_id) where i.kind = 'equity'")[0][0]
    if not last:
        raise Skip("the store copy holds no stock bar")
    back = subprocess.Popen([*ctx.python("marketdata"), "-m", "marketdata", "backfill", "--from", last, "--to", last], cwd=REPO, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 120
        while not (home / "writer.lock").exists() and back.poll() is None and time.monotonic() < deadline:
            time.sleep(0.2)
        if back.poll() is not None:
            raise Skip(f"the backfill ended (exit {back.returncode}) before the update could meet it")
        r = md(ctx, "update", env=env, timeout=300)
        check(r.code == 2, f"update during the backfill: exit {r.code}: {r.text.strip()[:200]}")
        time.sleep(3)
    finally:
        back.kill()
        back.wait()
    killed = sql(ctx, env, "select run_id from runs where running order by run_id desc limit 1")
    r = md(ctx, "update", env=env, timeout=3600)
    check(r.code in (0, 1, 3), f"the update after the kill: exit {r.code}: {r.text.strip()[-300:]}")
    check("took over stale lock" in log_text(home), "the next update did not take the dead backfill's lock over")
    if killed:
        row = sql(ctx, env, "select status, running, error from runs where run_id = ?", [killed[0][0]])
        check(row and row[0][0] == "failed" and not row[0][1] and "ended without finishing" in (row[0][2] or ""), f"the killed run reads {row}")


# runlog.py:107-109: a run log that can't be opened is warned about once on the console and the run goes on without it (a full or broken disk).
@case("S1-MD-078", area="marketdata", angle="chaos", writes=True,
      title="a run log that can't be opened doesn't stop the command",
      expected="with <home>/logs a file (no folder can be made there), clear-refusal smartapi exits 0 and warns once that the run log can't be opened")
def log_unwritable(ctx: Context) -> None:
    env, home = tiny_home(ctx)
    shutil.rmtree(home / "logs", ignore_errors=True)
    (home / "logs").write_text("a file where the logs folder should be", encoding="utf-8")
    r = md(ctx, "clear-refusal", "smartapi", env=env, timeout=120)
    check(r.code == 0, f"exit {r.code}: {r.text.strip()[:300]}")
    n = r.text.count("can't be opened")
    check(n == 1, f"{n} warnings about the run log")


# core/calendar.py:58-68 and cli.py:161 (now = datetime.now(IST)): the machine's time zone setting changes nothing.
@case("S1-MD-079", area="marketdata", angle="chaos", needs=("MARKETDATA_HOME",),
      title="check gives the same verdict under another time zone setting",
      expected="check with TZ set to America/Los_Angeles prints the same lines and exit code as without it")
def other_tz(ctx: Context) -> None:
    real_store(ctx)
    a = md(ctx, "check")
    b = md(ctx, "check", env=ctx.env(TZ="America/Los_Angeles"))
    check((a.code, a.out) == (b.code, b.out), f"exit {a.code} vs {b.code}; first lines {a.out[:120]!r} vs {b.out[:120]!r}")


# ======================================================================================================================
# support: config and the command line
# ======================================================================================================================
# files.py:81-92 and config.py:65-77: a missing overlay file is named.
@case("S1-MD-080", area="marketdata", angle="support", writes=True,
      title="a MARKETDATA_CONFIG that names no file is refused by name",
      expected="check exits 1 with one line naming the missing file")
def missing_overlay(ctx: Context) -> None:
    env, _ = tiny_home(ctx)
    path = ctx.scratch / "no-such-overlay.json"
    r = md(ctx, "check", env={**env, "MARKETDATA_CONFIG": str(path)})
    check(r.code == 1 and str(path) in r.err and no_traceback(r), f"exit {r.code}: {r.err[:200]}")


# config.py:56-57 and guide.md §11 ("An unknown key, or a source name ... that no source has, is refused (exit 1) so a typo can't be ignored").
@case("S1-MD-081", area="marketdata", angle="support", writes=True,
      title="an overlay's unknown key and unknown source are refused by name",
      expected="'lokc' exits 1 naming the file and 'lokc'; sources.dailyBars.order ['nse_file'] exits 1 naming the file, the data set and 'nse_file'")
def overlay_typos(ctx: Context) -> None:
    env, _ = tiny_home(ctx)
    r = md(ctx, "check", env=overlay(ctx, env, '{"lokc": {}}'))
    check(r.code == 1 and "lokc" in r.err and "overlay_" in r.err, f"unknown key: exit {r.code}: {r.err[:200]}")
    r = md(ctx, "check", env=overlay(ctx, env, '{"sources": {"dailyBars": {"order": ["nse_file"]}}}'))
    check(r.code == 1 and "nse_file" in r.err and "dailyBars" in r.err and "overlay_" in r.err, f"unknown source: exit {r.code}: {r.err[:200]}")


# doc/CONVENTIONS.md §5 ("Errors read `<file>: <key.path or row N>: <problem>`, on one line").
@case("S1-MD-082", area="marketdata", angle="support", writes=True,
      title="an overlay value of the wrong type is refused naming the file and the key",
      expected="lock.readerWaitSeconds 'x', session.finalAfterIST '25:99' and historyStart 'yesterday' each exit 1 with an error naming the overlay "
               "file and the key")
def overlay_types(ctx: Context) -> None:
    env, _ = tiny_home(ctx)
    bad = []
    for text, key in (('{"lock": {"readerWaitSeconds": "x"}}', "readerWaitSeconds"), ('{"session": {"finalAfterIST": "25:99"}}', "finalAfterIST"),
                      ('{"historyStart": "yesterday"}', "historyStart")):
        r = md(ctx, "check", env=overlay(ctx, env, text))
        if r.code != 1 or key not in r.err or "overlay_" not in r.err:
            bad.append(f"{key}: exit {r.code}: {r.err.strip()[:120]}")
    check(not bad, "; ".join(bad), "check each overlay value's type at load (review R-MD-013)", "low")


# files.py:81-96 (read_json refuses a key named twice).
@case("S1-MD-083", area="marketdata", angle="support", severity="low", writes=True,
      title="an overlay naming a key twice is refused",
      expected="an overlay with staleAfterHours twice in one object exits 1 naming the key and 'named twice'")
def overlay_twice(ctx: Context) -> None:
    env, _ = tiny_home(ctx)
    r = md(ctx, "check", env=overlay(ctx, env, '{"lock": {"staleAfterHours": 6, "staleAfterHours": 7}}'))
    check(r.code == 1 and "staleAfterHours" in r.err and "named twice" in r.err, f"exit {r.code}: {r.err[:200]}")


# cli.py:61-68 and CONVENTIONS §2: a usage error exits 1, never argparse's 2 (2 means busy here).
@case("S1-MD-084", area="marketdata", angle="architect", writes=True,
      title="usage errors exit 1, --help exits 0",
      expected="--bogus, an unknown command, no command, backfill --from 2026-13-01, verify --years 0, schedule without an action and add-action "
               "kind 'merger' exit 1; --help exits 0; the home is never created")
def usage(ctx: Context) -> None:
    env, home = empty_home(ctx)
    bad = []
    for args in (("--bogus",), ("frobnicate",), (), ("backfill", "--from", "2026-13-01"), ("verify", "--years", "0"), ("schedule",),
                 ("add-action", "AAA", "2024-01-10", "merger", "2")):
        r = md(ctx, *args, env=env, timeout=120)
        if r.code != 1:
            bad.append(f"{' '.join(args) or '(none)'}: {r.code}")
    h = md(ctx, "--help", env=env)
    check(not bad, f"usage errors with another exit: {bad}")
    check(h.code == 0, f"--help exited {h.code}")
    check(not home.exists(), "a usage error created the home")


# CLAUDE.md market data commands and cli.py:1-16: the help lists every command, health included.
@case("S1-MD-085", area="marketdata", angle="support", severity="low", writes=True,
      title="--help names every command, and CLAUDE.md names health too",
      expected="--help lists update, backfill, check, status, clear-refusal, import-tri, recheck-actions, add-action, verify, schedule and health; "
               "CLAUDE.md's market data command list includes health")
def help_commands(ctx: Context) -> None:
    env, _ = empty_home(ctx)
    r = md(ctx, "--help", env=env)
    missing = [c for c in ("update", "backfill", "check", "status", "clear-refusal", "import-tri", "recheck-actions", "add-action", "verify", "schedule",
                           "health") if c not in r.out]
    check(not missing, f"--help lacks {missing}")
    claude = (REPO / "CLAUDE.md").read_text(encoding="utf-8")
    line = next((x for x in claude.splitlines() if "python -m marketdata update [--scheduled]" in x), "")
    check("health" in line, "CLAUDE.md's market data command list leaves out `health`, which python -m health runs", "add it (review R-MD-014)", "low")


# cli.py:278-281: clear-refusal names a known source.
@case("S1-MD-086", area="marketdata", angle="support", severity="low", writes=True,
      title="clear-refusal of an unknown source is refused with the known ones",
      expected="clear-refusal bogus exits 1 naming the known sources (smartapi among them); nothing is written")
def clear_unknown(ctx: Context) -> None:
    env, _ = tiny_home(ctx)
    before = generation(ctx, env)
    r = md(ctx, "clear-refusal", "bogus", env=env)
    check(r.code == 1 and "smartapi" in r.err, f"exit {r.code}: {r.err[:200]}")
    check(generation(ctx, env) == before, "the store changed")


# services/compare.py:1354-1371 and cli.py:340-345: verify refuses a source name before it locks or writes.
@case("S1-MD-087", area="marketdata", angle="support", severity="low", writes=True,
      title="verify refuses a typo'd source before anything is written",
      expected="verify --sources nse_file exits 1 naming it; no verify folder is created in the home")
def verify_typo(ctx: Context) -> None:
    env, home = tiny_home(ctx)
    r = md(ctx, "verify", "--sources", "nse_file", env=env, timeout=120)
    check(r.code == 1 and "nse_file" in r.err, f"exit {r.code}: {r.err[:200]}")
    check(not (home / "verify").exists(), "a verify folder was created")


# ======================================================================================================================
# market and economist: owner entries (add-action) and the TRI import
# ======================================================================================================================
def stock_and_days(ctx: Context, env: dict) -> list[str]:
    """[a liquid stock, its newest session, a session about a month earlier, a recent Sunday that is no session] on the store env names."""
    got = ctx.api("marketdata", PRE + f"known = set(md.instruments().symbol)\ns = next((x for x in {LIQUID!r} if x in known), None)\n"
                  "cal = md.calendar()\nlast = date.fromisoformat(md.date)\nearlier = cal.add_sessions(last - timedelta(days=30), 1)\n"
                  "sun = last - timedelta(days=(last.weekday() + 1) % 7 or 7)\nwhile cal.is_trading_day(sun):\n    sun -= timedelta(days=7)\n"
                  "print(json.dumps([s, last.isoformat(), earlier.isoformat(), sun.isoformat()]))", env=env)
    if not got[0]:
        raise Skip("the store holds none of the liquid stocks")
    return got


# services/owner.py:122-179 and guide.md §8a: an entry that can't be right is refused with one line and exit 1, and nothing is written.
@case("S1-MD-088", area="marketdata", angle="market", severity="high", writes=True,
      title="add-action refuses entries that can't be right and writes nothing",
      expected="a day after the last session, a Sunday, a bonus of 0.5, a split of 1, a split of 5000, a split of nan, a split of 10 the prices don't show, "
               "and an unknown stock each exit 1 with one stderr line; the store's actions are unchanged")
def add_action_refusals(ctx: Context) -> None:
    env = sandbox_store(ctx)
    sym, last, earlier, sunday = stock_and_days(ctx, env)
    after = (date.fromisoformat(last) + timedelta(days=1)).isoformat()
    before = sql(ctx, env, "select count(*) from actions")
    entries = [(sym, after, "split", "2"), (sym, sunday, "split", "2"), (sym, earlier, "bonus", "0.5"), (sym, earlier, "split", "1"),
               (sym, earlier, "split", "5000"), (sym, earlier, "split", "nan"), (sym, earlier, "split", "10"), ("NO_SUCH_STOCK_QZ", earlier, "split", "2")]
    bad = []
    for e in entries:
        r = md(ctx, "add-action", *e, env=env, timeout=180)
        if r.code != 1 or not no_traceback(r) or len(r.err.strip().splitlines()) != 1:
            bad.append(f"{e[2]} {e[3]} on {e[1]}: exit {r.code}")
    check(not bad, f"accepted, or not one line: {bad}")
    check(sql(ctx, env, "select count(*) from actions") == before, "the store's actions changed")


# guide.md:228-229 ("special sessions, such as Sunday 2026-02-01, are sessions") and services/owner.py:140-141.
@case("S1-MD-089", area="marketdata", angle="market", writes=True,
      title="add-action takes the special Sunday session of 2026-02-01 as a session",
      expected="add-action <stock> 2026-02-01 split 10 is refused only because the prices don't show it, never as 'not a trading session'")
def add_action_special(ctx: Context) -> None:
    env = sandbox_store(ctx)
    sym, last, _, _ = stock_and_days(ctx, env)
    if last < "2026-02-01":
        raise Skip("the store does not reach 2026-02-01")
    r = md(ctx, "add-action", sym, "2026-02-01", "split", "10", env=env, timeout=180)
    check("not a trading session" not in r.err, f"2026-02-01 refused as no session: {r.err[:200]}", "store the special sessions (backfill --from 2026-01-01)")
    check(r.code == 1 and "don't show" in r.err, f"exit {r.code}: {r.err[:200]}")


# services/recheck.py:155-185, read/report.py:210-212 and guide.md §8a: a right owner entry is stored, source owner, and check names no wrong entry.
@case("S1-MD-090", area="marketdata", angle="market", writes=True,
      title="a right owner entry is stored as the owner's and passes check",
      expected="add-action <stock> <a session> dividend 0.5 exits 0 'stored ...'; actions() lists it with source owner; check names no 'Wrong entry'; "
               "status' last run is still the last update or backfill")
def add_action_stored(ctx: Context) -> None:
    env = private_home(ctx)
    sym, _, earlier, _ = stock_and_days(ctx, env)
    last_before = status_json(ctx, env).get("last_run", {}).get("run_id")
    r = md(ctx, "add-action", sym, earlier, "dividend", "0.5", env=env, timeout=300)
    check(r.code == 0 and f"stored {sym} {earlier} dividend" in r.out, f"exit {r.code}: {r.text.strip()[:200]}")
    got = ctx.api("marketdata", PRE + f"a = md.actions([{sym!r}], {earlier!r}, {earlier!r})\nprint(json.dumps([[x.kind, x.source] for x in a.itertuples()]))",
                  env=env)
    check(["dividend", "owner"] in got, f"stored actions that day: {got}")
    c = md(ctx, "check", env=env)
    check("Wrong entry" not in c.out, f"check names a wrong entry: {c.out[:200]}")
    check(status_json(ctx, env).get("last_run", {}).get("run_id") == last_before, "a maintenance write became 'the last run' (migration 2's rule)")


# cli.py:298-315, providers/niftyindices.py:138-175 and services/tri_file.py:24-52: import-tri stores a right file and refuses wrong ones whole.
@case("S1-MD-091", area="marketdata", angle="economist", severity="high", writes=True,
      title="import-tri stores a right file and refuses wrong ones whole",
      expected="a Date/Total Returns Index file is stored (exit 0); a future date, a 50% jump, two closes on one day, a price index file, another "
               "Index Name, an unreadable date and a negative value each exit 1 naming the file, and store nothing")
def import_tri(ctx: Context) -> None:
    env, _ = tiny_home(ctx)
    files = {
        "good": "Date,Total Returns Index\n01 Dec 2025,30000\n02 Dec 2025,30100\n03 Dec 2025,30050\n",
        "future": f"Date,Total Returns Index\n01 Dec {date.today().year + 2},30000\n",
        "jump": "Date,Total Returns Index\n08 Dec 2025,30000\n09 Dec 2025,45000\n",
        "twice": "Date,Total Returns Index\n10 Dec 2025,30000\n10 Dec 2025,30010\n",
        "price": "Date,Open,High,Low,Close\n11 Dec 2025,1,2,1,2\n",
        "other": "Index Name,Date,Total Returns Index\nNIFTY BANK,12 Dec 2025,30000\n",
        "baddate": "Date,Total Returns Index\n2025-13-01,30000\n",
        "negative": "Date,Total Returns Index\n15 Dec 2025,-5\n",
    }
    paths = {}
    for name, text in files.items():
        paths[name] = ctx.scratch / f"tri_{name}.csv"
        paths[name].write_text(text, encoding="utf-8")
    r = md(ctx, "import-tri", str(paths["good"]), env=env)
    check(r.code == 0 and "stored 3 value(s)" in r.out, f"the right file: exit {r.code}: {r.text.strip()[:200]}")
    count = sql(ctx, env, "select count(*), sum(value) from tri")
    bad = []
    for name in files:
        if name != "good":
            r = md(ctx, "import-tri", str(paths[name]), env=env)
            if r.code != 1 or paths[name].name not in r.err:
                bad.append(f"{name}: exit {r.code}")
    check(not bad, f"not refused by name: {bad}")
    check(sql(ctx, env, "select count(*), sum(value) from tri") == count, "a refused file stored values")


# services/tri_file.py:36-41: a file of the price index's values (every value within 0.2% of the price index) is refused.
@case("S1-MD-092", area="marketdata", angle="economist", severity="high", writes=True,
      title="import-tri refuses the price index's values passed off as the TRI",
      expected="a Date/Total Returns Index file holding the stored NIFTY 50 closes of the last 20 sessions exits 1 saying they are the price index; "
               "the TRI is unchanged")
def import_price_as_tri(ctx: Context) -> None:
    env = sandbox_store(ctx)
    rows = ctx.api("marketdata", PRE + "p = md.index('NIFTY 50').tail(20)\nprint(json.dumps([[d, float(c)] for d, c in zip(p.date, p.close)]))", env=env)
    if len(rows) < 5:
        raise Skip("fewer than five NIFTY 50 bars")
    path = ctx.scratch / "price_as_tri.csv"
    path.write_text("Date,Total Returns Index\n" + "".join(f"{d},{c}\n" for d, c in rows), encoding="utf-8")
    before = sql(ctx, env, "select count(*), sum(value) from tri")
    r = md(ctx, "import-tri", str(path), env=env)
    check(r.code == 1 and ("price index" in r.err or "can't be its total return" in r.err), f"exit {r.code}: {r.err[:200]}")
    check(sql(ctx, env, "select count(*), sum(value) from tri") == before, "the TRI changed")


# guide.md §8a and services/recheck.py:127-150: recheck-actions without --apply lists what it would change and writes nothing.
@case("S1-MD-093", area="marketdata", angle="market", writes=True,
      title="recheck-actions without --apply writes nothing",
      expected="recheck-actions on a store copy exits 0 with a last line ending 'nothing written (add --apply)', and the actions table is the same after")
def recheck_dry(ctx: Context) -> None:
    env = private_home(ctx)
    query = "select count(*), sum(hash(instrument_id, ex_date, kind, ratio, amount, source)) from actions"
    before = sql(ctx, env, query)
    r = md(ctx, "recheck-actions", env=env, timeout=7200)
    check(r.code == 0, f"exit {r.code}: {r.text.strip()[-300:]}")
    last = r.out.strip().splitlines()[-1] if r.out.strip() else ""
    check("nothing written (add --apply)" in last, f"the last line: {last[:200]}")
    check(sql(ctx, env, query) == before, "the actions changed without --apply")


# ======================================================================================================================
# architect: boundaries, versions, the health contract, the schedule, performance
# ======================================================================================================================
# CLAUDE.md market data: "marketdata/ imports nothing from app/, backtest/ or hpo/; marketdata/core/ imports only the standard library, pandas,
# numpy and marketdata.core"; "DuckDB code stays in marketdata/storage/".
@case("S1-MD-094", area="marketdata", angle="architect", severity="high",
      title="market data keeps its import boundaries",
      expected="no marketdata/ file imports another layer; core/ imports only stdlib, pandas, numpy, marketdata.core; duckdb only in storage/")
def md_boundary(ctx: Context) -> None:
    stdlib = set(sys.stdlib_module_names)
    bad = []
    for p in py_files("marketdata"):
        rel = p.relative_to(REPO).as_posix()
        for name in imports(p):
            top = name.split(".")[0]
            if top in ("app", "backtest", "hpo", "risk", "portfolio", "strategy_sdk", "evaluator", "health"):
                bad.append(f"{rel}: {name}")
            if rel.startswith("marketdata/core/") and top not in stdlib and top not in ("pandas", "numpy") and not name.startswith("marketdata.core"):
                bad.append(f"{rel}: {name}")
            if top == "duckdb" and not rel.startswith("marketdata/storage/"):
                bad.append(f"{rel}: duckdb")
    check(not bad, f"boundary breaches: {bad[:8]}")


# architecture.md §2 ("Consumers reach the module through thin adapters") and api.py:39-41 (Calendar and rebalance_dates exported as public).
@case("S1-MD-095", area="marketdata", angle="architect",
      title="other layers ask market data only through marketdata.api",
      expected="no file of app, backtest, hpo, risk, portfolio, evaluator or strategy_sdk imports a marketdata module other than marketdata.api")
def consumers_use_api(ctx: Context) -> None:
    bad = []
    for folder in ("app", "backtest", "hpo", "risk", "portfolio", "evaluator", "strategy_sdk"):
        for p in py_files(folder):
            bad += [f"{p.relative_to(REPO).as_posix()}: {n}" for n in imports(p) if n.startswith("marketdata.") and n != "marketdata.api"]
    check(not bad, f"{len(bad)} imports past the API: {bad[:8]}", "import Calendar and rebalance_dates from marketdata.api (review R-MD-012)")


# marketdata/pyproject.toml:13-15 ("this env writes the store and those envs read it, so both sides must agree on the file format").
@case("S1-MD-096", area="marketdata", angle="architect", severity="high",
      title="every environment that opens the store pins the same DuckDB",
      expected="each uv.lock (the root's and every layer's) that holds duckdb holds the version marketdata/uv.lock holds")
def duckdb_versions(ctx: Context) -> None:
    want = lock_version(REPO / "marketdata" / "uv.lock", "duckdb")
    check(want, "marketdata/uv.lock holds no duckdb")
    odd = {p.relative_to(REPO).as_posix(): v for p in [REPO / "uv.lock", *REPO.glob("*/uv.lock")] if (v := lock_version(p, "duckdb")) and v != want}
    check(not odd, f"other duckdb versions than {want}: {odd}")


# health.py:1-9 and 138-140, read/report.py:188-215: the health command's 'store fresh' is check's verdict; the exit is the worst check's.
@case("S1-MD-097", area="marketdata", angle="architect", needs=("MARKETDATA_HOME",),
      title="health --json agrees with check",
      expected="schema health/1, layer marketdata; 'store fresh' ok when check exits 0, failed when 1, degraded or ok (before 23:30 today) when 3; "
               "exit = worst check")
def health_agrees(ctx: Context) -> None:
    real_store(ctx)
    need_read_only("marketdata", "health")
    c = md(ctx, "check")
    h = md(ctx, "health", "--json")
    doc = h.json()
    check(doc.get("schema") == "health/1" and doc.get("layer") == "marketdata", f"schema {doc.get('schema')}, layer {doc.get('layer')}")
    fresh = next((x["status"] for x in doc.get("checks", []) if x.get("name") == "store fresh"), None)
    allowed = {0: {"ok"}, 1: {"failed"}, 3: {"degraded", "ok"}}.get(c.code, set())
    check(fresh in allowed, f"check exit {c.code} but store fresh {fresh}")
    worst = max((x["status"] for x in doc["checks"]), key=("ok", "degraded", "unknown", "failed").index)
    check(h.code == {"ok": 0, "degraded": 0, "unknown": 3, "failed": 1}[worst], f"exit {h.code} for worst {worst}")


def _task_xml() -> str:
    """The installed task as schtasks gives it (its XML may come as UTF-16)."""
    p = subprocess.run(["schtasks", "/Query", "/TN", "MarketData Update", "/XML"], capture_output=True, check=False)
    if p.returncode != 0:
        raise Defect("the MarketData Update task is not installed", "python -m marketdata schedule --install", "high")
    raw = p.stdout
    return raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00<" in raw[:8] else raw.decode("utf-8", errors="replace")


# services/schedule.py:123-142 and 215-260, guide.md §6: the installed task runs the environment's python with update --scheduled, as documented.
@case("S1-MD-098", area="marketdata", angle="support", severity="high",
      title="the 'MarketData Update' task is installed as documented",
      expected="it runs <repo>\\marketdata\\.venv\\Scripts\\python.exe -m marketdata update --scheduled in a folder that holds the package; daily at "
               "an IST start, every 30 minutes for 3 hours, boot and log-on triggers, IgnoreNew, StartWhenAvailable, WakeToRun, a 4-hour limit")
def task_installed(ctx: Context) -> None:
    if sys.platform != "win32":
        raise Skip("Task Scheduler is Windows' own")
    xml = _task_xml()

    def get(tag: str) -> str:
        m = re.search(rf"<{tag}>(.*?)</{tag}>", xml, re.S)
        return m.group(1).strip() if m else ""

    cmd, args, wd = get("Command").strip('"'), get("Arguments"), get("WorkingDirectory")
    check(cmd.lower().endswith("marketdata\\.venv\\scripts\\python.exe"), f"the task runs {cmd}", "never uv run (ADR 0004)")
    check(Path(cmd).is_file(), f"{cmd} does not exist", "uv sync --project marketdata")
    check(args.split() == ["-m", "marketdata", "update", "--scheduled"], f"arguments {args!r}")
    check((Path(wd) / "marketdata" / "__main__.py").is_file(), f"working folder {wd} holds no marketdata package")
    for tag, want in (("MultipleInstancesPolicy", "IgnoreNew"), ("StartWhenAvailable", "true"), ("WakeToRun", "true"), ("ExecutionTimeLimit", "PT4H"),
                      ("Interval", "PT30M"), ("Duration", "PT3H")):
        check(get(tag) == want, f"{tag} is {get(tag)!r}, not {want}")
    check("<BootTrigger>" in xml and "<LogonTrigger>" in xml, "a boot or log-on trigger is missing")
    check("+05:30" in get("StartBoundary"), f"the daily start {get('StartBoundary')} carries no IST offset")


# ADR 0001:36-38: the full load's guard is 10 s on Windows ("Beast's own time is not measured yet").
@case("S1-MD-099", area="marketdata", angle="performance", needs=("MARKETDATA_HOME",),
      title="the whole market's closes load within the Windows guard",
      expected="md.panel('close', None) over the whole stored history (every stock, split-adjusted) returns within 10 s after one warm-up read")
def full_load(ctx: Context) -> None:
    real_store(ctx)
    got = api(ctx, "import time\nmd.status()\nt = time.monotonic()\np = md.panel('close', None)\n"
                   "print(json.dumps({'s': time.monotonic() - t, 'shape': list(p.shape)}))")
    check(got["shape"][0] > 0, "the panel is empty")
    check(got["s"] <= 10, f"the full load took {got['s']:.1f} s for {got['shape'][1]} stocks x {got['shape'][0]} sessions")


# ======================================================================================================================
# news: the judge's rules (news.api with sources of the case's own: no network), the command, the boundaries
# ======================================================================================================================
def judge(ctx: Context, claim: dict, items: list[dict], fail: bool = False) -> dict:
    code = (f"from news.api import Claim, Item, verify\nc = Claim(**{claim!r})\nitems = [Item(**i) for i in {items!r}]\n"
            "def boom(_):\n    raise RuntimeError('down')\n"
            f"srcs = {{'given': lambda _: items}}\nif {fail!r}:\n    srcs['broken'] = boom\nv = verify(c, srcs)\n"
            "print(json.dumps({'kind': v.kind, 'confidence': v.confidence, 'confirmed': v.confirmed, 'failed': list(v.failed), 'line': v.line()}))")
    return ctx.api("news", code)


VEDL = {"symbol": "VEDL", "name": "Vedanta Limited", "day": "2026-04-30", "k": 2.67}
ABC = {"symbol": "ABC", "name": "Abc Industries", "day": "2026-03-02", "k": 2.0}


def item(text: str, publisher: str, day: str = "2026-04-30") -> dict:
    return {"day": day, "text": text, "publisher": publisher}


# doc/news/guide.md §4: one publisher 0.5 confirms nothing; two 0.75 confirm; three 0.88, four 0.94.
@case("S1-NEWS-001", area="news", angle="market", severity="high",
      title="confidence grows with separate publishers and two confirm",
      expected="1 publisher: 0.5 not confirmed; 2: 0.75 confirmed; 3: 0.875; 4: 0.9375")
def publishers(ctx: Context) -> None:
    text = "Vedanta shares adjust as demerger takes effect"
    seen = [(g["confidence"], g["confirmed"]) for g in (judge(ctx, VEDL, [item(text, f"P{i}") for i in range(n)]) for n in (1, 2, 3, 4))]
    check(seen == [(0.5, False), (0.75, True), (0.875, True), (0.9375, True)], f"(confidence, confirmed) for 1..4 publishers: {seen}")


# doc/news/architecture.md §12 ("one publisher is one voice however often it writes").
@case("S1-NEWS-002", area="news", angle="market", severity="high",
      title="one publisher writing three times is one voice",
      expected="three items of one publisher give confidence 0.5, not confirmed")
def one_voice(ctx: Context) -> None:
    got = judge(ctx, VEDL, [item(f"Vedanta demerger update {i}", "Mint") for i in range(3)])
    check(got["confidence"] == 0.5 and not got["confirmed"], f"got {got['confidence']}, confirmed {got['confirmed']}")


# doc/news/architecture.md §5 ("A confirmed demerger, bonus or split beats 'crash', because papers call an ex-demerger fall a slump").
@case("S1-NEWS-003", area="news", angle="market", severity="high",
      title="a confirmed demerger beats the papers' 'crash'",
      expected="two papers on the demerger and three on a crash give kind demerger, confirmed")
def demerger_beats_crash(ctx: Context) -> None:
    items = [item("Vedanta demerger: record date today", "Mint"), item("Vedanta demerger effective", "ET")]
    items += [item(f"Vedanta shares crash {i}", f"C{i}") for i in range(3)]
    got = judge(ctx, VEDL, items)
    check(got["kind"] == "demerger" and got["confirmed"], f"got {got['kind']} ({got['confidence']})")


# doc/news/architecture.md §5 ("A split or bonus whose own ratio is more than 15% off the move does not count").
@case("S1-NEWS-004", area="news", angle="market", severity="high",
      title="a split whose ratio doesn't fit the move doesn't count",
      expected="two papers saying 'stock split 1:5' for a halving (k 2) confirm no split; '1:2 stock split' does")
def ratio_fits(ctx: Context) -> None:
    off = judge(ctx, ABC, [item("Abc Industries stock split 1:5 today", p, "2026-03-02") for p in ("Mint", "ET")])
    fit = judge(ctx, ABC, [item("Abc Industries 1:2 stock split today", p, "2026-03-02") for p in ("Mint", "ET")])
    check(off["kind"] != "split", f"a 1:5 split confirmed a halving: {off}")
    check(fit["kind"] == "split" and fit["confirmed"], f"a 1:2 split for a halving: {fit}")


# news/core/judge.py:106-116 ("a bonus a:b gives (a + b) / b").
@case("S1-NEWS-005", area="news", angle="market",
      title="a 1:1 bonus explains a halving",
      expected="two papers on a '1:1 bonus issue' for k 2 give kind bonus, confirmed")
def bonus_ratio(ctx: Context) -> None:
    got = judge(ctx, ABC, [item("Abc Industries 1:1 bonus issue: shares turn ex-bonus", p, "2026-03-02") for p in ("Mint", "ET")])
    check(got["kind"] == "bonus" and got["confirmed"], f"got {got}")


# doc/news/architecture.md §5 ("dated from 7 days before to 4 after the move").
@case("S1-NEWS-006", area="news", angle="market",
      title="only items dated near the move count",
      expected="items 8 days before and 5 days after the move give nothing; items 7 days before and 4 after confirm")
def news_window(ctx: Context) -> None:
    text = "Vedanta demerger takes effect"
    out = judge(ctx, VEDL, [item(text, "Mint", "2026-04-22"), item(text, "ET", "2026-05-05")])
    inside = judge(ctx, VEDL, [item(text, "Mint", "2026-04-23"), item(text, "ET", "2026-05-04")])
    check(out["kind"] is None, f"items outside the window counted: {out}")
    check(inside["kind"] == "demerger" and inside["confirmed"], f"items at the window's edges: {inside}")


# doc/news/architecture.md §5 ("An item counts when it names the company") and news/core/judge.py:81-103 (a common first word alone is no name).
@case("S1-NEWS-007", area="news", angle="market", severity="high",
      title="a headline must name the company",
      expected="'Tata shares crash' does not name Tata Steel (TATASTEEL); 'Tata Steel shares crash' does")
def names_company(ctx: Context) -> None:
    claim = {"symbol": "TATASTEEL", "name": "Tata Steel Limited", "day": "2026-03-02", "k": 1.5}
    vague = judge(ctx, claim, [item("Tata shares crash", p, "2026-03-02") for p in ("Mint", "ET")])
    named = judge(ctx, claim, [item("Tata Steel shares crash", p, "2026-03-02") for p in ("Mint", "ET")])
    check(vague["kind"] is None, f"a group name counted for the company: {vague}")
    check(named["kind"] == "crash" and named["confirmed"], f"the company's name did not count: {named}")


# news/api.py:26-35 ("Never raises for a source"), doc/news/guide.md §8 ("not asked: ...").
@case("S1-NEWS-008", area="news", angle="architect", severity="high",
      title="a source that fails is named, never raised",
      expected="with a source that raises, verify returns a verdict whose failed names it, kind None, confidence 0, line ending 'not asked: broken'")
def source_fails(ctx: Context) -> None:
    got = judge(ctx, VEDL, [], fail=True)
    check(got["failed"] == ["broken"] and got["line"].endswith("not asked: broken"), f"got {got}")
    check(got["kind"] is None and got["confidence"] == 0.0, f"nothing found must give no kind: {got}")


# news/core/judge.py:119-128: a consolidation (k < 1) is told the same way round; a rise is a rally.
@case("S1-NEWS-009", area="news", angle="market",
      title="a consolidation and a rally are read the right way round",
      expected="for k 0.1 two papers on a '1:10 reverse split' confirm a split; for k 0.6 'shares surge' confirms a rally")
def consolidation(ctx: Context) -> None:
    rev = judge(ctx, {**ABC, "k": 0.1}, [item("Abc Industries 1:10 reverse split effective", p, "2026-03-02") for p in ("Mint", "ET")])
    up = judge(ctx, {**ABC, "k": 0.6}, [item("Abc Industries shares surge on order win", p, "2026-03-02") for p in ("Mint", "ET")])
    check(rev["kind"] == "split" and rev["confirmed"], f"reverse split: {rev}")
    check(up["kind"] == "rally" and up["confirmed"], f"rally: {up}")


# news/core/judge.py:57-60 ("so does an unconfirmed one that ties with it").
@case("S1-NEWS-010", area="news", angle="market",
      title="a demerger and a crash of one voice each tie to the demerger",
      expected="one paper on a demerger and one on a crash give kind demerger at 0.5, not confirmed")
def tie(ctx: Context) -> None:
    got = judge(ctx, VEDL, [item("Vedanta demerger effective", "Mint"), item("Vedanta shares crash", "ET")])
    check(got["kind"] == "demerger" and got["confidence"] == 0.5 and not got["confirmed"], f"got {got}")


# news/cli.py:37-43 and doc/news/guide.md §3: check (or --check) names the sources, with no network. writes=True only because `--check` is not
# on bench.READ_ONLY: the news layer has no home, so the sandbox changes nothing.
@case("S1-NEWS-011", area="news", angle="support", severity="low", writes=True,
      title="news check works with the network down",
      expected="news check and news --check exit 0 printing 'check ok: sources nse, google', with every proxy at a dead port")
def news_check(ctx: Context) -> None:
    env = offline(ctx.env())
    for args in (("check",), ("--check",)):
        r = news(ctx, *args, env=env)
        check(r.code == 0 and "check ok: sources nse, google" in r.out, f"{args[0]}: exit {r.code}: {r.text.strip()[:200]}")


# news/cli.py:89-93 and news/core/models.py:19-21: a claim that is no move is refused in one line, exit 1, before any network.
@case("S1-NEWS-012", area="news", angle="support",
      title="news verify refuses a bad claim in one line",
      expected="a day 2026-13-01 or 20260105, a K of 0, -2, nan or inf, and a missing K each exit 1 with no traceback")
def news_bad_claims(ctx: Context) -> None:
    bad = []
    for args in (("X", "2026-13-01", "2"), ("X", "20260105", "2"), ("X", "2026-01-05", "0"), ("X", "2026-01-05", "-2"), ("X", "2026-01-05", "nan"),
                 ("X", "2026-01-05", "inf"), ("X", "2026-01-05")):
        r = news(ctx, "verify", *args, env=offline(ctx.env()))
        if r.code != 1 or not no_traceback(r):
            bad.append(f"{' '.join(args)}: exit {r.code}")
    check(not bad, f"not refused cleanly: {bad}")


# news/errors.py:116-126 and news/cli.py:72-76: usage errors exit 1, --help 0.
@case("S1-NEWS-013", area="news", angle="architect", severity="low",
      title="news usage errors exit 1 and --help exits 0",
      expected="news verify --bogus exits 1 and news verify --help exits 0")
def news_usage(ctx: Context) -> None:
    r = news(ctx, "verify", "--bogus")
    h = news(ctx, "verify", "--help")
    check(r.code == 1, f"--bogus exited {r.code}")
    check(h.code == 0, f"--help exited {h.code}")


# news/api.py:26-35 and doc/news/guide.md §8: with no network every source is 'not asked'; the verdict is 'not confirmed' (3), never a failure.
@case("S1-NEWS-014", area="news", angle="chaos", severity="high",
      title="news verify with the network down says 'not asked' and exits 3",
      expected="with every proxy at a dead port, news verify VEDL 2026-04-30 2.67 exits 3 within 2 minutes, first line 'news: nothing found; not "
               "asked: nse, google', no traceback")
def news_offline(ctx: Context) -> None:
    r = news(ctx, "verify", "VEDL", "2026-04-30", "2.67", "--name", "Vedanta Limited", env=offline(ctx.env()))
    check(r.code == 3, f"exit {r.code}: {r.text.strip()[:300]}")
    line = first_line(r.out)
    check(line.startswith("news: nothing found") and "not asked: nse, google" in line, f"first line {line!r}")
    check(no_traceback(r), "a traceback was printed")
    check(r.seconds < 120, f"took {r.seconds} s")


# doc/news/architecture.md §10 and news ADR 0001: ZEEL's fall of 23 Jan 2024 was a crash; the news never confirms a split for it.
@case("S1-NEWS-015", area="news", angle="market", severity="high",
      title="the news calls ZEEL's fall of 2024-01-23 a crash, never a split",
      expected="news verify ZEEL 2024-01-23 1.43 --name 'Zee Entertainment' exits 0 or 3; when 0 the kind is crash")
def news_zeel(ctx: Context) -> None:
    r = news(ctx, "verify", "ZEEL", "2024-01-23", "1.43", "--name", "Zee Entertainment")
    check(r.code in (0, 3), f"exit {r.code}: {r.text.strip()[:300]}")
    if r.code == 0:
        check(first_line(r.out).startswith("news: crash"), f"confirmed as {first_line(r.out)[:80]!r}")


# doc/news/guide.md §3 example and architecture.md §10: VEDL's ex-demerger fall is a demerger when two publishers name it.
@case("S1-NEWS-016", area="news", angle="market",
      title="the news reads VEDL's move of 2026-04-30 as a demerger, never a crash",
      expected="news verify VEDL 2026-04-30 2.67 --name 'Vedanta Limited' exits 0 or 3; when 0 the kind is demerger")
def news_vedl(ctx: Context) -> None:
    r = news(ctx, "verify", "VEDL", "2026-04-30", "2.67", "--name", "Vedanta Limited")
    check(r.code in (0, 3), f"exit {r.code}: {r.text.strip()[:300]}")
    if r.code == 0:
        check(first_line(r.out).startswith("news: demerger"), f"confirmed as {first_line(r.out)[:80]!r}")


# CLAUDE.md news line ("news/ imports only the standard library and requests, news/core/ only the standard library") and doc/news/architecture.md §2.
@case("S1-NEWS-017", area="news", angle="architect", severity="high",
      title="the news layer imports only the standard library and requests",
      expected="no news/ file imports beyond stdlib, requests and news; news/core/ only stdlib and news.core; requests only in news/adapters/")
def news_boundary(ctx: Context) -> None:
    stdlib = set(sys.stdlib_module_names)
    bad = []
    for p in py_files("news"):
        rel = p.relative_to(REPO).as_posix()
        for name in imports(p):
            top = name.split(".")[0]
            if top not in stdlib and top not in ("requests", "news"):
                bad.append(f"{rel}: {name}")
            if rel.startswith("news/core/") and top not in stdlib and not name.startswith("news.core"):
                bad.append(f"{rel}: {name}")
            if top == "requests" and not rel.startswith("news/adapters/"):
                bad.append(f"{rel}: requests outside adapters")
    check(not bad, f"boundary breaches: {bad[:8]}")


# CLAUDE.md news line ("Only marketdata/services/ calls it, through news.api") and doc/news/architecture.md §2.
@case("S1-NEWS-018", area="news", angle="architect",
      title="only market data's services ask the news, through news.api",
      expected="outside news/ and tests/, only marketdata/services/ files import news, and only news.api")
def news_callers(ctx: Context) -> None:
    bad = []
    for p in sorted(REPO.rglob("*.py")):
        rel = p.relative_to(REPO).as_posix()
        if rel.startswith(("news/", "tests/", "graphify-out/")) or ".venv" in p.parts or "__pycache__" in p.parts:
            continue
        bad += [f"{rel}: {n}" for n in imports(p) if n.split(".")[0] == "news" and not (rel.startswith("marketdata/services/") and n == "news.api")]
    check(not bad, f"other callers: {bad[:8]}")


# doc/news/adr/0002 ("No home folder, config file, store or writer: it keeps nothing") and doc/news/guide.md §1 ("needs no key and no home folder").
@case("S1-NEWS-019", area="news", angle="security",
      title="the news layer reads no secret and writes no file",
      expected="no news/ file reads the environment, writes a file or names a *_HOME, ANGEL_ or SMTP_ variable")
def news_keeps_nothing(ctx: Context) -> None:
    bad = []
    for p in py_files("news"):
        text = p.read_text(encoding="utf-8")
        for pat in (r"os\.environ", r"getenv", r"open\([^)]*['\"][wax]", r"write_text|write_bytes", r"_HOME\b", r"ANGEL_|SMTP_"):
            if re.search(pat, text):
                bad.append(f"{p.relative_to(REPO).as_posix()}: {pat}")
    check(not bad, f"found: {bad[:8]}")


# doc/news/architecture.md §3 ("the stock and the days round the move, never who asks or what they hold"): no credential travels.
@case("S1-NEWS-020", area="news", angle="security", severity="low",
      title="the news requests carry no credential",
      expected="news/adapters/web.py sends only User-Agent, Accept and Accept-Language headers; neither source module names a key, token or password")
def news_headers(ctx: Context) -> None:
    text = (REPO / "news" / "adapters" / "web.py").read_text(encoding="utf-8")
    m = re.search(r"HEADERS = \{(.*?)\}", text, re.S)
    keys = set(re.findall(r'"([A-Za-z-]+)":', m.group(1))) if m else set()
    check(keys == {"User-Agent", "Accept", "Accept-Language"}, f"headers {sorted(keys)}")
    for f in ("nse.py", "google.py"):
        check(not re.search(r"(?i)(api_?key|token|secret|password)", (REPO / "news" / "adapters" / f).read_text(encoding="utf-8")), f"{f} names a credential")


# doc/news/adr/0002 and news/errors.py:99-109: the news layer's exit codes are app.cli's.
@case("S1-NEWS-021", area="news", angle="architect", severity="low",
      title="the news layer's exit codes equal the repo's table",
      expected="news/errors.py OK, FAILED and GATE equal app/cli.py's (0, 1, 3)")
def news_codes(ctx: Context) -> None:
    def consts(path: Path) -> dict:
        out = {}
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
                out |= {t.id: node.value.value for t in node.targets if getattr(t, "id", "") in ("OK", "FAILED", "BUSY", "GATE")}
        return out

    news_c, app_c = consts(REPO / "news" / "errors.py"), consts(REPO / "app" / "cli.py")
    odd = {k: (v, app_c.get(k)) for k, v in news_c.items() if app_c.get(k) != v}
    check(news_c and not odd, f"news {news_c} vs app {app_c}")


# doc/news/adr/0002 ("Market data imports it into its own environment, whose requests is the same version").
@case("S1-NEWS-022", area="news", angle="architect",
      title="news and market data pin the same requests",
      expected="news/uv.lock and marketdata/uv.lock hold one requests version")
def news_requests(ctx: Context) -> None:
    a, b = lock_version(REPO / "news" / "uv.lock", "requests"), lock_version(REPO / "marketdata" / "uv.lock", "requests")
    check(a and a == b, f"news requests {a}, marketdata requests {b}")


# news/health.py:129-130 and 143-162: health --dry-run judges the fixed sample with no network.
@case("S1-NEWS-023", area="news", angle="support", severity="low",
      title="news health --json --dry-run passes its sample judgement offline",
      expected="exit 0; layer news; checks 'sources' ok and 'sample judgement' ok (ZEEL's crash)")
def news_health(ctx: Context) -> None:
    need_read_only("news", "health")
    r = news(ctx, "health", "--json", "--dry-run", env=offline(ctx.env()))
    doc = r.json()
    st = {c["name"]: c["status"] for c in doc.get("checks", [])}
    check(r.code == 0 and doc.get("layer") == "news" and st == {"sources": "ok", "sample judgement": "ok"}, f"exit {r.code}: {st}")


# doc/news/guide.md §1 ("It stores nothing") and doc/news/adr/0002: a verify leaves no file behind in the repository.
@case("S1-NEWS-024", area="news", angle="security", severity="low",
      title="news verify leaves no file behind",
      expected="the repository's untracked files are the same before and after news verify ZEEL 2024-01-23 1.43")
def news_no_files(ctx: Context) -> None:
    def untracked() -> set[str]:
        out = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all"], cwd=REPO, capture_output=True, text=True, check=False).stdout
        return {x[3:] for x in out.splitlines() if x.startswith("??") and "__pycache__" not in x}

    before = untracked()
    news(ctx, "verify", "ZEEL", "2024-01-23", "1.43")
    new = sorted(untracked() - before)
    check(not new, f"new files: {new[:5]}")
