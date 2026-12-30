"""The health layer's exit codes (CLAUDE.md's table) and argument parser: its copy of app/cli.py's (it imports nothing from app/,
standalone like the news layer; tests/app/test_conventions.py checks the copy keeps app's codes). The health check never takes a
lock, so it has no busy: a layer busy writing is "could not tell" (3). Imports only the standard library."""

import argparse
import sys
from typing import NoReturn

OK = 0
FAILED = 1
GATE = 3


class Refused(Exception):
    """An input the health layer will not use (its config, an argument): the message names it."""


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
