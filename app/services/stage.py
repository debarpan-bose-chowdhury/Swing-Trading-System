"""The one stage runner of app/'s stage packages (live, report).

A stage's `__main__` calls its package's run_stage (this module's, with the package's Component bound). The runner parses the
command line (app.cli.parser: a usage error exits 1) and answers `--check` with no log file, lock or write. Otherwise it logs to
stdout and to `<logs>/<package>_<stage>_<IST date>.log` from before the config loads, takes the package's run lock, runs the
stage, then writes the status and sends the digest. Exits: 0 done, 1 failed, 2 busy, 3 gate not met (app.cli).
"""

import argparse
import logging
import sys
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from app import fileio
from app.cli import FAILED, Busy, Gate, exit_code, parser
from app.core.clock import IST
from app.core.home import LOGS as HOME_LOGS
from app.core.home import resolve_home
from portfolio.api import Busy as RecordBusy  # the standalone portfolio's own Busy (ADR portfolio-0011)

FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def early_logs() -> Path | None:
    """Where a stage logs until its config is read: ENGINE_HOME/logs, the folder the config names for every stage; None (the console
    only) while ENGINE_HOME is unset or refused, which the config's load then reports."""
    try:
        return resolve_home() / HOME_LOGS
    except ValueError:
        return None


@dataclass(frozen=True)
class Component:
    """What differs between the packages' stages."""

    name: str  # the package: module app.<name>.<stage>, logger <name>.<stage>, log file <name>_<stage>_<date>.log
    load_config: Callable[[str], dict]  # stage -> its checked config; raises naming the file
    config_file: Callable[[], str]  # the config's path, read raw for its mail block when the config is invalid
    logs: Callable[[dict], Path]  # the log folder the config names
    call: Callable  # call(run, cfg, now, log, report, args): runs a stage of this package with the arguments it takes
    check: Callable[[dict], None] = lambda cfg: None  # what `--check` checks for every stage of the package
    lock: Callable[[dict], AbstractContextManager] | None = None  # the run lock the stages share; None: no lock
    report: Callable[[str], object] | None = None  # Report(stage); None: no status file and no digest
    finish: Callable[[dict, object, datetime], None] | None = None  # writes the status of a run that has something to report
    prepare: Callable[[dict, logging.Logger], None] = lambda cfg, log: None  # under the lock, before the stage: fail fast, recover
    force: bool = False  # the stages take --force


class _LogFile(logging.FileHandler):
    """A log file made, with its folder, at the first record: a run that logs nothing leaves no file."""

    def __init__(self, path: Path) -> None:
        super().__init__(path, encoding="utf-8", delay=True)

    def _open(self):
        Path(self.baseFilename).parent.mkdir(parents=True, exist_ok=True)
        return super()._open()


class _OneLine(logging.Formatter):
    """The console's format: a record's message without its traceback, which only the log file keeps (CONVENTIONS §4)."""

    def format(self, record: logging.LogRecord) -> str:
        saved = record.exc_info, record.exc_text
        record.exc_info = record.exc_text = None
        try:
            return super().format(record)
        finally:
            record.exc_info, record.exc_text = saved


def _logger(component: Component, stage: str, now: datetime, folder: Path | None) -> logging.Logger:
    """The stage's logger: stdout and the log file in folder; with no folder (a read-only run, whose stdout is its output), stderr only."""
    log = logging.getLogger(f"{component.name}.{stage}")
    log.setLevel(logging.INFO)
    for handler in log.handlers:
        handler.close()
    log.handlers.clear()
    console = logging.StreamHandler(sys.stdout if folder else sys.stderr)
    console.setFormatter(_OneLine(FORMAT))
    log.addHandler(console)
    if folder:
        file = _LogFile(folder / f"{component.name}_{stage}_{now.date()}.log")
        file.setFormatter(logging.Formatter(FORMAT))
        log.addHandler(file)
    shared = logging.getLogger(fileio.__name__)  # a stale run lock taken over is logged with the stage's records
    shared.setLevel(logging.INFO)
    shared.handlers[:] = log.handlers
    return log


def check_stage(component: Component, stage: str, check_config: Callable[[dict, datetime], None] | None = None) -> int:
    """`--check`: the config loads, the package's checks pass and so does the stage's own check_config (the code its run uses);
    no network, lock, log file or write. Importing the stage module (which `python -m` already did) proves its dependencies."""
    try:
        cfg = component.load_config(stage)
        component.check(cfg)
        if check_config:
            check_config(cfg, datetime.now(IST))
    except Exception as e:
        print(f"{stage}: check FAILED: {e!r}", file=sys.stderr)
        return FAILED
    print(f"{stage}: check ok")
    return 0


def arguments(component: Component, stage: str, argv: list[str] | None = None,
              extra_args: Callable[[argparse.ArgumentParser], None] | None = None) -> argparse.Namespace:
    """argv parsed with the flags every stage of the package has and the stage's own (extra_args); a usage error exits 1, --help 0."""
    p = parser(f"python -m app {stage}")
    p.add_argument("--check", action="store_true", help="check the config and the stage's inputs only: no network, lock, log file or writes")
    if component.force:
        p.add_argument("--force", action="store_true", help="supersede the output this run would otherwise leave alone")
    if extra_args:
        extra_args(p)
    return p.parse_args(sys.argv[1:] if argv is None else argv)


def run_stage(component: Component, stage: str, run: Callable, argv: list[str] | None = None,
              extra_args: Callable[[argparse.ArgumentParser], None] | None = None,
              check_config: Callable[[dict, datetime], None] | None = None,
              read_only: Callable[[argparse.Namespace], bool] | None = None) -> None:
    """Parse argv, then `--check` or run the stage. `extra_args(parser)` adds the stage's flags; `check_config(cfg, now)` is what
    `--check` adds for this stage; `read_only(args)` true means a run that writes nothing: no log file, lock, status or digest."""
    args = arguments(component, stage, argv, extra_args)
    if args.check:
        sys.exit(check_stage(component, stage, check_config))

    now = datetime.now(IST)
    reading = bool(read_only and read_only(args))
    log = _logger(component, stage, now, None if reading else early_logs())
    try:
        cfg = component.load_config(stage)
    except Exception as e:
        log.error("config invalid: %s", e)
        if not reading:
            _mail_invalid_config(component, stage, now, log, e)
        sys.exit(FAILED)
    if not reading:
        log = _logger(component, stage, now, component.logs(cfg))
    report = component.report(stage) if component.report else None
    try:
        with nullcontext() if reading or not component.lock else component.lock(cfg):
            try:
                component.prepare(cfg, log)
                component.call(run, cfg, now, log, report, args)
            except Gate as g:
                log.warning("gate not met: %s", g)
                sys.exit(exit_code(g))
            except (Busy, RecordBusy) as busy:  # a lock the stage's work takes (the portfolio record's writer lock): busy, like its own
                raise Busy(str(busy)) from None
            except Exception as e:
                log.exception("%s failed: %s", stage, str(e) or repr(e))
                if report is None or reading:
                    sys.exit(FAILED)
                report.error = str(e) or repr(e)
            if report is not None and not report.quiet and not reading:
                _finish(component, cfg, report, log)
    except Busy as busy:
        log.error("%s", busy)
        sys.exit(exit_code(busy))
    if report is not None and report.error:
        sys.exit(FAILED)


def report_failure(component: Component, stage: str, report: object) -> None:
    """Log, record and mail a run of the stage that could not do so itself (its process ended): report holds its error. The run lock is
    taken as a run takes it, so a dead run's is cleared; when another run holds it already, that run's status and digest stand."""
    cfg = component.load_config(stage)
    log = _logger(component, stage, datetime.now(IST), component.logs(cfg))
    log.error("%s failed: %s", stage, report.error)
    try:
        with component.lock(cfg):
            _finish(component, cfg, report, log)
    except Busy as busy:
        log.error("%s", busy)


def _finish(component: Component, cfg: dict, report: object, log: logging.Logger) -> None:
    from app.adapters import mailer  # local import keeps smtplib out of the other modules

    now = datetime.now(IST)
    component.finish(cfg, report, now)
    mailer.send(cfg, *report.digest(now), log)


def _mail_invalid_config(component: Component, stage: str, now: datetime, log: logging.Logger, error: Exception) -> None:
    """A failed digest for a config that does not load, when the file still has a mail block."""
    if component.report is None:
        return
    from app.adapters import mailer

    try:
        raw = fileio.read_json(component.config_file())
    except (OSError, ValueError):
        return
    if isinstance(raw, dict) and "mail" in raw:
        report = component.report(stage)
        report.error = f"config invalid: {error}"
        mailer.send(raw, *report.digest(now), log)
