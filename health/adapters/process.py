"""A layer's own health command, run as a process from that layer's own environment (decision 2: the health layer never imports a
layer). Started in the repo folder, like every scheduled task (CLAUDE.md), with the layer's time limit; the process tree's start is
the only thing it changes."""

import os
import signal
import subprocess
import sys
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path

from health.core.ports import Answer, LayerSpec

OWN, CURRENT = "own", "current"
MAX_TAIL = 300


def venv_python(repo: Path, project: str, windows: bool = os.name == "nt") -> Path:
    """The python of a layer's own environment: <repo>/<project>/.venv, as `uv sync --project <project>` makes it."""
    venv = repo / project / ".venv"
    return venv / "Scripts" / "python.exe" if windows else venv / "bin" / "python"


def run(cmd: list[str], *, timeout: float, **kw) -> subprocess.CompletedProcess:
    """subprocess.run with captured output, but at the time limit the layer's whole process tree is ended: subprocess.run ends only
    the layer, then waits until every child that shares its output has finished."""
    done = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True, **kw)
    try:
        out, err = done.communicate(timeout=timeout)
    except BaseException:  # the limit, or Ctrl-C
        _end_tree(done)
        with suppress(subprocess.TimeoutExpired):  # a child that outlived its parent may still hold the output: it is not waited for
            done.communicate(timeout=5)
        raise
    return subprocess.CompletedProcess(cmd, done.returncode, out, err)


def _end_tree(done: subprocess.Popen) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(done.pid)], capture_output=True, check=False)
    else:
        with suppress(ProcessLookupError):
            os.killpg(done.pid, signal.SIGKILL)
    done.kill()


class ProcessProbe:
    """Runs `<python> -m <module> health --json [--ci] [--dry-run]`. interpreter own: each layer's .venv (Beast, CI); current: this
    python for every layer (a Docker image holds one environment)."""

    def __init__(self, repo: Path, interpreter: str = OWN, env: Mapping[str, str] | None = None,
                 runner: Callable[..., subprocess.CompletedProcess] = run, windows: bool = os.name == "nt"):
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
            done = self.runner(cmd, cwd=self.repo, env=None if self.env is None else dict(self.env), text=True,
                               encoding="utf-8", errors="replace", timeout=limit)
        except subprocess.TimeoutExpired:
            return Answer(error=f"no answer within {limit:g} s")
        except OSError as e:
            return Answer(error=f"could not start {python}: {e}")
        return Answer(done.stdout, done.returncode, _tail(done.stderr))


def _tail(text: str) -> str:
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return lines[-1][:MAX_TAIL] if lines else ""
