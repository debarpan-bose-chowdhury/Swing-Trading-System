"""What every command line here shares: the exit codes, the three exceptions that end a run with one of them, the argument
parser and the mapping from an exception to its exit code. Imports only the standard library, so backtest and hpo/run.py can
use it without the live runner; the standalone marketdata, portfolio, risk and news keep their own copies (marketdata/errors.py,
portfolio/errors.py, risk/errors.py, news/errors.py). TABLE is the one source of the exit table's wording; CLAUDE.md shows it."""

import argparse
import sys
from typing import NoReturn

OK = 0
FAILED = 1
BUSY = 2
GATE = 3

# The exit table, code -> (meaning, operator action). test_exit_table_matches_claude_md keeps CLAUDE.md's table equal to it.
TABLE = {
    OK: ("done, or nothing to do", "none"),
    FAILED: ("failed, refused, invalid config, or a usage error",
             "find the error (on stderr, in the stage's log or in its digest); fix what it names, then re-run by hand "
             "(a network failure may pass on a re-run)"),
    BUSY: ("busy: a live process holds the lock",
           "another run holds the lock; the next repeat retries. If the message says to remove a file \"if no run is going\" (an old-format "
           "lock from before the PID-only format, or a take-over a crash cut short), delete that file once no run is going"),
    GATE: ("gate not met: an upstream output or input is missing or not ready, or a statistical gate said no",
           "not ready: the next repeat retries. The last scheduled attempt of live.run and report.evaluate exits 1 instead, naming what "
           "was not ready; a command without a last-attempt rule keeps exiting 3: fix the named upstream step. `hpo gate`'s own verdict: final, do not re-run"),
}


class Busy(Exception):
    """Another run holds the run lock (exit 2)."""


class Gate(Exception):
    """A run precondition is not met yet; the scheduler's next repeat tries again (exit 3)."""


class Refused(Exception):
    """A run refused as asked (exit 1, the message alone)."""


class _Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)  # a cut or misspelt option (--forc) is refused, never guessed

    def error(self, message: str) -> NoReturn:
        """A usage error: the usage and the message on stderr, then exit 1 (argparse's own 2 means busy here)."""
        self.print_usage(sys.stderr)
        self.exit(FAILED, f"{self.prog}: error: {message}\n")


def parser(prog: str, **kwargs) -> argparse.ArgumentParser:
    """An argparse parser for the command prog: an unknown flag or a missing argument exits 1 with the usage; --help exits 0.
    kwargs go to argparse.ArgumentParser."""
    return _Parser(prog=prog, **kwargs)


def exit_code(error: BaseException) -> int:
    """The exit code of a run that error ended: Busy 2, Gate 3, anything else 1."""
    if isinstance(error, Busy):
        return BUSY
    if isinstance(error, Gate):
        return GATE
    return FAILED
