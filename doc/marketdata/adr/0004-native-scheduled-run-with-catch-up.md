# 4. A native scheduled run, at least once a day, with catch-up

Date: 2026-12-14

## Status

Accepted (14 Dec 2026). Decided: Deba for the requirement ("The task scheduler should be atleast once and what are the
solution if a run is missed due to device being offline", design review). Running natively rather than in Docker is plan
decision 6.

Amended (27 Dec 2026, docs audit): there are no analyst or risk containers. The live and portfolio images read the store
through a bind mount of `MARKETDATA_HOME` (`/data/marketdata`; README, `docker run` of the live image); whether DuckDB's lock
crosses that mount is still to be checked on Beast (architecture.md, section 11).

## Context

The old data stages ran in Docker from several Task Scheduler entries, and some relied on timing gaps instead of locks.
The metadata stages fetched only today's files, so a day the PC was off was a day lost. Start-up and wake triggers need
Docker Desktop running, which is not a given after a reboot.

## Decision

Three layers, so no single one has to be perfect:

1. **One Task Scheduler task**, "MarketData Update", created by `python -m marketdata schedule --install`: daily at 20:30
   IST and every 30 minutes for 3 hours after, at start-up and at log-on. It runs a missed start as soon as it can, wakes the
   PC, runs whether or not the user is logged on, starts no second copy, and restarts a failed run every 30 minutes up to 6
   times. It runs the module natively from the repository, not in a container.
2. **Catch-up inside the run.** The update fills every session since the newest one stored, so it is safe to run any number
   of times and a missed run is caught up by the next one.
3. **A freshness guard in the consumers.** The live stages read `md.status()` and wait (exit 3, retried) until the store
   holds their day and no update is writing it.

`update --scheduled` reports busy and behind to Task Scheduler as 0, since a restart can't fix either.

## Consequences

- Lists NSE serves for the newest session only (market caps, surveillance) can't be recovered after a missed day. The store
  keeps the last known list and logs a `gap`; `status` and the mail show it.
- The run log under `<home>/logs/` is the only record of a scheduled run's output.
- The task's action runs the marketdata environment's own Python, `<repo>\marketdata\.venv\Scripts\python.exe -m marketdata
  update --scheduled`, never `uv run`, which exits 1 or 2 on its own errors and may sync the environment at run time (the
  repo's shared conventions, §1). That environment must exist before the task runs: `uv sync --project marketdata` makes it,
  and a change of `marketdata/uv.lock` needs the sync again, since the task never syncs.
- The analyst and risk containers read the store through a bind mount of `MARKETDATA_HOME`; this must be checked on Beast.
