"""The run log of update and backfill: <home>/logs/marketdata.log (rotated, a few files of 1 MB), since Task Scheduler keeps no output
of a scheduled run. It takes the marketdata loggers' INFO records while the command runs: the start, the progress and summary the run
logs, the real exit code (cli) and the traceback of anything uncaught. A config or credentials file that fails to load is logged too,
at MARKETDATA_HOME or the default home (config paths.home isn't known yet). The log is diagnostic: one that can't be opened is
warned about once on stderr and the run goes on without it. No other command writes it, and none creates a home for it.
"""

import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path

from marketdata.storage.duckdb_store import inside_repo

LOGGED = ("update", "backfill")  # the commands that write the run log
LOG_FILE, LOG_BYTES, LOG_BACKUPS = "marketdata.log", 1_000_000, 5
LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"

log = logging.getLogger("marketdata.cli")


def _file(home: Path) -> RotatingFileHandler | None:
    """The file handler, or None after one warning on stderr when the folder or file can't be opened."""
    path = home / "logs" / LOG_FILE
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(path, maxBytes=LOG_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8")
    except OSError as exc:
        print(f"warning: the run log {path} can't be opened ({type(exc).__name__}: {exc}); running without it", file=sys.stderr)
        return None
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    handler.setLevel(logging.INFO)
    return handler


@contextmanager
def run_log(args, home: Path) -> Iterator[RotatingFileHandler | None]:
    """For update and backfill: append the marketdata loggers' INFO records to <home>/logs/marketdata.log while the block runs, and
    the traceback of an exception it lets out (re-raised); yields the file handler (None: no log). Not for a home inside the
    repository (the store refuses it)."""
    handler = _file(home) if args.command in LOGGED and not inside_repo(home) else None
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
    except Exception:
        _to_file(handler, "uncaught exception: exit 1", sys.exc_info())
        raise
    finally:
        top.removeHandler(handler)
        top.setLevel(level)
        handler.close()


def load_failed(args, home: Path, exc: BaseException) -> None:
    """A config or credentials file that failed to load: for update and backfill, logged with its traceback at home."""
    with run_log(args, home) as handler:
        if handler is not None:
            _to_file(handler, f"exit 1 (config): the configuration or credentials could not be loaded: {type(exc).__name__}: {exc}",
                     (type(exc), exc, exc.__traceback__))  # fmt: skip


def _to_file(handler: logging.Handler, message: str, exc_info) -> None:
    """To the file only: the CLI prints the error, or the interpreter the traceback, to stderr itself."""
    handler.handle(log.makeRecord(log.name, logging.ERROR, __file__, 0, message, None, exc_info))


def invocation(args) -> str:
    words = [args.command]
    if getattr(args, "scheduled", False):
        words.append("--scheduled")
    words += [f"{flag} {value}" for flag, value in (("--from", getattr(args, "start", None)), ("--to", getattr(args, "end", None))) if value]
    return " ".join(words)
