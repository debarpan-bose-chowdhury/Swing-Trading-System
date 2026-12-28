"""Runs the daily run in a process of its own, so a run whose process ends before the run did is never reported as done.

A process that ends early can't say so: a crash of the interpreter or a library, or someone ending it. (A strategy's os._exit(0) did
it too, before each strategy had a process of its own, app.adapters.session.) Task Scheduler then saw exit 0, with no signal file,
digest or message. So `python -m app.services.run` starts a second Python (the work) and only waits for it. The work ends with FINISHED
+ its exit code, which it does only after the stage runner is through; the parent takes FINISHED off again. The code alone proves
nothing (os._exit(100) read as done), so the work also writes it into a file only the parent named, at that same point, and the two
must agree. Anything else means the work ended without finishing: the parent logs it, writes the failed status, sends the digest and
exits 1 (`--check` only says so). What was written stays, the day has no finished_<asOf>.json, and the next run of the day does the
rest.

The work never outlives the parent, or it would hold the run lock while the next try finds it busy (app.adapters.processes).
"""

import logging
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import NoReturn

from app.adapters import processes
from app.cli import FAILED, OK, TABLE
from app.fileio import write_text_atomic
from app.services import stage
from app.services.common import COMPONENT, Report, load_config, risk_dir

FINISHED = 100  # the work's exit code is this plus a code of app.cli.TABLE; no code Python or Windows ends a process with is in 100-103
DONE_FILE = "LIVE_RUN_DONE_FILE"  # the environment variable that names the file
WORK = (sys.executable, "-c", "from app.services import run; run.work()")

log = logging.getLogger(__name__)


def supervise(argv: Sequence[str] | None = None, work: Sequence[str] = WORK) -> int:
    """The exit code of `python -m app.services.run argv`, run by the command work (its arguments follow). A usage error or --help ends
    here, before a second process starts."""
    argv = list(sys.argv[1:] if argv is None else argv)
    args = stage.arguments(COMPONENT, "run", argv)
    began = time.time()
    with tempfile.TemporaryDirectory(prefix="live_run_", ignore_cleanup_errors=True) as folder:
        done = Path(folder) / "done"
        code = _run([*work, *argv], os.environ | {DONE_FILE: str(done)})
        said = done.read_text(encoding="utf-8") if done.exists() else ""
    if code - FINISHED in TABLE and said == str(code):
        return code - FINISHED
    ended = f"its process ended before the run did (exit code {code}), most likely by a crash"
    if args.check:
        sys.stderr.write(f"run: check FAILED: {ended}\n")
        return FAILED
    report = Report("run", keep=("lastGoodAsOf",), error=f"the run did not finish: {ended}")
    report.lines.append(f"Written before it ended: {', '.join(_written(began)) or 'no signal file'}")
    report.lines.append("The last lines of the run's log say how far it got. The next run of the day does the rest")
    stage.report_failure(COMPONENT, "run", report)
    return FAILED


def finish(run: Callable[[], None]) -> NoReturn:
    """The work's side: run the stage, then write FINISHED + its code to the parent's file and exit with it (see the module docstring)."""
    done_file = os.environ.pop(DONE_FILE, None)
    processes.die_with_parent()
    try:
        run()
        code = OK
    except SystemExit as done:
        code = done.code or OK
    if done_file is not None:
        write_text_atomic(Path(done_file), str(FINISHED + code))
    sys.exit(FINISHED + code)


def _run(command: list[str], env: dict[str, str]) -> int:
    process = subprocess.Popen(command, env=env)
    job = processes.tie(process)  # noqa: F841 - Windows ends the work when this process, and so its handle, goes
    try:
        return process.wait()
    except KeyboardInterrupt:  # Ctrl-C reaches the work too: let it end first
        process.wait()
        raise


def _written(since: float) -> list[str]:
    """The signal files, and the day's finished mark, written since then, by their path in the risk folder."""
    risk = risk_dir(load_config("run"))
    files = [*risk.glob("**/signals/signals_????-??-??.json"), *risk.glob("signals/finished_*.json")]
    return sorted(p.relative_to(risk).as_posix() for p in files if p.stat().st_mtime >= since and not p.is_relative_to(risk / "backup"))
