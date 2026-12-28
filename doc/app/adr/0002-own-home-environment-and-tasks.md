# 2. Its own home, environment and scheduled tasks

Date: 2026-12-28

## Status

Accepted (Deba, 2026-12-28: "Own home, ENGINE_HOME", "Own environment, app/.venv", "Engine installs its own tasks").

## Context

The Engine wrote under `app/data/` inside the repository, which on Beast is in OneDrive; it ran in the root environment; its three
Task Scheduler tasks were made by hand. Every other layer has a `*_HOME` outside the repository and OneDrive, its own environment, and
installs its own task.

## Decision

- `ENGINE_HOME` (no default; refused when relative, in OneDrive or in the repository) holds everything the Engine writes, logs
  included (`app/core/home.py`). `app.files.safe_path` allows the working directory and `ENGINE_HOME` only.
- `app/pyproject.toml` and `app/uv.lock`: `uv sync --project app` makes `app/.venv`, pinned to the portfolio's and risk's versions.
- `python -m app schedule --install|--show|--remove` makes the three tasks at the hand-made ones' times (`app/adapters/schedule.py`),
  running `app\.venv\Scripts\python.exe -m app <stage>`.
- `python -m app` is the Engine's command line; the HTTPS `/health` is `python -m app serve` (moved to the health layer as `python -m health serve`, doc/health/adr/0001).

## Consequences

- On Beast, once: set `ENGINE_HOME`, move `app\data\risk` and `app\data\logs` into it, `uv sync --project app`, delete the hand-made
  tasks, `python -m app schedule --install`.
- `app/core/window.py` and the tasks' repeat durations are kept equal by a test, so the last try is the one that fails loudly.
