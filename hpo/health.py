"""`python -m hpo health`: the HPO engine's own health, in the health contract (health/core/model.py, schema health/1).

ready: every study file in hpo/studies loads and is valid; on Beast, `python -m hpo.run --check STUDY` passes for each of them too, in
a process of its own (the engine's setup, the space, the span and the TRI; exit 3, an input missing or busy, is could-not-tell).
intact (Beast): the lifetime try ledger (hpo/tries.json) reads, without its lock and without writing (hpo.core.tries.read_counts); it
is never edited here. HPO keeps no schedule, so it has no fresh check. works (--dry-run): the HPO core's own sampler and trial store
search a fixed sample space of one whole number (0 to 20, score -(x - 14)^2) for 16 tries in four batches, the store in a temporary
folder: no try repeats, every try is logged finished, and the best is within 2 of 14."""

import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
STUDIES = REPO / "hpo" / "studies"
LEDGER = REPO / "hpo" / "tries.json"
CHECK_S = 50  # every study's --check together: the health layer gives this command 60
CODES = {"ok": 0, "degraded": 0, "unknown": 3, "failed": 1}
ORDER = ("ok", "degraded", "unknown", "failed")
TARGET, BATCHES, BATCH = 14, 4, 4  # the sample search: its best point, and how it is asked


def checks(env: Mapping[str, str], ci: bool, dry_run: bool, study_check=None) -> tuple[list[dict], list[str]]:  # noqa: ANN001 - a seam
    """HPO's checks (no folders of its own to name: its data stays in hpo/data). study_check is a seam for tests."""
    studies = sorted(STUDIES.glob("*.json"))
    out = [_studies(studies)]
    if not ci:
        out.append(_study_checks(studies, study_check or _hpo_check))
        out.append(_ledger())
    if dry_run:
        out.append(_works())
    return out, []


def _studies(studies: list[Path]) -> dict:
    from hpo.core.study import load_study

    if not studies:
        return _check("studies", "ready", "degraded", f"no study file in {STUDIES.relative_to(REPO).as_posix()}")
    try:
        for path in studies:
            load_study(path.relative_to(REPO).as_posix())
    except Exception as e:  # noqa: BLE001 - whatever stops a study file is the check's verdict
        return _check("studies", "ready", "failed", f"{type(e).__name__}: {e}")
    return _check("studies", "ready", "ok", f"{len(studies)} study file(s) load: {', '.join(p.stem for p in studies)}")


def _hpo_check(study: str, timeout: float) -> tuple[int, str]:
    done = subprocess.run([sys.executable, "-m", "hpo.run", "--check", study], capture_output=True, text=True, timeout=timeout,
                          check=False, cwd=REPO)
    return done.returncode, done.stdout + done.stderr


def _study_checks(studies: list[Path], study_check) -> dict:  # noqa: ANN001 - (study, timeout) -> (exit code, what it said)
    codes, said = set(), []
    for path in studies:
        try:
            code, text = study_check(path.stem, CHECK_S / max(len(studies), 1))
        except Exception as e:  # noqa: BLE001 - a check that crashes or hangs is the check's verdict
            return _check("study checks", "ready", "failed", f"{path.stem}: {type(e).__name__}: {e}")
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if code:
            codes.add(code)
            said.append(f"{path.stem} exited {code}: {lines[-1] if lines else 'no message'}")
    if not codes:
        return _check("study checks", "ready", "ok", f"python -m hpo.run --check passed for {len(studies)} study file(s)")
    return _check("study checks", "ready", "unknown" if codes == {3} else "failed", "; ".join(said))  # 3 alone: could not tell


def _ledger() -> dict:
    from hpo.core.tries import read_counts

    try:
        counts = read_counts(LEDGER)
    except Exception as e:  # noqa: BLE001 - a ledger that does not read is the check's verdict
        return _check("try ledger", "intact", "failed", f"{LEDGER.name}: {type(e).__name__}: {e}")
    return _check("try ledger", "intact", "ok", f"{LEDGER.name} reads: {sum(counts.values())} tries of {len(counts)} strategies",
                  {"strategies": len(counts), "tries": sum(counts.values())})


def _works() -> dict:
    try:
        records = _sample_search()
    except Exception as e:  # noqa: BLE001 - any failure of the dry run is the check's verdict
        return _check("sample search", "works", "failed", f"{type(e).__name__}: {e}")
    points = [r["params"]["x"] for r in records]
    done = [r for r in records if r.get("status") == "ok"]
    best = max(done, key=lambda r: r["value"])["params"]["x"] if done else None
    ok = len(done) == BATCHES * BATCH and len(set(points)) == len(points) and best is not None and abs(best - TARGET) <= 2
    return _check("sample search", "works", "ok" if ok else "failed",
                  f"{len(done)} of {BATCHES * BATCH} tries finished, {len(set(points))} distinct, best x={best} (expected within 2 of "
                  f"{TARGET})", {"tries": len(done), "best": best})


def _sample_search() -> list[dict]:
    import pandas as pd

    from hpo.core.ports import TrialResult
    from hpo.core.sampler import make_sampler
    from hpo.core.space import IntParam, SearchSpace
    from hpo.core.store import TrialStore

    space = SearchSpace((IntParam("x", 0, 20),), ())
    with tempfile.TemporaryDirectory() as tmp:
        store = TrialStore(Path(tmp) / "sample")
        history: list[tuple[dict, float | None]] = []
        number = 0
        for batch in range(BATCHES):
            points = make_sampler(space, "tpe", 7, history, batch).ask(BATCH)
            entries = [(number + i, p) for i, p in enumerate(points)]
            store.asked_batch(entries, batch=batch, want=BATCH)
            for n, p in entries:
                value = -float((p["x"] - TARGET) ** 2)
                store.finished(n, "ok", value, TrialResult(pd.Series([0.0], index=["2025-01-01"]), {"score": value}, 0, f"sample-{n}", 0), None)
                history.append((p, value))
            number += len(entries)
        return store.records()


def _check(name: str, tier: str, status: str, detail: str, data: dict | None = None) -> dict:
    return {"name": name, "tier": tier, "status": status, "detail": " ".join(str(detail).split())[:300], "data": data or {}}


def report(env: Mapping[str, str], ci: bool, dry_run: bool, **seams) -> dict:
    """The whole report."""
    found, paths = checks(env, ci, dry_run, **seams)
    return {"schema": "health/1", "layer": "hpo", "mode": "ci" if ci else "beast", "checks": found, "paths": paths}


def exit_code(doc: dict) -> int:
    """The repo's exit code for the report's worst check: ok and degraded 0, failed 1, could not tell 3."""
    return CODES[max((c["status"] for c in doc["checks"]), key=ORDER.index)]


def lines(doc: dict) -> list[str]:
    """The report for people: one line per check."""
    return [f"hpo health: {c['status']} {c['tier']} {c['name']}: {c['detail']}" for c in doc["checks"]]


def main(argv: list[str] | None = None) -> int:
    """python -m hpo health [--json] [--ci] [--dry-run]."""
    import json
    import os

    from hpo import errors

    p = errors.parser("python -m hpo", description="The HPO engine's health (its studies run with python -m hpo.run).")
    sub = p.add_subparsers(dest="command", required=True)
    h = sub.add_parser("health", help="its health in the health contract (schema health/1)")
    h.add_argument("--json", action="store_true", help="print the report as JSON (what python -m health reads)")
    h.add_argument("--ci", action="store_true", help="only what CI can check: the study files, no store or ledger")
    h.add_argument("--dry-run", action="store_true", help="also search the fixed sample space with the HPO core")
    try:
        args = p.parse_args(argv)
    except SystemExit as done:  # --help exits 0, a usage error 1 (hpo.errors.parser)
        return done.code if isinstance(done.code, int) else errors.FAILED
    doc = report(os.environ, args.ci, args.dry_run)
    print(json.dumps(doc, indent=2) if args.json else "\n".join(lines(doc)))
    return exit_code(doc)
