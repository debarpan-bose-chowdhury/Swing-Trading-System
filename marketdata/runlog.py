"""The logs of a command (CONVENTIONS §4). update, backfill, verify, import-tri and clear-refusal (LOGGED) write
<home>/logs/marketdata_<command>_<YYYY-MM-DD>.log, dated in IST, since Task Scheduler keeps no output of a scheduled run and verify
runs for hours: it takes the marketdata loggers' INFO records while the command runs (the start, the progress and summary the run
logs, the real exit code and the traceback of anything that failed), and a config or credentials file that fails to load is logged
too, at MARKETDATA_HOME or the default home (config paths.home isn't known yet). import-tri and clear-refusal log only on a home that
holds a store: on one without they are refused, and create no home. The log is diagnostic: one that can't be opened is warned about
once on the console and the run goes on without it. schedule, check and status write none (the CLI keeps an unexpected error's
traceback on stderr for them).

The console (console()) gets one line per record, never a traceback: stdout for a command that writes, stderr for check and status,
whose stdout is their output. It shows warnings, and with -v the INFO records too.
"""

import argparse
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from types import TracebackType

from marketdata.core.calendar import IST
from marketdata.storage.duckdb_store import DB_NAME, inside_repo

LOGGED = ("update", "backfill", "verify", "import-tri", "clear-refusal", "recheck-actions", "add-action")  # the commands that write a log of their own
NEEDS_STORE = ("import-tri", "clear-refusal", "recheck-actions", "add-action")  # logged only on a home that holds a store (on one without they create no home)
READ_ONLY = ("check", "status")  # their console records go to stderr: their stdout is their output
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"

log = logging.getLogger("marketdata.cli")


class OneLine(logging.Formatter):
    """The console's format: a record's message without its traceback, which only the log file keeps (CONVENTIONS §4)."""

    def format(self, record: logging.LogRecord) -> str:
        """The record in LOG_FORMAT, its exc_info and stack left out."""
        saved = record.exc_info, record.exc_text, record.stack_info
        record.exc_info = record.exc_text = record.stack_info = None
        try:
            return super().format(record)
        finally:
            record.exc_info, record.exc_text, record.stack_info = saved


@contextmanager
def console(command: str | None, verbose: bool) -> Iterator[None]:
    """For the block: the root logger's console handler (one line a record; INFO with verbose, else WARNING), removed after."""
    level = logging.INFO if verbose else logging.WARNING
    handler = logging.StreamHandler(sys.stderr if command in READ_ONLY else sys.stdout)
    handler.setLevel(level)
    handler.setFormatter(OneLine(LOG_FORMAT))
    root = logging.getLogger()
    saved = root.level
    root.addHandler(handler)
    root.setLevel(level)
    try:
        yield
    finally:
        root.removeHandler(handler)
        root.setLevel(saved)


def log_path(home: Path, command: str, now: datetime) -> Path:
    """<home>/logs/marketdata_<command>_<IST date of now>.log."""
    return Path(home) / "logs" / f"marketdata_{command}_{now.astimezone(IST).date().isoformat()}.log"


def _file(path: Path) -> logging.FileHandler | None:
    """The file handler (appending), or None after one warning on the console when the folder or file can't be opened."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(path, encoding="utf-8")
    except OSError as exc:
        log.warning("the run log %s can't be opened (%s: %s); running without it", path, type(exc).__name__, exc)
        return None
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    handler.setLevel(logging.INFO)
    return handler


def _logs(command: str, home: Path) -> bool:
    """Whether command writes its log at home: a LOGGED one, never at a home inside the repository (the store refuses it), and a
    maintenance write only where a store already is."""
    if command not in LOGGED or inside_repo(home):
        return False
    return command not in NEEDS_STORE or (Path(home) / DB_NAME).exists()


@contextmanager
def run_log(args: argparse.Namespace, home: Path, now: datetime) -> Iterator[logging.FileHandler | None]:
    """For the LOGGED commands: append the marketdata loggers' INFO records to log_path(home, command, now) while the block runs;
    yields the file handler (None: no log). The CLI logs an exception's traceback itself (it lets none out of the block)."""
    handler = _file(log_path(home, args.command, now)) if _logs(args.command, home) else None
    if handler is None:
        yield None
        return
    top = logging.getLogger("marketdata")
    level = top.level
    top.addHandler(handler)
    top.setLevel(logging.INFO)
    try:
        log.info("%s: started (home %s)", invocation(args), home)
        yield handler
    finally:
        top.removeHandler(handler)
        top.setLevel(level)
        handler.close()


def load_failed(args: argparse.Namespace, home: Path, now: datetime, exc: BaseException) -> None:
    """A config or credentials file that failed to load: for a LOGGED command, logged with its traceback at home."""
    with run_log(args, home, now) as handler:
        if handler is not None:
            _to_file(handler, f"exit 1 (config): the configuration or credentials could not be loaded: {type(exc).__name__}: {exc}",
                     (type(exc), exc, exc.__traceback__))  # fmt: skip


ExcInfo = tuple[type[BaseException], BaseException, TracebackType | None] | tuple[None, None, None]


def _to_file(handler: logging.Handler, message: str, exc_info: ExcInfo) -> None:
    """To the file only: the CLI prints the error to the console itself, as one line."""
    handler.handle(log.makeRecord(log.name, logging.ERROR, __file__, 0, message, None, exc_info))


def invocation(args: argparse.Namespace) -> str:
    """The command as typed, for the "started" line: its name, --scheduled and the --from/--to days."""
    words = [args.command]
    if getattr(args, "scheduled", False):
        words.append("--scheduled")
    words += [f"{flag} {value}" for flag, value in (("--from", getattr(args, "start", None)), ("--to", getattr(args, "end", None))) if value]
    return " ".join(words)
