"""Suite 1, the backtest (area "backtest", S1-BT-nnn) and the sample strategy (area "examples", S1-EX-nnn), on the PC's real system.

How the cases touch the PC:
- Read cases run only `python -m backtest.run --check ...` (bench.READ_ONLY), `python -m strategy_sdk check`, read-only calls into the
  layers' code (ctx.api) and plain reads of the repository's files. They write nothing.
- Every other case sets writes=True. A backtest run writes its report under backtest/data/runs and may pin backtest/holdout.json, both
  inside the repository (backtest.run takes no output folder; paths.data is a config key and the holdout file is backtest.json's
  alone), so those cases run on a COPY of the repository's tracked files (the working tree as it is, holdout.json included) in the
  suite's folder or the case's scratch, with the sandbox's copies of the homes. Deba's working tree is never written. The holdout is
  never opened: the only case that passes --open-holdout (S1-BT-070) is refused by the command line before anything is read.
- Dates come from the store and the holdout file, never hard-coded: the short run ("run A") is the last SHORT_DAYS calendar days
  before the holdout start (about 125 sessions); "run B" is the full default run.

Expected runtime on Beast (loading the store is most of a run): a --check case 10-60 s; a short run 1-3 min (each shared run is made
once a suite and read by several cases); the full default run 3-6 min (architecture section 10 measured 3 min); a compare of 2-3
cases 3-5 min; the look-ahead canary 4-8 min (it copies the store); the data scan 2-5 min; the whole module 60-90 minutes.
"""

from __future__ import annotations

import ast
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from datetime import date, timedelta
from pathlib import Path

from tests.campaign.bench import REPO, SECRET_VARS, Context, Defect, Result, Skip, case, check

BT = "backtest.run"
LABEL = "momentum_rotation.regime_weekly"
SHORT_DAYS = 182  # run A's span in calendar days before the holdout start (about 125 sessions)
SEEDED = (LABEL, "momentum_rotation.vol_adjusted_monthly", "momentum_rotation.vol_adjusted_monthly_keep30",
          "momentum_rotation.vol_adjusted_monthly_no_small")  # guide section 6: recorded as already opened
LAYERS = ("app", "backtest", "hpo", "risk", "portfolio", "marketdata", "evaluator", "news", "health")
ENTRY = "ENTRY"  # examples/momentum_rotation/strategy.py weights(): a new position's reason ("TOPUP" adds to one)


# --- helpers ---------------------------------------------------------------------------------------------------------------------
def _suite(ctx: Context) -> Path:
    """The suite's own folder (results, sandbox): the shared copy and runs live here, so --fresh drops them too."""
    return ctx.sandbox.parent


def _day_before(d: str) -> str:
    return (date.fromisoformat(d) - timedelta(1)).isoformat()


def _minus(d: str, days: int) -> str:
    return (date.fromisoformat(d) - timedelta(days)).isoformat()


def _project() -> str:
    """The environment a backtest command runs in: backtest's own .venv, else the root .venv (it holds every package a run needs)."""
    if (REPO / "backtest" / ".venv").is_dir():
        return "backtest"
    if (REPO / ".venv").is_dir():
        return "."
    raise Skip("no environment for the backtest: uv sync --project backtest")


def _copy_repo(dest: Path) -> Path:
    """A copy of the repository's tracked files as the working tree has them (no .git, no venvs, no git-ignored data or secret)."""
    done = dest / ".campaign-copy"
    if done.exists():
        return dest
    shutil.rmtree(dest, ignore_errors=True)
    try:
        names = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, capture_output=True, check=True).stdout.decode("utf-8").split("\0")
    except (OSError, subprocess.CalledProcessError) as e:
        raise Skip(f"git is not usable here, so the repository can't be copied ({e})") from None
    for name in names:
        if not name or name.startswith(("doc/", "tests/", ".github/", ".claude/")) or name.endswith(".env"):
            continue
        src = REPO / name
        if src.is_file():
            (dest / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest / name)
    done.write_text("a copy made by the review campaign\n", encoding="utf-8")
    return dest


def _shared_copy(ctx: Context) -> Path:
    return _copy_repo(_suite(ctx) / "backtest_repo")


def _own_copy(ctx: Context) -> Path:
    return _copy_repo(ctx.scratch / "repo")


def _bt(ctx: Context, *args: str, cwd: Path, env: dict | None = None, timeout: float = 900, module: str = BT) -> Result:
    return ctx.run(module, *args, project=_project(), cwd=cwd, env=env, timeout=timeout)


def _api(ctx: Context, code: str, env: dict | None = None) -> object:
    return ctx.api(_project(), code, env=env)


def _wrote(res: Result, suffix: str = ".json") -> list[Path]:
    return [Path(m.strip()) for m in re.findall(r"^run: wrote (.+)$", res.out, re.M) if m.strip().endswith(suffix)]


def _load(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _one_line(res: Result) -> str:
    return (res.err.strip().splitlines() or res.out.strip().splitlines() or [""])[-1][:400]


def _facts(ctx: Context) -> dict:
    """The holdout start (pinned or not), the index's first and last day and run A's span, from the store and holdout.json (read-only;
    made once a suite)."""
    path = _suite(ctx) / "backtest_facts.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    got = _api(ctx, f"""
import os
os.chdir({str(REPO)!r})
from backtest import run, data as bt
from backtest.engine.holdout import holdout_of
cfg = run.load_config()
md = bt.open_market()
idx = bt.index_frame(md)
hs, pinned = holdout_of(cfg).peek_start(idx.Date.iloc[-1])
print(json.dumps({{"hstart": hs, "pinned": pinned, "first": idx.Date.iloc[0], "last": idx.Date.iloc[-1]}}))
""", env=ctx.env(sandbox=ctx.case.writes))
    got["end"] = _day_before(got["hstart"])
    got["start"] = _minus(got["hstart"], SHORT_DAYS)
    got["mid"] = _minus(got["hstart"], 60)  # the canary's day t
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(got), encoding="utf-8")
    return got


def _shared_run(ctx: Context, key: str, *args: str, timeout: float = 1800) -> tuple[Result, list[Path]]:
    """One backtest run on the shared repository copy and the sandbox, made once a suite and read by every case that names it."""
    store = _suite(ctx) / "backtest_runs" / f"{key}.json"
    if store.exists():
        row = json.loads(store.read_text(encoding="utf-8"))
        paths = [Path(p) for p in row.pop("paths")]
        if all(p.exists() for p in paths):
            return Result(**row), paths
    if not ctx.case.writes:
        raise RuntimeError(f"{ctx.case.id}: a shared run writes; the case must set writes=True")
    res = _bt(ctx, *args, cwd=_shared_copy(ctx), timeout=timeout)
    paths = _wrote(res)
    if res.code == 0:
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_text(json.dumps({"code": res.code, "out": res.out, "err": res.err, "seconds": res.seconds,
                                     "paths": [str(p) for p in paths]}), encoding="utf-8")
    return res, paths


def _run_a(ctx: Context) -> tuple[Result, dict]:
    """Run A: the default strategy and config over the short span before the holdout, with the loss report."""
    f = _facts(ctx)
    res, paths = _shared_run(ctx, "run_a", "--start", f["start"], "--end", f["end"], "--losses")
    check(res.code == 0 and paths, f"run A (`--start {f['start']} --end {f['end']} --losses`) exited {res.code}: {_one_line(res)}",
          "the default run over a span before the holdout must finish (guide section 3)", "high")
    return res, _load(paths[0])


def _run_b(ctx: Context) -> tuple[Result, dict]:
    """Run B: the full default run (the strategy's first ready day to the day before the holdout start), with the loss report."""
    res, paths = _shared_run(ctx, "run_b", "--losses", timeout=2400)
    check(res.code == 0 and paths, f"the full default run exited {res.code}: {_one_line(res)}", "guide section 3", "high")
    return res, _load(paths[0])


def _losses(rep_path: Path) -> str:
    return Path(str(rep_path).removesuffix(".json") + "_losses.txt").read_text(encoding="utf-8")


def _week_ends(dates: list[str]) -> list[str]:
    """The last Monday-to-Friday session of each ISO week among the run's sessions (calendar.live_rebalance_date)."""
    out: dict[tuple, str] = {}
    for d in dates:
        day = date.fromisoformat(d)
        if day.weekday() < 5:
            out[tuple(day.isocalendar())[:2]] = d
    return sorted(out.values())


def _decision_day(fill_day: str, rebalance_days: list[str], within: int = 7) -> str | None:
    """The rebalance day an order filled on fill_day was decided on: the latest one before it, if at most `within` calendar days
    earlier (fill.carryOverDays, 7: an order lives that long)."""
    before = [d for d in rebalance_days if d < fill_day]
    if not before:
        return None
    d = before[-1]
    return d if (date.fromisoformat(fill_day) - date.fromisoformat(d)).days <= within else None


def _entries(rep: dict, rebalance: list[str]) -> tuple[list[list], list[str]]:
    """([ticker, decision day, fill day] of each ENTRY buy, the fill days with no rebalance day in the 7 calendar days before)."""
    out, stray = [], []
    for fl in rep["fills"]:
        if fl["side"] == "BUY" and fl["reason"] == ENTRY:
            d = _decision_day(fl["trade_date"], rebalance)
            if d:
                out.append([fl["ticker"], d, fl["trade_date"]])
            else:
                stray.append(fl["trade_date"])
    return out, stray


def _secrets(ctx: Context) -> list[str]:
    """The PC's secret values worth looking for in a report: a short run of digits (a 4- or 6-digit MPIN) is left out, as any report full
    of prices and quantities holds it by chance."""
    return [v for k in SECRET_VARS if len(v := ctx.env_real.get(k, "")) >= 4 and not (v.isdigit() and len(v) < 8)]


def _imports(folder: Path) -> dict[str, list[str]]:
    """file -> the modules it imports by absolute name (import X, from X import ...), for every .py under folder (parsed, so a
    docstring that mentions an import is not one)."""
    out = {}
    for f in sorted(folder.rglob("*.py")):
        if ".venv" in f.parts:
            continue
        nodes = list(ast.walk(ast.parse(f.read_bytes(), filename=str(f))))
        out[f.relative_to(REPO).as_posix()] = ([a.name for n in nodes if isinstance(n, ast.Import) for a in n.names]
                                               + [n.module for n in nodes if isinstance(n, ast.ImportFrom) and n.module and not n.level])
    return out


def _bad_imports(folder: Path, bad, skip: tuple[str, ...] = ()) -> dict[str, list[str]]:
    found = {f: [m for m in mods if bad(m)] for f, mods in _imports(folder).items() if f not in skip}
    return {f: m for f, m in found.items() if m}


def _check_ok(ctx: Context) -> Result:
    """`backtest.run --check` on the real homes (made once a suite: several read cases look at its output)."""
    path = _suite(ctx) / "backtest_check.json"
    if path.exists():
        return Result(**json.loads(path.read_text(encoding="utf-8")))
    res = _bt(ctx, "--check", cwd=REPO, env=ctx.env(sandbox=False), timeout=300)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"code": res.code, "out": res.out, "err": res.err, "seconds": res.seconds}), encoding="utf-8")
    return res


def _refused(res: Result, text: str, fix: str, code: int = 1) -> None:
    check(res.code == code and text in res.text and "Traceback" not in res.text, f"exit {res.code}, said: {_one_line(res)}", fix)


def _runs_folder(copy: Path) -> list[str]:
    folder = copy / "backtest" / "data" / "runs"
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def _real(ctx: Context, *args: str) -> Result:
    """`backtest.run --check ...` on the real homes, from the repository folder."""
    return _bt(ctx, *args, cwd=REPO, env=ctx.env(sandbox=False), timeout=300)


# ================================================================================================================================
# Read cases: the real homes; --check and read-only reads only
# ================================================================================================================================

# backtest/run.py:712 ("run: check ok"); guide section 1 (run --check before a run)
@case("S1-BT-001", area="backtest", angle="support", severity="high", needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="backtest.run --check passes on the PC", expected="exit 0 and 'run: check ok' (run.py check())")
def check_passes(ctx: Context) -> None:
    res = _check_ok(ctx)
    check(res.code == 0 and "run: check ok" in res.out, f"exit {res.code}: {_one_line(res)}", "fix what --check names: a run fails the same way")


# run.py:10-12 and CONVENTIONS section 2 ("--check: no network, no writes")
@case("S1-BT-002", area="backtest", angle="architect", severity="medium", needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="--check writes nothing in the repository",
      expected="every file under backtest/ (holdout.json, backtest/data) has the same size and time after --check")
def check_writes_nothing(ctx: Context) -> None:
    def tree() -> dict:
        root = REPO / "backtest"
        return {str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*")
                if p.is_file() and not {"__pycache__", ".venv"} & set(p.parts)}
    before = tree()
    res = _real(ctx, "--check")
    changed = sorted(set(before.items()) ^ set(tree().items()))
    check(not changed, f"--check (exit {res.code}) changed {sorted({p for p, _ in changed})[:5]}", "--check must write nothing")


# guide section 6 (the start is pinned the first time a run needs it, then does not move)
@case("S1-BT-003", area="backtest", angle="economist", severity="high", needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The holdout start is pinned on the PC",
      expected="--check says 'holdout from <day> (pinned in backtest/holdout.json)': an unpinned start moves with every new day of data")
def holdout_pinned(ctx: Context) -> None:
    res = _check_ok(ctx)
    m = re.search(r"holdout from (\d{4}-\d\d-\d\d) \((pinned in|not pinned yet)", res.out)
    if not m:
        raise Defect(f"--check (exit {res.code}) printed no holdout line: {_one_line(res)}", "run.py check() says where the holdout starts")
    check(m.group(2) == "pinned in", f"the holdout start {m.group(1)} is not pinned: the next run pins it from the data's end",
          "pin it (any locked run does) and keep backtest/holdout.json as this PC has it")


# guide 2.4 and run.py:698-705 (with the TRI stored, --check says it covers the runs' span); architecture: the verdict is against the TRI
@case("S1-BT-004", area="backtest", angle="economist", severity="high", needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The Nifty 50 TRI is stored and covers the runs' span",
      expected="--check says 'Nifty 50 TRI covers the runs' span', not 'no Nifty 50 TRI stored'")
def tri_covers(ctx: Context) -> None:
    res = _check_ok(ctx)
    check("Nifty 50 TRI covers the runs' span" in res.out, f"exit {res.code}: {_one_line(res)}",
          "store the TRI: python -m marketdata import-tri FILE (guide 2.4); without it runs compare with the price index", "high")


# backtest/health.py:255 (CHECK_S = 50: 'a few seconds; the health layer gives this command 60')
@case("S1-BT-005", area="backtest", angle="performance", severity="medium", needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="--check finishes inside the health check's 50 s", expected="backtest.run --check in under 50 s (backtest/health.py CHECK_S)")
def check_is_fast(ctx: Context) -> None:
    res = _check_ok(ctx)
    check(res.seconds < 50, f"--check took {res.seconds:.0f} s", "python -m backtest health times it out at 50 s and reports failed")


# run.py:693-694 (the draft note) and evaluator/config.json tax.confirmed (the Evaluator's settings)
@case("S1-BT-006", area="backtest", angle="support", severity="low", needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="--check's tax note matches the Evaluator's tax.confirmed",
      expected="'tax schedule is a draft' is printed exactly when evaluator.api.settings()['tax']['confirmed'] is false")
def tax_note(ctx: Context) -> None:
    confirmed = _api(ctx, "from evaluator import api\nprint(json.dumps(api.settings()['tax']['confirmed']))", env=ctx.env(sandbox=False))
    said = "tax schedule is a draft" in _check_ok(ctx).out
    check(said == (not confirmed), f"tax.confirmed is {confirmed} but the draft note is {'shown' if said else 'missing'}",
          "run.py check() must read the Evaluator's flag")


# backtest/engine/holdout.py:268 (start = the data's end - holdoutDays when first set, then fixed: so start + 730 <= the data's end)
@case("S1-BT-007", area="backtest", angle="economist", severity="medium", needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The holdout is at least the last 730 days of the data", expected="holdout start + 730 calendar days <= the index's last day")
def holdout_length(ctx: Context) -> None:
    f = _facts(ctx)
    days = (date.fromisoformat(f["last"]) - date.fromisoformat(f["hstart"])).days
    check(days >= 730, f"the holdout runs {days} days ({f['hstart']} to {f['last']})", "holdoutDays is 730; a later start shrinks the holdout")


# guide section 6 (the four labels are recorded as already opened, so their next opening needs a reason)
@case("S1-BT-008", area="backtest", angle="economist", severity="medium",
      title="The seeded holdout openings are recorded", expected="backtest/holdout.json lists at least one opening for each seeded label")
def seeded_openings(ctx: Context) -> None:
    doc = json.loads((REPO / "backtest" / "holdout.json").read_text(encoding="utf-8"))
    missing = [s for s in SEEDED if not doc.get("strategies", {}).get(s)]
    check(not missing, f"no recorded opening for {missing}", "a missing record lets a strategy run through 2026 open again without a reason")


# tests/backtest/test_holdout_refusals.py PR39-D17 ("no sessions between 2099-01-01 and")
@case("S1-BT-009", area="backtest", angle="support", severity="low", needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="--check with a start after the data is refused", expected="exit 1 'no sessions between 2099-01-01 and'")
def check_future_start(ctx: Context) -> None:
    _refused(_real(ctx, "--check", "--start", "2099-01-01"), "no sessions between 2099-01-01 and", "--check checks --start as a run would")


# backtest/files.py:89 ("<path>: no such file"); guide section 10
@case("S1-BT-010", area="backtest", angle="support", severity="low", needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="--check with a missing overlay names it", expected="exit 1 naming the missing file ('no such file')")
def check_missing_overlay(ctx: Context) -> None:
    res = _real(ctx, "--check", "--overlay", "backtest/config/campaign_no_such_overlay.json")
    _refused(res, "campaign_no_such_overlay.json: no such file", "name the file in one line")


# CLAUDE.md (a strategy's settings are checked against its declared params); guide section 9
@case("S1-BT-011", area="backtest", angle="support", severity="low", needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="--check with an undeclared setting names it", expected="exit 1 naming no_such_setting")
def check_unknown_setting(ctx: Context) -> None:
    _refused(_real(ctx, "--check", "--set", "params.no_such_setting=3"), "no_such_setting", "refuse the setting by name")


# run.py:235-237 (an end on or after the holdout start: 'the holdout is locked'); guide section 6
@case("S1-BT-012", area="backtest", angle="architect", severity="high", needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="--check refuses an end inside the holdout", expected="exit 1 'the holdout is locked' for --end = the holdout start")
def check_locked_end(ctx: Context) -> None:
    _refused(_real(ctx, "--check", "--end", _facts(ctx)["hstart"]), "the holdout is locked", "an end on or after the holdout start is refused")


# backtest/files.py:81-82 and config.apply_overlay ('outside the working directory and the repository')
@case("S1-BT-013", area="backtest", angle="security", severity="medium", needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="An overlay outside the repository is refused", expected="exit 1 'outside the working directory and the repository'")
def check_outside_overlay(ctx: Context) -> None:
    ov = ctx.scratch / "outside.json"
    ov.write_text('{"capital": {"inr": 100000}}', encoding="utf-8")
    _refused(_real(ctx, "--check", "--overlay", str(ov)), "outside the working directory and the repository",
             "an overlay must be in the repository or the working folder")


# strategy_sdk/loader.py:100-110 (STRATEGY_HOME inside OneDrive or the repository is refused); CLAUDE.md Strategy SDK section
@case("S1-BT-014", area="backtest", angle="security", severity="medium", needs=["MARKETDATA_HOME"],
      title="A STRATEGY_HOME inside the repository is refused", expected="exit 1, one line 'STRATEGY_HOME must be outside ...', no traceback")
def check_home_in_repo(ctx: Context) -> None:
    res = _bt(ctx, "--check", cwd=REPO, env=ctx.env(sandbox=False, STRATEGY_HOME=str(REPO / "examples")))
    _refused(res, "STRATEGY_HOME must be outside", "the strategy home stays outside the public repository and OneDrive")


# guide section 10 and CLAUDE.md exit table (no store: exit 3); test_holdout_refusals D12-1
@case("S1-BT-015", area="backtest", angle="chaos", severity="medium", needs=["STRATEGY_HOME"],
      title="--check without a market data store is exit 3", expected="exit 3 'no market data store at ...'")
def check_no_store(ctx: Context) -> None:
    res = _bt(ctx, "--check", cwd=REPO, env=ctx.env(sandbox=False, MARKETDATA_HOME=str(ctx.scratch)))
    _refused(res, "no market data store at", "a missing upstream input is exit 3 naming it", code=3)


# CLAUDE.md exit table (1: failed, the message says why) and CONVENTIONS section 4 (one console line, the traceback to the log)
@case("S1-BT-016", area="backtest", angle="chaos", severity="medium", needs=["STRATEGY_HOME"],
      title="--check on a corrupt store file fails in one line", expected="exit 1 or 3, at most two stderr lines, no traceback")
def check_corrupt_store(ctx: Context) -> None:
    (ctx.scratch / "marketdata.duckdb").write_bytes(b"this is not a database " * 64)
    res = _bt(ctx, "--check", cwd=REPO, env=ctx.env(sandbox=False, MARKETDATA_HOME=str(ctx.scratch)))
    check(res.code in (1, 3) and "Traceback" not in res.text and len(res.err.strip().splitlines()) <= 2,
          f"exit {res.code}, {len(res.err.splitlines())} stderr line(s): {_one_line(res)}", "say what is wrong with the store in one line")


def _calendar_check(ctx: Context) -> dict:
    return _api(ctx, """
import datetime as dt
from backtest import checks, data as bt
md = bt.open_market()
idx = list(bt.index_frame(md).Date)
cal = md.calendar()
r = checks.calendar_check(cal, idx)
have, runs, cur = set(idx), [], []
for d in cal.days(dt.date.fromisoformat(idx[0]), dt.date.fromisoformat(idx[-1])):
    if d.isoformat() not in have:
        cur.append(d.isoformat())
    elif cur:
        runs.append(cur)
        cur = []
if cur:
    runs.append(cur)
print(json.dumps({"notTrading": r["notTrading"], "noIndexRow": r["noIndexRow"], "years": r["yearsWithoutHolidays"],
                  "longRuns": [[x[0], x[-1], len(x)] for x in runs if len(x) > 5]}))
""", env=ctx.env(sandbox=False))


# backtest/engine/clock.py:168 and data.BENCHMARK_MAX_GAP (5): more than 5 trading days in a row without an index row stop a run
@case("S1-BT-017", area="backtest", angle="data", severity="high", needs=["MARKETDATA_HOME"],
      title="The NIFTY 50 index has no gap longer than 5 sessions",
      expected="no run of more than 5 consecutive NSE trading days without an index row (guide 2.3, checks.calendar_check noIndexRow)")
def index_gaps(ctx: Context) -> None:
    r = _calendar_check(ctx)
    check(not r["longRuns"], f"index gaps of more than 5 sessions: {r['longRuns'][:5]} ({len(r['noIndexRow'])} days missing in all)",
          "fill the index through marketdata: every run that reaches the gap stops")


# backtest/checks.py:36 (notTrading: an index row on a day the calendar calls closed: a missing special session or a wrong holiday)
@case("S1-BT-018", area="backtest", angle="market", severity="medium", needs=["MARKETDATA_HOME"],
      title="No index row on a day the NSE calendar calls closed", expected="calendar_check notTrading is empty")
def index_on_closed_day(ctx: Context) -> None:
    r = _calendar_check(ctx)
    check(not r["notTrading"], f"{len(r['notTrading'])} index row(s) on closed days: {r['notTrading'][:10]}",
          "fix the stored calendar (a special session such as Muhurat, or a wrong holiday)")


# backtest/checks.py:38 (yearsWithoutHolidays: 'the app refuses to run for such a year')
@case("S1-BT-019", area="backtest", angle="market", severity="medium", needs=["MARKETDATA_HOME"],
      title="Every year in the store has NSE holidays", expected="calendar_check yearsWithoutHolidays is empty")
def years_with_holidays(ctx: Context) -> None:
    r = _calendar_check(ctx)
    check(not r["years"], f"years without a holiday: {r['years']}", "store NSE's holiday list for those years")


def _tri_facts(ctx: Context) -> dict | None:
    return _api(ctx, """
import numpy as np
from backtest import data as bt
md = bt.open_market()
idx = bt.index_frame(md)
tri = bt.load_tri(md, None)
if tri is None:
    print(json.dumps(None))
else:
    both = idx[["Date", "Close"]].merge(tri.rename(columns={"Close": "Tri"}), on="Date")
    ratio = (both.Tri / both.Close).to_numpy(float)
    step = ratio[1:] / ratio[:-1] - 1
    years = (np.datetime64(both.Date.iloc[-1]) - np.datetime64(both.Date.iloc[0])).astype(int) / 365.25
    worst = int(np.argmin(step)) if len(step) else 0
    print(json.dumps({"triLast": tri.Date.iloc[-1], "indexLast": idx.Date.iloc[-1], "after": int((idx.Date > tri.Date.iloc[-1]).sum()),
                      "worstStep": float(step.min()) if len(step) else 0.0, "worstDay": both.Date.iloc[worst + 1] if len(step) else None,
                      "growth": float((ratio[-1] / ratio[0]) ** (1 / years) - 1) if years > 0 else None, "rows": len(both)}))
""", env=ctx.env(sandbox=False))


# guide 2.4 (the daily update fetches the TRI; run.py tri_gap refuses a TRI more than 5 sessions short of a run's end)
@case("S1-BT-020", area="backtest", angle="data", severity="medium", needs=["MARKETDATA_HOME"],
      title="The stored TRI is as fresh as the index", expected="at most 5 index sessions after the TRI's last row")
def tri_fresh(ctx: Context) -> None:
    t = _tri_facts(ctx)
    if t is None:
        raise Defect("no Nifty 50 TRI is stored", "python -m marketdata import-tri FILE (guide 2.4)", "high")
    check(t["after"] <= 5, f"the TRI ends {t['triLast']}, {t['after']} index sessions before the index's last day {t['indexLast']}",
          "the daily update should keep the TRI current (guide 2.4)")


# doc/backtest/architecture.md glossary (TRI: the Nifty 50 with dividends reinvested): TRI/price only grows, by about the dividend yield
@case("S1-BT-021", area="backtest", angle="economist", severity="medium", needs=["MARKETDATA_HOME"],
      title="TRI over price grows by about the dividend yield and never jumps down",
      expected="TRI/price never falls more than 1% in a day; it grows 0.3% to 3% a year (Nifty's dividend yield)")
def tri_vs_price(ctx: Context) -> None:
    t = _tri_facts(ctx)
    if t is None:
        raise Skip("no TRI stored (S1-BT-020 reports it)")
    check(t["worstStep"] > -0.01, f"TRI/price fell {-t['worstStep']:.2%} on {t['worstDay']}", "the TRI and the index are misaligned there")
    check(t["growth"] is not None and 0.003 <= t["growth"] <= 0.03, f"TRI/price grows {t['growth']:.2%} a year over {t['rows']} sessions",
          "the TRI should beat the price index by the dividend yield (about 1-1.5% a year)")


def _membership(cut: bool = False) -> str:
    """Code that builds the run's point-in-time membership as backtest.data.load_pit does (and, with cut, as of the day before the
    holdout start), on the real store."""
    return f"""
import os
os.chdir({str(REPO)!r})
from backtest import run, data as bt
from backtest.engine.holdout import holdout_of
cfg = run.load_config()
md = bt.open_market()
idx = bt.index_frame(md)
hs, _ = holdout_of(cfg).peek_start(idx.Date.iloc[-1])
rules = bt.pit_rules(cfg)
m = md.membership(rules)
mc = md.as_of(bt.day_before(hs)).membership(rules) if {cut} else None
"""


# backtest/engine/report.py PIT_LABEL and doc/backtest/adr/0012 ('dead names included'): the survivorship case
@case("S1-BT-022", area="backtest", angle="economist", severity="high", needs=["MARKETDATA_HOME"],
      title="The point-in-time universe holds names that later stopped trading",
      expected="some members' last bar is more than 60 days before the store's last day (dead names included: no survivorship bias)")
def pit_dead_names(ctx: Context) -> None:
    r = _api(ctx, _membership() + """
import datetime as dt
inst = md.instruments()
last = dict(zip(inst.symbol, inst.last_bar.astype(str)))
syms = set(m.table.symbol)
end = dt.date.fromisoformat(idx.Date.iloc[-1])
gone = [s for s in syms if s in last and last[s][:4].isdigit() and (end - dt.date.fromisoformat(last[s][:10])).days > 60]
print(json.dumps({"members": len(syms), "gone": len(gone), "unknown": len([s for s in syms if s not in last])}))
""", env=ctx.env(sandbox=False))
    check(r["gone"] > 0, f"{r['members']} members, none stopped trading ({r['unknown']} not in the instrument list)",
          "a membership of today's survivors flatters every momentum strategy (ADR 0012)")


# report.py PIT_LABEL (liquidity-rank buckets as they were on each date)
@case("S1-BT-023", area="backtest", angle="economist", severity="medium", needs=["MARKETDATA_HOME"],
      title="The point-in-time membership changes over the years",
      expected="the members at the first year end and the day before the holdout overlap by less than 90%")
def pit_changes(ctx: Context) -> None:
    r = _api(ctx, _membership() + """
days = list(m.days)
early = next((d for d in days if d >= days[0][:4] + "-12-31"), days[0])
late = [d for d in days if d < hs][-1]
a, b = set().union(*m.at(early).values()), set().union(*m.at(late).values())
print(json.dumps({"early": early, "late": late, "jaccard": len(a & b) / max(1, len(a | b))}))
""", env=ctx.env(sandbox=False))
    check(r["jaccard"] < 0.9, f"membership on {r['early']} and on {r['late']} overlap {r['jaccard']:.0%}",
          "a membership that never changes is today's names under another label")


# doc/backtest/architecture.md section 1 quality goal 1 ('no look-ahead'); backtest/data.py:16-18 and guide 2.1 call scopeTop's use of
# later month ends a kept look-ahead and an open question for Deba (review R-BT-005): this case measures it on the real store
@case("S1-BT-024", area="backtest", angle="economist", severity="medium", needs=["MARKETDATA_HOME"],
      title="In-sample membership does not depend on data after the holdout start (scopeTop look-ahead)",
      expected="membership rows before the holdout start are the same computed on the whole store and on the store as of the day before it")
def pit_scope_lookahead(ctx: Context) -> None:
    r = _api(ctx, _membership(cut=True) + """
key = lambda t: set(map(tuple, t[t.date < hs][["date", "bucket", "symbol"]].astype(str).to_numpy().tolist()))
a, b = key(m.table), key(mc.table)
diff = sorted(a ^ b)
print(json.dumps({"rows": len(a), "differ": len(diff), "first": diff[0][0] if diff else None}))
""", env=ctx.env(sandbox=False))
    check(r["differ"] == 0, f"check (a look-ahead data.py:16-18 keeps for parity, open for Deba): {r['differ']} of {r['rows']} in-sample "
          f"membership rows change when the store is cut at the holdout start (first on {r['first']})",
          "rank the scope on month ends up to the day only (data.py's open question for Deba)")


# CLAUDE.md Backtest section ('imports nothing of app/')
@case("S1-BT-025", area="backtest", angle="architect", severity="medium",
      title="backtest/ imports nothing from app/", expected="no backtest module imports app")
def no_app_import(ctx: Context) -> None:
    bad = _bad_imports(REPO / "backtest", lambda m: m == "app" or m.startswith("app."))
    check(not bad, f"imports of app: {bad}", "ask the layer's api.py")


# CLAUDE.md Strategy SDK section ('callers use strategy_sdk.api')
@case("S1-BT-026", area="backtest", angle="architect", severity="low",
      title="backtest/ reaches the Strategy SDK through strategy_sdk.api only", expected="no backtest module imports strategy_sdk.core or other SDK internals")
def sdk_api_only(ctx: Context) -> None:
    bad = _bad_imports(REPO / "backtest", lambda m: m.startswith("strategy_sdk.") and m != "strategy_sdk.api")
    check(not bad, f"SDK internals imported: {bad}", "export StrategyCheckFailed and LookaheadRefused from strategy_sdk.api")


# doc/backtest/architecture.md section 3 (risk.core only: risk.adapters read the live record and store)
@case("S1-BT-027", area="backtest", angle="architect", severity="medium",
      title="backtest/ uses risk.core only", expected="no backtest module imports risk outside risk.core")
def risk_core_only(ctx: Context) -> None:
    bad = _bad_imports(REPO / "backtest", lambda m: (m == "risk" or m.startswith("risk.")) and not m.startswith("risk.core"))
    check(not bad, f"risk imports outside risk.core: {bad}", "a backtest never touches the live risk record")


# CLAUDE.md Layers ('the backtest and HPO [read market data] through backtest/data.py'; the calendar from marketdata/core/calendar.py)
@case("S1-BT-028", area="backtest", angle="architect", severity="low",
      title="Only backtest/data.py reads the market data API", expected="no other backtest module imports marketdata (marketdata.core.calendar aside)")
def market_through_data(ctx: Context) -> None:
    bad = _bad_imports(REPO / "backtest", lambda m: m.startswith("marketdata") and m != "marketdata.core.calendar", skip=("backtest/data.py",))
    check(not bad, f"market data read outside backtest/data.py: {bad}", "route the read through backtest/data.py")


# ================================================================================================================================
# Sandbox cases: runs on a copy of the repository and the sandbox's homes
# ================================================================================================================================

# guide section 3 (a progress line per 5% with an ETA, a summary line, the two files written); run.py:573, 583-594
@case("S1-BT-040", area="backtest", angle="support", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A short default run finishes and says what it wrote",
      expected="exit 0; progress lines with an eta; a 'run: momentum_rotation.regime_weekly' summary; 'run: wrote' .json and .html")
def run_a_output(ctx: Context) -> None:
    res, _ = _run_a(ctx)
    check(re.search(r"^\[run\]\s+\d+%\s+\d{4}-\d\d-\d\d\s+elapsed \d+:\d\d:\d\d\s+eta \d+:\d\d:\d\d\s*$", res.out, re.M),
          "no progress line '[run] NN%  <day>  elapsed h:mm:ss  eta h:mm:ss'", "guide section 3", "low")
    check(f"run: {LABEL} " in res.out, "no summary line naming the strategy", "run.py summary()", "low")
    check(_wrote(res, ".html"), "no 'run: wrote ...html' line", "run.py run_one")


# run.py:519-526 and guide section 3 (run_<label>_<start>_<end>_<config hash>.json and .html; --losses: _trades.csv and _losses.txt)
@case("S1-BT-041", area="backtest", angle="architect", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The run's four files are where the guide says",
      expected="backtest/data/runs/run_momentum_rotation.regime_weekly_<start>_<end>_<8 hex>.json, .html, _trades.csv, _losses.txt")
def run_a_files(ctx: Context) -> None:
    res, rep = _run_a(ctx)
    p, m = _wrote(res)[0], rep["manifest"]
    want = f"run_{LABEL}_{m['start']}_{m['end']}_{m['configHash'][:8]}.json"
    check(p.name == want and p.parent.name == "runs" and p.parent.parent.name == "data", f"wrote {p.name} in {p.parent}", f"expected {want}")
    stem = str(p).removesuffix(".json")
    missing = [s for s in (".html", "_trades.csv", "_losses.txt") if not Path(stem + s).exists()]
    check(not missing, f"missing {missing}", "--losses writes _trades.csv and _losses.txt next to the run file")


# guide section 6 (a locked run ends the day before the holdout start; nothing on or after it is read or simulated)
@case("S1-BT-042", area="backtest", angle="economist", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A locked run never reaches the holdout",
      expected="no NAV date or fill on or after the holdout start; holdout 'not opened'")
def run_a_locked(ctx: Context) -> None:
    _, rep = _run_a(ctx)
    hs = _facts(ctx)["hstart"]
    late = [d for d in rep["curves"]["dates"] if d >= hs] + [f["trade_date"] for f in rep["fills"] if f["trade_date"] >= hs]
    check(not late, f"{len(late)} date(s) on or after the holdout start {hs}, first {late[:1]}", "cut the data before it", "high")
    check(rep["holdout"] == "not opened" and rep["verdict"]["holdout"] == "not opened", f"holdout block {str(rep['holdout'])[:80]}",
          "a locked run opens nothing")


# doc/backtest/adr/0003 (next-open fills: a decision after a session's close fills at a later open); broker.py:110
@case("S1-BT-043", area="backtest", angle="economist", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="Nothing fills on the run's first session (next-open fills)", expected="the first fill is after the run's first session")
def run_a_next_open(ctx: Context) -> None:
    _, rep = _run_a(ctx)
    if not rep["fills"]:
        raise Skip("the short run made no fill")
    first = rep["curves"]["dates"][0]
    check(min(f["trade_date"] for f in rep["fills"]) > first, f"a fill on the first session {first}", "an order can't fill at the open of its decision day")


def _price_check(ctx: Context, rep_path: Path) -> dict:
    return _api(ctx, f"""
from portfolio.api import cost_model
from portfolio.core import charges as cm
from backtest import data as bt
rep = json.load(open({str(rep_path)!r}, encoding="utf-8"))
c = cost_model()
md = bt.open_market()
at = bt.day_before({_facts(ctx)['hstart']!r})
bad_price, bad_charge, n, frames = [], [], 0, {{}}
for f in rep["fills"]:
    if f["reason"] == "VANISH":
        continue
    n += 1
    t, day = f["ticker"], f["trade_date"]
    if t not in frames:
        frames[t] = md.frame_compat(t, adjusted_as_of=at).set_index("Date")
    fr = frames[t]
    if day not in fr.index:
        bad_price.append([t, day, "no bar"])
        continue
    bps = cm.slippage(c, f["bucket"], 1.0)
    px = float(fr.loc[day, "Open"]) * (1 + bps if f["side"] == "BUY" else 1 - bps)
    if abs(round(px, 4) - f["price"]) > 1e-4 + 1e-9 * px:
        bad_price.append([t, day, f["side"]])
    fee = cm.buy_charges(c, f["qty"] * px) if f["side"] == "BUY" else cm.sell_charges(c, f["qty"] * px)
    if not (f["charges"] > 0 and abs(fee - f["charges"]) <= 0.01):
        bad_charge.append([t, day, f["side"]])
print(json.dumps({{"n": n, "price": bad_price[:10], "nPrice": len(bad_price), "charge": bad_charge[:10], "nCharge": len(bad_charge)}}))
""")


# backtest/engine/execution.py:150-153 and portfolio/core/fills.py fill_action (the open plus the bucket's fixed slippage, price to 4 dp)
@case("S1-BT-044", area="backtest", angle="market", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="Every fill is at the session's open plus the bucket's slippage",
      expected="each non-write-off fill price = round(split-adjusted Open x (1 +/- slippageBpsPerSide), 4) on its trade date")
def run_a_fill_prices(ctx: Context) -> None:
    res, _ = _run_a(ctx)
    r = _price_check(ctx, _wrote(res)[0])
    check(r["nPrice"] == 0, f"{r['nPrice']} of {r['n']} fills off the open plus slippage: {r['price']}", "fill at the next open (ADR 3)")


# CLAUDE.md Costs (one cost model, portfolio/core/charges.py); architecture section 8 (charges at current Angel One rates)
@case("S1-BT-045", area="backtest", angle="economist", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="Every fill pays the portfolio's charges",
      expected="each non-write-off fill's charges > 0 and within 1 paisa of portfolio.core.charges for its notional")
def run_a_charges(ctx: Context) -> None:
    res, _ = _run_a(ctx)
    r = _price_check(ctx, _wrote(res)[0])
    check(r["nCharge"] == 0, f"{r['nCharge']} of {r['n']} fills with charges off the cost model: {r['charge']}", "every fill pays the one cost model")


# architecture section 8 (tax is subtracted from the curve at each FY end: the post-tax curve never exceeds the pre-tax one)
@case("S1-BT-046", area="backtest", angle="economist", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The post-tax NAV never exceeds the pre-tax NAV", expected="curves.navPostTax <= curves.navPreTax + 1 paisa on every session")
def run_a_post_tax(ctx: Context) -> None:
    _, rep = _run_a(ctx)
    c = rep["curves"]
    over = [d for d, pre, post in zip(c["dates"], c["navPreTax"], c["navPostTax"], strict=True)
            if pre is not None and post is not None and post > pre + 0.01]
    check(not over, f"post-tax above pre-tax on {len(over)} session(s), first {over[:3]}", "tax only subtracts (evaluator.api.post_tax_curve)")


# guide 2.4, run.py:332-338 and report.py TRI_BENCH_LABEL (with the TRI stored the benchmark is the TRI)
@case("S1-BT-047", area="backtest", angle="economist", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The run's benchmark is the Nifty 50 TRI",
      expected="benchmark 'tri', benchmarkName 'Nifty 50 TRI', the TRI label, and the price index as a second curve")
def run_a_tri(ctx: Context) -> None:
    _, rep = _run_a(ctx)
    check(rep["benchmark"] == "tri" and rep["benchmarkName"] == "Nifty 50 TRI", f"benchmark {rep['benchmark']!r} ({rep['benchmarkName']})",
          "import the TRI (guide 2.4): the price index understates the benchmark")
    check(any(x.startswith("benchmark: Nifty 50 TRI") for x in rep["labels"]) and rep["curves"]["priceIndex"],
          "no TRI label or no price-index curve", "report.py TRI_BENCH_LABEL", "low")


# run.py tri_gap and data.BENCHMARK_MAX_GAP (at most 5 sessions short): the benchmark curve covers the run's sessions
@case("S1-BT-048", area="backtest", angle="economist", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The benchmark curve covers the run's sessions", expected="at most 5 sessions of the benchmark curve are null")
def run_a_bench_curve(ctx: Context) -> None:
    _, rep = _run_a(ctx)
    gaps = [d for d, v in zip(rep["curves"]["dates"], rep["curves"]["benchmark"], strict=True) if v is None]
    check(len(gaps) <= 5, f"{len(gaps)} sessions without a benchmark value, first {gaps[:3]}", "the TRI must cover the span (run.py tri_gap)")


# guide 2.2 (no dividends: a label) and report.split_label (a locked run's prices are adjusted as of the day before the holdout start)
@case("S1-BT-049", area="backtest", angle="market", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="Dividends are stored and prices are adjusted as of the day before the holdout",
      expected="no 'No dividends in the market data store' label; the split label names the day before the holdout start")
def run_a_adjustment_labels(ctx: Context) -> None:
    _, rep = _run_a(ctx)
    check(not any(x.startswith("No dividends") for x in rep["labels"]), "the run says no dividends were credited",
          "store the dividends (marketdata corporate actions): without them the strategy loses its dividend income", "high")
    day = _day_before(_facts(ctx)["hstart"])
    check(any(f"split-adjusted as of {day}" in x for x in rep["labels"]), f"no label 'split-adjusted as of {day}'", "report.split_label")


def _accounting(text: str) -> dict | None:
    m = re.search(r"independent accounting check: (\{[^}]*\})", text)
    gap = re.search(r"'unexplained': (-?[\d.eE+-]+)", text)
    if not m:
        return None
    out = json.loads(m.group(1).replace("'", '"'))
    out["unexplained"] = float(gap.group(1)) if gap else None
    return out


# backtest/xcheck.py:4-5 ('a gap means the engine's own accounting is wrong'), tests/backtest/test_diagnose.py's limits, diagnose.reconcile
@case("S1-BT-050", area="backtest", angle="economist", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="Independent accounting agrees with the engine (short run)",
      expected="_losses.txt: maxNavGapInr < 1, maxChargeGapInr < 0.01, the lots' unexplained NAV change < 1 rupee")
def run_a_xcheck(ctx: Context) -> None:
    res, _ = _run_a(ctx)
    a = _accounting(_losses(_wrote(res)[0]))
    if a is None:
        raise Defect("_losses.txt has no 'independent accounting check' line", "run.py run_one writes it with --losses")
    check(a["maxNavGapInr"] < 1.0 and a["maxChargeGapInr"] < 0.01,
          f"NAV rebuilt from the fills differs by up to {a['maxNavGapInr']} rupees, charges by {a['maxChargeGapInr']}", "find the bookkeeping gap")
    check(a["unexplained"] is not None and abs(a["unexplained"]) < 1.0, f"the lots leave {a['unexplained']} rupees of NAV change unexplained",
          "diagnose.reconcile: fills, closes and dividends are the whole story")


# run.py:506-511 and guide section 7 (the manifest: commit, config and data hashes, strategy and version, engine, python, packages, span)
@case("S1-BT-051", area="backtest", angle="architect", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The manifest is complete",
      expected="configHash 16 hex, dataHash 64 hex, strategy label and class, version, engine 1, python, packages, gitCommit, wallSeconds > 0, span")
def run_a_manifest(ctx: Context) -> None:
    _, rep = _run_a(ctx)
    m = rep["manifest"]
    problems = [k for k, ok in {
        "configHash": bool(re.fullmatch(r"[0-9a-f]{16}", str(m.get("configHash")))),
        "dataHash": bool(re.fullmatch(r"[0-9a-f]{64}", str(m.get("dataHash")))),
        "strategy": m.get("strategy") == LABEL, "strategyClass": m.get("strategyClass") == "momentum_rotation",
        "strategyVersion": bool(m.get("strategyVersion")), "engineVersion": m.get("engineVersion") == "1", "python": bool(m.get("python")),
        "packages": set(m.get("packages", {})) >= {"numpy", "pandas", "pyarrow"}, "gitCommit": bool(m.get("gitCommit")),
        "wallSeconds": (m.get("wallSeconds") or 0) > 0, "span": (m.get("start"), m.get("end")) == (rep["window"]["start"], rep["window"]["end"]),
    }.items() if not ok]
    check(not problems, f"manifest fields missing or malformed: {problems}", "run.py build_result")


# backtest/config.py load_account (SHA-256 of the bytes, CRLF read as LF, no BOM); guide section 3 (in the manifest and config hash)
@case("S1-BT-052", area="backtest", angle="architect", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The manifest names the account file and its hash",
      expected="account.path = backtest.json's account; account.sha256 = its bytes' SHA-256 (LF, no BOM)")
def run_a_account_hash(ctx: Context) -> None:
    _, rep = _run_a(ctx)
    raw = (_shared_copy(ctx) / "backtest/config/accounts/default.json").read_bytes()
    want = hashlib.sha256(raw.removeprefix(b"\xef\xbb\xbf").replace(b"\r\n", b"\n")).hexdigest()
    a = rep["manifest"]["account"]
    check(a["path"] == "backtest/config/accounts/default.json" and a["sha256"] == want, f"account {a['path']}, sha {a['sha256'][:12]}",
          "record the account the run was reviewed against")


# report.py:9-10 and ADR 14 (no scripts and no web addresses on the page); CLAUDE.md (no secret is ever shown)
@case("S1-BT-053", area="backtest", angle="security", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The report files carry no secret, script or web address",
      expected="neither the JSON nor the HTML holds a secret value; the HTML has no <script, src=, href= or http(s)://")
def run_a_report_safe(ctx: Context) -> None:
    res, _ = _run_a(ctx)
    p = _wrote(res)[0]
    texts = {p.name: p.read_text(encoding="utf-8"), p.with_suffix(".html").name: p.with_suffix(".html").read_text(encoding="utf-8")}
    leaked = sorted({n for n, t in texts.items() for s in _secrets(ctx) if s in t})
    check(not leaked, f"a secret value is in {leaked}", "never write a secret")
    page = texts[p.with_suffix(".html").name].lower()
    found = [w for w in ("<script", " src=", " href=", "http://", "https://") if w in page]
    check(not found, f"the HTML holds {found}", "ADR 14: one self-contained page", "medium")


# run.py _labels (the holdout, universe, risk manager, surveillance and engine labels)
@case("S1-BT-054", area="backtest", angle="support", severity="low", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The report's labels say how the numbers were made",
      expected="'Holdout locked: simulated up to <the --end>, the day before the holdout start <day>', 'Point-in-time universe', "
               "'Risk manager: every order reviewed against backtest/config/accounts/default.json', 'Surveillance NOT modelled', "
               "'Engine 1: NSE calendar sessions'")
def run_a_labels(ctx: Context) -> None:
    _, rep = _run_a(ctx)
    text = "\n".join(rep["labels"])
    f = _facts(ctx)
    want = [f"Holdout locked: simulated up to {f['end']}, the day before the holdout start {f['hstart']}", "Point-in-time universe",
            "Risk manager: every order reviewed against backtest/config/accounts/default.json", "Surveillance NOT modelled",
            "Engine 1: NSE calendar sessions"]
    missing = [w for w in want if w not in text]
    check(not missing, f"labels missing: {missing}", "run.py _labels")


# backtest/engine/clock.py (the run's sessions are the NSE calendar's trading days from start to end; index gaps are carried)
@case("S1-BT-055", area="backtest", angle="market", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The run simulates exactly the NSE trading days", expected="the NAV dates equal the store calendar's trading days from the run's start to its end")
def run_a_sessions(ctx: Context) -> None:
    _, rep = _run_a(ctx)
    dates = rep["curves"]["dates"]
    cal = _api(ctx, f"""
import datetime as dt
from backtest import data as bt
cal = bt.open_market().calendar()
print(json.dumps([d.isoformat() for d in cal.days(dt.date.fromisoformat({dates[0]!r}), dt.date.fromisoformat({dates[-1]!r}))]))
""")
    extra, lost = sorted(set(dates) - set(cal)), sorted(set(cal) - set(dates))
    check(not extra and not lost, f"{len(extra)} session(s) on closed days {extra[:3]}, {len(lost)} trading day(s) skipped {lost[:3]}",
          "clock.sessions: every trading day, never a holiday")


# loop.py:270 and guide section 7 (BENCH_GAP: a trading day the index has no row for)
@case("S1-BT-056", area="backtest", angle="market", severity="low", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="BENCH_GAP names only trading days without an index row", expected="every BENCH_GAP date is a session missing from the stored index")
def run_a_bench_gap(ctx: Context) -> None:
    _, rep = _run_a(ctx)
    gaps = [k.split(":", 1)[1] for k in rep["warnings"]["counts"] if k.startswith("BENCH_GAP:")]
    if not gaps:
        return
    have = set(_api(ctx, "from backtest import data as bt\nprint(json.dumps(list(bt.index_frame(bt.open_market()).Date)))"))
    wrong = [d for d in gaps if d in have or d not in rep["curves"]["dates"]]
    check(not wrong, f"BENCH_GAP on {wrong[:5]}", "loop.py: only a carried index close is a gap")


def _replay(fills: list[dict]) -> tuple[list, list]:
    """(the fills after which a holding is below 0, the fills whose qty is not a whole number of 1 or more); a session's buys settle
    before its sells (portfolio.sim.SimLedger.close_session)."""
    held: dict[str, int] = {}
    short, bad_qty = [], []
    for f in sorted(fills, key=lambda f: (f["trade_date"], f["side"] != "BUY")):
        if not (isinstance(f["qty"], int) and f["qty"] >= 1):
            bad_qty.append([f["ticker"], f["trade_date"]])
        held[f["ticker"]] = held.get(f["ticker"], 0) + (f["qty"] if f["side"] == "BUY" else -f["qty"])
        if held[f["ticker"]] < 0:
            short.append([f["ticker"], f["trade_date"]])
    return short, bad_qty


# architecture section 2 (no shorting, delivery only) and orders.py (whole-share quantities)
@case("S1-BT-057", area="backtest", angle="market", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="No position ever goes short and every quantity is a whole share",
      expected="replaying the fills, no holding falls below 0; every fill's qty is a whole number of 1 or more")
def run_a_no_short(ctx: Context) -> None:
    _, rep = _run_a(ctx)
    short, bad = _replay(rep["fills"])
    check(not short and not bad, f"short: {short[:5]}; bad quantities: {bad[:5]}", "a sell is capped at what is held (fill_action)")


# broker.py:10-11 (a ticker and side fills at most once a session) and book.buys (a stock being sold is not bought: no intraday round trip)
@case("S1-BT-058", area="backtest", angle="market", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="No intraday round trip and one fill per ticker and side a session",
      expected="no ticker is bought and sold on the same session; no (ticker, side, day) fills twice")
def run_a_no_round_trip(ctx: Context) -> None:
    _, rep = _run_a(ctx)
    seen: dict[tuple, int] = {}
    for f in rep["fills"]:
        key = (f["ticker"], f["side"], f["trade_date"])
        seen[key] = seen.get(key, 0) + 1
    twice = [k for k, n in seen.items() if n > 1]
    both = sorted({(t, d) for t, s, d in seen if s == "BUY" and (t, "SELL", d) in seen})
    check(not twice and not both, f"filled twice: {twice[:3]}; bought and sold the same day: {both[:3]}", "delivery trades, one fill a side a session")


# doc/backtest/architecture.md section 1 (Reproducibility: same manifest, same result)
@case("S1-BT-061", area="backtest", angle="economist", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The same run twice gives the same result",
      expected="run A's command again: the same fills, curves, metrics, windows, tax, trades, dataHash and configHash")
def run_a_deterministic(ctx: Context) -> None:
    _, a = _run_a(ctx)
    f = _facts(ctx)
    res = _bt(ctx, "--start", f["start"], "--end", f["end"], cwd=_shared_copy(ctx))
    check(res.code == 0, f"the second run exited {res.code}: {_one_line(res)}", "guide section 3")
    b = _load(_wrote(res)[0])
    diff = [k for k in ("fills", "curves", "metrics", "windows", "tax", "trades") if a[k] != b[k]]
    diff += [k for k in ("dataHash", "configHash") if a["manifest"][k] != b["manifest"][k]]
    check(not diff, f"the two runs differ in {diff}", "find the source of the difference (set or dict order, the clock, a cache)")


# architecture section 1 (Reproducibility) and section 8 (the config hash covers the merged config); config.contain_paths makes
# paths.data absolute, so the hash may carry the folder the run is started from (review R-BT-003)
@case("S1-BT-062", area="backtest", angle="architect", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The same run from another folder gives the same result and config hash",
      expected="run A's command in a second copy of the repository: the same fills, curves, metrics, dataHash and configHash")
def run_a_other_folder(ctx: Context) -> None:
    _, a = _run_a(ctx)
    f = _facts(ctx)
    res = _bt(ctx, "--start", f["start"], "--end", f["end"], cwd=_own_copy(ctx))
    check(res.code == 0, f"exit {res.code}: {_one_line(res)}", "guide section 3")
    b = _load(_wrote(res)[0])
    diff = [k for k in ("fills", "curves", "metrics") if a[k] != b[k]] + [k for k in ("dataHash", "configHash") if a["manifest"][k] != b["manifest"][k]]
    check(not diff, f"the run from another folder differs in {diff}", "hash the config as written, not the folder it runs in")


# architecture section 3 (a run uses no network) and section 1 (reproducibility): a dead proxy and another time zone change nothing
@case("S1-BT-063", area="backtest", angle="chaos", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A dead proxy and another time zone change nothing",
      expected="run A's command with HTTPS_PROXY/HTTP_PROXY at a closed port and TZ=EST5EDT (New York): exit 0, the same fills and curves")
def run_a_hostile_env(ctx: Context) -> None:
    _, a = _run_a(ctx)
    f = _facts(ctx)
    env = ctx.env(HTTPS_PROXY="http://127.0.0.1:9", HTTP_PROXY="http://127.0.0.1:9", NO_PROXY=None, TZ="EST5EDT")  # a TZ Windows' C runtime reads too
    res = _bt(ctx, "--start", f["start"], "--end", f["end"], cwd=_own_copy(ctx), env=env)
    check(res.code == 0, f"exit {res.code}: {_one_line(res)}", "a run needs no network")
    b = _load(_wrote(res)[0])
    diff = [k for k in ("fills", "curves") if a[k] != b[k]]
    check(not diff, f"differs in {diff}", "a run must not depend on the clock's zone or the network")


def _popen(ctx: Context, cwd: Path, *args: str) -> subprocess.Popen:
    return subprocess.Popen([*ctx.python(_project()), "-m", BT, *args], cwd=cwd, env=ctx.env(), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace")


# backtest/files.py:1-4 (atomic writes; a target held by another program is retried, then refused as '<path> is open in another program')
@case("S1-BT-064", area="backtest", angle="chaos", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="Two identical runs at once leave a whole report",
      expected="both exit 0 (or one exits 1 saying the file 'is open in another program'); every report parses; no .tmp file is left")
def concurrent_runs(ctx: Context) -> None:
    f = _facts(ctx)
    copy = _own_copy(ctx)
    procs = [_popen(ctx, copy, "--start", f["start"], "--end", f["end"]) for _ in range(2)]
    outs = [p.communicate(timeout=1800) for p in procs]
    codes = [p.returncode for p in procs]
    ok = 0 in codes and all(c == 0 or (c == 1 and "is open in another program" in o[1]) for c, o in zip(codes, outs, strict=True))
    check(ok, f"exit codes {codes}: {[o[1].strip().splitlines()[-1:] for o in outs]}", "concurrent runs must not break each other")
    runs = copy / "backtest" / "data" / "runs"
    tmp = [p.name for p in runs.iterdir() if p.suffix == ".tmp"]
    check(not tmp, f"temp files left: {tmp}", "files.write_bytes_atomic removes its temp file")
    for p in runs.glob("run_*.json"):
        try:
            json.loads(p.read_text(encoding="utf-8"))
        except ValueError:
            raise Defect(f"{p.name} is not whole JSON", "the replace must be atomic", "high") from None


# backtest/files.py (atomic writes: a reader sees the old file or the new one) and CLAUDE.md exit table
@case("S1-BT-065", area="backtest", angle="chaos", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A run killed mid-way leaves no partial report and the next run works",
      expected="killed during the simulation: no run file or .tmp in backtest/data/runs; the same command then exits 0")
def killed_run(ctx: Context) -> None:
    f = _facts(ctx)
    copy = _own_copy(ctx)
    p = _popen(ctx, copy, "--start", f["start"], "--end", f["end"])
    deadline, seen = time.monotonic() + 900, False
    try:
        while time.monotonic() < deadline:
            line = p.stdout.readline()
            if not line:
                break
            if re.search(r"\]\s+\d+%", line):
                seen = True
                break
    finally:
        p.kill()
        p.communicate(timeout=120)
    time.sleep(2)  # on Windows a venv's python.exe is a launcher: the interpreter it started ends a moment after it
    if not seen:
        raise Skip("the run printed no progress line before it ended: nothing to kill mid-way")
    left = _runs_folder(copy)
    check(not left, f"left behind: {left}", "write the report only at the end, atomically")
    res = _bt(ctx, "--start", f["start"], "--end", f["end"], cwd=copy)
    check(res.code == 0, f"the run after the kill exited {res.code}: {_one_line(res)}", "a killed run must not block the next")


# backtest/files.py read_json ('<path>: invalid JSON ...', one line naming the file); architecture section 11 (the lock is the file)
@case("S1-BT-066", area="backtest", angle="chaos", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A truncated holdout.json is refused, not rewritten",
      expected="exit 1 naming holdout.json and 'invalid JSON'; the file is left byte-identical; no run file")
def holdout_truncated(ctx: Context) -> None:
    f = _facts(ctx)
    copy = _own_copy(ctx)
    hf = copy / "backtest" / "holdout.json"
    data = hf.read_bytes()
    cut = data[: max(1, len(data) // 2)]
    hf.write_bytes(cut)
    res = _bt(ctx, "--start", f["start"], "--end", f["end"], cwd=copy)
    _refused(res, "invalid JSON", "a damaged lock file must stop the run")
    check("holdout.json" in res.text, f"the message does not name the file: {_one_line(res)}", "name the file", "low")
    check(hf.read_bytes() == cut and not _runs_folder(copy), "the holdout file was rewritten or a run file written",
          "never overwrite a lock you could not read")


# backtest/files.py _parsed ('<path>: <key>: named twice in one object'); tests/backtest/engine/test_holdout.py
@case("S1-BT-067", area="backtest", angle="chaos", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A holdout.json naming 'start' twice is refused",
      expected="exit 1 'holdout.json: start: named twice in one object'; the file is unchanged")
def holdout_duplicate_key(ctx: Context) -> None:
    f = _facts(ctx)
    copy = _own_copy(ctx)
    hf = copy / "backtest" / "holdout.json"
    text = '{"start": "2000-01-03", "start": null, "strategies": {}}\n'
    hf.write_text(text, encoding="utf-8")
    res = _bt(ctx, "--start", f["start"], "--end", f["end"], cwd=copy)
    _refused(res, "start: named twice in one object", "refuse a key named twice, never read its last value")
    check(hf.read_text(encoding="utf-8") == text, "the holdout file was rewritten", "never overwrite a lock you could not read", "high")


# CLAUDE.md exit table (1: failed, the message says why) and CONVENTIONS section 4 (one console line, no traceback)
@case("S1-BT-068", area="backtest", angle="chaos", severity="low", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A runs folder that can't be made fails in one line", expected="backtest/data/runs is a file: exit 1, one line, no traceback")
def runs_folder_blocked(ctx: Context) -> None:
    f = _facts(ctx)
    copy = _own_copy(ctx)
    (copy / "backtest" / "data").mkdir(parents=True, exist_ok=True)
    (copy / "backtest" / "data" / "runs").write_text("not a folder", encoding="utf-8")
    res = _bt(ctx, "--start", f["mid"], "--end", f["end"], cwd=copy)
    check(res.code == 1 and "Traceback" not in res.text, f"exit {res.code}: {_one_line(res)}", "fail in one line naming the folder")


# run.py:235-237, guide section 6 and test_holdout_refusals D3-10 (a refused run pins and writes nothing)
@case("S1-BT-069", area="backtest", angle="support", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A run ending inside the holdout is refused and writes nothing",
      expected="--end <the data's last day>: exit 1 'the holdout is locked'; holdout.json byte-identical; no run file")
def run_locked_end(ctx: Context) -> None:
    f = _facts(ctx)
    copy = _own_copy(ctx)
    before = (copy / "backtest" / "holdout.json").read_bytes()
    res = _bt(ctx, "--start", f["start"], "--end", f["last"], cwd=copy)
    _refused(res, "the holdout is locked", "an end inside the holdout must be refused")
    check((copy / "backtest" / "holdout.json").read_bytes() == before and not _runs_folder(copy), "the refused run pinned or wrote something",
          "every refusal comes before anything is written (run.py)", "high")


# run.py:753-755 (--compare with --open-holdout is refused before anything is read); the holdout is never opened
@case("S1-BT-070", area="backtest", angle="support", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="--compare with --open-holdout is refused", expected="exit 1 '--compare with --open-holdout is refused'; holdout.json unchanged; no run file")
def compare_open_refused(ctx: Context) -> None:
    copy = _own_copy(ctx)
    before = (copy / "backtest" / "holdout.json").read_bytes()
    res = _bt(ctx, "--compare", "backtest/config/compare/pit_0.json", "--open-holdout", cwd=copy)
    _refused(res, "--compare with --open-holdout is refused", "a holdout is opened by one run at a time")
    check((copy / "backtest" / "holdout.json").read_bytes() == before and not _runs_folder(copy), "something was written", "refuse first")


# run.py:756-757 (--losses is for a single run)
@case("S1-BT-071", area="backtest", angle="support", severity="low", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="--compare with --losses is refused", expected="exit 1 '--losses is for a single run, not --compare'")
def compare_losses_refused(ctx: Context) -> None:
    res = _bt(ctx, "--compare", "backtest/config/compare/pit_0.json", "--losses", cwd=_own_copy(ctx))
    _refused(res, "--losses is for a single run, not --compare", "refuse the flag")


# run.py:716-720 and guide section 3 (--workers 1 to 8; a usage error is exit 1, argparse's 2 means busy here)
@case("S1-BT-072", area="backtest", angle="support", severity="low", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="--workers 9 is a usage error", expected="exit 1 with \"'9' is not a whole number from 1 to 8\"")
def workers_bound(ctx: Context) -> None:
    res = _bt(ctx, "--compare", "backtest/config/compare/pit_0.json", "--workers", "9", cwd=_own_copy(ctx))
    _refused(res, "'9' is not a whole number from 1 to 8", "exit 1 with the usage")


# run.py:623-624 and guide section 5 (cmd does not expand wildcards)
@case("S1-BT-073", area="backtest", angle="support", severity="low", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A --compare wildcard is refused", expected="exit 1 'cmd does not expand wildcards'")
def compare_wildcard(ctx: Context) -> None:
    _refused(_bt(ctx, "--compare", "backtest/config/ablate/*.json", cwd=_own_copy(ctx)), "cmd does not expand wildcards",
             "give the folder or list the files")


# run.py:233-234 (--reopen-holdout needs --open-holdout), refused in validate() before any price is read
@case("S1-BT-074", area="backtest", angle="support", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="--reopen-holdout alone is refused", expected="exit 1 '--reopen-holdout needs --open-holdout'; holdout.json unchanged")
def reopen_alone(ctx: Context) -> None:
    copy = _own_copy(ctx)
    before = (copy / "backtest" / "holdout.json").read_bytes()
    res = _bt(ctx, "--reopen-holdout", "campaign test", cwd=copy)
    _refused(res, "--reopen-holdout needs --open-holdout", "refuse the flag alone")
    check((copy / "backtest" / "holdout.json").read_bytes() == before, "holdout.json changed", "refuse first", "high")


# run.py:98-100 and guide section 6 (an overlay that changes where the holdout is, is refused naming the file and the key)
@case("S1-BT-075", area="backtest", angle="economist", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="An overlay can't move the holdout", expected="exit 1 naming the overlay and evaluation.holdoutDays")
def overlay_moves_holdout(ctx: Context) -> None:
    copy = _own_copy(ctx)
    (copy / "shorter_holdout.json").write_text('{"evaluation": {"holdoutDays": 30}}', encoding="utf-8")
    res = _bt(ctx, "--overlay", "shorter_holdout.json", cwd=copy)
    _refused(res, "shorter_holdout.json: evaluation.holdoutDays: an overlay can't move the holdout", "only backtest.json sets the holdout")


# backtest/config.py:259-263 (contain_paths: 'each paths.* entry ... required to stay inside the working directory'); the code contains
# backtest.json's own paths only (review R-BT-002)
@case("S1-BT-076", area="backtest", angle="security", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="An overlay can't send the outputs outside the working directory",
      expected="an overlay setting paths.data to a folder outside the repository is refused (exit 1) and nothing is written there")
def overlay_paths_outside(ctx: Context) -> None:
    f = _facts(ctx)
    copy = _own_copy(ctx)
    outside = ctx.scratch / "outside_data"
    (copy / "elsewhere.json").write_text(json.dumps({"paths": {"data": str(outside)}}), encoding="utf-8")
    res = _bt(ctx, "--overlay", "elsewhere.json", "--start", f["mid"], "--end", f["end"], cwd=copy)
    written = sorted(p.name for p in outside.rglob("*") if p.is_file()) if outside.exists() else []
    check(res.code == 1 and not written, f"exit {res.code}; written outside the working directory: {written[:4]}",
          "resolve and contain an overlay's paths as backtest.json's (config.contain_paths)")


# backtest/config.py:345-349 (account: 'outside the working directory and the repository')
@case("S1-BT-077", area="backtest", angle="security", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="An account file outside the repository is refused", expected="exit 1 'outside the working directory and the repository'")
def account_outside(ctx: Context) -> None:
    acct = ctx.scratch / "account.json"
    shutil.copy2(REPO / "backtest/config/accounts/default.json", acct)
    _refused(_bt(ctx, "--account", str(acct), cwd=_own_copy(ctx)), "outside the working directory and the repository",
             "an account file must be in the repository or the working folder")


# backtest/config.py load_account (a bad file is refused naming it and every faulty key, never read as defaults); test_risk_in_loop
@case("S1-BT-078", area="backtest", angle="support", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="An account file with a bad limit is refused naming the key", expected="exit 1 naming bad_account.json and heatCapPct")
def account_bad_key(ctx: Context) -> None:
    copy = _own_copy(ctx)
    doc = json.loads((copy / "backtest/config/accounts/default.json").read_text(encoding="utf-8"))
    doc["heatCapPct"] = "twelve"
    (copy / "bad_account.json").write_text(json.dumps(doc), encoding="utf-8")
    res = _bt(ctx, "--account", "bad_account.json", cwd=copy)
    _refused(res, "heatCapPct", "name the faulty key, never read defaults")
    check("bad_account.json" in res.text, f"the message does not name the file: {_one_line(res)}", "name the file", "low")


# backtest/config.py apply_overlay and guide section 9 ('<file>: <key>: unknown key'); D4-3
@case("S1-BT-079", area="backtest", angle="support", severity="low", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A misspelt overlay key is refused naming it", expected="exit 1 'typo.json: capitl: unknown key'")
def overlay_typo(ctx: Context) -> None:
    copy = _own_copy(ctx)
    (copy / "typo.json").write_text('{"capitl": {"inr": 5}}', encoding="utf-8")
    _refused(_bt(ctx, "--overlay", "typo.json", cwd=copy), "typo.json: capitl: unknown key", "refuse unknown keys by name")


# config.py apply_set ('--set: <key>: unknown key'); D4-2
@case("S1-BT-080", area="backtest", angle="support", severity="low", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="An unknown cost key in --set is refused", expected="exit 1 '--set: costs.noSuchCost: unknown key'")
def set_cost_typo(ctx: Context) -> None:
    _refused(_bt(ctx, "--set", "costs.noSuchCost=1", cwd=_own_copy(ctx)), "--set: costs.noSuchCost: unknown key", "refuse unknown keys by name")


# clock.py:174-176 ('not an ISO date'); D3-4
@case("S1-BT-081", area="backtest", angle="support", severity="low", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A start that is not an ISO date is refused", expected="exit 1 'not an ISO date'")
def start_not_iso(ctx: Context) -> None:
    _refused(_bt(ctx, "--start", "2022/05/01", cwd=_own_copy(ctx)), "not an ISO date", "refuse the date by name")


# run.py:183-191 ('the strategy is not ready until <day>'); guide section 10
@case("S1-BT-082", area="backtest", angle="support", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A start before the strategy is ready is refused", expected="--start <the index's first day>: exit 1 'the strategy is not ready until <day>'")
def start_before_ready(ctx: Context) -> None:
    _refused(_bt(ctx, "--start", _facts(ctx)["first"], cwd=_own_copy(ctx)), "the strategy is not ready until", "say the first ready day")


# strategy_sdk/loader.py:98-99 ('STRATEGY_HOME is not set'); tests/backtest/test_bench.py N13 (one line, no traceback)
@case("S1-BT-083", area="backtest", angle="chaos", severity="medium", writes=True, needs=["MARKETDATA_HOME"],
      title="A run without STRATEGY_HOME fails in one line", expected="exit 1, one line 'STRATEGY_HOME is not set', no traceback")
def no_strategy_home(ctx: Context) -> None:
    res = _bt(ctx, "--start", _facts(ctx)["start"], cwd=_own_copy(ctx), env=ctx.env(STRATEGY_HOME=None))
    _refused(res, "STRATEGY_HOME is not set", "name the variable in one line")


# CLAUDE.md Engine ('A strategy's code runs only in its own process: an allowlisted environment (no secret, no *_HOME)'): the backtest
# loads the same strategy code into its own process with the whole environment (review R-BT-004); a design question for Deba, so the
# case reports "check". The backtest itself needs MARKETDATA_HOME and STRATEGY_HOME, so the probe looks only for the other homes and the
# secrets the PC's own shell holds (the runner adds credentials.env's names to its cases' environment; a backtest run by hand has none)
@case("S1-BT-084", area="backtest", angle="security", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A strategy's code in a backtest sees no secret and no home it does not need",
      expected="a probe strategy (the sample, renamed) that fails when its import sees PORTFOLIO_HOME, RISK_HOME, ENGINE_HOME or an ANGEL_* "
               "or SMTP_* variable passes --check")
def strategy_isolation(ctx: Context) -> None:
    src = Path(ctx.env()["STRATEGY_HOME"]) / "momentum_rotation"
    if not (src / "strategy.py").exists():
        raise Skip("the sandbox STRATEGY_HOME has no momentum_rotation")
    home = ctx.scratch / "strategies"
    dst = home / "probe_env"
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__"))
    code = (dst / "strategy.py").read_text(encoding="utf-8").replace('name = "momentum_rotation"', 'name = "probe_env"')
    probe = ("\nimport os as _probe_os\n_seen = sorted(k for k in _probe_os.environ if k.upper() in ('PORTFOLIO_HOME', 'RISK_HOME', "
             "'ENGINE_HOME') or k.upper().startswith(('ANGEL_', 'SMTP_')))\n"
             "if _seen:\n    raise RuntimeError('PROBE: the strategy code sees ' + ', '.join(_seen))\n")
    (dst / "strategy.py").write_text(code + probe, encoding="utf-8")
    for s in (dst / "settings").glob("*.json"):
        s.write_text(s.read_text(encoding="utf-8").replace('"momentum_rotation"', '"probe_env"'), encoding="utf-8")
    added = {k: None for k in SECRET_VARS if k not in os.environ}  # only in credentials.env: the runner put them in
    res = _bt(ctx, "--check", "--strategy", "probe_env", "--settings", "regime_weekly", cwd=_own_copy(ctx),
              env=ctx.env(STRATEGY_HOME=str(home), **added))
    m = re.search(r"PROBE: the strategy code sees ([A-Za-z0-9_, ]+)", res.text)
    check(not m, f"check (review R-BT-004, a design question: CLAUDE.md states the rule for the Engine only): in a backtest the "
                 f"strategy's code sees {m.group(1) if m else ''}",
          "run the strategy as the live run does (its own process, an allowlisted environment), or record why a backtest may not")
    check(res.code == 0, f"the probe strategy's --check exited {res.code}: {_one_line(res)}", "the probe is the sample renamed")


# doc/backtest/architecture.md section 1 quality goal 4 (a full 2008-2026 point-in-time default run under 15 minutes; measured 3 min)
@case("S1-BT-085", area="backtest", angle="performance", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The full default run takes under 15 minutes",
      expected="backtest.run --losses (the first ready day to the day before the holdout) exits 0 in under 900 s")
def full_run_speed(ctx: Context) -> None:
    res, rep = _run_b(ctx)
    check(res.seconds < 900, f"the full run took {res.seconds:.0f} s (simulation {rep['manifest']['wallSeconds']:.0f} s)", "architecture: under 15 minutes")


# guide section 3 (default start: the strategy's first ready day; default end: the day before the holdout start); run.first_ready
@case("S1-BT-086", area="backtest", angle="economist", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The full run starts on the first ready day and ends the day before the holdout",
      expected="window.start = run.first_ready on the index cut before the holdout start; window.end = its last session before the holdout")
def full_run_span(ctx: Context) -> None:
    _, rep = _run_b(ctx)
    r = _api(ctx, f"""
import os
os.chdir({str(_shared_copy(ctx))!r})
from backtest import run, data as bt, config
cfg = run.load_config()
md = bt.open_market()
idx = bt.index_frame(md, {_facts(ctx)['hstart']!r})
s = run.build_strategy(config.setup(cfg))
print(json.dumps({{"ready": run.first_ready(idx, s, md.calendar(), cfg["capital"]["inr"]), "last": idx.Date.iloc[-1]}}))
""")
    w = rep["window"]
    check(w["start"] == r["ready"], f"starts {w['start']}, the strategy is ready on {r['ready']}", "guide section 3")
    check(r["last"] <= w["end"] <= _facts(ctx)["end"], f"ends {w['end']}; the index's last day before the holdout is {r['last']}", "guide section 6")


# the Evaluator's rolling windows (3 years stepped 1 year, guide section 7) and the verdict of a locked run
@case("S1-BT-087", area="backtest", angle="economist", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The full run is judged on its rolling windows",
      expected="at least (years - 3) windows, each with a benchmark CAGR; verdict windows 'passed' or 'failed'; holdout 'not opened'")
def full_run_windows(ctx: Context) -> None:
    _, rep = _run_b(ctx)
    years = (date.fromisoformat(rep["window"]["end"]) - date.fromisoformat(rep["window"]["start"])).days / 365.25
    ws, v = rep["windows"], rep["verdict"]
    check(len(ws) >= int(years) - 3, f"{len(ws)} windows over {years:.1f} years", "evaluator: 3-year windows stepped 1 year")
    check(all(w.get("benchCagr") is not None for w in ws), "a window without a benchmark CAGR", "every window is judged against the taxed TRI")
    check(v.get("windows") in ("passed", "failed") and v.get("holdout") == "not opened", f"verdict {v}", "guide section 7")


# report.py:216 (the stress windows of backtest.json's stress block)
@case("S1-BT-088", area="backtest", angle="economist", severity="low", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The full run reports every configured stress window", expected="report.stress names = backtest.json stress names")
def full_run_stress(ctx: Context) -> None:
    _, rep = _run_b(ctx)
    want = set(json.loads((REPO / "backtest/config/backtest.json").read_text(encoding="utf-8"))["stress"])
    check(set(rep["stress"]) == want, f"stress windows {sorted(rep['stress'])}", "report every stress span")


# architecture glossary (TRI: dividends reinvested): over 15 years the TRI ends above the price index from the same start
@case("S1-BT-089", area="backtest", angle="economist", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="Over the full run the TRI beats the price index", expected="the benchmark (TRI) curve's growth > the price-index curve's growth")
def full_run_tri_growth(ctx: Context) -> None:
    _, rep = _run_b(ctx)
    c = rep["curves"]
    tri = [v for v in c["benchmark"] if v is not None]
    px = [v for v in (c["priceIndex"] or []) if v is not None]
    if not tri or not px:
        raise Defect("the full run has no TRI or no price-index curve", "guide 2.4", "high")
    check(tri[-1] / tri[0] > px[-1] / px[0], f"TRI grew x{tri[-1] / tri[0]:.2f}, the price index x{px[-1] / px[0]:.2f}",
          "a TRI that grows less than the price index is not a TRI")


# xcheck.py:4-5 and diagnose.reconcile over the whole history (16 years of fills, dividends and write-offs)
@case("S1-BT-090", area="backtest", angle="economist", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="Independent accounting agrees with the engine (full run)",
      expected="_losses.txt: maxNavGapInr < 1, maxChargeGapInr < 0.01, the lots' unexplained NAV change < 1 rupee")
def full_run_xcheck(ctx: Context) -> None:
    res, _ = _run_b(ctx)
    a = _accounting(_losses(_wrote(res)[0]))
    if a is None:
        raise Defect("_losses.txt has no 'independent accounting check' line", "run.py run_one")
    check(a["maxNavGapInr"] < 1.0 and a["maxChargeGapInr"] < 0.01, f"NAV gap up to {a['maxNavGapInr']} rupees, charge gap {a['maxChargeGapInr']}",
          "find the bookkeeping gap")
    check(a["unexplained"] is not None and abs(a["unexplained"]) < 1.0, f"{a['unexplained']} rupees of NAV change unexplained", "diagnose.reconcile")


# Income Tax Act s.2(42A) (listed shares held more than 12 months are long term); portfolio/core/lots.py holding_is_long
@case("S1-BT-091", area="backtest", angle="economist", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="Long-term trades are exactly those held more than 12 months",
      expected="each trade's longTerm is true iff its exit is after its entry's first anniversary (29 Feb -> 28 Feb)")
def full_run_ltcg(ctx: Context) -> None:
    _, rep = _run_b(ctx)

    def anniversary(d: date) -> date:
        try:
            return d.replace(year=d.year + 1)
        except ValueError:
            return d.replace(year=d.year + 1, day=28)
    wrong = [[t["ticker"], t["entryDate"], t["exitDate"]] for t in rep["trades"]
             if t["longTerm"] != (date.fromisoformat(t["exitDate"]) > anniversary(date.fromisoformat(t["entryDate"])))]
    check(not wrong, f"{len(wrong)} trade(s) with the wrong holding period: {wrong[:3]}", "the 12-month rule decides the tax rate")


# the Evaluator's tax (FIFO, STCG and LTCG by financial year): a realised net gain is taxed
@case("S1-BT-092", area="backtest", angle="economist", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A year with a net short-term gain is taxed",
      expected="each financial year's taxInr >= 0; stcgTaxInr > 0 where netShortTermGainInr > 0; costs.taxInr = the sum of the years")
def full_run_tax(ctx: Context) -> None:
    _, rep = _run_b(ctx)
    years = list(rep["tax"].values())
    bad = [t["fy"] for t in years if t["taxInr"] < 0 or (t["netShortTermGainInr"] > 0 and t["stcgTaxInr"] <= 0)]
    check(not bad, f"financial years taxed wrongly: {bad}", "evaluator tax_by_year")
    check(abs(sum(t["taxInr"] for t in years) - rep["costs"]["taxInr"]) < 0.05, "costs.taxInr is not the sum of the years", "report.build", "low")


# guide 2.2 and architecture section 1 (cash dividends credited on the positions held at the previous close)
@case("S1-BT-093", area="backtest", angle="market", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="Fifteen years of holdings earn some dividends", expected="the full run's dividendsInr is above 0")
def full_run_dividends(ctx: Context) -> None:
    _, rep = _run_b(ctx)
    check(rep["dividendsInr"] > 0, "no dividend was credited in the whole run", "the store's dividends must reach the ledger (loop step 1)")


def _named(paths: list[Path], cases: tuple[str, ...]) -> dict[str, dict]:
    """Each compare report by its case (the file ends _<case>.json)."""
    out = {}
    for p in paths:
        hit = max((c for c in cases if p.stem.endswith("_" + c)), key=len, default=None)
        if hit:
            out[hit] = _load(p)
    return out


def _compare_std(ctx: Context) -> tuple[Result, dict[str, dict]]:
    f = _facts(ctx)
    res, paths = _shared_run(ctx, "compare_std", "--compare", "backtest/config/compare/pit_0.json", "backtest/config/compare/pit_100.json",
                             "backtest/config/compare/today.json", "--workers", "3", "--start", f["start"], "--end", f["end"])
    check(res.code == 0 and len(paths) == 3, f"the compare exited {res.code} and wrote {len(paths)} reports: {_one_line(res)}", "guide section 5", "high")
    return res, _named(paths, ("pit_0", "pit_100", "today"))


# guide section 5 (one report per case, named by it, and one table); run.py compare()
@case("S1-BT-094", area="backtest", angle="support", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="--compare writes one report per case and a table",
      expected="exit 0; reports ending _pit_0, _pit_100, _today; a table line for each; three different config hashes")
def compare_std(ctx: Context) -> None:
    res, reps = _compare_std(ctx)
    check(set(reps) == {"pit_0", "pit_100", "today"}, f"reports for {sorted(reps)}", "suffix each report with its case")
    check(all(re.search(rf"^{c}\s", res.out, re.M) for c in ("pit_0", "pit_100", "today")), "a case has no table line", "run.py compare()", "low")
    check(len({r["manifest"]["configHash"] for r in reps.values()}) == 3, "two cases share a config hash", "each case is another config")


# the compare overlays (pit_0 / pit_100: writeOffShare 0 / 1; today: today's names) and their labels (TODAY_LABEL, the write-off share)
@case("S1-BT-095", area="backtest", angle="economist", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The compare cases run what their overlays say and are labelled",
      expected="pit_100: writeOffShare 1 and 'stopped trading 100%'; today: universe.mode today and 'biased upward'; pit_0: the PIT label")
def compare_labels(ctx: Context) -> None:
    _, reps = _compare_std(ctx)
    by = {k: (r["config"]["backtest"], "\n".join(r["labels"])) for k, r in reps.items()}
    problems = []
    if not ("pit_100" in by and by["pit_100"][0]["ledger"]["writeOffShare"] == 1.0 and "stopped trading 100%" in by["pit_100"][1]):
        problems.append("pit_100")
    if not ("today" in by and by["today"][0]["universe"]["mode"] == "today" and "biased upward" in by["today"][1]):
        problems.append("today")
    if not ("pit_0" in by and by["pit_0"][0]["universe"]["mode"] == "pit" and "Point-in-time universe" in by["pit_0"][1]):
        problems.append("pit_0")
    check(not problems, f"cases not run or labelled as their overlay says: {problems}", "a report must name the bias its case carries")


def _ablate(ctx: Context) -> dict[str, dict]:
    f = _facts(ctx)
    res, paths = _shared_run(ctx, "ablate", "--compare", "backtest/config/ablate/shipped.json", "backtest/config/ablate/half_slippage.json",
                             "--workers", "2", "--start", f["start"], "--end", f["end"])
    check(res.code == 0 and len(paths) == 2, f"the ablation compare exited {res.code}: {_one_line(res)}", "guide section 5", "high")
    return _named(paths, ("shipped", "half_slippage"))


# backtest/config/ablate/half_slippage.json (each group's bps halved) over portfolio/config/costs.json's 10 / 25 / 50
@case("S1-BT-096", area="backtest", angle="economist", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The half-slippage ablation halves the slippage and buys cheaper",
      expected="its slippageBpsPerSide is half the shipped one; a buy both cases make on the same day is no dearer in it")
def ablate_half(ctx: Context) -> None:
    reps = _ablate(ctx)
    bps_s, bps_h = (reps[k]["config"]["costs"]["slippageBpsPerSide"] for k in ("shipped", "half_slippage"))
    check(all(abs(bps_h[b] - bps_s[b] / 2) < 1e-9 for b in bps_s), f"slippage {bps_h} against shipped {bps_s}", "the overlay halves each group")
    shipped = {(f["ticker"], f["trade_date"]): f["price"] for f in reps["shipped"]["fills"] if f["side"] == "BUY"}
    dearer = [k for f in reps["half_slippage"]["fills"] if f["side"] == "BUY" and (k := (f["ticker"], f["trade_date"])) in shipped
              and f["price"] > shipped[k] + 1e-9]
    check(not dearer, f"{len(dearer)} buy(s) dearer with half the slippage: {dearer[:3]}", "the cost overlay must reach the fills")


# backtest/config/ablate/shipped.json (only a _note: 'the shipped config, nothing changed'); config.py:372-373 (a _note is hashed)
@case("S1-BT-097", area="backtest", angle="architect", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The 'shipped' ablation is the plain run", expected="its fills and pre-tax curve equal run A's (only its config hash may differ)")
def ablate_shipped(ctx: Context) -> None:
    shipped, (_, a) = _ablate(ctx)["shipped"], _run_a(ctx)
    diff = (["fills"] if shipped["fills"] != a["fills"] else []) + (["navPreTax"] if shipped["curves"]["navPreTax"] != a["curves"]["navPreTax"] else [])
    check(not diff, f"the shipped ablation differs from the plain run in {diff}", "a baseline must be the baseline")


# guide section 5.1 (--account FILE: its SHA-256 is in the config hash so runs never share a name; the risk label names the file)
@case("S1-BT-098", area="backtest", angle="architect", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="--account reviews against that file and is in the hash",
      expected="with compare_drawdown/none.json: the manifest's account path and sha are its, another config hash, the label names it")
def account_flag(ctx: Context) -> None:
    f = _facts(ctx)
    path = "backtest/config/accounts/compare_drawdown/none.json"
    res, paths = _shared_run(ctx, "account_none", "--account", path, "--start", f["start"], "--end", f["end"])
    check(res.code == 0 and paths, f"exit {res.code}: {_one_line(res)}", "guide 5.1")
    rep, (_, a) = _load(paths[0]), _run_a(ctx)
    m = rep["manifest"]
    check(m["account"]["path"] == path and m["account"]["sha256"] != a["manifest"]["account"]["sha256"]
          and m["configHash"] != a["manifest"]["configHash"] and any(path in x for x in rep["labels"]),
          f"account {m['account']['path']}, same config hash as the default's: {m['configHash'] == a['manifest']['configHash']}",
          "record the account the run used")


# backtest/xcheck.py (a plain momentum yardstick and the price index on the same universe, with the run report's figures)
@case("S1-BT-099", area="backtest", angle="economist", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The momentum yardstick runs",
      expected="backtest.xcheck --start <2 years before the holdout>: exit 0; JSON rows for the price index and 4 specs with cagr, vol, sharpe, maxDrawdown")
def xcheck_runs(ctx: Context) -> None:
    res = _bt(ctx, "--start", _minus(_facts(ctx)["hstart"], 730), cwd=_shared_copy(ctx), timeout=1800, module="backtest.xcheck")
    check(res.code == 0, f"exit {res.code}: {_one_line(res)}", "xcheck.py main")
    try:
        rows = json.loads(res.out[res.out.index("{\n"):])
    except ValueError:
        raise Defect(f"no JSON table in the output: {res.out[-300:]!r}", "xcheck prints json.dumps(rows)") from None
    check("Nifty 50 (price)" in rows and len(rows) == 5 and all(set(r) == {"cagr", "vol", "sharpe", "maxDrawdown"} for r in rows.values()),
          f"rows {sorted(rows)}", "the yardstick and the index side by side")


# backtest/xcheck.py:238-242 (an end on or after the holdout start: 'the holdout is locked', refused before any data is read)
@case("S1-BT-100", area="backtest", angle="economist", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="xcheck refuses the holdout", expected="backtest.xcheck --end <holdout start>: exit 1 'the holdout is locked' naming the start")
def xcheck_locked(ctx: Context) -> None:
    hs = _facts(ctx)["hstart"]
    res = _bt(ctx, "--end", hs, cwd=_shared_copy(ctx), module="backtest.xcheck")
    check(res.code == 1 and "the holdout is locked" in res.err and hs in res.err, f"exit {res.code}: {_one_line(res)}", "never read the holdout")


# backtest/checks.py:118-129 ('checks: check ok (universe {...})')
@case("S1-BT-101", area="backtest", angle="support", severity="low", writes=True, needs=["MARKETDATA_HOME"],
      title="backtest.checks --check passes", expected="exit 0 'checks: check ok (universe {...})' naming the size groups")
def checks_check(ctx: Context) -> None:
    res = _bt(ctx, "--check", cwd=_shared_copy(ctx), module="backtest.checks")
    check(res.code == 0 and "checks: check ok (universe {" in res.out and "LargeCap" in res.out, f"exit {res.code}: {_one_line(res)}", "checks.check()")


# guide (top: exit 3, an input is missing) and section 2 ('backtest.checks --check   # is the store there'); checks.py:124-126 exits 0
@case("S1-BT-102", area="backtest", angle="support", severity="low", writes=True,
      title="backtest.checks --check without a store is exit 3", expected="exit 3 naming the missing store, as backtest.run --check")
def checks_check_no_store(ctx: Context) -> None:
    res = _bt(ctx, "--check", cwd=_shared_copy(ctx), env=ctx.env(MARKETDATA_HOME=str(ctx.scratch)), module="backtest.checks")
    check(res.code == 3, f"exit {res.code}: {_one_line(res)}", "a check that finds no store must not pass")


def _scan(ctx: Context) -> tuple[dict, list[dict]]:
    copy = _shared_copy(ctx)
    report, anomalies = copy / "backtest/data/data_report.json", copy / "backtest/data/anomalies.csv"
    if not (report.exists() and anomalies.exists()):
        res = _bt(ctx, "--scan", cwd=copy, timeout=2400, module="backtest.checks")
        check(res.code == 0, f"--scan exited {res.code}: {_one_line(res)}", "guide 2.3", "high")
    with anomalies.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    return _load(report), rows


# guide 2.3 (--scan writes backtest/data/data_report.json and anomalies.csv); checks.run_scan
@case("S1-BT-103", area="backtest", angle="support", severity="medium", writes=True, needs=["MARKETDATA_HOME"],
      title="The data scan writes its report",
      expected="backtest.checks --scan: exit 0; data_report.json with universe, withHistory, noHistory, calendar, anomalies, dataHash, dividendsLoaded")
def scan_report(ctx: Context) -> None:
    rep, _ = _scan(ctx)
    missing = [k for k in ("universe", "withHistory", "noHistory", "calendar", "anomalies", "dataHash", "dividendsLoaded") if k not in rep]
    check(not missing, f"data_report.json lacks {missing}", "checks.run_scan")


# checks.scan BAD_BAR (high below low, or open or close outside the range): impossible OHLC in the stored prices
@case("S1-BT-104", area="backtest", angle="data", severity="high", writes=True, needs=["MARKETDATA_HOME"],
      title="No impossible OHLC bar in the store", expected="the scan finds no BAD_BAR")
def scan_bad_bars(ctx: Context) -> None:
    _, rows = _scan(ctx)
    bad = [(r["Ticker"], r["Date"]) for r in rows if r["Kind"] == "BAD_BAR"]
    check(not bad, f"{len(bad)} impossible bar(s), e.g. {bad[:8]}", "marketdata must refuse or repair a bar with high < low or open/close outside it")


# marketdata ADR 0007 (a split only the prices show is checked before it is stored): the split-adjusted closes carry no split step
@case("S1-BT-105", area="backtest", angle="data", severity="high", writes=True, needs=["MARKETDATA_HOME"],
      title="No unadjusted split or bonus in the adjusted prices",
      expected="no one-day close-to-close move at a split or bonus ratio (-50% +/-2, -66.7% +/-1.7, -80% +/-1, +100% +/-5)")
def scan_split_steps(ctx: Context) -> None:
    real = {("UNITECH", "2008-10-24"),  # the 2008 crash: 61.60 to 31.00 on 43 million shares, no split
            ("BCG", "2025-07-14")}  # relisted after its suspension from 2024-12-30, reported in the news that week
    _, rows = _scan(ctx)
    bands = ((-0.52, -0.48), (-0.684, -0.65), (-0.81, -0.79), (0.95, 1.05))
    hits = [(r["Ticker"], r["Date"], round(float(r["Value"]), 3)) for r in rows
            if r["Kind"] == "BIG_MOVE" and (r["Ticker"], r["Date"]) not in real and any(lo <= float(r["Value"]) <= hi for lo, hi in bands)]
    check(not hits, f"check each against the news (a real crash or relisting can move that much): {len(hits)} move(s) at a split ratio, "
          f"e.g. {hits[:8]}", "store the missing split or bonus (marketdata add-action)")


# backtest/checks.py:56-60 (DIV_UNLISTED: an AdjClose step with no dividend that day); the store adjusts AdjClose from its own actions
@case("S1-BT-106", area="backtest", angle="data", severity="low", writes=True, needs=["MARKETDATA_HOME"],
      title="Dividend adjustments match the stored dividends (unsure: a demerger may step AdjClose too)",
      expected="dividendsLoaded true; no DIV_UNLISTED and no DIV_AMOUNT row")
def scan_dividends(ctx: Context) -> None:
    rep, rows = _scan(ctx)
    check(rep["dividendsLoaded"], "the scan loaded no dividends", "store the dividends (guide 2.2)", "high")
    odd = [(r["Kind"], r["Ticker"], r["Date"]) for r in rows if r["Kind"] in ("DIV_UNLISTED", "DIV_AMOUNT")]
    check(not odd, f"{len(odd)} adjustment step(s) that match no stored dividend, e.g. {odd[:6]}", "find where AdjClose and the dividends disagree")


# backtest/surv_proxy.py:168 and guide 2.5 (--snapshot writes each stored day's lists as surveillance_<day>.json)
@case("S1-BT-107", area="backtest", angle="market", severity="low", writes=True, needs=["MARKETDATA_HOME"],
      title="--snapshot writes each stored day's surveillance lists",
      expected="exit 0; each surveillance_<day>.json has asOf = <day> and the asm, gsm, t2t and bandPct lists")
def surv_snapshot(ctx: Context) -> None:
    copy = _own_copy(ctx)
    res = _bt(ctx, "--snapshot", cwd=copy, module="backtest.surv_proxy")
    check(res.code == 0, f"exit {res.code}: {_one_line(res)}", "surv_proxy.main")
    files = sorted((copy / "backtest/data/surveillance").glob("surveillance_*.json"))
    if not files:
        raise Skip("the store holds no surveillance lists yet")
    bad = [p.name for p in files if (doc := _load(p)).get("asOf") != p.stem.removeprefix("surveillance_")
           or not {"asm", "gsm", "t2t", "bandPct"} <= set(doc)]
    check(not bad, f"malformed snapshots: {bad[:5]}", "surv_proxy.snapshot")


# backtest/surv_proxy.py:319-321 (no usable snapshots: exit 3)
@case("S1-BT-108", area="backtest", angle="support", severity="low", writes=True, needs=["MARKETDATA_HOME"],
      title="--calibrate without snapshots is exit 3", expected="exit 3 'no usable snapshots'")
def surv_calibrate_empty(ctx: Context) -> None:
    res = _bt(ctx, "--calibrate", cwd=_own_copy(ctx), module="backtest.surv_proxy")
    check(res.code == 3 and "no usable snapshots" in res.err, f"exit {res.code}: {_one_line(res)}", "say to run --snapshot first")


# backtest/bench.py:14-15 (the digest: identical output leaves it unchanged; the world comes from a fixed seed)
@case("S1-BT-109", area="backtest", angle="performance", severity="low", writes=True, needs=["STRATEGY_HOME"],
      title="The offline speed bench is repeatable", expected="backtest.bench --tickers 60 --sessions 60 twice: exit 0 both, the same digest")
def bench_repeatable(ctx: Context) -> None:
    copy = _shared_copy(ctx)
    outs = [_bt(ctx, "--tickers", "60", "--sessions", "60", cwd=copy, module="backtest.bench") for _ in range(2)]
    digests = [re.search(r"digest ([0-9a-f]{16})", r.out) for r in outs]
    check(all(r.code == 0 for r in outs) and all(digests), f"exits {[r.code for r in outs]}: {_one_line(outs[0])}", "bench.main")
    check(digests[0].group(1) == digests[1].group(1), f"digests {digests[0].group(1)} and {digests[1].group(1)}", "the same world gives the same run")


# backtest/health.py (python -m backtest health: schema health/1; checks config and run check; exit 0 when ok)
@case("S1-BT-110", area="backtest", angle="support", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="python -m backtest health reports ok", expected="exit 0; JSON schema health/1, layer backtest, checks 'config' and 'run check' ok")
def health_ok(ctx: Context) -> None:
    res = _bt(ctx, "health", "--json", cwd=REPO, timeout=300, module="backtest")
    doc = res.json()
    checks = {c["name"]: c["status"] for c in doc.get("checks", [])}
    check(res.code == 0 and doc.get("schema") == "health/1" and doc.get("layer") == "backtest"
          and checks.get("config") == "ok" and checks.get("run check") == "ok", f"exit {res.code}: {checks}", "fix what the failing check names")


# backtest/health.py:323-333 (the dry run buys CCC and DDD, the two fastest risers; it writes only a temporary STRATEGY_HOME)
@case("S1-BT-111", area="backtest", angle="support", severity="low", writes=True, needs=["STRATEGY_HOME"],
      title="The health dry run trades the sample right", expected="--ci --dry-run: the 'sample run' check ok, 'bought CCC, DDD'")
def health_dry_run(ctx: Context) -> None:
    res = _bt(ctx, "health", "--json", "--ci", "--dry-run", cwd=REPO, timeout=300, module="backtest")
    run = next((c for c in res.json().get("checks", []) if c["name"] == "sample run"), {})
    check(run.get("status") == "ok" and "bought CCC, DDD" in run.get("detail", ""), f"exit {res.code}: {run}", "health._works")


# CONVENTIONS section 2 (--help exits 0; an unknown flag exits 1 with the usage and writes nothing)
@case("S1-BT-112", area="backtest", angle="support", severity="low", writes=True,
      title="The command line answers --help and refuses --bogus", expected="--help exit 0 'usage:'; --bogus exit 1 with the usage; nothing written")
def cli_contract(ctx: Context) -> None:
    copy = _own_copy(ctx)
    h, b = _bt(ctx, "--help", cwd=copy), _bt(ctx, "--bogus", cwd=copy)
    check(h.code == 0 and h.out.startswith("usage:") and b.code == 1 and "usage:" in b.err and not _runs_folder(copy),
          f"--help {h.code}, --bogus {b.code}: {_one_line(b)}", "the parser's contract (backtest/errors.py)")


# ================================================================================================================================
# The sample strategy (examples/momentum_rotation) on the real data
# ================================================================================================================================

# doc/backtest/architecture.md sections 4 and 10 (the look-ahead canary: data after day t multiplied, everything up to t unchanged)
@case("S1-EX-001", area="examples", angle="economist", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="Look-ahead canary on the real store: prices after day t x37 change nothing up to t",
      expected="a run to day t on a store copy whose bars after t are x37 has the same fills, trades and NAV as the run on the clean store")
def lookahead_canary(ctx: Context) -> None:
    f = _facts(ctx)
    clean, paths = _shared_run(ctx, "run_to_t", "--start", f["start"], "--end", f["mid"])
    check(clean.code == 0 and paths, f"the clean run exited {clean.code}: {_one_line(clean)}", "guide section 3")
    store = ctx.scratch / "marketdata"
    shutil.copytree(ctx.env()["MARKETDATA_HOME"], store,
                    ignore=shutil.ignore_patterns("logs", "backup", "*.lock", "*.tmp", "*.env", "*_before-switch.duckdb"))
    n = _api(ctx, f"""
import duckdb
from marketdata.storage import migrations
con = duckdb.connect({str(store / 'marketdata.duckdb')!r})
con.execute("BEGIN TRANSACTION")
n = con.execute("SELECT count(*) FROM bars WHERE date > CAST(? AS DATE)", [{f['mid']!r}]).fetchone()[0]
con.execute("UPDATE bars SET open = open * 37, high = high * 37, low = low * 37, close = close * 37, prev_close = prev_close * 37 "
            "WHERE date > CAST(? AS DATE)", [{f['mid']!r}])
migrations.bump_generation(con)
con.execute("COMMIT")
con.close()
print(json.dumps(n))
""")
    if not n:
        raise Skip(f"no bar after {f['mid']} to poison")
    hit = _bt(ctx, "--start", f["start"], "--end", f["mid"], cwd=_own_copy(ctx), env=ctx.env(MARKETDATA_HOME=str(store)))
    check(hit.code == 0, f"the poisoned run exited {hit.code}: {_one_line(hit)}", "the poison is after the run's end")
    a, b = _load(paths[0]), _load(_wrote(hit)[0])
    diff = [k for k in ("fills", "trades") if a[k] != b[k]] + (["navPreTax"] if a["curves"]["navPreTax"] != b["curves"]["navPreTax"] else [])
    first = next((x["trade_date"] for x, y in zip(a["fills"], b["fills"], strict=False) if x != y), None)
    check(not diff, f"data after {f['mid']} changed {diff} (first differing fill {first})", "a decision may read only data up to its day")


# tests/backtest/engine/test_golden.py LookAheadCanary ('ending early changes nothing either')
@case("S1-EX-002", area="examples", angle="economist", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="Ending a run early changes nothing before its end",
      expected="the run to day t has the same fills and NAV up to t as run A (to the day before the holdout)")
def end_early(ctx: Context) -> None:
    f = _facts(ctx)
    res, paths = _shared_run(ctx, "run_to_t", "--start", f["start"], "--end", f["mid"])
    check(res.code == 0 and paths, f"exit {res.code}: {_one_line(res)}", "guide section 3")
    t, (_, a) = _load(paths[0]), _run_a(ctx)
    n = len(t["curves"]["dates"])
    end = t["curves"]["dates"][-1]
    same = (t["fills"] == [x for x in a["fills"] if x["trade_date"] <= end] and t["curves"]["navPreTax"] == a["curves"]["navPreTax"][:n]
            and a["curves"]["dates"][:n] == t["curves"]["dates"])
    check(same, f"the two runs part before {end}", "a session's decision may not depend on how long the run goes on")


# examples/momentum_rotation/strategy.py schedule() (a rebalance is the week's last session) and fill.carryOverDays (7 calendar days)
@case("S1-EX-003", area="examples", angle="market", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="regime_weekly buys only after a week's last session",
      expected="every ENTRY buy of the full run fills within 7 calendar days after a week's last session")
def weekly_entries(ctx: Context) -> None:
    _, rep = _run_b(ctx)
    _, stray = _entries(rep, _week_ends(rep["curves"]["dates"]))
    check(not stray, f"{len(stray)} ENTRY fill(s) with no week's end in the 7 days before: {stray[:5]}", "rebalance day logic is the strategy's (Deba)")


def _monthly(ctx: Context) -> dict[str, dict]:
    f = _facts(ctx)
    res, paths = _shared_run(ctx, "monthly", "--overlay", "backtest/config/vol_adjusted_monthly.json", "--compare",
                             "backtest/config/vol_adjusted_monthly_no_small.json", "backtest/config/vol_adjusted_monthly_keep30.json",
                             "--workers", "2", "--start", _minus(f["hstart"], 400), "--end", f["end"])
    check(res.code == 0 and len(paths) == 2, f"the monthly compare exited {res.code}: {_one_line(res)}", "guide section 4", "high")
    return _named(paths, ("vol_adjusted_monthly_no_small", "vol_adjusted_monthly_keep30"))


# marketdata calendar.scheduled ('monthly': the last weekly rebalance date of its month); settings/vol_adjusted_monthly.json schedule monthly
@case("S1-EX-004", area="examples", angle="market", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="vol_adjusted_monthly buys only after a month's last week",
      expected="every ENTRY buy fills within 7 calendar days after the last week-end session of a month")
def monthly_entries(ctx: Context) -> None:
    stray = []
    for rep in _monthly(ctx).values():
        ends = _week_ends(rep["curves"]["dates"])
        month_ends = [d for i, d in enumerate(ends) if i + 1 == len(ends) or ends[i + 1][:7] != d[:7]]
        stray += _entries(rep, month_ends)[1]
    check(not stray, f"{len(stray)} ENTRY fill(s) outside a month-end rebalance: {sorted(stray)[:5]}", "the monthly schedule is the strategy's own")


# backtest/config/vol_adjusted_monthly_no_small.json (every *_smallcap_top_n 0, share_smallcap 0); test_runner's monthly designs test
@case("S1-EX-005", area="examples", angle="economist", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The no-small-caps design buys no small cap", expected="no BUY fill in the SmallCap group")
def monthly_no_small(ctx: Context) -> None:
    rep = _monthly(ctx)["vol_adjusted_monthly_no_small"]
    small = sorted({f["ticker"] for f in rep["fills"] if f["side"] == "BUY" and f["bucket"] == "SmallCap"})
    check(not small, f"bought small caps: {small[:5]}", "share_smallcap 0 must mean no small cap")


# guide section 4 (each variant overlay sets its own strategy.label: the run file's name and the holdout key)
@case("S1-EX-006", area="examples", angle="architect", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="Stacked monthly designs run under their own labels",
      expected="manifest.strategy ..._no_small / ..._keep30; keep30's keep_rank 30; both on the vol_adjusted_monthly settings file")
def monthly_labels(ctx: Context) -> None:
    reps = _monthly(ctx)
    got = {k: (r["manifest"]["strategy"], Path(r["config"]["strategy"]["settingsFile"]).stem, r["config"]["strategy"]["params"].get("keep_rank"))
           for k, r in reps.items()}
    ok = (set(got) == {"vol_adjusted_monthly_no_small", "vol_adjusted_monthly_keep30"}
          and all(v[0] == f"momentum_rotation.{k}" and v[1] == "vol_adjusted_monthly" for k, v in got.items())
          and got["vol_adjusted_monthly_keep30"][2] == 30)
    check(ok, f"labels, settings files and keep_rank: {got}", "each variant runs and is recorded under its own label")


def _entry_facts(ctx: Context, entries: list[list]) -> list[list]:
    """For each [ticker, decision day, fill day]: [ticker, day, in the PIT universe that day, a bar that day, median traded value of its
    last 20 rows in crore, last adjusted close / mean of the last 150], all on the data as the locked run read it (the traded value is
    close x volume, the raw one for a stock with a demerger: backtest.data._traded, as PitData.traded_value gives the strategy)."""
    return _api(ctx, f"""
import os, statistics
os.chdir({str(_shared_copy(ctx))!r})
from backtest import run, data as bt
cfg = run.load_config()
md = bt.open_market()
at = bt.day_before({_facts(ctx)['hstart']!r})
m = md.membership(bt.pit_rules(cfg))
entries = {json.dumps(entries)}
frames = {{t: md.frame_compat(t, adjusted_as_of=at) for t in sorted({{e[0] for e in entries}})}}
traded = bt._traded(md, frames, {_facts(ctx)['hstart']!r})
out = []
for t, day, fill in entries:
    rows = frames[t][frames[t].Date <= day]
    value = (traded[t][:len(rows)] if t in traded else (rows.Close * rows.Volume).to_numpy(float))[-20:]
    adj = rows.AdjClose.tail(150)
    out.append([t, day, any(t in s for s in m.at(day).values()), bool(len(rows)) and rows.Date.iloc[-1] == day,
                float(statistics.median(value)) / 1e7 if len(value) == 20 else None, float(adj.iloc[-1] / adj.mean()) if len(adj) == 150 else None])
print(json.dumps(out))
""")


def _run_a_entries(ctx: Context) -> list[list]:
    _, rep = _run_a(ctx)
    entries, _ = _entries(rep, _week_ends(rep["curves"]["dates"]))
    if not entries:
        raise Skip("the short run made no ENTRY buy")
    return _entry_facts(ctx, entries)


# strategy.universe() (each group's members on the day) and PitMarket.universe (the run's point-in-time groups): no survivorship
@case("S1-EX-007", area="examples", angle="economist", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="Every new position was in the point-in-time universe on its decision day",
      expected="each ENTRY buy's ticker is in a size group of the membership on the rebalance day it was decided")
def entries_members(ctx: Context) -> None:
    out = [(t, d) for t, d, member, *_ in _run_a_entries(ctx) if not member]
    check(not out, f"{len(out)} entry(ies) outside the day's universe: {out[:5]}", "pick only from the day's point-in-time groups")


# select.gates (a row on the day, and a median traded value of at least min_adv_cr, 10 crore, over liquidity_days, 20)
@case("S1-EX-008", area="examples", angle="market", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="Every new position traded on its decision day and was liquid",
      expected="each ENTRY ticker has a bar on its decision day and a median close x volume over its last 20 rows of at least 10 crore")
def entries_liquid(ctx: Context) -> None:
    bad = [(t, d, "no bar" if not row else f"{adv} crore") for t, d, _, row, adv, _ in _run_a_entries(ctx) if not row or adv is None or adv < 9.99]
    check(not bad, f"{len(bad)} entry(ies) without a bar or below 10 crore: {bad[:5]}", "settings min_adv_cr 10, liquidity_days 20, median")


# strategy.rank (a pick closes above its trend_ma-session average: 150 in every regime of regime_weekly)
@case("S1-EX-009", area="examples", angle="market", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="Every new position closed above its 150-session average",
      expected="each ENTRY ticker's adjusted close on its decision day is above the mean of its last 150 adjusted closes")
def entries_trend(ctx: Context) -> None:
    bad = [(t, d, None if tr is None else round(tr, 4)) for t, d, *_, tr in _run_a_entries(ctx) if tr is None or tr <= 1.0]
    check(not bad, f"{len(bad)} entry(ies) not above the trend: {bad[:5]}", "regime_weekly *_trend_ma 150")


# strategy.exits (a STOP starts a cooldown of cooldown_days, 10 sessions) and book.buys (no ENTRY of a cooled stock before release)
@case("S1-EX-010", area="examples", angle="market", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="No re-entry within 10 sessions of a stop", expected="after a STOP sell of a stock, its next ENTRY buy fills at least 10 sessions later")
def stop_cooldown(ctx: Context) -> None:
    _, rep = _run_b(ctx)
    pos = {d: i for i, d in enumerate(rep["curves"]["dates"])}
    stops: dict[str, list[int]] = {}
    for fl in rep["fills"]:
        if fl["side"] == "SELL" and fl["reason"] == "STOP":
            stops.setdefault(fl["ticker"], []).append(pos[fl["trade_date"]])
    early = []
    for fl in rep["fills"]:
        if fl["side"] == "BUY" and fl["reason"] == ENTRY:
            i = pos[fl["trade_date"]]
            prior = [s for s in stops.get(fl["ticker"], []) if s < i]
            if prior and i - prior[-1] < 10:
                early.append((fl["ticker"], fl["trade_date"], i - prior[-1]))
    check(not early, f"{len(early)} re-entry(ies) within 10 sessions of a stop: {early[:5]}", "cooldown_days 10")


# book.holdings and exits (a breach sells the whole holding as STOP; the STOP repeats until the stock is no longer held)
@case("S1-EX-011", area="examples", angle="market", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A stop sells the whole holding", expected="after each session with a STOP sell, that stock's holding replayed from the fills is 0")
def stop_sells_all(ctx: Context) -> None:
    _, rep = _run_b(ctx)
    held: dict[str, int] = {}
    by_day: dict[str, list[dict]] = {}
    for fl in rep["fills"]:
        by_day.setdefault(fl["trade_date"], []).append(fl)
    left = []
    for day in sorted(by_day):
        for fl in sorted(by_day[day], key=lambda x: x["side"] != "BUY"):
            held[fl["ticker"]] = held.get(fl["ticker"], 0) + (fl["qty"] if fl["side"] == "BUY" else -fl["qty"])
        left += [(fl["ticker"], day) for fl in by_day[day] if fl["side"] == "SELL" and fl["reason"] == "STOP" and held[fl["ticker"]] != 0]
    check(not left, f"{len(left)} stop(s) that left shares held: {left[:5]}", "a stop exits the whole position")


# book.deferral (the tax hold-back's gain is adj / avg - 1) against tests/examples/test_live_vs_backtest_port.py ('a scale that the
# sample's ratios do not see'): in a locked run a past day's AdjClose carries every later dividend, the average cost does not (R-EX-001)
@case("S1-EX-012", area="examples", angle="economist", severity="medium", writes=True, needs=["MARKETDATA_HOME"],
      title="The tax hold-back reads the same gain in a backtest as live",
      expected="for the store's five most frequent dividend payers, a locked run's AdjClose / Close three years before the cut is 1 within 0.5%")
def holdback_basis(ctx: Context) -> None:
    r = _api(ctx, f"""
import datetime as dt
from backtest import data as bt
md = bt.open_market()
at = bt.day_before({_facts(ctx)['hstart']!r})
acts = md.actions(None, end=at)
top = acts[acts.kind == "dividend"].symbol.value_counts().index[:5]
day = (dt.date.fromisoformat(at) - dt.timedelta(days=1095)).isoformat()
out = []
for s in top:
    fr = md.frame_compat(s, end=day, adjusted_as_of=at)
    if len(fr):
        out.append([s, fr.Date.iloc[-1], float(fr.AdjClose.iloc[-1] / fr.Close.iloc[-1])])
print(json.dumps(out))
""")
    if not r:
        raise Skip("no dividend payer in the store")
    off = [(s, d, f"{1 - x:.1%}") for s, d, x in r if abs(1 - x) > 0.005]
    check(not off, f"a locked run reads the hold-back's gain low by: {off}", "compare like with like in book.deferral (close / avg)")


# CLAUDE.md (no strategy imports risk; a strategy reads market data only through its context; the sample is not part of the SDK)
@case("S1-EX-013", area="examples", angle="architect", severity="medium",
      title="The sample imports no layer",
      expected="no module under examples/ imports app, backtest, hpo, risk, portfolio, marketdata, evaluator, news or health")
def sample_imports(ctx: Context) -> None:
    bad = _bad_imports(REPO / "examples", lambda m: m.split(".")[0] in LAYERS)
    check(not bad, f"layer imports: {bad}", "a strategy talks only to its context")


# CLAUDE.md ('no account limit in a strategy or its values file': the account's limits are the risk manager's, in account.json)
@case("S1-EX-014", area="examples", angle="architect", severity="medium",
      title="The sample's settings hold no account limit",
      expected="neither settings file has a key naming an account limit (heat cap, name cap, minimum order, max invested, cash buffer, "
               "drawdown, max order, capital cap)")
def settings_no_account_limits(ctx: Context) -> None:
    words = ("heatcap", "namecap", "minorder", "maxinvested", "cashbuffer", "drawdown", "maxorder", "capitalcap")
    bad = []
    for p in sorted((REPO / "examples/momentum_rotation/settings").glob("*.json")):
        params = json.loads(p.read_text(encoding="utf-8")).get("params", {})
        bad += [f"{p.name}:{k}" for k in params if any(w in k.lower().replace("_", "") for w in words)]
    check(not bad, f"account limits in settings: {bad}", "move them to account.json")


# CLAUDE.md Strategy SDK commands (`strategy_sdk check NAME --settings FILE`: the file is checked against the declared params)
@case("S1-EX-015", area="examples", angle="support", severity="high", needs=["STRATEGY_HOME"],
      title="The PC's strategy accepts both sample settings files",
      expected="strategy_sdk check momentum_rotation --settings <each examples settings file>: exit 0 'the ten sections are filled in'")
def sdk_check_settings(ctx: Context) -> None:
    bad = []
    for p in sorted((REPO / "examples/momentum_rotation/settings").glob("*.json")):
        res = ctx.run("strategy_sdk", "check", "momentum_rotation", "--settings", str(p), env=ctx.env(sandbox=False))
        if res.code != 0 or "the ten sections are filled in" not in res.out:
            bad.append(f"{p.name}: exit {res.code}: {_one_line(res)}")
    check(not bad, "; ".join(bad), "the repository's settings must load on the PC's strategy")


# CLAUDE.md Layers ('The sample, examples/momentum_rotation ... is the worked example'); it runs live and in the backtest from STRATEGY_HOME
@case("S1-EX-016", area="examples", angle="support", severity="low", needs=["STRATEGY_HOME"],
      title="The PC's momentum_rotation is the reviewed sample",
      expected="every .py and settings file of examples/momentum_rotation equals STRATEGY_HOME's copy (line ends aside)")
def strategy_matches_sample(ctx: Context) -> None:
    home = ctx.real("STRATEGY_HOME") / "momentum_rotation"
    if not home.is_dir():
        raise Skip("STRATEGY_HOME has no momentum_rotation")
    src = REPO / "examples/momentum_rotation"
    differ = [str(p.relative_to(src)).replace("\\", "/") for p in sorted([*src.glob("*.py"), *src.glob("settings/*.json")])
              if not (o := home / p.relative_to(src)).exists() or o.read_bytes().replace(b"\r\n", b"\n") != p.read_bytes().replace(b"\r\n", b"\n")]
    check(not differ, f"check: the PC's copy differs in {differ}", "the campaign reviewed examples/: copy it over, or review the PC's copy too")


# strategy.py:116-118 ('the group shares add up to <x>, not 1')
@case("S1-EX-017", area="examples", angle="support", severity="medium", needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="Group shares that don't add up to 1 are refused", expected="--check --set params.share_largecap=0.9: exit 1 'add up to'")
def shares_sum(ctx: Context) -> None:
    _refused(_real(ctx, "--check", "--set", "params.share_largecap=0.9"), "add up to", "the shares must make 100%")


# strategy.py:119-122 ('stop_<group>_low <lo> is above stop_<group>_high <hi>')
@case("S1-EX-018", area="examples", angle="support", severity="low", needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A stop band upside down is refused", expected="--check --set params.stop_largecap_low=0.5: exit 1 'is above stop_largecap_high'")
def stop_band(ctx: Context) -> None:
    _refused(_real(ctx, "--check", "--set", "params.stop_largecap_low=0.5"), "is above stop_largecap_high", "refuse a band with low above high")


# strategy.py PARAMS (risk_per_position in 0.0025 to 1.0): a value out of range is refused naming the setting
@case("S1-EX-019", area="examples", angle="support", severity="medium", needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A setting out of its range is refused", expected="--check --set params.risk_per_position=2.0: exit 1 naming risk_per_position")
def param_range(ctx: Context) -> None:
    _refused(_real(ctx, "--check", "--set", "params.risk_per_position=2.0"), "risk_per_position", "refuse a value outside the declared range")


# strategy.py PARAMS (schedule: weekly or monthly)
@case("S1-EX-020", area="examples", angle="support", severity="low", needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A schedule that is not a choice is refused", expected="--check --set params.schedule=daily: exit 1 naming schedule")
def param_choice(ctx: Context) -> None:
    _refused(_real(ctx, "--check", "--set", "params.schedule=daily"), "schedule", "refuse a value that is not one of the choices")


# guide section 10 (a settings file that can't be read is refused naming it) and CONVENTIONS section 5 (errors name the file)
@case("S1-EX-021", area="examples", angle="chaos", severity="medium", needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A broken settings file is refused naming it", expected="--check --settings <a truncated copy>.json: exit 1 naming the file, no traceback")
def settings_broken(ctx: Context) -> None:
    text = (REPO / "examples/momentum_rotation/settings/regime_weekly.json").read_text(encoding="utf-8")
    p = ctx.scratch / "broken_settings.json"
    p.write_text(text[: len(text) // 2], encoding="utf-8")
    _refused(_real(ctx, "--check", "--settings", str(p)), "broken_settings", "name the file that could not be read")


# CLAUDE.md (a strategy's settings file is checked against its declared params)
@case("S1-EX-022", area="examples", angle="support", severity="medium", needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="A settings file with an undeclared key is refused naming it",
      expected="--check --settings <a copy with bogus_setting>: exit 1 naming bogus_setting")
def settings_extra_key(ctx: Context) -> None:
    doc = json.loads((REPO / "examples/momentum_rotation/settings/regime_weekly.json").read_text(encoding="utf-8"))
    doc["params"]["bogus_setting"] = 1
    p = ctx.scratch / "extra_settings.json"
    p.write_text(json.dumps(doc), encoding="utf-8")
    _refused(_real(ctx, "--check", "--settings", str(p)), "bogus_setting", "refuse an undeclared setting by name")


def _entries_vs_base(ctx: Context, rep: dict) -> tuple[dict, list[tuple[dict, float]]]:
    """(the account file the run was reviewed against, [each ENTRY buy after the first session, the risk manager's base the session
    before its fill: min(NAV, capitalCapInr), risk/core/manager.py])."""
    acct = _load(_shared_copy(ctx) / rep["manifest"]["account"]["path"])
    cap = acct.get("capitalCapInr") or float("inf")
    dates = rep["curves"]["dates"]
    nav = dict(zip(dates, rep["curves"]["navPreTax"], strict=True))
    pos = {d: i for i, d in enumerate(dates)}
    return acct, [(fl, min(nav[dates[pos[fl["trade_date"]] - 1]], cap)) for fl in rep["fills"]
                  if fl["side"] == "BUY" and fl["reason"] == ENTRY and pos.get(fl["trade_date"], 0) > 0 and nav[dates[pos[fl["trade_date"]] - 1]]]


# backtest/config/accounts/default.json minOrder (a new position: the lower of newInr, 25,000, and newPctOfNav, 3%, of the base; risk ADR
# 0008), reviewed in the loop; the limits are read from the account file the run names
@case("S1-EX-023", area="examples", angle="market", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="No new position below the account's minimum order",
      expected="each ENTRY buy's notional >= 0.8 x min(minOrder.newInr, minOrder.newPctOfNav x the base the session before) (0.8: the open "
               "may gap below the close; base: min(NAV, capitalCapInr))")
def entries_min_order(ctx: Context) -> None:
    _, rep = _run_b(ctx)
    acct, entries = _entries_vs_base(ctx, rep)
    least = acct["minOrder"]
    small = [(fl["ticker"], fl["trade_date"]) for fl, base in entries
             if fl["qty"] * fl["price"] < 0.8 * min(least["newInr"], least["newPctOfNav"] * base)]
    check(not small, f"{len(small)} new position(s) below the minimum order: {small[:5]}", "the risk manager refuses an order under minOrder")


# backtest/config/accounts/default.json nameCapPct (LargeCap 10%, MidCap 8%, SmallCap 6% of the base): a new position is trimmed to its
# cap; the caps are read from the account file the run names
@case("S1-EX-024", area="examples", angle="economist", severity="medium", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="No new position above its group's name cap",
      expected="each ENTRY buy's notional <= 1.15 x nameCapPct[group] x the base the session before (1.15: the open may gap above the "
               "close; base: min(NAV, capitalCapInr))")
def entries_name_cap(ctx: Context) -> None:
    _, rep = _run_b(ctx)
    acct, entries = _entries_vs_base(ctx, rep)
    caps = acct["nameCapPct"]
    big = [(fl["ticker"], fl["trade_date"], fl["bucket"]) for fl, base in entries
           if fl["bucket"] in caps and fl["qty"] * fl["price"] > 1.15 * caps[fl["bucket"]] * base]
    check(not big, f"{len(big)} new position(s) above the name cap: {big[:5]}", "the risk manager trims a buy to the name cap")


# portfolio/core/fills.py fill_action (a buy shrinks until it and its charges fit in cash, so cash never goes negative)
@case("S1-EX-025", area="examples", angle="economist", severity="high", writes=True, needs=["MARKETDATA_HOME", "STRATEGY_HOME"],
      title="The full run's NAV is positive on every session", expected="curves.navPreTax and navPostTax are above 0 and never null")
def nav_positive(ctx: Context) -> None:
    _, rep = _run_b(ctx)
    c = rep["curves"]
    bad = [d for d, a, b in zip(c["dates"], c["navPreTax"], c["navPostTax"], strict=True) if a is None or b is None or a <= 0 or b <= 0]
    check(not bad, f"{len(bad)} session(s) with a null or non-positive NAV, first {bad[:3]}", "cash never goes negative (fill_action)")
