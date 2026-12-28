# 11. The portfolio is a standalone package

Date: 2026-12-22

## Status

Accepted (Deba, 22 Dec 2026, from the PR 37 review: "Implement 1 to 5", point 1, "Standalone").

Amended (27 Dec 2026, docs audit): `app.analyst.costs` is gone, and `portfolio/core/charges.py` is no longer a copy: it is
the charge formula's one home, which the app and the backtest import. The cost rates are the costs block of
`app/config/costs.json` (`costsFile`); `app/config/analyst.json` is gone. `tests/app/test_conventions.py` checks only the exit
codes.

## Context

The portfolio was part of the root project. It imported `app.cli` (exit codes and the three run-ending exceptions),
`app.fileio` (the atomic writer, the strict JSON reader and the run lock) and `app.analyst.costs` (the charge formula), and it
reached into market data's internals: `marketdata.errors`, `marketdata.config` and `marketdata.credentials` (the broker secrets),
`marketdata.services.schedule` (the Windows task) and `marketdata.services.mailer` (the digest). To share the task layout it had
edited `marketdata/services/schedule.py`. The review asked for the layout the other modules follow: market data
(ADR marketdata-0005) and the HPO engine (ADR hpo-0007) each have their own environment and keep their own copy of the helpers
they use, checked by one contract test.

## Decision

- `portfolio/pyproject.toml` and `portfolio/uv.lock` make the portfolio's own environment (`uv sync --project portfolio`),
  pinned to the root lock's versions of duckdb, numpy, pandas, pyarrow, requests and yfinance (it reads the store the
  marketdata environment writes, and the app environment imports the same code). `Dockerfile.portfolio` builds its image.
- The portfolio imports nothing from `app/`. It keeps its own copies: `portfolio/errors.py` (exit codes, Busy, Gate, Refused,
  the parser), `portfolio/files.py` (writer, reader, lock), `portfolio/core/charges.py` (the charge formula),
  `portfolio/services/schedule.py` (the "Portfolio Sync" task), `portfolio/services/mailer.py` (the digest) and
  `portfolio/credentials.py` (the broker secrets).
- From market data it imports only `marketdata.api`, which now exports its `Busy` as public; the portfolio's edits to
  market data's scheduler and SmartAPI provider are undone.
- Settings stay in one place: the cost rates are still the costs block of `app/config/analyst.json` (the portfolio reads it
  as a file through `costsFile`), and the secrets are still the one credentials file (`MARKETDATA_CREDENTIALS` names it, else
  `marketdata/credentials.env`). The portfolio has no variable of its own for it, so it can't point at a second file.
- The scheduled task runs the portfolio environment's own Python (`portfolio\.venv\Scripts\python.exe -m portfolio sync
  --scheduled`), as market data's task runs its own.

## Consequences

- `tests/hpo/test_fileio_contract.py` runs its write, JSON and lock cases against `portfolio.files` too;
  `tests/app/test_conventions.py` checks that `portfolio.errors` keeps app's exit codes and that `portfolio.core.charges`
  gives the same charges as `app.analyst.costs`; `test_layers` and `tests/portfolio/test_boundary.py` refuse any import of
  `app/` or of market data beyond `marketdata.api`.
- CI runs `tests/portfolio` in the portfolio's environment and checks its lock; the deploy workflow builds and smoke-tests its
  image.
- The app's stage runner turns the record's own Busy (its writer lock) into app's Busy, so a stage the record holds still
  exits 2.
- A second environment on the PC: `uv sync --project portfolio` once, and again after each pull that changes its lock. The
  app environment still imports the portfolio (the risk run, signals and the backtest read it through `portfolio.api`).
