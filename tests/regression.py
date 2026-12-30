"""The whole-system regression run: every suite CI runs, one after another, with one coverage measurement across all of them, and
each package's coverage held to a floor (95% by default, line and branch together, as CI's reports count it).

    uv run --frozen --no-sync python -m tests.regression [--min 95] [--out FOLDER] [--only SUITE ...]

A package's figure counts what any suite runs of it (the file helpers are tested by the HPO suite's contract tests, the portfolio's
simulated ledger by the backtest suite), so it is the whole system's own coverage, not one suite's. The sample strategy is loaded
from a copy outside the repository (the SDK refuses a home inside it); every suite uses the same copy (SAMPLE_COPY_HOME) and the
report maps it back to examples/. Writes only to a temp folder and, with --out, the summary file there (regression_<time>.json):
the suites' own fakes keep it offline, and nothing in the repository changes.

Exit 0 when every suite passed and every package reached the floor; 1 otherwise, naming each failure."""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PACKAGES = ("app", "portfolio", "risk", "strategy_sdk", "evaluator", "backtest", "hpo", "marketdata", "news", "health", "examples")
FLOOR = 95.0
SUITE_LIMIT = 3 * 3600.0  # seconds: market data's, the slowest, takes under an hour on a busy PC; a suite over it hangs


@dataclass(frozen=True)
class Suite:
    name: str
    project: str | None  # the uv project the suite runs in (None: the root)
    tests: tuple[str, ...]


SUITES = (  # build.yml's test matrix
    Suite("app", "app", ("tests/app", "tests/test_one_place.py")),
    Suite("portfolio", "portfolio", ("tests/portfolio",)),
    Suite("risk", "risk", ("tests/risk",)),
    Suite("strategy_sdk", "strategy_sdk", ("tests/strategy_sdk",)),
    Suite("evaluator", "evaluator", ("tests/evaluator",)),
    Suite("backtest", "backtest", ("tests/backtest",)),
    Suite("examples", "backtest", ("tests/examples",)),
    Suite("hpo", "hpo", ("tests/hpo",)),
    Suite("marketdata", "marketdata", ("tests/marketdata",)),
    Suite("news", "news", ("tests/news",)),
    Suite("health", "health", ("tests/health",)),
)


def rcfile(work: Path, sample: Path) -> Path:
    """The coverage settings: branch coverage of every package, one data file per process in work, the sample's copy mapped back."""
    source = "\n    ".join([*PACKAGES, (sample / "strategies").as_posix()])
    text = (f"[run]\nbranch = true\nparallel = true\ndata_file = {(work / '.coverage').as_posix()}\nsource =\n    {source}\n\n"
            f"[paths]\nsample =\n    examples/momentum_rotation/\n    {(sample / 'strategies' / 'momentum_rotation').as_posix()}/\n")
    path = work / "coverage.ini"
    path.write_text(text, encoding="utf-8")
    return path


def command(suite: Suite, rc: Path) -> list[str]:
    project = ["--project", suite.project] if suite.project else []
    config = ["-c", f"{suite.project}/pyproject.toml"] if suite.project else []
    return ["uv", "run", "--frozen", "--no-sync", *project, "pytest", *config, *suite.tests, "-q", "-p", "no:cacheprovider",
            "--cov", f"--cov-config={rc}", "--cov-append", "--cov-report="]  # append: each suite adds to the one data set


def run_suite(suite: Suite, rc: Path, env: dict, logs: Path) -> dict:
    start = time.monotonic()
    log = logs / f"{suite.name}.log"
    with log.open("w", encoding="utf-8") as out:
        try:
            code = subprocess.run(command(suite, rc), cwd=REPO, env=env, stdout=out, stderr=subprocess.STDOUT, check=False,
                                  timeout=SUITE_LIMIT).returncode
        except subprocess.TimeoutExpired:  # shortcut: on Linux only uv is killed, not its pytest; kill the group if CI ever runs this
            code = 1
            out.write(f"\nstopped: still running after {SUITE_LIMIT / 60:.0f} minutes\n")
    lines = [x for x in log.read_text(encoding="utf-8", errors="replace").splitlines() if x.strip()]
    return {"suite": suite.name, "exit": code, "seconds": round(time.monotonic() - start, 1), "result": lines[-1] if lines else "", "log": str(log)}


def package_of(path: str, sample: Path) -> str | None:
    """The package a measured file belongs to (the sample's copy counts as examples/); None for a file outside them."""
    p = Path(path) if Path(path).is_absolute() else REPO / path  # coverage names files under the working folder relative to it
    try:
        rel = p.resolve().relative_to(REPO)
    except ValueError:
        return "examples" if (sample / "strategies") in p.resolve().parents else None
    return rel.parts[0] if rel.parts and rel.parts[0] in PACKAGES else None


def per_package(report: dict, sample: Path) -> dict[str, dict]:
    """{package: covered and total lines and branches, and the percent} from coverage's JSON report."""
    out: dict[str, dict] = {p: {"covered": 0, "total": 0, "files": 0} for p in PACKAGES}
    for path, data in report["files"].items():
        package = package_of(path, sample)
        if package is None:
            continue
        s = data["summary"]
        out[package]["covered"] += s["covered_lines"] + s.get("covered_branches", 0)
        out[package]["total"] += s["num_statements"] + s.get("num_branches", 0)
        out[package]["files"] += 1
    for v in out.values():
        v["percent"] = round(100.0 * v["covered"] / v["total"], 1) if v["total"] else None
    return out


def coverage(rc: Path, work: Path, env: dict) -> dict:
    """The JSON report of the one data set every suite appended to (pytest-cov combines each run's process files into it, mapping the
    sample's copy back by [paths]); coverage runs in the backtest project, which has it."""
    base = ["uv", "run", "--frozen", "--no-sync", "--project", "backtest", "coverage"]
    out = work / "coverage.json"
    subprocess.run([*base, "json", f"--rcfile={rc}", "-o", str(out), "--quiet"], cwd=REPO, env=env, check=True)
    with (work / "coverage.txt").open("w", encoding="utf-8") as text:
        subprocess.run([*base, "report", f"--rcfile={rc}", "--skip-covered", "--show-missing"], cwd=REPO, env=env, check=True, stdout=text)
    return json.loads(out.read_text(encoding="utf-8"))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m tests.regression", description=__doc__.split("\n\n")[0])
    ap.add_argument("--min", type=float, default=FLOOR, help="each package's coverage floor in percent (default 95)")
    ap.add_argument("--out", type=Path, help="a folder for the summary file regression_<time>.json (and the logs)")
    ap.add_argument("--only", nargs="+", choices=[s.name for s in SUITES], help="run only these suites (no coverage floor then)")
    args = ap.parse_args(argv)
    work = Path(tempfile.mkdtemp(prefix="regression_"))
    sample = work / "sample"
    (sample / "strategies").mkdir(parents=True)
    env = {**os.environ, "SAMPLE_COPY_HOME": str(sample)}
    rc = rcfile(work, sample)
    suites = [s for s in SUITES if not args.only or s.name in args.only]
    results = []
    for suite in suites:
        r = run_suite(suite, rc, env, work)
        results.append(r)
        print(f"{suite.name:<13} {'ok  ' if r['exit'] == 0 else 'FAIL'} {r['seconds']:>7.1f}s  {r['result']}", flush=True)
    try:
        report = coverage(rc, work, env)
    except (subprocess.CalledProcessError, OSError) as e:  # no suite measured anything: still a summary, every package below the floor
        report = {"files": {}}
        (work / "coverage.txt").write_text(f"no coverage data: {e}\n", encoding="utf-8")
        print(f"no coverage data: {e}")
    packages = per_package(report, sample)
    floor = None if args.only else args.min
    print(f"\ncoverage (line and branch), floor {floor if floor is not None else 'not applied (--only)'}%:")
    for name, v in packages.items():
        low = floor is not None and (v["percent"] is None or v["percent"] < floor)
        print(f"  {name:<13} {'-' if v['percent'] is None else v['percent']:>6}%  {v['files']:>4} files{'  BELOW' if low else ''}")
    failed = [r["suite"] for r in results if r["exit"] != 0]
    below = [] if floor is None else [n for n, v in packages.items() if v["percent"] is None or v["percent"] < floor]
    summary = {"at": datetime.now().isoformat(timespec="seconds"), "floor": floor, "suites": results, "packages": packages,
               "failedSuites": failed, "belowFloor": below, "missingLines": str(work / "coverage.txt"), "ok": not failed and not below}
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        target = args.out / f"regression_{datetime.now():%Y%m%d_%H%M%S}.json"
        target.write_text(json.dumps(summary, indent=2), encoding="utf-8")
        shutil.copy(work / "coverage.txt", args.out / f"{target.stem}_missing.txt")
        print(f"\nsummary: {target}")
    print(f"missing lines: {work / 'coverage.txt'}")
    if failed:
        print(f"FAILED suites: {', '.join(failed)} (their logs are in {work})")
    if below:
        print(f"BELOW {floor}%: {', '.join(below)}")
    return 0 if summary["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
