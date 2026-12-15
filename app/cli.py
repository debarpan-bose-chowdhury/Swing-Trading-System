"""What every command line here shares: the exit codes, the three exceptions that end a run with one of them, the argument
parser and the mapping from an exception to its exit code. Imports only the standard library, so backtest, hpo/run.py and
marketdata can use it without the live runner. The exit table in CLAUDE.md is the one for these codes."""

import argparse
import sys
from typing import NoReturn

OK = 0  # done, or nothing to do
FAILED = 1  # failed, refused, invalid config, or a usage error
BUSY = 2  # busy: a live process holds the lock
GATE = 3  # gate not met: an upstream output or input is missing or not ready, or a statistical gate said no


class Busy(Exception):
    """Another run holds the run lock (exit 2)."""


class Gate(Exception):
    """A run precondition is not met yet; the scheduler's next repeat tries again (exit 3)."""


class Refused(Exception):
    """A run refused as asked (exit 1, the message alone)."""


class _Parser(argparse.ArgumentParser):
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
