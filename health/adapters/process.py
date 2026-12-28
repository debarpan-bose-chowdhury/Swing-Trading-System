"""A layer's own health command, run as a process from that layer's own environment (decision 2: the health layer never imports a
layer). Started in the repo folder, like every scheduled task (CLAUDE.md), with the layer's time limit; the process tree's start is
the only thing it changes."""

import os
import subprocess
import sys
from collections.abc import Callable, Mapping
from pathlib import Path

from health.core.ports import Answer, LayerSpec

OWN, CURRENT = "own", "current"
MAX_TAIL = 300


def venv_python(repo: Path, project: str, windows: bool = os.name == "nt") -> Path:
    """The python of a layer's own environment: <repo>/<project>/.venv, as `uv sync --project <project>` makes it."""
    venv = repo / project / ".venv"
    return venv / "Scripts" / "python.exe" if windows else venv / "bin" / "python"


class ProcessProbe:
    """Runs `<python> -m <module> health --json [--ci] [--dry-run]`. interpreter own: each layer's .venv (Beast, CI); current: this
    python for every layer (a Docker image holds one environment)."""

    def __init__(self, repo: Path, interpreter: str = OWN, env: Mapping[str, str] | None = None,
                 runner: Callable[..., subprocess.CompletedProcess] = subprocess.run, windows: bool = os.name == "nt"):
        if interpreter not in (OWN, CURRENT):
            raise ValueError(f"interpreter: {interpreter!r}, one of {OWN}, {CURRENT}")
        self.repo, self.interpreter, self.env, self.runner, self.windows = repo, interpreter, env, runner, windows

    def python(self, spec: LayerSpec) -> Path:
        """The python that runs spec's health command."""
        return Path(sys.executable) if self.interpreter == CURRENT else venv_python(self.repo, spec.project, self.windows)

    def ask(self, spec: LayerSpec, mode: str, dry_run: bool) -> Answer:
        """The layer's answer; error set when its environment is missing, it could not start, or its time limit passed."""
        python = self.python(spec)
        if not python.is_file():
            return Answer(error=f"no environment at {python.parent.parent}: run uv sync --project {spec.project}")
        cmd = [str(python), "-m", spec.module, "health", "--json", *(["--ci"] if mode == "ci" else []), *(["--dry-run"] if dry_run else [])]
        limit = spec.dry_run_timeout_s if dry_run else spec.timeout_s
        try:
            done = self.runner(cmd, cwd=self.repo, env=None if self.env is None else dict(self.env), capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=limit, check=False)
        except subprocess.TimeoutExpired:
            return Answer(error=f"no answer within {limit:g} s")
        except OSError as e:
            return Answer(error=f"could not start {python}: {e}")
        return Answer(done.stdout, done.returncode, _tail(done.stderr))


def _tail(text: str) -> str:
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return lines[-1][:MAX_TAIL] if lines else ""
