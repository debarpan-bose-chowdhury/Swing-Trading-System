"""python -m tests.campaign --suite N [--home FOLDER] [--continue | --fresh] [--only ID|AREA|ANGLE ...] [--list] [--anytime]

The review campaign's test suites, played on the trading PC against the real system: every layer's real commands in its own
environment, the real market data store, the real Angel One account (read-only: no order route exists) and the real records for
the cases that only read; copies of all the homes in <home>/sandbox for every case that writes, breaks something or races (the
real homes are never written: the runner checks their data files around every case and reports a change as a defect).

Run it from the repository folder with the root environment, outside the scheduled tasks' evening window:

    .venv\\Scripts\\python.exe -m tests.campaign --suite 1
    .venv\\Scripts\\python.exe -m tests.campaign --suite 1 --continue     (after the PC went off or the run was stopped)

Results: <home>/suite_NNN/results.jsonl (one line per case run; --continue runs again the skipped ones and case errors),
summary.md (counts by angle and area,
every defect with what was expected and seen; amounts, quantities and secrets hidden by pattern) and summary.json. Default home
C:\\ReviewCampaign. Exit 0 when every case passed or was skipped, 1 when a defect was found, 2 when it could not start or stopped at
20:00, before the scheduled tasks, with cases left (--continue runs them).
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import shutil
import sys
from pathlib import Path

from tests.campaign.bench import CASES, HOMES, MARKER, REPO, Results, Scrubber, default_home, make_sandbox, now_ist, run_case, summary

FINISHED = ("pass", "defect")  # --continue runs a skipped case or a case error again


def _refuse(why: str) -> int:
    print(f"campaign: not started: {why}", file=sys.stderr)
    return 2


def _secrets_env() -> dict[str, str]:
    """The environment plus marketdata/credentials.env's names (as the layers read them), so a case sees what the PC holds."""
    env = dict(os.environ)
    creds = Path(env.get("MARKETDATA_CREDENTIALS", REPO / "marketdata" / "credentials.env"))
    if creds.is_file():
        for line in creds.read_text(encoding="utf-8", errors="replace").splitlines():
            k, sep, v = line.partition("=")
            if sep and k.strip() and not k.strip().startswith("#"):
                env.setdefault(k.strip(), v.strip().strip('"'))
    return env


def _evening(anytime: bool) -> bool:
    return now_ist().hour >= 20 and not anytime


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m tests.campaign", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--suite", type=int, required=True)
    p.add_argument("--home", type=Path, default=default_home())
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--continue", dest="resume", action="store_true",
                      help="carry on: run again every case not yet passed or failed (skipped ones too, once the PC has what they need)")
    mode.add_argument("--fresh", action="store_true", help="drop this suite's results and sandbox and start it again")
    p.add_argument("--only", nargs="*", default=[], help="case ids, areas or angles (a word that is an area picks the area)")
    p.add_argument("--list", action="store_true", help="print the suite's cases and stop")
    p.add_argument("--anytime", action="store_true", help="run during the scheduled tasks' window (20:00-23:59 IST) as well")
    args = p.parse_args(argv)
    try:
        importlib.import_module(f"tests.campaign.suite_{args.suite:03d}")
    except ModuleNotFoundError as e:
        return _refuse(f"no suite {args.suite} ({e})")
    cases = [c for c in CASES.values() if c.id.startswith(f"S{args.suite}-")]
    if args.only:
        want = set(args.only)
        areas = {c.area for c in cases}  # a word that names an area picks that area only ("data" is an area and an angle)
        unknown = sorted(w for w in want if not any(w in (c.id, c.area, c.angle) for c in cases))
        if unknown:
            return _refuse(f"--only {' '.join(unknown)}: no case, area or angle of suite {args.suite} has that name (--list shows them)")
        cases = [c for c in cases if c.id in want or c.area in want or (c.angle in want and c.angle not in areas)]
    if args.list:
        for c in cases:
            print(f"{c.id}\t{c.angle}\t{c.area}\t{'sandbox' if c.writes else 'real'}\t{c.title}")
        print(f"{len(cases)} cases")
        return 0
    root = args.home.expanduser().resolve()
    env = _secrets_env()
    for var in HOMES:  # a home whose folder does not exist is not set up on this PC: its cases skip rather than fail
        if env.get(var) and not Path(env[var]).is_dir():
            del env[var]
            print(f"campaign: the folder {var} names does not exist; its cases are skipped", flush=True)
    for var in HOMES:
        h = env.get(var)
        if h and (root == Path(h).resolve() or Path(h).resolve() in root.parents or root in Path(h).resolve().parents):
            return _refuse(f"{root} overlaps {var}; give the campaign a folder of its own with --home")
    if "onedrive" in str(root).lower() or REPO in root.parents or root == REPO:
        return _refuse(f"{root} is inside OneDrive or the repository; the default is {default_home()}")
    try:
        pinned = json.loads((REPO / "backtest" / "holdout.json").read_text(encoding="utf-8")).get("start")
    except (OSError, ValueError, AttributeError):
        pinned = None
    if not pinned and any(c.area in ("backtest", "examples", "hpo") for c in cases):
        # the backtest and HPO cases copy this file: unpinned, their runs would pin a later start and read the holdout
        return _refuse(f"{REPO / 'backtest' / 'holdout.json'} has no pinned start; copy the holdout.json that holds your pinned start "
                       "into this checkout's backtest folder first, or leave those areas out with --only")
    now = now_ist()
    if _evening(args.anytime):
        return _refuse("it is between 20:00 and midnight IST, when the scheduled tasks write the store and the records; run it "
                       "earlier, or add --anytime if they are not installed on this PC")
    if root.exists() and any(root.iterdir()) and not (root / MARKER).exists():
        return _refuse(f"{root} is not empty and this runner did not make it")
    root.mkdir(parents=True, exist_ok=True)
    (root / MARKER).write_text("made by python -m tests.campaign\n", encoding="utf-8")
    folder = root / f"suite_{args.suite:03d}"
    if args.fresh and folder.exists():
        try:
            (folder / "results.jsonl").unlink(missing_ok=True)  # first: old results must never count as this run's
            shutil.rmtree(folder)
        except OSError as e:
            return _refuse(f"--fresh could not delete {e.filename or folder} ({e.strerror}); close the program that has it open and run --fresh again")
    results = Results(folder)
    done = results.done()
    if done and not args.resume and not args.fresh:
        return _refuse(f"suite {args.suite} already has {len(done)} finished cases in {folder}; add --continue, or --fresh to start again")
    scrub = Scrubber(env)
    sandbox = folder / "sandbox"
    if any(c.writes for c in cases if done.get(c.id, {}).get("status") not in FINISHED):
        make_sandbox(sandbox, env, lambda s: print(f"campaign: {s}", flush=True))
    state_path = folder / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {"started": now.isoformat(timespec="seconds")}
    todo = [c for c in cases if done.get(c.id, {}).get("status") not in FINISHED]
    print(f"campaign: suite {args.suite}, {len(cases)} cases, {len(cases) - len(todo)} already finished, {len(todo)} to run; results in {folder}", flush=True)
    stopped = False
    for n, c in enumerate(todo, 1):
        if stopped := _evening(args.anytime):
            print(f"campaign: stopped at 20:00, before the scheduled tasks, with {len(todo) - n + 1} cases left; add --continue after midnight", flush=True)
            break
        print(f"[{n}/{len(todo)}] {c.id} {c.angle} {c.title}", flush=True)
        row = run_case(c, root, sandbox, env, scrub)
        results.add(row)
        mark = {"pass": "ok", "skip": "skip", "defect": "DEFECT", "case-error": "CASE ERROR"}[row["status"]]
        print(f"      {mark}" + ("" if row["status"] == "pass" else f": {row.get('seen', '')[:300]}"), flush=True)
    rows = list(results.done().values())
    state["finished"] = now_ist().isoformat(timespec="seconds")
    state_path.write_text(json.dumps(state, indent=2), encoding="utf-8")
    total = sum(1 for c in CASES.values() if c.id.startswith(f"S{args.suite}-"))
    (folder / "summary.md").write_text(summary(args.suite, rows, state["started"], state["finished"], total), encoding="utf-8")
    (folder / "summary.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    found = sum(1 for r in rows if r["status"] in ("defect", "case-error"))
    print(f"\ncampaign: {len(rows)} of {total} cases finished, {found} defect(s) or case error(s). Summary: {folder / 'summary.md'}")
    return 2 if stopped else 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
