# 5. A standalone package that imports no app code

Date: 2026-12-14

## Status

Accepted (Deba, 14 Dec 2026). Decided: Deba ("a standalone module like `hpo/` and the backtest engine, usable anywhere market
data is needed"; on 15 Dec, during the team review, that it stays fully standalone).

Amended (27 Dec 2026, docs audit): the portfolio (`portfolio/adapters/marketdata.py`) and the risk manager
(`risk/adapters/marketdata.py`) are consumers too, and `backtest/surv_proxy.py` opens `MarketData` itself. Since 25 Dec 2026
`marketdata/services/` (`run.py`, `actions.py`, `recheck.py`) imports the sibling `news` package through `news.api` to check
price-only splits and large moves (ADR 0007, news ADR 0002). `news/` is installed beside `marketdata/` (the repo root,
`Dockerfile.market`); `marketdata/pyproject.toml` does not declare it, so marketdata alone, outside this repo, no longer runs
the update, the backfill or `recheck-actions`.

## Context

The data code was spread over `app/` and `backtest/`, with the same NSE client and parsers twice. Deba wants one module that
any part of the system, or another project, can use.

## Decision

`marketdata/` is a top-level package with its own uv project (`marketdata/pyproject.toml`). It imports nothing from `app`,
`backtest` or `hpo`. Its `core/` imports only the standard library, pandas, numpy and `marketdata.core`.
`tests/marketdata/test_boundary.py` enforces both rules. Consumers depend on it, never the other way:
`app/adapters/market.py` for the live stages, `backtest/data.py` for the backtest and HPO.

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
  or guard holding no process id is stale only when written before the machine last started. A live process that started
  more than 2 s after the lock or guard was last written holds a reused id and is taken over with a warning (21 Dec 2026,
  final review I-2: a power cut during an update left the lock, Windows gave its id to another process after the restart,
  and every scheduled update exited 2). The start is Windows' creation time, which a clock step can't move; elsewhere, or
  where it can't be read, a live id stays busy, and `refresh()` never dates the lock back. Kept from its own design: no
  `os.kill` on Windows, only checked fields in the log (never the file's text), and the fsync when the lock is made. One home
  is written from one machine: the lock can't tell whether another machine's process is alive.
- Provider modules load only when a run builds its sources, so the read API loads no HTTP client.
