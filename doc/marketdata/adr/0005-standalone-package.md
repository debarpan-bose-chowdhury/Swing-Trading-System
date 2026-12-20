# 5. A standalone package that imports no app code

Date: 2026-12-14

## Status

Accepted (Deba, 14 Dec 2026). Decided: Deba ("a standalone module like `hpo/` and the backtest engine, usable anywhere market
data is needed"; on 15 Dec, during the team review, that it stays fully standalone).

## Context

The data code was spread over `app/` and `backtest/`, with the same NSE client and parsers twice. Deba wants one module that
any part of the system, or another project, can use.

## Decision

`marketdata/` is a top-level package with its own uv project (`marketdata/pyproject.toml`). It imports nothing from `app`,
`backtest` or `hpo`. Its `core/` imports only the standard library, pandas, numpy and `marketdata.core`.
`tests/marketdata/test_boundary.py` enforces both rules. Consumers depend on it, never the other way:
`app/shared/market.py` for the live stages, `backtest/data.py` for the backtest and HPO.

## Consequences

- The module has its own config, CLI, exit codes, lock and log; it does not share the app's.
- The repo's shared conventions (§7) let `marketdata/` import `app.cli` and `app.fileio`. Staying fully standalone means
  recording an exception row there and joining the file-I/O contract tests, as `hpo/core` does.
- **The writer lock follows the repo's lock contract (20 Dec 2026).** Deba asked that the whole repo follow one standard, so
  `marketdata/storage/lock.py` is a copy of the contract (CONVENTIONS §3), not a design of its own, and
  `tests/hpo/test_fileio_contract.py` runs its lock cases against it as against `app.fileio` and `hpo.core`. It used to take
  over a live writer's lock once the file was older than `lock.staleAfterHours`, judge a lock written on another machine by
  age alone, hold JSON (process id, host, start) and clear a take-over guard after 60 seconds. Now a live writer is never
  taken over (past `staleAfterHours` the `Busy` names the lock's age instead), the file holds the process id alone, and a lock
  or guard holding no process id is stale only when written before the machine last started.
- **A lock written before the last start is stale whatever it holds (20 Dec 2026, final review I-2).** A power cut during
  an update leaves its lock; after the restart Windows may give its process id to an unrelated process (and a process this
  user can't query counts as alive), so every scheduled update exited 2 and nothing recovered it. No process that held a lock
  before the start can still run, so the contract (CONVENTIONS §3) now takes such a lock or guard over whatever process id it
  holds, in all three copies. The cost, recorded in §3: the boot test reads the wall clock, so a forward time sync after the
  start can make a running writer's lock read as older than the start; the writer's next write (`refresh`) then finds the lock
  is no longer its own and stops with `Busy`. Kept from its own design: no
  `os.kill` on Windows, only checked fields in the log (never the file's text), and the fsync when the lock is made. One home
  is written from one machine: the lock can't tell whether another machine's process is alive.
- Provider modules load only when a run builds its sources, so the read API loads no HTTP client.
