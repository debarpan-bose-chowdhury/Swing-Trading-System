"""What the health core asks of the outside: a layer's own health command run (LayerProbe) and the free space of a folder's drive
(DiskProbe). The adapters in health/adapters implement them; tests pass fakes."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class LayerSpec:
    """One layer the health check asks: its name, the module whose `health` command answers, the folder of its own environment
    (relative to the repo) and its time limits."""

    name: str
    module: str
    project: str
    timeout_s: float
    dry_run_timeout_s: float


@dataclass(frozen=True)
class Answer:
    """What a layer's health command gave: its stdout, exit code and last stderr line; or why it could not be run (error)."""

    stdout: str = ""
    returncode: int | None = None
    stderr_tail: str = ""
    error: str = ""


@dataclass(frozen=True)
class Volume:
    """The drive a folder sits on: a key that is equal for folders on the same drive, its name for people, and its free bytes."""

    key: str
    name: str
    free_bytes: int


class LayerProbe(Protocol):
    """Runs one layer's `python -m <module> health --json [--ci] [--dry-run]` and returns what it gave."""

    def ask(self, spec: LayerSpec, mode: str, dry_run: bool) -> Answer:
        """The layer's answer, or an Answer with error set when it could not be run (no environment, time limit passed)."""
        ...


class DiskProbe(Protocol):
    """The drive a folder sits on."""

    def volume(self, path: str) -> Volume | None:
        """The folder's drive, or None when the folder does not exist."""
        ...
